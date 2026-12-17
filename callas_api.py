"""
callas_api.py
HTTP API over ws_pdf_tools so quickproof-api can call callas-app instead of
pdftoolbox.exe. One endpoint per pdftoolbox command quickproof-api uses
(see quickproof-api/Helpers/CommandBuilder.cs).

Run with:
    python -m uvicorn callas_api:app --host 0.0.0.0 --port 8000

Environment:
    CALLAS_API_KEY       required; callers send it as the X-Api-Key header
    CALLAS_PROFILES_DIR  recipe JSON folder (default: ./profiles)

Every endpoint takes multipart/form-data with the PDF in `file` and returns
the resulting file. /preflight also returns the report in the
X-Preflight-Report header, shaped like pdftoolbox's finish.json.
"""

import hmac, json, math, os, re, shutil, sys, tempfile
from pathlib import Path

# ws_pdf_tools prints "→" etc.; on Windows a redirected stdout is cp1252 and would
# raise UnicodeEncodeError mid-request
for _stream in (sys.stdout, sys.stderr):
    _stream.reconfigure(encoding="utf-8", errors="replace")

import boto3
import fitz
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from starlette.background import BackgroundTask

import proof3d
import ws_pdf_tools as ws

BASE_DIR     = Path(__file__).parent
PROFILES_DIR = Path(os.environ.get("CALLAS_PROFILES_DIR", BASE_DIR / "profiles"))

# Same bucket/prefix ws_app.py uses for recipe cutpaths
S3_BUCKET         = "quickproof-database-2"
S3_CUTPATH_PREFIX = "Cutpaths-PDF/"
CUTPATHS_DIR      = Path(tempfile.gettempdir()) / "ws_pdf_cache" / "cutpaths"

# Location-aware profile choice (3pc/5pc by production queue), table in location_profiles.json.
# LOCATION_PROFILES_MODE: "off" = ignore, "shadow" (default) = log what the table would pick but keep
# the profile that was sent, "on" = use the table's pick.
LOCATION_PROFILES_PATH = BASE_DIR / "location_profiles.json"
LOCATION_PROFILES_MODE = os.environ.get("LOCATION_PROFILES_MODE", "shadow").strip().lower()

app = FastAPI(title="callas-app API")


def require_api_key(x_api_key: str = Header(default="")):
    expected = os.environ.get("CALLAS_API_KEY", "")
    if not expected:
        raise HTTPException(500, "CALLAS_API_KEY is not configured")
    if not hmac.compare_digest(x_api_key.encode(), expected.encode()):
        raise HTTPException(401, "Invalid API key")


def _save_upload(upload: UploadFile, folder: str, name: str) -> str:
    path = os.path.join(folder, name)
    with open(path, "wb") as fh:
        shutil.copyfileobj(upload.file, fh)
    # Customers sometimes send EPS / legacy .ai (even renamed .pdf): Callas skips those,
    # so turn them into a real PDF first. Real PDFs pass through untouched.
    raw = path + ".raw"
    os.replace(path, raw)
    try:
        ws.convert_to_pdf(raw, path)
    except Exception as e:
        os.replace(raw, path)
        raise HTTPException(422, f"Could not read file as PDF/EPS/AI: {e}")
    os.remove(raw)
    return path


def _respond(path: str, workdir: str, media_type: str, headers: dict = None):
    """Stream the file back, then delete the request's temp folder."""
    return FileResponse(path, media_type=media_type, headers=headers,
                        background=BackgroundTask(shutil.rmtree, workdir, True))


def _load_location_table() -> dict:
    try:
        return json.loads(LOCATION_PROFILES_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[LOCATION] cannot read {LOCATION_PROFILES_PATH.name}: {e}")
        return {}


def resolve_profile(product: str, queue: str = "", location: str = "") -> str:
    """Pick the real profile for a location-based product from the order's location
    (the `location` field, CA/PA/MX) or, when that is not sent, from the production queue's prefix.

    `product` may be the base name (6ft-4-multi) or one of its per-location names
    (6ft-4-multi-5-piece). Products that are not in location_profiles.json are returned unchanged.
    In "shadow" mode the choice is only logged; the profile that was sent is still the one used."""
    mode = LOCATION_PROFILES_MODE
    if mode == "off":
        return product
    table = _load_location_table()
    profiles = table.get("profiles") or {}
    sent = (product or "").strip()
    base = sent if sent in profiles else next(
        (b for b, per in profiles.items() if sent in per.values()), None)
    if base is None:
        return product                       # not location-based (e.g. the 4ft multis)
    q = (queue or "").strip()
    raw = (location or "").strip()
    prefixes = table.get("queue_prefixes") or {}
    qloc = prefixes.get(q.split("_")[0].upper()) if q else None
    if raw:
        key = raw.upper()
        loc = ((table.get("location_aliases") or {}).get(key)
               or (key if key in (table.get("locations") or []) else prefixes.get(key)))
        source = f"location={raw}"
        if q and qloc and loc and qloc != loc:
            print(f"[LOCATION] note: location says {loc} but queue {q} says {qloc}")
    elif q:
        loc, source = qloc, f"queue={q}"
    else:
        print(f"[LOCATION] mode={mode} no location or queue sent: sent={sent} base={base} -> unchanged")
        return product
    if loc is None or loc not in profiles[base]:
        print(f"[LOCATION] mode={mode} cannot read the location from {source}: sent={sent}")
        if mode == "on":
            raise HTTPException(422, f"Cannot tell the location from {source}")
        return product
    resolved = profiles[base][loc]
    verdict = "MATCH" if resolved == sent else ("BASE" if sent == base else "MISMATCH")
    print(f"[LOCATION] mode={mode} {source} loc={loc} sent={sent} table={resolved} {verdict}")
    return resolved if mode == "on" else product


def find_recipe(product: str) -> dict | None:
    """Recipe whose name (or file stem) matches the quickproof product name."""
    key = (product or "").strip().lower()
    if not key or not PROFILES_DIR.exists():
        return None
    for p in sorted(PROFILES_DIR.rglob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if data.get("type") == "recipe" and key in (str(data.get("name", "")).lower(), p.stem.lower()):
            return data
    return None


def _fetch_cutpath(name: str) -> None:
    """Download a recipe cutpath from S3 into CUTPATHS_DIR (cached)."""
    if not name or (CUTPATHS_DIR / name).exists():
        return
    (CUTPATHS_DIR / name).parent.mkdir(parents=True, exist_ok=True)   # names may include a subfolder
    try:
        boto3.client("s3").download_file(S3_BUCKET, S3_CUTPATH_PREFIX + name,
                                         str(CUTPATHS_DIR / name))
    except Exception as e:
        # run_recipe would carry on and return a production file with no cutpath; fail instead
        # so quickproof-api falls back to pdftoolbox
        print(f"[S3 fetch error] {S3_CUTPATH_PREFIX + name}: {e}")
        raise HTTPException(502, f"Cutpath '{name}' could not be fetched from S3")


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/recipe", dependencies=[Depends(require_api_key)])
def recipe(product: str, location: str = ""):
    """Is there a recipe for this product (at this location)? quickproof-api asks before a proof:
    404 = run the whole proof on pdftoolbox instead."""
    name = resolve_profile(product, "", location)
    if find_recipe(name) is None:
        raise HTTPException(404, f"No callas-app recipe for product '{name}'")
    return {"product": name}


@app.post("/preflight", dependencies=[Depends(require_api_key)])
def preflight(file: UploadFile = File(...), product: str = Form(...),
              width_in: float | None = Form(None), height_in: float | None = Form(None),
              queue: str = Form(""), location: str = Form("")):
    """Recipe preflight colour fixes + page-size check (pdftoolbox preflight KFPX)."""
    product = resolve_profile(product, queue, location)
    workdir = tempfile.mkdtemp(prefix="callas_")
    src = _save_upload(file, workdir, "in.pdf")
    out = os.path.join(workdir, "out.pdf")
    errors = []

    try:
        with fitz.open(src) as doc:
            encrypted = bool(doc.needs_pass or doc.is_encrypted)
    except Exception as e:
        encrypted = False
        errors.append(f"Could not open PDF: {e}")

    recipe = find_recipe(product)
    if errors or encrypted:
        shutil.copy2(src, out)
    elif recipe is None:
        errors.append(f"No callas-app recipe for product '{product}'")
        shutil.copy2(src, out)
    else:
        target = recipe.get("preflight") or ""
        if target in ws._PREFLIGHT_TARGETS:
            ws.preflight_colors(src, out, target)
        else:
            shutil.copy2(src, out)

        size = dict(recipe.get("check_size") or {})
        # Product HasVariables dimensions win over the recipe, as with --setvariable
        if width_in and height_in:
            size.update(width_inch=width_in, height_inch=height_in)
        if size.get("width_inch") and size.get("height_inch"):
            results = ws.check_page_size(out, width_inch=size["width_inch"],
                                         height_inch=size["height_inch"],
                                         tolerance_inch=size.get("tolerance_inch", 1.0))
            errors += [r["message"] for r in results if not r["passed"]]

    # Template elements are left in the file and printed, so the customer is warned instead
    # (production KFPX rule "File contains template elements": a document-level warning).
    warnings = []
    if not encrypted:
        try:
            tpl = ws.find_template_spot_names(out)
        except Exception as e:
            tpl = []
            print(f"[template check] failed: {e}")
        if tpl:
            warnings.append("File contains template elements: " + ", ".join(tpl)
                            + " — these areas will print. Remove template elements before uploading if unintended.")

    report = {
        "doc_errors":        len(errors),
        "doc_warnings":      len(warnings),
        "doc_size":          os.path.getsize(src),
        "pdf_encrypted":     encrypted,
        "doc_errors_list":   errors[:20],
        "doc_warnings_list": warnings[:20],
        # KFPX finish.json shape: QuickProof's ProofMessage.GetWarningMessage reads this list by hit name
        "doc_warning_list":  [{"name": n.replace("Template Layer", "Template Color Used")} for n in tpl] if warnings else [],
    }
    return _respond(out, workdir, "application/pdf",
                    {"X-Preflight-Report": json.dumps(report)})


@app.post("/split", dependencies=[Depends(require_api_key)])
def split(file: UploadFile = File(...), page: int = Form(...)):
    """Return one page (1-based) of a multi-page PDF (pdftoolbox --splitpdf)."""
    workdir = tempfile.mkdtemp(prefix="callas_")
    src = _save_upload(file, workdir, "in.pdf")
    out = os.path.join(workdir, "out.pdf")
    with fitz.open(src) as doc:
        if not 1 <= page <= len(doc):
            shutil.rmtree(workdir, True)
            raise HTTPException(400, f"page {page} out of range 1..{len(doc)}")
        single = fitz.open()
        single.insert_pdf(doc, from_page=page - 1, to_page=page - 1)
        single.save(out, garbage=4, deflate=True)
        single.close()
    return _respond(out, workdir, "application/pdf")


@app.post("/spot-to-cmyk", dependencies=[Depends(require_api_key)])
def spot_to_cmyk(file: UploadFile = File(...)):
    """Template spot colours → CMYK (ConvertTemplateSpotColorsToCMYK KFPX)."""
    workdir = tempfile.mkdtemp(prefix="callas_")
    src = _save_upload(file, workdir, "in.pdf")
    out = os.path.join(workdir, "out.pdf")
    ws.convert_template_colors_to_cmyk(src, out)
    return _respond(out, workdir, "application/pdf")


CUT_SAFE_IN = 2.0   # safe margin of the cut-to-size template (the site's TEMPO engine: safeMarginX/Y 2.0", no bleed)


FINISH_LABELS = {
    "pole": "Pole pocket", "hem": "Hem", "cut": "Cut to size", "seg": "SEG strip",
    "grommet-black": "Black grommets", "grommet-brass": "Brass grommets", "grommet-nickel": "Nickel grommets",
    "velcro-hook": "Velcro hook (rough side)", "velcro-loop": "Velcro loop (soft side)", "velcro-both": "Velcro hook and loop",
}


def read_finishing(raw: str | None) -> dict | None:
    """The finishing of a custom-size line (QuickProof Proof.Finishing, from the sync app): {fin, size, where, note}.
    Held again to the known kinds and plain words; None when it is not such a finishing."""
    try:
        d = json.loads(raw) if raw else None
    except ValueError:
        return None
    if not isinstance(d, dict) or d.get("fin") not in FINISH_LABELS:
        return None
    out = {"fin": d["fin"]}
    size = str(d.get("size") or "")
    if size:
        try:
            out["size_in"] = float(size.replace("in", "").strip())
        except ValueError:
            return None
        if not 0 < out["size_in"] <= 10:
            return None
    where = str(d.get("where") or "")[:60]
    if where:
        out["where"] = where
    note = " ".join(str(d.get("note") or "").split())[:300]
    if note and where.lower().startswith("custom"):
        out["note"] = note
    return out


def finishing_words(f: dict) -> str:
    """The finishing in words for the proof: "Pole pocket 2.5 in, top and bottom", "Black grommets, custom: 3 on top"."""
    words = FINISH_LABELS[f["fin"]]
    if "size_in" in f:
        words += f" {f['size_in']:g} in"
    if f.get("where"):
        words += ", " + f["where"].lower()
    if f.get("note"):
        words += ": " + f["note"]
    return words


def _edges(where: str) -> list:
    """The edges a "where" names (Top, Bottom, Top and bottom, Left and right, All 4 sides); Custom names none."""
    t = (where or "").lower()
    if "all 4" in t:
        return ["top", "bottom", "left", "right"]
    return [e for e in ("top", "bottom", "left", "right") if re.search(rf"\b{e}\b", t)]


GROMMET_IN = 0.75        # Brian's production files (Scrim-10x2 hem + grommet, Dec 4 2026): a grommet's centre 0.75 in in from the cut
GROMMET_GAP_IN = 24.0    # and at most 24 in apart along an edge (10 x 2 ft: 6 along each long edge, 12 in all)


def _grommets(where: str, w: float, h: float) -> list:
    """Grommet centres (points, on a W x H pt piece), 0.75 in in from the edges: the 4 corners; plus the middles of top and
    bottom (6); or every 2 ft, evenly spaced at most 24 in apart (the store counts the same: assets/ws-sqft.js chargeOf)."""
    g = GROMMET_IN * 72
    pts = [(g, g), (w - g, g), (g, h - g), (w - g, h - g)]
    t = (where or "").lower()
    if "middle" in t or "(6)" in t:
        pts += [(w / 2, g), (w / 2, h - g)]
    elif "2 ft" in t:
        gaps = lambda x: max(1, math.ceil((x - 2 * g) / (GROMMET_GAP_IN * 72) - 1e-9))
        nx, ny = gaps(w), gaps(h)
        pts += [(g + (w - 2 * g) * i / nx, y) for i in range(1, nx) for y in (g, h - g)]
        pts += [(x, g + (h - 2 * g) * i / ny) for i in range(1, ny) for x in (g, w - g)]
    elif t.startswith("custom"):
        return []                                                   # placed by hand from the note
    return pts


GROMMET_HEM_IN = 1.0     # the hem a grommet is set in, added on every edge (Brian's 10 x 2 ft file: 1 in all round)
VELCRO_BLEED_IN = 1.0    # Orlando, Dec 5 2026: 1 in bleed at a Velcro edge
POCKET_FOLD_IN = 0.5   # Kerwin, Dec 4 2026: a pocket loses about 0.5 in in the fold (4.5 in of material = a 4 in pocket laid flat)


def allowances(finishing: dict | None) -> dict:
    """Material added past the cut size on each edge, inches (Brian and Kerwin, Dec 4 2026): no bleed; a hem adds its size
    on every edge; grommets their 1 in hem on every edge; a pole pocket its size + 0.5 in at each pocket edge; Velcro 1 in
    at each Velcro edge (Dec 5); cut to size adds nothing."""
    f = finishing or {}
    fin, out = f.get("fin", ""), {"top": 0.0, "bottom": 0.0, "left": 0.0, "right": 0.0}
    if fin == "hem":
        out = {e: f.get("size_in") or 0.25 for e in out}
    elif fin.startswith("grommet"):
        # grommets are set in a hemmed edge: Brian's Scrim-10x2 hem + grommet file is 122 x 26 in for a 120 x 24 piece
        out = {e: GROMMET_HEM_IN for e in out}
    elif fin == "pole":
        for e in _edges(f.get("where", "")):
            out[e] = (f.get("size_in") or 2) + POCKET_FOLD_IN
    elif fin.startswith("velcro"):
        # Orlando via Kerwin, Dec 5 2026: 1 in bleed to sew the Velcro on, at each Velcro edge.
        # ponytail: "Custom" names no edge, so it gets all 4: spare material is trimmed, missing material cannot be added
        for e in _edges(f.get("where", "")) or list(out):
            out[e] = VELCRO_BLEED_IN
    return out


def production_file(src: str, path: str, width_in: float, height_in: float, finishing: dict | None = None) -> str:
    """The production PDF of a custom-size piece, laid out as Brian's files are: the art at the cut size (TrimBox), the page
    grown by the allowances (a hem's size, a pocket's size + 0.5 in) with a magenta line on the page edge (the material's
    cut), and grommet marks: 1/8 in circles, 1 pt black stroke, cyan fill (as PreFlow), at the grommets' centres. ponytail: the allowance is left
    white (Brian's 10 x 2 ft file has its margin white); the art is not stretched into it."""
    a = allowances(finishing)
    w, h = width_in * 72, height_in * 72
    W, H = w + (a["left"] + a["right"]) * 72, h + (a["top"] + a["bottom"]) * 72
    trim = fitz.Rect(a["left"] * 72, a["top"] * 72, a["left"] * 72 + w, a["top"] * 72 + h)
    art = fitz.open(src)
    doc = fitz.open()
    page = doc.new_page(width=W, height=H)
    page.show_pdf_page(trim, art, 0, keep_proportion=False)
    page.set_trimbox(trim)
    f = finishing or {}
    if f.get("fin", "").startswith("grommet"):
        # Brian/Kerwin, Dec 5 2026: as PreFlow draws them, a black stroke with a cyan fill, so a mark shows on any background
        for x, y in _grommets(f.get("where", ""), w, h):
            page.draw_circle((trim.x0 + x, trim.y0 + y), 4.5, color=(0, 0, 0), fill=(0, 0.682, 0.937), width=1)
    page.draw_rect(page.rect, color=(0.926, 0, 0.548), width=1)
    doc.save(path)
    doc.close()
    art.close()
    return path


def cut_to_size_template(path: str, width_in: float, height_in: float, kind: str, finishing: dict | None = None) -> str:
    """Draw the template of a custom cut-to-size piece, W x H inches, no bleed.
    overlay = the customer's proof: the cut line, the 2" safe area dashed, the finishing drawn (pocket folds, hem
              stitching, grommets, Velcro strips at the edges chosen) and the size and finishing in words.
    cutpath = the cut line, and the grommet holes."""
    w, h = width_in * 72, height_in * 72
    doc = fitz.open()
    page = doc.new_page(width=w, height=h)
    cut = fitz.Rect(0, 0, w, h)
    page.draw_rect(cut, color=(1, 0, 1), width=2)                      # magenta cut line on the trim
    f = finishing or {}
    fin = f.get("fin", "")
    if fin.startswith("grommet"):
        for x, y in _grommets(f.get("where", ""), w, h):
            page.draw_circle((x, y), 18, color=(1, 0, 1), width=1.5)   # a 1/2 in hole
    if kind == "overlay":
        m = CUT_SAFE_IN * 72
        safe = fitz.Rect(m, m, w - m, h - m)
        if safe.width > 36 and safe.height > 36:                     # ponytail: no safe line on pieces under 5" a side
            page.draw_rect(safe, color=(0, 0.6, 1), width=1.5, dashes="[12 8] 0")
        green = (0, 0.55, 0.25)
        if fin == "pole" or fin.startswith("velcro"):
            # a pocket: its fold, size in from the edge (ponytail: drawn on the art; the art is not enlarged for it);
            # Velcro: a 2 in strip along the edge
            d = (f.get("size_in") or 2) * 72 if fin == "pole" else 2 * 72
            for e in _edges(f.get("where", "")):
                band = {"top": fitz.Rect(0, 0, w, d), "bottom": fitz.Rect(0, h - d, w, h),
                        "left": fitz.Rect(0, 0, d, h), "right": fitz.Rect(w - d, 0, w, h)}[e]
                page.draw_rect(band, color=green, width=1.5, dashes="[6 6] 0",
                               fill=green if fin != "pole" else None, fill_opacity=0.15)
        elif fin == "hem" or fin.startswith("grommet"):
            s = (f.get("size_in") or 0.25) * 72
            page.draw_rect(fitz.Rect(s, s, w - s, h - s), color=green, width=1, dashes="[4 4] 0")   # the stitching
        size = max(8, min(24, w / 60))
        label = f"Cut to size {width_in:g} x {height_in:g} in. Keep text inside the dashed line."
        lines = [label] + ([finishing_words(f)] if fin else [])
        for i, text in enumerate(reversed(lines)):
            page.insert_text((10, h - 10 - i * size * 1.3), text, fontsize=size, color=(1, 0, 1))
    doc.save(path)
    doc.close()
    return path


@app.post("/overlay", dependencies=[Depends(require_api_key)])
def overlay(file: UploadFile = File(...), overlay: UploadFile | None = File(None),
            placement: str = Form("Center"), width_in: float | None = Form(None),
            height_in: float | None = Form(None), kind: str = Form("overlay"), finishing: str | None = Form(None)):
    """Stamp an overlay or cutpath PDF on the art (pdftoolbox --overlay). With no overlay file,
    width_in + height_in draw the cut-to-size template of that size (kind overlay|cutpath)."""
    if placement not in ("Center", "TopCenter"):
        raise HTTPException(400, "placement must be Center or TopCenter")
    if overlay is None:
        if kind not in ("overlay", "cutpath"):
            raise HTTPException(400, "kind must be overlay or cutpath")
        if not (width_in and height_in and 0 < width_in <= 1200 and 0 < height_in <= 1200):
            raise HTTPException(400, "an overlay file, or width_in and height_in (inches, up to 1200), is needed")
    workdir = tempfile.mkdtemp(prefix="callas_")
    src = _save_upload(file, workdir, "in.pdf")
    ov  = (_save_upload(overlay, workdir, "overlay.pdf") if overlay is not None
           else cut_to_size_template(os.path.join(workdir, "overlay.pdf"), width_in, height_in, kind,
                                     read_finishing(finishing)))
    out = os.path.join(workdir, "out.pdf")
    ws.stamp_overlay(src, out, ov, opacity=1.0, placement=placement)
    return _respond(out, workdir, "application/pdf")


@app.post("/jpeg", dependencies=[Depends(require_api_key)])
def jpeg(file: UploadFile = File(...), dpi: int = Form(72)):
    """Low-res preview of the first page (pdftoolbox --saveasimg)."""
    if not 1 <= dpi <= 300:
        raise HTTPException(400, "dpi must be 1..300")
    workdir = tempfile.mkdtemp(prefix="callas_")
    src = _save_upload(file, workdir, "in.pdf")
    paths = ws.export_jpeg(src, os.path.join(workdir, "out.jpg"), dpi=dpi)
    return _respond(paths[0], workdir, "image/jpeg")


def _pixel_analyze(raw: str, workdir: str, width_in: float, warn_ppi: float, fail_ppi: float) -> dict:
    """Find low-resolution / blocky artwork.

    PDF with placed images -> exact effective ppi per image (reliable: WARN / FAIL).
    PDF with one page-size image, or a JPG/PNG/TIFF -> tile scan for blocky pixelation.
    That scan is only a screening tool (it can miss soft areas and flag busy textures),
    so its findings are REVIEW, never FAIL: Graphics looks and decides.
    Two signals: block-scan (hard-edged pixelation) and softness (blurry, upscaled art).
    Positions are inches from the top-left of the page (or image).
    """
    import pixelation_check as pc
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    with open(raw, "rb") as fh:
        is_pdf = fh.read(5) == b"%PDF-"

    def level(ppi):
        return "FAIL" if ppi < fail_ppi else ("WARN" if ppi < warn_ppi else "OK")

    findings, mode, canvas_ppi, scan_path = [], "", None, None
    softness_out = None
    off_x = off_y = 0.0
    if is_pdf:
        doc = fitz.open(raw)
        page = doc[0]
        placed = []
        for im in page.get_images(full=True):
            for r in page.get_image_rects(im[0]):
                if r.width > 0 and r.height > 0:
                    placed.append((im[0], im[2], im[3], r))
        big = [t for t in placed if (t[3].width * t[3].height) / (page.rect.width * page.rect.height) >= 0.9]
        if big and len(big) == len(placed):   # everything on the page is a page-size image (duplicates / stacked layers)
            xref, pxw, pxh, r = big[-1]
            scan_path = os.path.join(workdir, "flat.png")
            if len(placed) == 1:
                # one image = the art itself: scan its own pixels
                pm = fitz.Pixmap(doc, xref)
                if pm.colorspace is not None and pm.colorspace.n >= 4:
                    pm = fitz.Pixmap(fitz.csRGB, pm)
                width_in = width_in or r.width / 72.0
                off_x, off_y = r.x0 / 72.0, r.y0 / 72.0
            else:
                # stacked page-size images (masks / blend modes): the visible art only exists
                # once the page is composited, so scan a render at the image's own ppi (max 150)
                render_dpi = int(max(50, min(150, pxw / (r.width / 72.0))))
                pm = page.get_pixmap(dpi=render_dpi)
                width_in = page.rect.width / 72.0
            pm.save(scan_path)
            mode = "flattened-pdf"
        else:
            mode = "layered-pdf"
            for xref, pxw, pxh, r in placed:
                w_in, h_in = r.width / 72.0, r.height / 72.0
                if w_in < 0.5 or h_in < 0.5:
                    continue
                ppi = min(pxw / w_in, pxh / h_in)
                lv = level(ppi)
                if lv != "OK":
                    findings.append(dict(x_in=round(r.x0 / 72.0, 2), y_in=round(r.y0 / 72.0, 2),
                                         w_in=round(w_in, 2), h_in=round(h_in, 2),
                                         eff_ppi=round(ppi, 1), level=lv, source="placed-image"))
    else:
        scan_path = raw
        mode = "raster"
        if not width_in:
            dpi = (Image.open(raw).info.get("dpi") or (0, 0))[0]
            if dpi and dpi > 1:
                width_in = Image.open(raw).size[0] / float(dpi)
    if scan_path:
        if not width_in:
            raise HTTPException(422, "width_in is required for flattened files without a usable DPI tag")
        canvas_ppi = Image.open(scan_path).size[0] / width_in
        res = pc.scan(scan_path, canvas_ppi, warn_ppi=warn_ppi, fail_ppi=fail_ppi)
        for g in res["regions"]:
            findings.append(dict(x_in=round(off_x + g["x"] / canvas_ppi, 2), y_in=round(off_y + g["y"] / canvas_ppi, 2),
                                 w_in=round(g["w"] / canvas_ppi, 2), h_in=round(g["h"] / canvas_ppi, 2),
                                 eff_ppi=g["eff_ppi"], level="REVIEW", source="block-scan"))
        soft = res.get("softness")
        if soft:
            if soft["soft"]:
                for t in soft["softest"]:
                    findings.append(dict(x_in=round(off_x + t["x"] / canvas_ppi, 2), y_in=round(off_y + t["y"] / canvas_ppi, 2),
                                         w_in=round(t["w"] / canvas_ppi, 2), h_in=round(t["h"] / canvas_ppi, 2),
                                         edge_width_in=round(t["width_px"] / canvas_ppi, 3),
                                         level="REVIEW", source="softness"))
            softness_out = {k: soft[k] for k in ("edges", "median_px", "share_sharp", "share_soft", "soft")}
            softness_out["median_edge_in"] = round(soft["median_px"] / canvas_ppi, 3)
    worst = "OK"
    for lv in ("FAIL", "WARN", "REVIEW"):
        if any(f["level"] == lv for f in findings):
            worst = lv
            break
    signals = None
    if softness_out is not None:
        signals = {"soft_art": softness_out["soft"],
                   "block_areas": sum(1 for f in findings if f["source"] == "block-scan")}
    return {"result": worst, "mode": mode, "is_pdf": is_pdf,
            "canvas_ppi": round(canvas_ppi, 1) if canvas_ppi else None,
            "softness": softness_out, "signals": signals,
            "thresholds": {"warn_ppi": warn_ppi, "fail_ppi": fail_ppi},
            "findings": findings}


def _pixel_input(file: UploadFile, warn_ppi: float, fail_ppi: float):
    if warn_ppi < fail_ppi:
        raise HTTPException(400, "warn_ppi must be >= fail_ppi")
    workdir = tempfile.mkdtemp(prefix="callas_")
    raw = os.path.join(workdir, "in.bin")
    with open(raw, "wb") as fh:
        shutil.copyfileobj(file.file, fh)
    return workdir, raw


@app.post("/pixelcheck", dependencies=[Depends(require_api_key)])
def pixelcheck(file: UploadFile = File(...), width_in: float = Form(0.0),
               warn_ppi: float = Form(50.0), fail_ppi: float = Form(35.0)):
    """Low-res / pixelation check. result: OK | REVIEW | WARN | FAIL (see _pixel_analyze)."""
    workdir, raw = _pixel_input(file, warn_ppi, fail_ppi)
    try:
        out = _pixel_analyze(raw, workdir, width_in, warn_ppi, fail_ppi)
        out.pop("is_pdf", None)
        return out
    finally:
        shutil.rmtree(workdir, True)


def _pixel_crops(raw: str, info: dict, dpi: int = 100, crop_in: float = 8.0, max_crops: int = 12):
    """Actual-size JPEG crops of the flagged areas. Returns [(filename, jpeg_bytes, report_dict)]."""
    import io
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    order = {"FAIL": 0, "WARN": 1, "REVIEW": 2}
    picks = sorted(info["findings"], key=lambda f: (order[f["level"]], -f["w_in"] * f["h_in"]))[:max_crops]
    if info["is_pdf"]:
        page = fitz.open(raw)[0]
        pw, ph = page.rect.width / 72.0, page.rect.height / 72.0
    else:
        img = Image.open(raw).convert("RGB")
        pw, ph = img.size[0] / info["canvas_ppi"], img.size[1] / info["canvas_ppi"]
    out = []
    for f in picks:
        # crop window centred on the visible part of the finding
        x0, y0 = max(f["x_in"], 0.0), max(f["y_in"], 0.0)
        x1, y1 = min(f["x_in"] + f["w_in"], pw), min(f["y_in"] + f["h_in"], ph)
        if x1 <= x0 or y1 <= y0:
            continue
        cw, ch = min(x1 - x0, crop_in), min(y1 - y0, crop_in)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        bx0 = min(max(cx - cw / 2, 0.0), pw - cw)
        by0 = min(max(cy - ch / 2, 0.0), ph - ch)
        if info["is_pdf"]:
            clip = fitz.Rect(bx0 * 72, by0 * 72, (bx0 + cw) * 72, (by0 + ch) * 72)
            pm = page.get_pixmap(dpi=dpi, clip=clip)
            if pm.colorspace is not None and pm.colorspace.n != 3:
                pm = fitz.Pixmap(fitz.csRGB, pm)
            crop = Image.frombytes("RGB", (pm.width, pm.height), pm.samples)
        else:
            cp = info["canvas_ppi"]
            crop = img.crop((int(bx0 * cp), int(by0 * cp), int((bx0 + cw) * cp), int((by0 + ch) * cp)))
        jb = io.BytesIO()
        crop.save(jb, "JPEG", quality=92)
        name = f"pic{len(out) + 1}.jpg"
        out.append((name, jb.getvalue(),
                    dict(file=name, x_in=round(bx0, 2), y_in=round(by0, 2), w_in=round(cw, 2), h_in=round(ch, 2),
                         eff_ppi=f.get("eff_ppi"), edge_width_in=f.get("edge_width_in"),
                         level=f["level"], source=f["source"])))
    return out


@app.post("/pixelcrops", dependencies=[Depends(require_api_key)])
def pixelcrops(file: UploadFile = File(...), width_in: float = Form(0.0),
               warn_ppi: float = Form(50.0), fail_ppi: float = Form(35.0),
               dpi: int = Form(100), crop_in: float = Form(8.0), max_crops: int = Form(12)):
    """Zip of actual-size crops (pic1.jpg, pic2.jpg ...) of every flagged area + report.json.

    Same job as scrubbing the art at 100% in Photoshop and cropping the problem spots.
    """
    import io, zipfile
    if not 20 <= dpi <= 300 or not 1 <= max_crops <= 40 or not 1 <= crop_in <= 30:
        raise HTTPException(400, "dpi 20..300, max_crops 1..40, crop_in 1..30")
    workdir, raw = _pixel_input(file, warn_ppi, fail_ppi)
    try:
        info = _pixel_analyze(raw, workdir, width_in, warn_ppi, fail_ppi)
        crops = _pixel_crops(raw, info, dpi, crop_in, max_crops)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data, _ in crops:
                z.writestr(name, data)
            z.writestr("report.json", json.dumps(dict(result=info["result"], mode=info["mode"],
                                                      crops=[c[2] for c in crops]), indent=2))
        return Response(buf.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="pixelation-crops.zip"',
                                 "X-Pixel-Result": info["result"]})
    finally:
        shutil.rmtree(workdir, True)


# ── RGB / Pantone colour check: /colorcheck, /colorpreview, /tocmyk (see color_api.py) ──
import color_api
color_api.register(app, require_api_key, _save_upload, _respond)

# ── Scale-to-fit: /fitcheck, /fit (see fit_api.py) ──
import fit_api
fit_api.register(app, require_api_key, _save_upload, _respond)


@app.post("/finish", dependencies=[Depends(require_api_key)])
def finish(file: UploadFile = File(...), product: str = Form(...),
           order_name: str = Form(""), queue: str = Form(""), location: str = Form(""),
           width_in: float | None = Form(None), height_in: float | None = Form(None), finishing: str | None = Form(None)):
    """Recipe finishing → production PDF (pdftoolbox finishing KFPX). A custom-size piece (width_in + height_in, a
    <SKU>-custom product) gets its production file drawn from its size and finishing instead (production_file)."""
    if width_in is not None or height_in is not None:
        if not (width_in and height_in and 0 < width_in <= 1200 and 0 < height_in <= 1200):
            raise HTTPException(400, "width_in and height_in are inches, up to 1200")
        workdir = tempfile.mkdtemp(prefix="callas_")
        src = _save_upload(file, workdir, "in.pdf")
        out = production_file(src, os.path.join(workdir, "out.pdf"), width_in, height_in, read_finishing(finishing))
        return _respond(out, workdir, "application/pdf")
    product = resolve_profile(product, queue, location)
    recipe = find_recipe(product)
    if recipe is None:
        raise HTTPException(404, f"No callas-app recipe for product '{product}'")
    # Art is already preflighted, overlaid and cut by earlier calls; run finishing only
    recipe = dict(recipe, preflight="", overlay="", cutpath="", check_size={})
    lbl = recipe.get("labels") or (recipe["finishing"] if isinstance(recipe.get("finishing"), dict)
                                   and recipe["finishing"].get("type") == "flag_label" else None)
    if lbl is not None:
        _fetch_cutpath(lbl.get("cutpath"))
        if order_name:
            # ponytail: var_order_name equivalent — fills the recipe's "ORDER #00000" placeholder
            lbl = dict(lbl, placeholder=lbl.get("placeholder", "ORDER #00000").replace("00000", order_name))
            recipe["labels"] = lbl
    _fetch_cutpath(recipe.get("impose_cutpath"))
    _fetch_cutpath(recipe.get("finishing_cutpath"))

    workdir = tempfile.mkdtemp(prefix="callas_")
    src = _save_upload(file, workdir, "in.pdf")
    result = ws.run_recipe(src, recipe, profiles_dir=str(PROFILES_DIR),
                           cutpaths_dir=str(CUTPATHS_DIR))
    out = os.path.join(workdir, "out.pdf")
    shutil.copy2(result["finished_pdf"], out)
    return _respond(out, workdir, "application/pdf")


@app.post("/model3d", dependencies=[Depends(require_api_key)])
def model3d(file: UploadFile = File(...), product: str = Form(...), format: str = Form("html")):
    """3D proof of the art: `html` = interactive viewer page, `glb` = textured model.
    204 when the product has no 3D mesh. Tent pages map to sides: Front, Right, Back, Left;
    flags use page 1."""
    if format not in ("html", "glb"):
        raise HTTPException(400, "format must be html or glb")
    recipe = find_recipe(product) or {}
    mesh = recipe.get("mesh") or ""
    if not proof3d.has_mesh(mesh):
        return Response(status_code=204)
    workdir = tempfile.mkdtemp(prefix="callas_")
    try:
        src = _save_upload(file, workdir, "in.pdf")
        jpegs = []
        with fitz.open(src) as doc:
            # export_jpeg returns page 1 only when pdftocairo is installed, so render page by page
            for i in range(min(len(doc), 4 if mesh.startswith("tent") else 1)):
                one = os.path.join(workdir, f"p{i}.pdf")
                with fitz.open() as single:
                    single.insert_pdf(doc, from_page=i, to_page=i)
                    single.save(one)
                jpegs.append(ws.export_jpeg(one, os.path.join(workdir, f"p{i}.jpg"))[0])
        if format == "glb":
            return Response(proof3d.build_glb(mesh, jpegs), media_type="model/gltf-binary")
        return Response(proof3d.build_viewer_html(mesh, jpegs, recipe.get("name") or product),
                        media_type="text/html")
    finally:
        shutil.rmtree(workdir, True)
