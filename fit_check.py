"""Scale-to-fit: a customer file that is a few percent too small is scaled up proportionally to the
template size, but only when every important element still lands inside the template's safe area.

  find_safe_area(overlay)         - the yellow safe area read from the product's overlay PDF (vector)
  content_items(pdf)              - every painted object with its bounding box, layer and importance
  fit_to_template(src, dst, ...)  - decide, and write the scaled PDF when it is safe

Scaling wraps the existing page content in one `cm` operator and resizes the page boxes, so layers,
spot colors, fonts and images are untouched (nothing is re-rendered or re-encoded).
"""
import colorsys
import math
import os

import fitz
import numpy as np
from PIL import Image, ImageDraw

PT = 72.0
MASK_PT_PER_PX = 5.0           # safe-area mask resolution (5 pt = 0.07")
TEMPLATE_LAYER_WORDS = ("template", "overlay", "guide", "safe area", "bleed area")
_SKIP_LOG = ("clip", "pop", "ignore", "begin", "end", "layer")


# ───────────────────────────── safe area from the overlay ─────────────────────────────

def _is_yellow(rgb) -> bool:
    if not rgb or len(rgb) != 3:
        return False
    h, s, v = colorsys.rgb_to_hsv(*[max(0.0, min(1.0, float(c))) for c in rgb])
    return 0.10 <= h <= 0.20 and s >= 0.45 and v >= 0.6          # yellow = hue 36-72 degrees


def _flatten(items) -> list:
    pts = []
    for it in items:
        k = it[0]
        if k == "l":
            pts += [(it[1].x, it[1].y), (it[2].x, it[2].y)]
        elif k == "c":
            p1, p2, p3, p4 = it[1:5]
            for i in range(0, 13):
                t = i / 12.0
                a, b, c, d = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
                pts.append((a * p1.x + b * p2.x + c * p3.x + d * p4.x, a * p1.y + b * p2.y + c * p3.y + d * p4.y))
        elif k == "re":
            r = it[1]
            pts += [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]
        elif k == "qu":
            q = it[1]
            pts += [(q.ul.x, q.ul.y), (q.ur.x, q.ur.y), (q.lr.x, q.lr.y), (q.ll.x, q.ll.y)]
    return pts


def find_safe_area(overlay_path: str, page_no: int = 0) -> dict | None:
    """The yellow safe area of an overlay PDF as a raster mask (True = safe). Works for a yellow spot
    color or plain CMYK/RGB yellow, because the test is on the color the file actually paints.
    Returns dict(mask, px, size_pt, rect) or None when no yellow area is found."""
    doc = fitz.open(overlay_path)
    pg = doc[page_no]
    R = pg.rect
    mw, mh = int(math.ceil(R.width / MASK_PT_PER_PX)), int(math.ceil(R.height / MASK_PT_PER_PX))
    fills, strokes = [], []
    for d in pg.get_drawings():
        pts = _flatten(d["items"])
        if len(pts) < 3:
            continue
        if _is_yellow(d.get("fill")):
            fills.append(pts)
        elif d.get("fill") is None and _is_yellow(d.get("color")):
            strokes.append(pts)
    big = []
    for pts in fills:
        xs, ys = zip(*pts)
        if (max(xs) - min(xs)) * (max(ys) - min(ys)) >= 0.05 * R.width * R.height:
            big.append(pts)
    polys = big or [p for p in strokes if len(p) > 3]            # outlined safe area as a fallback
    if not polys:
        doc.close()
        return None
    img = Image.new("L", (mw, mh), 0)
    dr = ImageDraw.Draw(img)
    for pts in polys:
        dr.polygon([(x / MASK_PT_PER_PX, y / MASK_PT_PER_PX) for x, y in pts], fill=255)
    mask = np.asarray(img) > 0
    doc.close()
    ys, xs = np.nonzero(mask)
    rect = (xs.min() * MASK_PT_PER_PX, ys.min() * MASK_PT_PER_PX, (xs.max() + 1) * MASK_PT_PER_PX, (ys.max() + 1) * MASK_PT_PER_PX)
    return dict(mask=mask, px=MASK_PT_PER_PX, size_pt=(R.width, R.height), rect=rect, shapes=len(polys))


# ───────────────────────────── customer content ─────────────────────────────

def _trim_rect(path: str, page_no: int):
    """(page, trim rect in the same y-down space as the drawing calls, rotation)."""
    from pypdf import PdfReader
    doc = fitz.open(path)
    pg = doc[page_no]
    tb = PdfReader(path).pages[page_no].trimbox
    r = fitz.Rect(float(tb.left), float(tb.bottom), float(tb.right), float(tb.top)) * pg.transformation_matrix
    r.normalize()
    return doc, pg, r


def content_items(path: str, page_no: int = 0) -> dict:
    """All painted objects of the page: bbox (y-down page space), kind, layer, and whether it is a
    background / bleed element (allowed to run past the safe area) or an important one."""
    doc, pg, trim = _trim_rect(path, page_no)
    W, H = trim.width, trim.height
    log = pg.get_bboxlog(layers=True)
    boxes, kinds, layers = [], [], []
    for entry in log:
        typ, rect = entry[0], entry[1]
        layer = entry[2] if len(entry) > 2 else ""
        if any(typ.startswith(s) or s in typ for s in _SKIP_LOG):
            continue
        r = fitz.Rect(rect)
        if r.is_empty and r.width == 0 and r.height == 0:
            continue
        r = r & pg.rect if r.intersects(pg.rect) else None
        if r is None:
            continue                                   # pasteboard only
        boxes.append(tuple(fitz.Rect(rect)))
        kinds.append("image" if "image" in typ or "shade" in typ else "text" if "text" in typ else "vector")
        layers.append(layer or "")
    b = np.array(boxes, dtype=np.float64).reshape(-1, 4)
    if len(b):                                         # a fill + stroke of one shape is one object
        key = np.column_stack([np.round(b / 6.0), [hash((k, l)) % 100000 for k, l in zip(kinds, layers)]])
        _, first = np.unique(key, axis=0, return_index=True)
        first = np.sort(first)
        b = b[first]
        kinds = [kinds[i] for i in first]
        layers = [layers[i] for i in first]
    rotation = pg.rotation
    doc.close()
    layer_skip = np.array([any(w in l.lower() for w in TEMPLATE_LAYER_WORDS) for l in layers], dtype=bool)
    # coordinates relative to the trim box
    b = b - np.array([trim.x0, trim.y0, trim.x0, trim.y0])
    w, h = b[:, 2] - b[:, 0], b[:, 3] - b[:, 1]
    area = np.clip(w, 0, None) * np.clip(h, 0, None)
    page_area = W * H
    eps = 1.0
    bleeds = (b[:, 0] < -eps) | (b[:, 1] < -eps) | (b[:, 2] > W + eps) | (b[:, 3] > H + eps)
    spans = ((w >= 0.95 * W) & ((b[:, 0] <= 0.02 * W) | (b[:, 2] >= 0.98 * W))) | \
            ((h >= 0.95 * H) & ((b[:, 1] <= 0.02 * H) | (b[:, 3] >= 0.98 * H)))
    background = (area >= 0.5 * page_area) | spans | bleeds
    return dict(boxes=b, kinds=np.array(kinds), layers=np.array(layers), background=background,
                skipped_layer=layer_skip, size_pt=(W, H), trim=trim, rotation=rotation)


# ───────────────────────────── the decision ─────────────────────────────

def _violations(boxes, s, src_size, target, safe) -> np.ndarray:
    """Per object: True when, after scaling by s about the page center, any part of its bbox is
    outside the safe mask (or outside the page)."""
    W, H = target
    sw, sh = src_size
    x0 = (boxes[:, 0] - sw / 2) * s + W / 2
    y0 = (boxes[:, 1] - sh / 2) * s + H / 2
    x1 = (boxes[:, 2] - sw / 2) * s + W / 2
    y1 = (boxes[:, 3] - sh / 2) * s + H / 2
    mask, px = safe["mask"], safe["px"]
    # summed-area table of the unsafe pixels (outside the overlay page counts as unsafe)
    sat = np.pad(np.cumsum(np.cumsum(~mask, axis=0), axis=1), ((1, 0), (1, 0)))
    mh, mw = mask.shape
    out = (x0 < 0) | (y0 < 0) | (x1 > W) | (y1 > H)
    ix0 = np.clip(np.floor(x0 / px).astype(int), 0, mw)
    ix1 = np.clip(np.ceil(x1 / px).astype(int), 0, mw)
    iy0 = np.clip(np.floor(y0 / px).astype(int), 0, mh)
    iy1 = np.clip(np.ceil(y1 / px).astype(int), 0, mh)
    unsafe = sat[iy1, ix1] - sat[iy0, ix1] - sat[iy1, ix0] + sat[iy0, ix0]
    return out | (unsafe > 0)


def _describe(items, idx, s, src_size, target) -> list:
    W, H = target
    sw, sh = src_size
    out = []
    for i in idx[:8]:
        bx = items["boxes"][i]
        out.append(dict(kind=str(items["kinds"][i]), layer=str(items["layers"][i]),
                        at_in=[float(round(((bx[0] - sw / 2) * s + W / 2) / PT, 1)), float(round(((bx[1] - sh / 2) * s + H / 2) / PT, 1)),
                               float(round(((bx[2] - sw / 2) * s + W / 2) / PT, 1)), float(round(((bx[3] - sh / 2) * s + H / 2) / PT, 1))]))
    return out


def _apply_scale(src: str, dst: str, s: float, target_pt: tuple, page_no: int = 0):
    """Scale the page content by s about the trim-box center and resize the page to the target."""
    from pypdf import PdfReader
    W, H = target_pt
    tb = PdfReader(src).pages[page_no].trimbox
    cx, cy = (float(tb.left) + float(tb.right)) / 2, (float(tb.bottom) + float(tb.top)) / 2
    tx, ty = W / 2 - s * cx, H / 2 - s * cy
    doc = fitz.open(src)
    pg = doc[page_no]
    old = [int(x) for x in pg.get_contents()]
    pre, post = doc.get_new_xref(), doc.get_new_xref()
    for x, data in ((pre, f"q {s:.8f} 0 0 {s:.8f} {tx:.4f} {ty:.4f} cm\n".encode()), (post, b"\nQ\n")):
        doc.update_object(x, "<<>>")
        doc.update_stream(x, data)
    doc.xref_set_key(pg.xref, "Contents", "[" + " ".join(f"{x} 0 R" for x in [pre] + old + [post]) + "]")
    box = f"[0 0 {W:.4f} {H:.4f}]"
    for key in ("MediaBox", "TrimBox", "BleedBox", "CropBox", "ArtBox"):
        doc.xref_set_key(pg.xref, key, box)
    doc.save(dst, garbage=0, deflate=True)
    doc.close()


def fit_to_template(src: str, dst: str, overlay: str, width_in: float, height_in: float,
                    tolerance_in: float = 1.0, max_pct: float = 11.0, page_no: int = 0) -> dict:
    """Decide whether src can be scaled up to the template size, and write dst if so.

    status: 'ok' (already the right size, dst not written) | 'scaled' (dst written) | 'flag' (needs a person;
    dst not written; 'reason' says why).
    """
    W, H = width_in * PT, height_in * PT
    safe = find_safe_area(overlay)
    if safe is None:
        return dict(status="flag", reason="No yellow safe area found in the overlay")
    items = content_items(src, page_no)
    sw, sh = items["size_pt"]
    res = dict(status="flag", src_in=[round(sw / PT, 2), round(sh / PT, 2)], target_in=[width_in, height_in],
               max_pct=max_pct)
    if items["rotation"]:
        res["reason"] = "Page is rotated - not scaled"
        return res
    tol = tolerance_in * PT
    if abs(sw - W) <= tol and abs(sh - H) <= tol:
        res.update(status="ok", scale=1.0, reason="Already the template size")
        return res
    if sw > W + tol or sh > H + tol:
        res["reason"] = (f"File is {sw / PT:.1f}\" x {sh / PT:.1f}\" - larger than the {width_in}\" x {height_in}\" "
                         "template in at least one direction. Only scaling up is automatic.")
        return res
    s = max(W / sw, H / sh)
    pct = (s - 1) * 100
    res.update(scale=round(s, 5), scale_pct=round(pct, 2),
               crop_in=[round(max(0.0, sw * s - W) / PT, 2), round(max(0.0, sh * s - H) / PT, 2)],
               ppi_change_pct=round((1 / s - 1) * 100, 1))
    if pct > max_pct:
        res["reason"] = f"Needs +{pct:.1f}% to reach the template size; the limit is {max_pct:g}%."
        return res

    important = ~(items["background"] | items["skipped_layer"])
    boxes = items["boxes"][important]
    kept = np.nonzero(important)[0]
    res["important_objects"] = int(important.sum())
    res["background_objects"] = int((items["background"] & ~items["skipped_layer"]).sum())
    if len(boxes):
        before = _violations(boxes, 1.0, (sw, sh), (W, H), safe)
        after = _violations(boxes, s, (sw, sh), (W, H), safe)
        if after.any():
            bad = kept[np.nonzero(after)[0]]
            pre = bool(before[after].all())
            res["blocking"] = _describe(items, bad, s, (sw, sh), (W, H))
            res["blocking_count"] = int(after.sum())
            res["already_outside_before_scaling"] = pre
            # largest scale that is still safe (informational)
            ok_s = 1.0
            for t in np.linspace(1.0, s, 41):
                if not _violations(boxes, t, (sw, sh), (W, H), safe).any():
                    ok_s = t
            res["max_safe_pct"] = float(round((ok_s - 1) * 100, 1))
            res["reason"] = (f"{int(after.sum())} important object(s) would leave the safe area when scaled +{pct:.1f}%"
                             + (" (they are already outside it before scaling)." if pre else
                                f". Largest safe scale is about +{res['max_safe_pct']}%."))
            return res
    _apply_scale(src, dst, s, (W, H), page_no)
    res.update(status="scaled", reason=f"Scaled +{pct:.1f}% to {width_in}\" x {height_in}\"; all important objects stay in the safe area.")
    return res


def preview(src: str, overlay: str, width_in: float, height_in: float, s: float, max_px: int = 1400,
            page_no: int = 0, show_overlay: bool = True) -> Image.Image:
    """The file scaled by s with the template overlay stamped on it (50%, centered) and the objects that would leave the safe area outlined in red."""
    import tempfile
    W, H = width_in * PT, height_in * PT
    fd, tmp = tempfile.mkstemp(suffix=".pdf")
    os.close(fd)                                   # Windows: an open handle blocks writing/deleting the file
    try:
        _apply_scale(src, tmp, s, (W, H), page_no)
        doc = fitz.open(tmp)
        z = max_px / max(W, H)
        pm = doc[page_no].get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csRGB, alpha=False)
        im = Image.frombytes("RGB", (pm.width, pm.height), pm.samples).convert("RGBA")
        doc.close()
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    safe = find_safe_area(overlay)
    ov = Image.new("RGBA", im.size, (0, 0, 0, 0))
    if show_overlay:
        odoc = fitz.open(overlay)                  # the template overlay itself, stamped at 50% like a proof
        opm = odoc[0].get_pixmap(matrix=fitz.Matrix(z, z), colorspace=fitz.csRGB, alpha=False)
        oim = Image.frombytes("RGB", (opm.width, opm.height), opm.samples).convert("RGBA")
        oim.putalpha(128)
        ov.paste(oim, ((im.width - oim.width) // 2, (im.height - oim.height) // 2))
        odoc.close()
    items = content_items(src, page_no)
    sw, sh = items["size_pt"]
    imp = ~(items["background"] | items["skipped_layer"])
    if safe and imp.any():
        bx = items["boxes"][imp]
        bad = _violations(bx, s, (sw, sh), (W, H), safe)
        dr = ImageDraw.Draw(ov)
        for b in bx[bad]:
            x0, y0 = ((b[0] - sw / 2) * s + W / 2) * z, ((b[1] - sh / 2) * s + H / 2) * z
            x1, y1 = ((b[2] - sw / 2) * s + W / 2) * z, ((b[3] - sh / 2) * s + H / 2) * z
            dr.rectangle([x0, y0, x1, y1], outline=(255, 30, 90, 255), width=3)
    return Image.alpha_composite(im, ov).convert("RGB")
