"""RGB / Pantone color check for customer artwork.

Large-format printing is CMYK only, so a customer PDF in RGB color mode is flagged
and the customer can (a) see an on-screen simulation of how it will look in print
and (b) convert it to CMYK (GRACoL 2013) for new proofs, or keep the RGB file.

Three jobs:
  analyze(path)   - find RGB images / vectors / shadings and classify spot colors
                    (Pantone coated "C" is the only Pantone family we can approach)
  preview(...)    - "as uploaded" vs "as printed" images + a shift heat-map
  convert_to_cmyk - Ghostscript RGB -> CMYK through the GRACoL ICC profile
"""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageCms

Image.MAX_IMAGE_PIXELS = None

HERE = Path(__file__).resolve().parent
ICC_NAME = "GRACoL2013_CRPC6.icc"
FABRIC_ICC = "StretchPolyBlend.icc"       # drop the real fabric profile in ./color and it is used automatically
MATERIALS = {"paper": "GRACoL 2013 - coated paper reference",
             "stretch": "Stretch Poly Blend"}


def find_material_icc(material: str):
    """Real ICC for a material, or None. 'paper' is the GRACoL profile."""
    if material == "stretch":
        for cand in (os.environ.get("STRETCH_ICC", ""), str(HERE / "color" / FABRIC_ICC), str(HERE / FABRIC_ICC)):
            if cand and os.path.isfile(cand):
                return cand
    return None


def _color_dir() -> Path:
    d = HERE / "color"
    d.mkdir(exist_ok=True)
    return d


def _icc_ok(b: bytes) -> bool:
    return len(b) > 128 and b[36:40] == b"acsp" and b[12:16] == b"prtr" and b[16:20] == b"CMYK"


def _icc_from_pmm(data: bytes) -> tuple[bytes, dict]:
    """PrintFactory .pmm is a zip. The printer profile is the CMYK 'prtr' ICC inside it (the
    'Visual Match >' files are DeviceLinks and are skipped). Also reads media/mode/dates from the XML."""
    import io, zipfile
    z = zipfile.ZipFile(io.BytesIO(data))
    cands = []
    for n in z.namelist():
        if not n.lower().endswith(".icc") or n.startswith("Visual Match"):
            continue
        b = z.read(n)
        if _icc_ok(b):
            cands.append((n, b))
    if not cands:
        raise ValueError("No CMYK printer profile (ICC) found inside this PMM")
    cands.sort(key=lambda t: (not t[0].startswith("VISU"), "reduction" in t[0].lower() or "%" in t[0], len(t[0])))
    meta = dict(source_entry=cands[0][0])
    try:
        import xml.etree.ElementTree as ET
        x = ET.fromstring(z.read("PrinterCalibration.xml"))
        meta.update(media=(x.findtext("Media") or "").strip("* ").strip(), mode=x.findtext("Mode"),
                    modified=(x.findtext("Times/Modification") or "")[:10])
    except Exception:
        pass
    return cands[0][1], meta


def install_material_profile(data: bytes, filename: str = "") -> dict:
    """Replace the Stretch Poly Blend profile from an uploaded .pmm or .icc. The old one is archived."""
    import datetime, json, shutil as _sh
    meta = dict(uploaded_as=filename)
    if data[:2] == b"PK":
        icc, m = _icc_from_pmm(data)
        meta.update(m)
    elif _icc_ok(data):
        icc = data
    else:
        raise ValueError("Not a PMM or a CMYK printer ICC profile")
    d = _color_dir()
    cur, side = d / FABRIC_ICC, d / "StretchPolyBlend.json"
    if cur.exists():
        arch = d / "archive"
        arch.mkdir(exist_ok=True)
        stamp = datetime.datetime.fromtimestamp(cur.stat().st_mtime).strftime("%Y%m%d-%H%M%S")
        _sh.copy2(cur, arch / f"StretchPolyBlend_{stamp}.icc")
    cur.write_bytes(icc)
    meta["installed"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    side.write_text(json.dumps(meta, indent=2))
    return meta


def material_profile_info() -> dict | None:
    import json
    p = find_material_icc("stretch")
    if not p:
        return None
    info = dict(path=p)
    side = Path(p).with_suffix(".json")
    if side.exists():
        try:
            info.update(json.loads(side.read_text()))
        except Exception:
            pass
    return info


def _fabric_look(img: Image.Image) -> Image.Image:
    """DEMO approximation of dye on stretch poly until a measured profile exists: duller colors,
    a fabric white that is not paper white, and blacks that do not go all the way down."""
    a = np.asarray(img, dtype=np.float32)
    lum = (a * np.array([0.299, 0.587, 0.114], dtype=np.float32)).sum(axis=2, keepdims=True)
    a = lum + (a - lum) * 0.80
    a = 14.0 + a / 255.0 * (236.0 - 14.0)
    a *= np.array([1.0, 0.995, 0.975], dtype=np.float32)
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


# ───────────────────────────── ICC profile ─────────────────────────────

def find_icc() -> tuple[str | None, bool]:
    """(path, is_standin). GRACOL_ICC env var, then ./profiles/GRACoL2013_CRPC6.icc,
    then a stand-in CMYK profile so the feature can be built before the real file lands."""
    for cand in (os.environ.get("GRACOL_ICC", ""), str(HERE / "color" / ICC_NAME), str(HERE / ICC_NAME)):
        if cand and os.path.isfile(cand):
            return cand, False
    for cand in ("/usr/share/color/icc/ghostscript/default_cmyk.icc",
                 "/usr/share/ghostscript/iccprofiles/default_cmyk.icc",
                 r"C:\Program Files\gs\iccprofiles\default_cmyk.icc"):
        if os.path.isfile(cand):
            return cand, True
    return None, True


# ───────────────────────────── analysis ─────────────────────────────

def _go(x):
    """Resolve an indirect reference (pypdf)."""
    try:
        return x.get_object()
    except Exception:
        return x


def _unesc(name: str) -> str:
    name = str(name).lstrip("/")
    return re.sub(r"#([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), name)


def _family(cs) -> str:
    """rgb | cmyk | gray | spot | lab | pattern | other"""
    try:
        cs = _go(cs)
        if isinstance(cs, str):
            return {"/DeviceRGB": "rgb", "/CalRGB": "rgb", "/DeviceCMYK": "cmyk", "/DeviceGray": "gray",
                    "/CalGray": "gray", "/Pattern": "pattern", "/RGB": "rgb", "/CMYK": "cmyk",
                    "/G": "gray", "/Lab": "lab"}.get(str(cs), "other")
        head = str(cs[0])
        if head == "/ICCBased":
            n = _go(cs[1]).get("/N")
            return {3: "rgb", 4: "cmyk", 1: "gray"}.get(int(n), "other")
        if head in ("/CalRGB",):
            return "rgb"
        if head in ("/CalGray",):
            return "gray"
        if head == "/Lab":
            return "lab"
        if head in ("/Separation", "/DeviceN"):
            return "spot"
        if head in ("/Indexed", "/I"):
            return _family(cs[1])
        if head == "/Pattern":
            return "pattern"
    except Exception:
        pass
    return "other"


def _spot_names(cs) -> list[str]:
    try:
        cs = _go(cs)
        if isinstance(cs, list) and cs:
            head = str(cs[0])
            if head == "/Separation":
                return [_unesc(cs[1])]
            if head == "/DeviceN":
                return [_unesc(n) for n in cs[1].get_object()]
            if head in ("/Indexed", "/I"):
                return _spot_names(cs[1])
    except Exception:
        pass
    return []


def _spot_alt_lab(cs):
    """(name, Lab) of a Separation's 100% tint from its alternate space, or None if it can't be read.
    Handles Lab / DeviceRGB / CalRGB alternates with a type-2 tint function (what Illustrator writes)."""
    try:
        cs = _go(cs)
        if not (isinstance(cs, list) and str(cs[0]) == "/Separation"):
            return None
        alt, fn = _go(cs[2]), _go(cs[3])
        if int(fn.get("/FunctionType", -1)) != 2:
            return None
        c1 = [float(x) for x in fn["/C1"]]
        head = str(alt[0]) if isinstance(alt, list) else str(alt)
        if head == "/Lab" and len(c1) == 3:
            return tuple(c1)
        if head in ("/DeviceRGB", "/CalRGB") and len(c1) == 3:
            im = Image.new("RGB", (1, 1), tuple(int(round(max(0, min(1, v)) * 255)) for v in c1))
            lab = ImageCms.applyTransform(im, ImageCms.buildTransform(
                ImageCms.createProfile("sRGB"), ImageCms.createProfile("LAB"), "RGB", "LAB"))
            L, a, b = lab.getpixel((0, 0))
            return (L * 100 / 255, a - 128, b - 128)
    except Exception:
        pass
    return None


GAMUT_CLOSE, GAMUT_OUT = 6.0, 15.0      # dE76 after a trip through the press profile


def gamut_shift(lab, icc: str, intent: int = 1, bpc: bool = True) -> dict:
    """How far a Lab color moves when printed in CMYK (Lab -> press CMYK -> Lab, dE76)."""
    flags = ImageCms.Flags.BLACKPOINTCOMPENSATION if bpc else ImageCms.Flags.NONE
    prof, labp = ImageCms.getOpenProfile(icc), ImageCms.createProfile("LAB")
    t = ImageCms.buildTransform(labp, prof, "LAB", "CMYK", renderingIntent=intent, flags=flags)
    b = ImageCms.buildTransform(prof, labp, "CMYK", "LAB", renderingIntent=intent, flags=flags)
    L, a, bb = lab
    q = lambda v: int(round(max(0, min(255, v))))
    cm = ImageCms.applyTransform(Image.new("LAB", (1, 1), (q(L * 255 / 100), q(a + 128), q(bb + 128))), t)
    L2, a2, b2 = ImageCms.applyTransform(cm, b).getpixel((0, 0))
    L2, a2, b2 = L2 * 100 / 255, a2 - 128, b2 - 128
    de = ((L - L2) ** 2 + (a - a2) ** 2 + (bb - b2) ** 2) ** 0.5
    return dict(de=round(de, 1), cmyk=[round(v / 2.55) for v in cm.getpixel((0, 0))],
                gamut="close" if de <= GAMUT_CLOSE else "slight" if de <= GAMUT_OUT else "out")


_TOKEN = re.compile(
    rb"(?P<rgb>(?P<r>[-+]?\d*\.?\d+)\s+(?P<g>[-+]?\d*\.?\d+)\s+(?P<b>[-+]?\d*\.?\d+)\s+(?P<rgbop>rg|RG)(?![A-Za-z0-9*]))"
    rb"|(?P<gk>[-+]?\d*\.?\d+(?:\s+[-+]?\d*\.?\d+){0,3}\s+(?P<gkop>g|G|k|K)(?![A-Za-z0-9*]))"
    rb"|(?P<cs>/(?P<csname>[^\s/<>\[\]()]+)\s+(?P<csop>cs|CS)(?![A-Za-z0-9*]))"
    rb"|(?P<sc>(?:[-+]?\d*\.?\d+\s+){3}(?P<scop>sc|scn|SC|SCN)(?![A-Za-z0-9*]))"
    rb"|(?<![\w/])(?P<q>q)(?![\w*])|(?<![\w/])(?P<Q>Q)(?![\w*])"
)
_INLINE = re.compile(rb"\bBI\b(?P<hdr>.*?)\bID\b.*?\bEI\b", re.S)
_INLINE_CS = re.compile(rb"/(?:CS|ColorSpace)\s*/(\w+)")


def _scan_stream(data: bytes, csmap: dict) -> dict:
    """Count RGB color operators in a content stream (with q/Q and cs tracking)."""
    out = dict(ops=0, nonneutral=0, black=0, inline_rgb=0)
    for m in _INLINE.finditer(data):
        cm = _INLINE_CS.search(m.group("hdr"))
        if cm and cm.group(1) in (b"RGB", b"DeviceRGB"):
            out["inline_rgb"] += 1
    data = _INLINE.sub(b" ", data)
    fill = stroke = "gray"
    stack = []
    for m in _TOKEN.finditer(data):
        if m.group("rgb"):
            out["ops"] += 1
            r, g, b = (float(m.group(k)) for k in ("r", "g", "b"))
            if abs(r - g) > 0.02 or abs(g - b) > 0.02:
                out["nonneutral"] += 1
            elif r < 0.02:
                out["black"] += 1
            if m.group("rgbop") == b"rg":
                fill = "rgb"
            else:
                stroke = "rgb"
        elif m.group("gk"):
            fam = "gray" if m.group("gkop") in (b"g", b"G") else "cmyk"
            if m.group("gkop") in (b"g", b"k"):
                fill = fam
            else:
                stroke = fam
        elif m.group("cs"):
            fam = {b"DeviceRGB": "rgb", b"DeviceCMYK": "cmyk", b"DeviceGray": "gray",
                   b"Pattern": "pattern"}.get(m.group("csname"), csmap.get(m.group("csname").decode("latin-1"), "other"))
            if m.group("csop") == b"cs":
                fill = fam
            else:
                stroke = fam
        elif m.group("sc"):
            cur = fill if m.group("scop") in (b"sc", b"scn") else stroke
            if cur == "rgb":
                out["ops"] += 1
                out["nonneutral"] += 1     # sc/scn values are not checked individually
        elif m.group("q"):
            stack.append((fill, stroke))
        elif m.group("Q") and stack:
            fill, stroke = stack.pop()
    return out


def analyze(path: str) -> dict:
    """Find RGB content and classify spot colors.

    Returns {
      rgb_level: 'none' | 'neutral_only' | 'rgb',
      rgb_images, rgb_vector_ops, rgb_nonneutral_ops, rgb_shadings, pages_with_rgb: [1-based],
      spots: [{name, kind, status('ok'|'warn'|'info'), reason}], pages
    }"""
    from pypdf import PdfReader
    reader = PdfReader(path)
    res = dict(rgb_images=0, rgb_vector_ops=0, rgb_nonneutral_ops=0, rgb_shadings=0,
               pages_with_rgb=[], spots=[], pages=len(reader.pages), image_examples=[])
    spot_names: list[str] = []
    spot_lab: dict = {}

    def add_spots(cs):
        names = _spot_names(cs)
        spot_names.extend(names)
        if len(names) == 1 and names[0] not in spot_lab:
            spot_lab[names[0]] = _spot_alt_lab(cs)
    memo: dict[int, dict] = {}

    def merge(a, b):
        for k in ("images", "ops", "nonneutral", "shadings"):
            a[k] += b[k]
        a["examples"].extend(b["examples"])

    def scan_resources(resources, data, depth=0, owner=None) -> dict:
        r = dict(images=0, ops=0, nonneutral=0, shadings=0, examples=[])
        if resources is None or depth > 12:
            return r
        resources = resources.get_object()
        csmap = {}
        cs_dict = resources.get("/ColorSpace")
        if cs_dict:
            for key, val in cs_dict.get_object().items():
                fam = _family(val)
                csmap[str(key).lstrip("/")] = fam
                if fam == "spot":
                    add_spots(val)
        if data:
            s = _scan_stream(data, csmap)
            r["ops"] += s["ops"]
            r["nonneutral"] += s["nonneutral"] + s["inline_rgb"]
            r["images"] += s["inline_rgb"]
        xo = resources.get("/XObject")
        if xo:
            for key, ref in xo.get_object().items():
                obj = ref.get_object()
                sub = str(obj.get("/Subtype"))
                if sub == "/Image":
                    if obj.get("/ImageMask") is True:
                        continue
                    fam = _family(obj["/ColorSpace"]) if "/ColorSpace" in obj else "gray"
                    if fam == "spot" and "/ColorSpace" in obj:
                        add_spots(obj["/ColorSpace"])
                    if fam == "rgb":
                        r["images"] += 1
                        r["nonneutral"] += 1
                        if len(r["examples"]) < 8:
                            r["examples"].append(dict(w=int(obj.get("/Width", 0)), h=int(obj.get("/Height", 0))))
                elif sub == "/Form":
                    rid = getattr(ref, "idnum", None)
                    if rid is not None and rid in memo:
                        merge(r, memo[rid])
                        continue
                    sub_r = scan_resources(obj.get("/Resources", resources), _safe_data(obj), depth + 1)
                    grp = obj.get("/Group")
                    if grp and "/CS" in grp.get_object() and _family(grp.get_object()["/CS"]) == "rgb":
                        pass                                   # blend space only; not counted as RGB content
                    if rid is not None:
                        memo[rid] = sub_r
                    merge(r, sub_r)
        sh = resources.get("/Shading")
        if sh:
            for _, val in sh.get_object().items():
                o = val.get_object()
                if "/ColorSpace" in o:
                    fam = _family(o["/ColorSpace"])
                    if fam == "rgb":
                        r["shadings"] += 1
                        r["nonneutral"] += 1
                    elif fam == "spot":
                        add_spots(o["/ColorSpace"])
        pat = resources.get("/Pattern")
        if pat:
            for _, val in pat.get_object().items():
                o = val.get_object()
                if "/Shading" in o:
                    s = o["/Shading"].get_object()
                    if "/ColorSpace" in s:
                        fam = _family(s["/ColorSpace"])
                        if fam == "rgb":
                            r["shadings"] += 1
                            r["nonneutral"] += 1
                        elif fam == "spot":
                            add_spots(s["/ColorSpace"])
                elif str(o.get("/PatternType")) == "1":
                    merge(r, scan_resources(o.get("/Resources", resources), _safe_data(o), depth + 1))
        return r

    for i, page in enumerate(reader.pages, start=1):
        try:
            contents = page.get_contents()
            data = contents.get_data() if contents is not None else b""
        except Exception:
            data = b""
        r = scan_resources(page.get("/Resources"), data)
        res["rgb_images"] += r["images"]
        res["rgb_vector_ops"] += r["ops"]
        res["rgb_nonneutral_ops"] += r["nonneutral"] - r["images"] - r["shadings"]
        res["rgb_shadings"] += r["shadings"]
        res["image_examples"].extend(r["examples"][:4])
        if r["nonneutral"] or r["ops"]:
            res["pages_with_rgb"].append(i)

    res["rgb_nonneutral_ops"] = max(res["rgb_nonneutral_ops"], 0)
    if res["rgb_images"] or res["rgb_shadings"] or res["rgb_nonneutral_ops"]:
        res["rgb_level"] = "rgb"
    elif res["rgb_vector_ops"]:
        res["rgb_level"] = "neutral_only"
    else:
        res["rgb_level"] = "none"

    gicc, gstand = find_icc()
    seen = set()
    for n in spot_names:
        if n in seen or n.lower() in ("none", "all"):
            continue
        seen.add(n)
        sp = dict(name=n, **classify_spot(n))
        lab = spot_lab.get(n)
        if lab and sp["kind"] != "production" and gicc and not gstand:
            try:
                g = gamut_shift(lab, gicc)
                sp.update(g, lab=[round(v, 1) for v in lab])
                if sp["kind"] == "pantone" and sp["status"] == "ok":
                    if g["gamut"] == "out":
                        sp["status"] = "warn"
                        sp["reason"] = ("Pantone coated, but outside what CMYK inks can print - "
                                        "will look duller than on screen")
                    elif g["gamut"] == "slight":
                        sp["reason"] = "Pantone coated - close match with a slight shift"
            except Exception:
                pass
        res["spots"].append(sp)
    res["pantone_issues"] = [s for s in res["spots"] if s["status"] == "warn"]
    return res


def _safe_data(obj) -> bytes:
    try:
        return obj.get_data()
    except Exception:
        return b""


# ───────────────────────────── Pantone rules ─────────────────────────────

_PRODUCTION = ("template", "cut contour", "cutcontour", "thru-cut", "thrucut", "dieline", "die line",
               "crop", "bleed", "safe", "finish", "registration", "fold", "seam", "weld", "grommet")


def _metallic_or_fluor(num: int | None, up: str) -> str | None:
    if "METALLIC" in up:
        return "metallic"
    if "NEON" in up or "FLUORESCENT" in up:
        return "fluorescent"
    if num is None:
        return None
    if 871 <= num <= 877 or 8001 <= num <= 8965 or 10101 <= num <= 10399:
        return "metallic"
    if 801 <= num <= 814:
        return "fluorescent"
    return None


def classify_spot(name: str) -> dict:
    """Pantone coated (C) is the only family the presses can come close to."""
    up = name.upper().strip()
    low = name.lower()
    if any(k in low for k in _PRODUCTION):
        return dict(kind="production", status="info", reason="Production / template mark")
    if "PANTONE" not in up:
        return dict(kind="custom", status="info",
                    reason="Custom spot color - prints as its CMYK alternate")
    toks = up.replace("PANTONE+", "PANTONE").split()
    suf = toks[-1] if len(toks) > 1 else ""
    m = re.search(r"\b(\d{3,5})\b", up)
    num = int(m.group(1)) if m else None
    special = _metallic_or_fluor(num, up)
    if special:
        return dict(kind="pantone", status="warn",
                    reason=f"{special.capitalize()} Pantone - CMYK inks cannot reproduce it")
    if suf in ("C", "CP", "CVC"):
        return dict(kind="pantone", status="ok", reason="Pantone coated - close match possible")
    if suf in ("EC", "XGC"):
        return dict(kind="pantone", status="warn", reason="Extended-gamut Pantone - outside what CMYK can reach")
    if suf in ("U", "UP", "CVU"):
        return dict(kind="pantone", status="warn", reason="Pantone uncoated (U) - prints differently than coated")
    if suf in ("M",):
        return dict(kind="pantone", status="warn", reason="Pantone matte (M) - prints differently than coated")
    if suf in ("TCX", "TPX", "TPG", "TN", "TSX"):
        return dict(kind="pantone", status="warn", reason="Pantone textile/fashion book - not a coated color")
    return dict(kind="pantone", status="warn", reason="Pantone without a coated (C) suffix")


# ───────────────────────────── preview ─────────────────────────────

def _transforms(icc: str, intent: int, bpc: bool):
    flags = ImageCms.Flags.BLACKPOINTCOMPENSATION if bpc else ImageCms.Flags.NONE
    srgb = ImageCms.createProfile("sRGB")
    cmyk = ImageCms.getOpenProfile(icc)
    lab = ImageCms.createProfile("LAB")
    to_cmyk = ImageCms.buildTransform(srgb, cmyk, "RGB", "CMYK", renderingIntent=intent, flags=flags)
    back = ImageCms.buildTransform(cmyk, srgb, "CMYK", "RGB", renderingIntent=intent, flags=flags)
    to_lab = ImageCms.buildTransform(srgb, lab, "RGB", "LAB")
    return to_cmyk, back, to_lab


def delta_e(a: Image.Image, b: Image.Image, to_lab) -> np.ndarray:
    la = np.asarray(ImageCms.applyTransform(a, to_lab), dtype=np.float32)
    lb = np.asarray(ImageCms.applyTransform(b, to_lab), dtype=np.float32)
    d = la - lb
    d[..., 0] *= 100.0 / 255.0       # Pillow's 8-bit Lab: L 0..255 -> 0..100, a/b offset 128
    return np.sqrt((d ** 2).sum(axis=2))


def render_page(path: str, page_no: int = 0, max_px: int = 1600) -> Image.Image:
    import fitz
    doc = fitz.open(path)
    page = doc[page_no]
    z = min(max_px / max(page.rect.width, page.rect.height), 6.0)
    pm = page.get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csRGB, alpha=False)
    return Image.frombytes("RGB", (pm.width, pm.height), pm.samples)


def preview(path: str, icc: str | None = None, page_no: int = 0, max_px: int = 1600,
            intent: int = 1, bpc: bool = True, noticeable: float = 8.0, strong: float = 20.0,
            scope: str = "rgb", material: str = "paper") -> dict:
    """Simulated print: sRGB screen render -> GRACoL CMYK -> back to sRGB.

    scope 'rgb' (default): only the RGB artwork is simulated. Spot colors (Pantone C) and CMYK
    areas are shown unchanged, and the stats count RGB areas only. The RGB areas are found by
    rendering the file before/after conversion and diffing - no guesswork about object types.
    scope 'page': simulate every pixel.

    Returns dict(original, printed, heat, pct_rgb_area, pct_noticeable, pct_strong, mean_de, standin);
    the pct_ values are a share of the RGB area (scope 'rgb') or of the page ('page').
    """
    icc_path, standin = (icc, False) if icc else find_icc()
    approx = False
    if material == "stretch":
        real = find_material_icc("stretch")
        if real:
            icc_path, standin = real, False
        else:
            approx = True              # GRACoL + fabric look (demo)
    if not icc_path:
        raise RuntimeError("No CMYK ICC profile found (put GRACoL2013_CRPC6.icc in the color folder)")
    big_px = max(max_px, 2800)
    im = render_page(path, page_no, big_px)
    to_cmyk, back, to_lab = _transforms(icc_path, intent, bpc)
    sim = ImageCms.applyTransform(ImageCms.applyTransform(im, to_cmyk), back)
    if approx:
        sim = _fabric_look(sim)
    if scope == "rgb":
        tmp = tempfile.mkdtemp(prefix="prevmask_")
        try:
            conv = os.path.join(tmp, "c.pdf")
            convert_native(path, conv, icc_path, intent, bpc)
            other = render_page(conv, page_no, big_px)
        finally:
            shutil.rmtree(tmp, True)
        if other.size != im.size:
            other = other.resize(im.size)
        diff = np.abs(np.asarray(im, dtype=np.int16) - np.asarray(other, dtype=np.int16)).max(axis=2)
        mask = diff > 3
        # keep non-RGB pixels exactly as uploaded
        a, b = np.asarray(im).copy(), np.asarray(sim)
        a[mask] = b[mask]
        printed = Image.fromarray(a)
    else:
        mask = np.ones(im.size[::-1], dtype=bool)
        printed = sim
    de = delta_e(im, printed, to_lab)
    area = float(mask.mean())
    denom = max(mask.sum(), 1)
    nm, sm = (de > noticeable) & mask, (de > strong) & mask
    gray = np.asarray(im.convert("L"), dtype=np.float32)
    heat = np.stack([gray * 0.35] * 3, axis=2)
    heat[nm] = [255, 170, 0]
    heat[sm] = [255, 30, 90]
    # zoom window: the stretch of RGB art that shifts the most (grid search, 3x3 cells wide)
    H, W = de.shape
    gy, gx = 8, 10
    score = np.zeros((gy, gx))
    for iy in range(gy):
        for ix in range(gx):
            blk = (slice(iy * H // gy, (iy + 1) * H // gy), slice(ix * W // gx, (ix + 1) * W // gx))
            score[iy, ix] = float((de[blk] * mask[blk]).sum())
    zoom = None
    if score.max() > 0:
        iy, ix = np.unravel_index(score.argmax(), score.shape)
        cx, cy = (ix + 0.5) * W / gx, (iy + 0.5) * H / gy
        zw, zh = W * 0.30, H * 0.30
        x0 = int(min(max(cx - zw / 2, 0), W - zw)); y0 = int(min(max(cy - zh / 2, 0), H - zh))
        zoom = (x0, y0, int(x0 + zw), int(y0 + zh))

    def small(img):
        if max(img.size) <= max_px:
            return img
        r = max_px / max(img.size)
        return img.resize((max(1, int(img.width * r)), max(1, int(img.height * r))), Image.LANCZOS)

    out = dict(original=small(im), printed=small(printed), heat=small(Image.fromarray(heat.astype(np.uint8))),
               pct_rgb_area=round(area * 100, 1),
               pct_noticeable=round(float(nm.sum() / denom * 100), 1),
               pct_strong=round(float(sm.sum() / denom * 100), 1),
               mean_de=round(float(de[mask].mean()) if mask.any() else 0.0, 2), standin=standin,
               material=material, approx=approx)
    if zoom:
        out["zoom_original"], out["zoom_printed"] = im.crop(zoom), printed.crop(zoom)
    return out


# ───────────────────────────── conversion ─────────────────────────────

_PURE_RGB_BLACK = re.compile(rb"(?<![\d.])0(?:\.0+)?\s+0(?:\.0+)?\s+0(?:\.0+)?\s+(rg|RG)(?![A-Za-z0-9*])")


def _black_to_k(src: str, dst: str) -> int:
    """Pure RGB black (0 0 0 rg) -> pure K black so text does not become 4-color rich black."""
    import fitz
    doc = fitz.open(src)
    changed = 0

    def fix(xref):
        nonlocal changed
        try:
            data = doc.xref_stream(xref)
        except Exception:
            return
        if not data or b"rg" not in data.lower():
            return
        new = _PURE_RGB_BLACK.sub(lambda m: b"0 0 0 1 k" if m.group(1) == b"rg" else b"0 0 0 1 K", data)
        if new != data:
            doc.update_stream(xref, new)
            changed += 1

    for page in doc:
        for x in page.get_contents():
            fix(x)
    for x in range(1, doc.xref_length()):
        if doc.xref_get_key(x, "Subtype") == ("name", "/Form"):
            fix(x)
    doc.save(dst, garbage=0, deflate=True)
    doc.close()
    return changed


def _convert_ghostscript(src: str, dst: str, icc: str | None = None, intent: int = 1, bpc: bool = True,
                         black_to_k: bool = True, gs: str | None = None) -> dict:
    """RGB -> CMYK with Ghostscript. Keeps CMYK, spot colors and fonts, but FLATTENS layers (OCGs)."""
    icc_path = icc or find_icc()[0]
    if not icc_path:
        raise RuntimeError("No CMYK ICC profile found")
    if gs is None:
        import ws_pdf_tools as ws
        gs = ws._find_ghostscript()
    if not gs:
        raise RuntimeError("Ghostscript not found")
    work = tempfile.mkdtemp(prefix="tocmyk_")
    try:
        stage = src
        fixed = 0
        if black_to_k:
            stage = os.path.join(work, "pre.pdf")
            fixed = _black_to_k(src, stage)
        cmd = [gs, "-q", "-dBATCH", "-dNOPAUSE", "-dSAFER",
               "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.6",
               "-sColorConversionStrategy=CMYK", "-sColorConversionStrategyForImages=CMYK",
               "-dProcessColorModel=/DeviceCMYK", f"-sOutputICCProfile={icc_path}",
               f"-dRenderIntent={intent}", f"-dBlackPtComp={1 if bpc else 0}",
               "-dPreserveOverprintSettings=true", "-dAutoRotatePages=/None",
               "-dDownsampleColorImages=false", "-dDownsampleGrayImages=false", "-dDownsampleMonoImages=false",
               "-dEmbedAllFonts=true", "-dSubsetFonts=true",
               "-o", dst, stage]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0 or not os.path.exists(dst):
            raise RuntimeError(f"Ghostscript failed (rc={r.returncode}): {(r.stderr or r.stdout)[:400]}")
        return dict(black_streams_fixed=fixed, icc=os.path.basename(icc_path))
    finally:
        shutil.rmtree(work, True)


# ───────────────────────────── customer message ─────────────────────────────

def customer_message(info: dict) -> dict | None:
    """Text for the upload screen, or None when nothing needs saying."""
    parts = []
    if info["rgb_level"] == "rgb":
        parts.append((
            "This file is in RGB color mode",
            "Our presses print with CMYK inks only, so RGB colors get converted at print time and some "
            "of them will look different - bright blues, greens and oranges shift the most. What you see "
            "on screen will never exactly match the printed result, but the CMYK version is much closer. "
            "You can convert to CMYK now and see new proofs, or continue with RGB and compare both."))
    bad = info.get("pantone_issues", [])
    dull = [x for x in bad if x.get("gamut") == "out" and x["kind"] == "pantone" and "coated, but" in x["reason"]]
    other = [x for x in bad if x not in dull]
    if other:
        names = ", ".join(x["name"] for x in other)
        parts.append((
            "Some Pantone colors can't be matched closely",
            f"We can only come close to Pantone Coated (C) colors. Found: {names}. "
            "These will print as a CMYK approximation and may look noticeably different."))
    if dull:
        names = ", ".join(x["name"] for x in dull)
        parts.append((
            "Some Pantone colors are brighter than CMYK inks can print",
            f"{names}: these are coated Pantones, but they sit outside the range our CMYK presses can reach. "
            "They will print duller than they look on screen."))
    return dict(parts=parts) if parts else None


# ───────────────────────────── native conversion (keeps layers) ─────────────────────────────
# Ghostscript's pdfwrite flattens optional-content layers, and our cut / finishing layers matter.
# This converter edits the PDF in place (pypdf reads, PyMuPDF writes): only RGB colors change.

class _Converter:
    def __init__(self, icc: str, intent: int, bpc: bool):
        self.flags = ImageCms.Flags.BLACKPOINTCOMPENSATION if bpc else ImageCms.Flags.NONE
        self.intent = intent
        self.dst = ImageCms.getOpenProfile(icc)
        self.srgb = ImageCms.createProfile("sRGB")
        self._t, self._c = {}, {}

    def transform(self, key, pbytes=None):
        if key not in self._t:
            src = self.srgb
            if pbytes:
                try:
                    import io
                    src = ImageCms.ImageCmsProfile(io.BytesIO(pbytes))
                    if src.profile.xcolor_space.strip() != "RGB":
                        src = self.srgb
                except Exception:
                    src = self.srgb
            self._t[key] = ImageCms.buildTransform(src, self.dst, "RGB", "CMYK",
                                                   renderingIntent=self.intent, flags=self.flags)
        return self._t[key]

    def color(self, key, pbytes, r, g, b):
        r, g, b = (min(max(float(v), 0.0), 1.0) for v in (r, g, b))
        if r == g == b == 0.0:
            return (0.0, 0.0, 0.0, 1.0)          # RGB black -> pure K, not 4-color rich black
        ck = (key, round(r, 3), round(g, 3), round(b, 3))
        if ck not in self._c:
            im = Image.new("RGB", (1, 1), (round(r * 255), round(g * 255), round(b * 255)))
            px = ImageCms.applyTransform(im, self.transform(key, pbytes)).getpixel((0, 0))
            self._c[ck] = tuple(round(v / 255.0, 4) for v in px)
        return self._c[ck]

    def image(self, im: Image.Image, key, pbytes) -> bytes:
        t = self.transform(key, pbytes)
        w, h = im.size
        out = bytearray()
        step = max(1, 4_000_000 // max(w, 1))
        for y in range(0, h, step):
            out += ImageCms.applyTransform(im.crop((0, y, w, min(h, y + step))), t).tobytes()
        return bytes(out)


def _fam_info(cs):
    """(family, key, icc_bytes) for a color-space object (pypdf)."""
    fam = _family(cs)
    key, pbytes = "srgb", None
    try:
        o = _go(cs)
        if not isinstance(o, str) and str(o[0]) == "/ICCBased" and fam == "rgb":
            key = ("icc", getattr(o[1], "idnum", None))
            pbytes = _go(o[1]).get_data()
    except Exception:
        pass
    return fam, key, pbytes


def _fmt(vals) -> str:
    return "[" + " ".join(f"{v:.4f}".rstrip("0").rstrip(".") or "0" for v in vals) + "]"


def convert_native(src: str, dst: str, icc: str | None = None, intent: int = 1, bpc: bool = True,
                   max_pixels: int = 400_000_000) -> dict:
    """Convert RGB images, vector colors and simple gradients to CMYK in place.

    Reads the structure with pypdf and edits objects with PyMuPDF (both already PreFlow dependencies).
    Layers, fonts, spot colors, page boxes and CMYK content are untouched. Anything that can't be
    converted safely (mesh shadings, sampled functions, color-key masks...) is listed in `skipped`
    and left as-is - the RIP converts it.
    """
    import fitz
    from pypdf import PdfReader

    icc_path = icc or find_icc()[0]
    if not icc_path:
        raise RuntimeError("No CMYK ICC profile found")
    conv = _Converter(icc_path, intent, bpc)
    stats = dict(images=0, ops=0, shadings=0, forms=0)
    skipped: list[str] = []
    done: set = set()
    reader = PdfReader(src)
    doc = fitz.open(src)

    def set_key(xref, key, value):
        doc.xref_set_key(xref, key, value)

    # ── images ──
    def do_image(xid, img):
        if xid is None or xid in done:
            return
        done.add(xid)
        if img.get("/ImageMask") is True or "/ColorSpace" not in img:
            return
        fam, key, pbytes = _fam_info(img["/ColorSpace"])
        if fam != "rgb":
            return
        w, h = int(img.get("/Width", 0)), int(img.get("/Height", 0))
        mask = img.get("/Mask")
        if "/Decode" in img or isinstance(mask, list) or w * h > max_pixels:
            skipped.append(f"image {w}x{h} (decode array / color-key mask / too large)")
            return
        try:
            pix = fitz.Pixmap(doc, xid)
            if pix.alpha:
                pix = fitz.Pixmap(pix, 0)
            if pix.colorspace is None or pix.colorspace.n != 3:
                pix = fitz.Pixmap(fitz.csRGB, pix)
            im = Image.frombuffer("RGB", (pix.width, pix.height), pix.samples, "raw", "RGB", pix.stride)
            data = conv.image(im, key, pbytes)
            for k in ("Filter", "DecodeParms", "Decode", "Mask"):
                if k != "Mask" or not isinstance(mask, list):
                    pass
            set_key(xid, "Filter", "null")
            set_key(xid, "DecodeParms", "null")
            doc.update_stream(xid, data, compress=True)
            set_key(xid, "ColorSpace", "/DeviceCMYK")
            set_key(xid, "BitsPerComponent", "8")
            set_key(xid, "Width", str(pix.width))
            set_key(xid, "Height", str(pix.height))
        except Exception as e:
            skipped.append(f"image {w}x{h} ({type(e).__name__}: {e})")
            return
        stats["images"] += 1

    # ── gradients ──
    def plan_function(raw, owner, prefix, key, pbytes, plan) -> bool:
        """Collect the edits that turn an RGB function into a CMYK one (types 2 and 3). No writes yet."""
        if hasattr(raw, "idnum"):
            xref, fn, prefix = raw.idnum, raw.get_object(), ""
        else:
            xref, fn = owner, raw
        try:
            ft = int(fn["/FunctionType"])
            if ft == 2:
                c0 = [float(v) for v in fn.get("/C0", [0, 0, 0])]
                c1 = [float(v) for v in fn.get("/C1", [1, 1, 1])]
                if len(c0) != 3 or len(c1) != 3:
                    return False
                plan.append((xref, prefix + "C0", _fmt(conv.color(key, pbytes, *c0))))
                plan.append((xref, prefix + "C1", _fmt(conv.color(key, pbytes, *c1))))
                return True
            if ft == 3:
                subs = list(fn["/Functions"])
                return bool(subs) and all(hasattr(x, "idnum") and plan_function(x, xref, "", key, pbytes, plan)
                                          for x in subs)
        except Exception:
            pass
        return False

    def do_shading(xid, sh):
        if xid is None or xid in done:
            return
        done.add(xid)
        if "/ColorSpace" not in sh:
            return
        fam, key, pbytes = _fam_info(sh["/ColorSpace"])
        if fam != "rgb":
            return
        plan: list = []
        ok = int(sh.get("/ShadingType", 0)) in (1, 2, 3) and "/Function" in sh and \
            plan_function(sh.raw_get("/Function"), xid, "Function/", key, pbytes, plan)
        if not ok:
            skipped.append(f"shading type {sh.get('/ShadingType')}")
            return
        try:
            for xref, k, v in plan:
                set_key(xref, k, v)
            bg = sh.get("/Background")
            if bg is not None and len(bg) == 3:
                set_key(xid, "Background", _fmt(conv.color(key, pbytes, *[float(x) for x in bg])))
            set_key(xid, "ColorSpace", "/DeviceCMYK")
            stats["shadings"] += 1
        except Exception as e:
            skipped.append(f"shading ({type(e).__name__})")

    def fix_group(xid, obj):
        g = obj.get("/Group")
        if g is None or "/CS" not in g or _family(g["/CS"]) != "rgb":
            return
        try:
            set_key(xid, "Group/CS", "/DeviceCMYK")
        except Exception:
            ref = obj.raw_get("/Group")
            if hasattr(ref, "idnum"):
                set_key(ref.idnum, "CS", "/DeviceCMYK")

    # ── color operators in content streams ──
    def rewrite(data: bytes, csinfo: dict):
        out, changed = [], False
        fill = stroke = ("gray", None, None)
        stack = []
        pos = 0
        segs = []
        for m in _INLINE.finditer(data):
            segs.append((False, data[pos:m.start()]))
            segs.append((True, data[m.start():m.end()]))      # inline image: copied verbatim
            pos = m.end()
        segs.append((False, data[pos:]))
        for is_inline, seg in segs:
            if is_inline:
                out.append(seg)
                continue
            p = 0
            for m in _TOKEN.finditer(seg):
                out.append(seg[p:m.start()])
                p = m.end()
                text = seg[m.start():m.end()]
                if m.group("rgb"):
                    r, g, b = (float(m.group(k)) for k in ("r", "g", "b"))
                    c, mm, y, k = conv.color("srgb", None, r, g, b)
                    out.append(f"{c:g} {mm:g} {y:g} {k:g} {'k' if m.group('rgbop') == b'rg' else 'K'}".encode())
                    if m.group("rgbop") == b"rg":
                        fill = ("cmyk", None, None)
                    else:
                        stroke = ("cmyk", None, None)
                    stats["ops"] += 1
                    changed = True
                    continue
                if m.group("gk"):
                    fam = "gray" if m.group("gkop") in (b"g", b"G") else "cmyk"
                    if m.group("gkop") in (b"g", b"k"):
                        fill = (fam, None, None)
                    else:
                        stroke = (fam, None, None)
                elif m.group("cs"):
                    nm = m.group("csname").decode("latin-1")
                    info = ("rgb", "srgb", None) if nm == "DeviceRGB" else csinfo.get(
                        nm, {"DeviceCMYK": ("cmyk", None, None), "DeviceGray": ("gray", None, None)}.get(
                            nm, ("other", None, None)))
                    is_fill = m.group("csop") == b"cs"
                    if info[0] == "rgb":
                        out.append(b"/DeviceCMYK " + m.group("csop"))
                        changed = True
                        info = ("rgbconv", info[1], info[2])
                        if is_fill:
                            fill = info
                        else:
                            stroke = info
                        continue
                    if is_fill:
                        fill = info
                    else:
                        stroke = info
                elif m.group("sc"):
                    is_fill = m.group("scop") in (b"sc", b"scn")
                    cur = fill if is_fill else stroke
                    if cur[0] == "rgbconv":
                        nums = [float(x) for x in text.split()[:3]]
                        c, mm, y, k = conv.color(cur[1], cur[2], *nums)
                        out.append(f"{c:g} {mm:g} {y:g} {k:g} ".encode() + m.group("scop"))
                        stats["ops"] += 1
                        changed = True
                        continue
                elif m.group("q"):
                    stack.append((fill, stroke))
                elif m.group("Q") and stack:
                    fill, stroke = stack.pop()
                out.append(text)
            out.append(seg[p:])
        return b"".join(out), changed

    def csinfo_of(resources):
        info = {}
        cs_dict = resources.get("/ColorSpace") if resources is not None else None
        if cs_dict is not None:
            for k, v in _go(cs_dict).items():
                info[str(k).lstrip("/")] = _fam_info(v)
        return info

    def do_form_content(xid, resources):
        try:
            data = doc.xref_stream(xid)
        except Exception:
            skipped.append("unreadable form stream")
            return
        new, changed = rewrite(data, csinfo_of(resources))
        if changed:
            set_key(xid, "Filter", "null")
            set_key(xid, "DecodeParms", "null")
            doc.update_stream(xid, new, compress=True)

    def do_resources(resources, depth=0):
        if resources is None or depth > 10:
            return
        resources = _go(resources)
        for _, ref in (_go(resources.get("/XObject")) or {}).items():
            obj = _go(ref)
            xid = getattr(ref, "idnum", None)
            sub = str(obj.get("/Subtype"))
            if sub == "/Image":
                do_image(xid, obj)
            elif sub == "/Form" and xid is not None and xid not in done:
                done.add(xid)
                res = obj.get("/Resources", resources)
                do_resources(res, depth + 1)
                do_form_content(xid, _go(res))
                fix_group(xid, obj)
                stats["forms"] += 1
        for _, ref in (_go(resources.get("/Shading")) or {}).items():
            do_shading(getattr(ref, "idnum", None), _go(ref))
        for _, ref in (_go(resources.get("/Pattern")) or {}).items():
            p = _go(ref)
            xid = getattr(ref, "idnum", None)
            if int(p.get("/PatternType", 0)) == 2 and "/Shading" in p:
                sref = p.raw_get("/Shading")
                do_shading(getattr(sref, "idnum", None), _go(sref))
            elif int(p.get("/PatternType", 0)) == 1 and xid is not None and xid not in done:
                done.add(xid)
                res = p.get("/Resources", resources)
                do_resources(res, depth + 1)
                if int(p.get("/PaintType", 1)) == 1:
                    do_form_content(xid, _go(res))

    for pno, ppage in enumerate(reader.pages):
        res = ppage.get("/Resources")
        do_resources(res)
        fpage = doc[pno]
        xs = fpage.get_contents()
        if xs:
            data = b"\n".join(doc.xref_stream(x) for x in xs)
            new, changed = rewrite(data, csinfo_of(_go(res) if res is not None else None))
            if changed:
                set_key(xs[0], "Filter", "null")
                set_key(xs[0], "DecodeParms", "null")
                doc.update_stream(xs[0], new, compress=True)
                for x in xs[1:]:
                    set_key(x, "Filter", "null")
                    doc.update_stream(x, b"", compress=False)
        fix_group(fpage.xref, ppage)

    doc.save(dst, garbage=1, deflate=True)
    doc.close()
    return dict(engine="native", icc=os.path.basename(icc_path), skipped=skipped, **stats)


def convert_to_cmyk(src: str, dst: str, icc: str | None = None, intent: int = 1, bpc: bool = True,
                    engine: str = "native", **kw) -> dict:
    """RGB -> CMYK (GRACoL). engine 'native' keeps layers; 'ghostscript' is the fallback."""
    if engine == "ghostscript":
        return dict(engine="ghostscript", **_convert_ghostscript(src, dst, icc, intent, bpc, **kw))
    return convert_native(src, dst, icc, intent, bpc)
