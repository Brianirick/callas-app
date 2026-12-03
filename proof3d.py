"""
proof3d.py
3D proofs: skin a product mesh (viewer3d/*.glb) with the proof JPEG(s).
Used by callas_api.py (/model3d). ws_app.py has its own copy of the texture code
(Streamlit viewer + customer link): keep the two in step when meshes or templates change.

    build_viewer_html(...)  self-contained interactive page
    build_glb(...)          textured model file
"""

import base64, html, io, json, os, struct
from pathlib import Path

import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None   # large-format proofs

VIEWER3D_DIR = Path(__file__).parent / "viewer3d"
MESH_INFO = {  # mesh name -> display dimensions (W x H x D, inches)
    "tent-10ft": "121 × 121 × 132 in",
    "flag14-single": "14 ft",
    "flag14-double": "14 ft",
    "throw-4ft-3": "64 × 28 × 38 in",
    "throw-4ft-4": "64 × 29 × 43 in",
    "throw-6ft-3": "91 × 28 × 38 in",
    "throw-6ft-4": "95 × 29 × 46 in",
    "throw-8ft-3": "110 × 28 × 38 in",
    "throw-8ft-4": "109 × 29 × 43 in",
    "fitted-4ft-3-24": "51 × 31 × 27 in",
    "fitted-4ft-3-30": "49 × 32 × 31 in",
    "fitted-4ft-4-24": "51 × 31 × 27 in",
    "fitted-4ft-4-30": "49 × 32 × 31 in",
    "fitted-6ft-3": "73 × 30 × 30 in",
    "fitted-6ft-4": "73 × 30 × 30 in",
    "fitted-8ft-3": "96 × 30 × 30 in",
    "fitted-8ft-4": "96 × 30 × 30 in",
    "multi-4ft-3-24": "50 × 31 × 26 in",
    "multi-4ft-3-30": "50 × 31 × 31 in",
    "multi-4ft-4-24": "50 × 31 × 27 in",
    "multi-4ft-4-30": "50 × 31 × 31 in",
    "multi-6ft-3": "72 × 31 × 31 in",
    "multi-6ft-4": "72 × 31 × 31 in",
    "multi-8ft-3": "97 × 31 × 31 in",
    "multi-8ft-4": "97 × 31 × 31 in",
}


def _apply_gap_fill(im, npz_path):
    """Extend each UV panel's edge colors into the empty gaps between panels (uses a precomputed
    nearest-edge map shipped with the mesh), so seams/rims never sample the white gap."""
    z = np.load(npz_path)
    S = int(z["S"])
    gap = np.unpackbits(z["gap"])[:S * S].reshape(S, S).astype(bool)
    W, H = im.size
    a = np.asarray(im.convert("RGB")).copy()
    ys, xs = np.nonzero(gap)
    sy, sx = z["iy"].astype(np.int64), z["ix"].astype(np.int64)
    fy, fx = H / S, W / S
    for oy in range(int(np.ceil(fy))):
        for ox in range(int(np.ceil(fx))):
            dy = np.minimum((ys * fy).astype(np.int64) + oy, H - 1)
            dx = np.minimum((xs * fx).astype(np.int64) + ox, W - 1)
            ssy = np.minimum((sy * fy + fy / 2).astype(np.int64), H - 1)
            ssx = np.minimum((sx * fx + fx / 2).astype(np.int64), W - 1)
            a[dy, dx] = a[ssy, ssx]
    return Image.fromarray(a)


def _proof_jpeg(path: str, max_edge: int = 2048, fill=None) -> bytes:
    """Downscale the proof JPEG to the texture used by the 3D model."""
    im = Image.open(path).convert("RGB")
    im.thumbnail((max_edge, max_edge))
    if fill and os.path.exists(fill):
        try:
            im = _apply_gap_fill(im, fill)
        except Exception:
            pass
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


# UV boxes of each tent side in tent-10ft.glb: (u0, u1, v_valance_bottom, v_seam, v_peak_top)
TENT_UV = {
    "front": (0.0587, 0.9408, 0.0192, 0.1751, 0.9462),
    "left":  (0.0653, 0.9355, 0.0171, 0.1757, 0.9588),
    "back":  (0.0534, 0.9466, 0.0159, 0.1756, 0.9546),
    "right": (0.0583, 0.9417, 0.0178, 0.1748, 0.9590),
}


# Printable (blue) left edge of the 10ft tent peak in the template: (inches up from page bottom, x in)
TENT_EDGE = [(14.0, 1.7), (17, 4.97), (20, 8.0), (23, 10.92), (26, 13.82), (29, 16.7), (32, 19.52), (35, 22.35),
             (38, 25.15), (41, 27.8), (44, 30.3), (47, 32.83), (50, 35.33), (53, 37.83), (56, 40.35), (59, 42.85),
             (62, 45.38), (65, 47.75), (68, 49.82), (71, 51.85), (74, 53.88), (77, 55.9), (80, 57.92), (83, 59.95),
             (86, 61.98), (86.5, 62.32), (87.03, 63.0)]


def _tent_texture(path: str, side: str, valance_in: float = 13.75, size: int = 2048) -> bytes:
    """Build the UV texture for one tent side from its flat 126 x 87 in proof JPEG.
    Plain linear mapping (no warping, so customer art is never distorted): the valance band
    (bottom 13.75 in, x 2.5..123.5) goes on the valance quad, the peak (x 1.4..124.6, above
    13.75 in) on the peak triangle. Both are padded outward so no seam shows at the edges."""
    full = Image.open(path).convert("RGB")
    W, H = full.size
    ppi, PAD = W / 126.0, 1.0
    vin = valance_in
    u0, u1, vb, vs, vt = TENT_UV[side]
    X0, X1 = u0 * size, u1 * size
    ys, yb, yt = (1 - vs) * size, (1 - vb) * size, (1 - vt) * size
    canvas = Image.new("RGB", (size, size), (128, 128, 128))
    # Peak
    ax0, ax1, ay1 = 1.4, 124.6, H / ppi
    sx, sy = (X1 - X0) / (ax1 - ax0), (ys - yt) / (ay1 - vin)
    cx0, cx1, cy0 = max(ax0 - PAD, 0), min(ax1 + PAD, 126.0), max(vin - PAD * 2, 0)
    crop_img = full.crop((int(cx0 * ppi), 0, int(cx1 * ppi), int(H - cy0 * ppi)))
    canvas.paste(crop_img.resize((int(round((cx1 - cx0) * sx)), int(round((ay1 - cy0) * sy))), Image.LANCZOS),
                 (int(round(X0 - (ax0 - cx0) * sx)), int(round(yt))))
    # Edge band: the printable triangle bows inward of the straight model edge, so art in that thin
    # band is unprinted (often white). Mirror the printable edge outward over it; nothing is stretched.
    ey = np.array([p[0] for p in TENT_EDGE])
    ex = np.array([p[1] for p in TENT_EDGE])
    arr = np.array(canvas)
    half_w, cxm = (X1 - X0) / 2.0, (X0 + X1) / 2.0
    for r in range(int(yt) + 1, int(ys)):
        t = (r - yt) / (ys - yt)
        ya = ay1 - t * (ay1 - vin)
        if ya < vin or ya > ey[-1]:
            continue
        xb = X0 + (np.interp(ya, ey, ex) - ax0) * sx      # printable left edge (canvas px)
        xs = cxm - half_w * t                             # straight model edge
        n = int(round(xb - xs))
        if n < 1:
            continue
        IN = 5   # mirror from a few px inside the edge so anti-aliased edge pixels are overwritten
        xi, xo = int(round(xb)) + IN, int(round(2 * cxm - xb)) - IN
        n = min(n + IN, xi - int(xs) + 1, 120)
        for k in range(1, n + 1):
            arr[r, xi - k] = arr[r, min(xi + k, size - 1)]
            arr[r, xo + k - 1] = arr[r, max(xo - k - 1, 0)]
    canvas = Image.fromarray(arr)
    # Valance (pasted over the peak's lower padding)
    vx0, vx1 = 2.5, 123.5
    vsx = (X1 - X0) / (vx1 - vx0)
    px0, px1 = vx0 - PAD * 0.5, vx1 + PAD * 0.5
    val = full.crop((int(px0 * ppi), int(H - vin * ppi), int(px1 * ppi), H))
    canvas.paste(val.resize((int(round((px1 - px0) * vsx)), int(round(yb - ys))), Image.LANCZOS),
                 (int(round(X0 - (vx0 - px0) * vsx)), int(round(ys))))
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _tent_side_map(n_pages: int) -> dict:
    """Which input page goes on which side of the tent (page order: Front, Right, Back, Left)."""
    if n_pages >= 4:
        return {"front": 0, "right": 1, "back": 2, "left": 3}
    if n_pages == 2:   # page 1 = Front + Back, page 2 = Right + Left
        return {"front": 0, "back": 0, "right": 1, "left": 1}
    return {"front": 0, "right": 0, "back": 0, "left": 0}   # one page = same art on all sides


def _flag_back(path: str) -> bytes:
    """Single-sided flag: the back shows the print through the fabric, washed out."""
    im = Image.open(path).convert("RGB")
    im.thumbnail((4096, 4096))
    im = Image.blend(im, Image.new("RGB", im.size, (255, 255, 255)), 0.55)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def _glb_path(mesh: str) -> Path:
    # ponytail: flags come with an X base or a spike base; the API always shows the X base
    return VIEWER3D_DIR / (f"{mesh}-x.glb" if mesh.startswith("flag14") else f"{mesh}.glb")


def _template(mesh: str) -> str:
    if mesh.startswith("flag14"):
        return "viewer_flag_template.html"
    return "viewer_tent_template.html" if mesh.startswith("tent") else "viewer_template.html"


def _textures(mesh: str, jpegs: list) -> dict:
    """Texture JPEG bytes: one per side for tents and flags, or a single "" entry for one-piece meshes."""
    if mesh.startswith("flag14"):
        front = _proof_jpeg(jpegs[0], max_edge=4096)
        return {"front": front, "back": front if mesh.endswith("double") else _flag_back(jpegs[0])}
    if mesh.startswith("tent"):
        return {side: _tent_texture(jpegs[i], side) for side, i in _tent_side_map(len(jpegs)).items()}
    return {"": _proof_jpeg(jpegs[0], fill=str(VIEWER3D_DIR / f"{mesh}.fill.npz"))}


def has_mesh(mesh: str) -> bool:
    return mesh in MESH_INFO and _glb_path(mesh).exists()


def _uri(mime: str, data: bytes) -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def build_viewer_html(mesh: str, jpegs: list, label: str) -> str:
    """Self-contained 3D proof page."""
    tex = _textures(mesh, jpegs)
    # The label lands in markup and in a JS string, so make it safe for both
    label = html.escape(label.replace("\\", "/").replace("\n", " "))
    page = ((VIEWER3D_DIR / _template(mesh)).read_text(encoding="utf-8")
            .replace("__GLB__", _uri("model/gltf-binary", _glb_path(mesh).read_bytes()))
            .replace("__PNAME__", label)
            .replace("__DIMS__", MESH_INFO[mesh])
            .replace("__MESH__", mesh))
    if "" not in tex:
        page = page.replace("__SIDES__", json.dumps({s: _uri("image/jpeg", d) for s, d in tex.items()}))
    else:
        page = page.replace("__JPG__", _uri("image/jpeg", tex[""]))
    return ('<!doctype html>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width,initial-scale=1">\n' + page)


def build_glb(mesh: str, jpegs: list) -> bytes:
    """The product mesh with the proof art embedded as its texture."""
    raw = _glb_path(mesh).read_bytes()
    n = struct.unpack_from("<I", raw, 12)[0]
    gltf = json.loads(raw[20:20 + n])
    src = raw[28 + n:]
    placeholder = gltf["images"][0]["bufferView"]   # mesh ships with a blank image

    blob, views, remap = bytearray(), [], {}

    def add(data, view=None):
        blob.extend(b"\0" * (-len(blob) % 4))
        views.append(dict(view or {}, buffer=0, byteOffset=len(blob), byteLength=len(data)))
        blob.extend(data)
        return len(views) - 1

    for i, v in enumerate(gltf["bufferViews"]):
        if i != placeholder:
            start = v.get("byteOffset", 0)
            remap[i] = add(src[start:start + v["byteLength"]], v)
    for acc in gltf["accessors"]:
        if "bufferView" in acc:
            acc["bufferView"] = remap[acc["bufferView"]]

    gltf["images"], gltf["textures"], gltf["materials"] = [], [], []
    material_of = {}                                # mesh name -> material index
    for side, jpeg in _textures(mesh, jpegs).items():
        k = len(gltf["images"])
        gltf["images"].append({"bufferView": add(jpeg), "mimeType": "image/jpeg"})
        gltf["textures"].append({"source": k})
        gltf["materials"].append({"name": side or "art", "doubleSided": True, "pbrMetallicRoughness": {
            "baseColorTexture": {"index": k}, "metallicFactor": 0, "roughnessFactor": 0.85}})
        material_of[f"side_{side}"] = k
    if "" not in material_of and "side_" not in material_of:   # tent / flag: hardware parts
        gltf["materials"].append({"name": "frame", "pbrMetallicRoughness": {
            "baseColorFactor": [0.48, 0.48, 0.5, 1], "metallicFactor": 0.7, "roughnessFactor": 0.4}})
    for m in gltf["meshes"]:
        for prim in m["primitives"]:
            # Last material: tent frame / flag pole, or the only one on one-piece meshes
            prim["material"] = material_of.get(m.get("name"), len(gltf["materials"]) - 1)

    blob.extend(b"\0" * (-len(blob) % 4))
    gltf["bufferViews"], gltf["buffers"] = views, [{"byteLength": len(blob)}]
    js = json.dumps(gltf, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    return (struct.pack("<4sIIII", b"glTF", 2, 28 + len(js) + len(blob), len(js), 0x4E4F534A) + js
            + struct.pack("<II", len(blob), 0x004E4942) + bytes(blob))
