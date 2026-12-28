"""Check Everything: one pass over a customer PDF, reusing PreFlow's existing checks.

run_all(path, ...) yields one result per check:
  {key, title, status: ok | look | stop | skip | error, summary, details: [...], crops: [...], file: path or None}
Reads only; the customer's file is never changed (a scaled copy is written when Fit to Template allows it).
"""
import io
import os
import subprocess

import fitz
import numpy as np
from PIL import Image

BIG_PIXELS = 80_000_000        # flattened art above this is scanned from disk, tile by tile


# ── Resolution ───────────────────────────────────────────────────────────────
class _Gray:
    """A gray image on disk that hands out float tiles, so huge art never sits in memory."""
    def __init__(self, path):
        with open(path, "rb") as fh:
            tok = []
            while len(tok) < 4:
                line = fh.readline()
                if not line.startswith(b"#"):
                    tok += line.split()
            off = fh.tell()
        if tok[0] != b"P5":
            raise RuntimeError("Unexpected render format")
        self.shape = (int(tok[2]), int(tok[1]))
        self.raw = np.memmap(path, np.uint8, "r", off, self.shape)

    def __getitem__(self, k):
        return np.asarray(self.raw[k], dtype=np.float32)


def _single_big_image(path):
    """(pixel width, height, rect) when page 1 is one very large page-size image, else None."""
    doc = fitz.open(path)
    try:
        page = doc[0]
        ims = page.get_image_info()            # reads sizes and positions without decoding the image
        if len(ims) != 1 or ims[0]["width"] * ims[0]["height"] < BIG_PIXELS:
            return None
        r = fitz.Rect(ims[0]["bbox"])
        if r.width * r.height < 0.9 * page.rect.width * page.rect.height:
            return None
        return ims[0]["width"], ims[0]["height"], (r.x0, r.y0, r.width, r.height)
    finally:
        doc.close()


def _scan_big(path, workdir, big, warn, fail):
    import pixelation_check as pc
    import reprint_check as rc
    W, H, (x0, y0, w, h) = big
    root = os.path.join(workdir, "gray")
    subprocess.run([rc._poppler(), "-f", "1", "-l", "1", "-singlefile", "-gray", "-scale-to-x", str(W),
                    "-scale-to-y", str(H), path, root], check=True, stderr=subprocess.DEVNULL)
    g = _Gray(root + ".pgm")
    ppi = W / (w / 72.0)
    flagged, t = [], pc.TILE
    for y in range(0, g.shape[0] - t + 1, t):
        for x in range(0, g.shape[1] - t + 1, t):
            r = pc.tile_block(g[y:y + t, x:x + t])
            if r and r[1] >= pc.MIN_SCORE and ppi / r[0] < warn:
                e = ppi / r[0]
                flagged.append(dict(x=x, y=y, w=t, h=t, period_px=round(r[0], 2), score=round(r[1], 1),
                                    eff_ppi=round(e, 1), level="FAIL" if e < fail else "WARN"))
    soft = pc.softness(g)
    inch = lambda q: dict(x_in=round(q["x"] / ppi, 2), y_in=round(q["y"] / ppi, 2),
                          w_in=round(q["w"] / ppi, 2), h_in=round(q["h"] / ppi, 2), level="REVIEW")
    found = [dict(inch(q), eff_ppi=q["eff_ppi"], source="block-scan") for q in pc.merge_regions(flagged, t)]
    if soft and soft["soft"]:
        found += [dict(inch(q), edge_width_in=round(q["width_px"] / ppi, 3), source="softness") for q in soft["softest"]]
    out = None
    if soft:
        out = {k: soft[k] for k in ("edges", "median_px", "share_sharp", "share_soft", "soft")}
        out["median_edge_in"] = round(soft["median_px"] / ppi, 3)
    info = dict(result="REVIEW" if found else "OK", mode="flattened-pdf", is_pdf=True, canvas_ppi=round(ppi, 1),
                softness=out, thresholds=dict(warn_ppi=warn, fail_ppi=fail), findings=found,
                signals=dict(soft_art=out["soft"], block_areas=sum(f["source"] == "block-scan" for f in found)) if out else None)
    return info, g, ppi


def pixelation(path, workdir, width_in=0.0, warn=50.0, fail=35.0, crop_in=6.0, max_crops=12):
    """(info, crops) in the Pixelation Check format. Very large flattened files are scanned from disk."""
    import callas_api as api
    with open(path, "rb") as fh:
        is_pdf = fh.read(5) == b"%PDF-"
    big = _single_big_image(path) if is_pdf else None
    if not big:
        info = api._pixel_analyze(path, workdir, width_in, warn, fail)
        return info, list(api._pixel_crops(path, info, 100, crop_in, max_crops))
    info, g, ppi = _scan_big(path, workdir, big, warn, fail)
    crops = []
    for i, f in enumerate(sorted(info["findings"], key=lambda f: -f["w_in"] * f["h_in"])[:max_crops], 1):
        s = int(crop_in * ppi)
        cx, cy = (f["x_in"] + f["w_in"] / 2) * ppi, (f["y_in"] + f["h_in"] / 2) * ppi
        x = int(min(max(cx - s / 2, 0), max(0, g.shape[1] - s)))
        y = int(min(max(cy - s / 2, 0), max(0, g.shape[0] - s)))
        im = Image.fromarray(np.array(g.raw[y:y + s, x:x + s]))
        im = im.resize((max(1, int(im.width * 100 / ppi)), max(1, int(im.height * 100 / ppi))), Image.LANCZOS)
        b = io.BytesIO()
        im.save(b, "JPEG", quality=90)
        crops.append((f"pic{i}.jpg", b.getvalue(), dict(f, x_in=round(x / ppi, 2), y_in=round(y / ppi, 2))))
    del g
    return info, crops


# ── The checks ───────────────────────────────────────────────────────────────
def _result(key, title, status, summary, details=(), **kw):
    return dict(key=key, title=title, status=status, summary=summary, details=list(details),
                crops=kw.get("crops", []), file=kw.get("file"))


def _setup(path):
    import ws_pdf_tools as ws
    doc = fitz.open(path)
    try:
        pages = len(doc)
        loose = sorted({f[3] for i in range(min(pages, 20)) for f in doc.get_page_fonts(i, full=True) if f[1] == "n/a" and f[2] != "Type3"})
    finally:
        doc.close()
    template = ws.find_template_spot_names(path)
    det = []
    if template:
        det.append("Template layers are still in the file and could print: " + ", ".join(template) + ".")
    if loose:
        det.append("Fonts not included in the file: " + ", ".join(loose[:6]) + ". The text could change.")
    if pages > 1:
        det.append(f"The file has {pages} pages. Only page 1 is checked for resolution and size.")
    if det:
        return _result("preflight", "File setup", "look", f"{len(det)} thing{'s' if len(det) != 1 else ''} to look at", det)
    return _result("preflight", "File setup", "ok", "One page, no template layers, no missing fonts")


def _color(path):
    import color_check as cc
    import reprint_check as rc
    info = cc.analyze(path)
    det, look = [], False
    if info["rgb_level"] == "rgb":
        look = True
        det.append("The art uses RGB, so some colors will shift when printed. Color Check can show the shift and convert it.")
    elif info["rgb_level"] == "neutral_only":
        det.append("Only the black or gray text is RGB. That converts on its own.")
    for s in info["pantone_issues"]:
        look = True
        n = s["name"] if isinstance(s, dict) else str(s)
        det.append(f"{n}: {s['reason']}" if isinstance(s, dict) and s.get("reason") else n)
    d = rc.describe(path)
    inside = sorted({i for _, im in d["images"] for i in rc.cs_info(im.get("/ColorSpace"))[1]
                     if i not in rc.IGNORE and i not in ("Red", "Green", "Blue", "Gray")})
    d["pdf"].close()
    if inside:
        look = True
        det.append("Pantones inside a flattened image: " + ", ".join(inside) + ". Compare these colors closely on the proof.")
    if look:
        return _result("color", "Color", "look", "Some colors need a look", det)
    return _result("color", "Color", "ok", "CMYK, nothing to flag", det)


def _resolution(path, workdir):
    info, crops = pixelation(path, workdir, max_crops=6)
    r, at = info["result"], f" at {info['canvas_ppi']:g} ppi" if info.get("canvas_ppi") else ""
    if r == "OK":
        return _result("pixelation", "Resolution", "ok", "No low-res or blurry art found" + at)
    n = len(info["findings"])
    s = {"FAIL": ("stop", "Some art is too low-res to print well"), "WARN": ("look", "Some art is low-res"),
         "REVIEW": ("look", "Some areas may be soft or blocky" + at)}[r]
    return _result("pixelation", "Resolution", s[0], s[1], [f"{n} area{'s' if n != 1 else ''} to look at. If the crop looks sharp, it's fine. The scan can flag clean text by mistake."
                                                    if r == "REVIEW" else f"{n} area{'s' if n != 1 else ''} to look at."], crops=crops)


def _size(path, workdir, prof, overlay, max_pct):
    doc = fitz.open(path)
    r = doc[0].rect
    doc.close()
    w, h = r.width / 72, r.height / 72
    if not prof:
        return _result("fit", "Size", "skip", f'{w:.2f}" x {h:.2f}"', ["Pick a template above to check the size."])
    cs = prof["check_size"]
    W, H, tol = float(cs["width_inch"]), float(cs["height_inch"]), float(cs.get("tolerance_inch", 1.0))
    if abs(w - W) <= tol and abs(h - H) <= tol:
        return _result("fit", "Size", "ok", f'{w:.2f}" x {h:.2f}" matches the template')
    if not overlay:
        return _result("fit", "Size", "look", f'{w:.2f}" x {h:.2f}", the template is {W:g}" x {H:g}"',
                       ["The overlay could not be loaded, so scaling was not checked."])
    import fit_check as fc
    out = os.path.join(workdir, "scaled.pdf")
    res = fc.fit_to_template(path, out, overlay, W, H, tol, max_pct)
    if res["status"] == "scaled":
        return _result("fit", "Size", "look", f'{w:.2f}" x {h:.2f}", the template is {W:g}" x {H:g}"',
                       [f"It can be scaled up {res['scale_pct']}% and everything stays in the safe area."], file=out)
    return _result("fit", "Size", "stop", f'{w:.2f}" x {h:.2f}", the template is {W:g}" x {H:g}"', [res.get("reason", "")])


def run_all(path, workdir, prof=None, overlay=None, max_pct=11.0):
    steps = [("preflight", "File setup", lambda: _setup(path)), ("color", "Color", lambda: _color(path)),
             ("fit", "Size", lambda: _size(path, workdir, prof, overlay, max_pct)),
             ("pixelation", "Resolution", lambda: _resolution(path, workdir))]
    for key, title, fn in steps:
        try:
            yield fn()
        except Exception as e:                      # one check failing never hides the others
            yield _result(key, title, "error", "This check could not run", [str(getattr(e, "detail", None) or e)[:300]])


def verdict(results):
    s = {r["status"] for r in results}
    return "stop" if "stop" in s else "look" if s & {"look", "error"} else "partial" if "skip" in s else "ok"
