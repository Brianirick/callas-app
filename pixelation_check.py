"""Pixelation (blocky upscale) detection for flattened raster proofs.

Idea: an image enlarged by pixel replication has gradients that only occur on a
regular grid of period P source-pixels. We find P per tile from the FFT of the
mean |gradient| profile, then effective ppi = canvas_ppi / P.
"""
import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIPS = None
Image.MAX_IMAGE_PIXELS = None

MIN_P, MAX_P = 1.7, 8.0
TILE = 512
MIN_ACTIVITY = 0.6
MIN_SCORE = 150.0
JPEG_GRID = (7.5, 8.5)        # period band of the JPEG 8x8 block grid: not pixelation


def _period(profile):
    n = len(profile)
    k = max(3, int(MAX_P * 2) | 1)
    prof = profile - np.convolve(profile, np.ones(k) / k, mode="same")
    prof = prof[k:-k] if n > 4 * k else prof
    n = len(prof)
    if n < 64:
        return None, 0.0
    win = np.hanning(n)
    spec = np.abs(np.fft.rfft(prof * win)) ** 2
    freqs = np.fft.rfftfreq(n)
    band = (freqs >= 1 / MAX_P) & (freqs <= 1 / MIN_P)
    if not band.any():
        return None, 0.0
    idx = np.where(band)[0]
    per = 1.0 / freqs[idx]
    keep = ~((per >= JPEG_GRID[0]) & (per <= JPEG_GRID[1]))
    if not keep.any():
        return None, 0.0
    idx = idx[keep]
    i = idx[np.argmax(spec[idx])]
    score = spec[i] / (np.median(spec[idx]) + 1e-9)
    return 1.0 / freqs[i], float(score)


def tile_block(g):
    """Return (period_px, score) for a gray tile, or None if too flat."""
    gx = np.abs(np.diff(g, axis=1))
    gy = np.abs(np.diff(g, axis=0))
    if gx.mean() < MIN_ACTIVITY and gy.mean() < MIN_ACTIVITY:
        return None
    px, sx = _period(gx.mean(axis=0))
    py, sy = _period(gy.mean(axis=1))
    best = max([(sx, px), (sy, py)], key=lambda t: t[0])
    if best[1] is None:
        return None
    return best[1], best[0]


def _max_filter(a, k):
    r = k // 2
    p = np.pad(a, r, mode="edge")
    h, w = a.shape
    m = p[:, :w]
    for dx in range(1, k):
        m = np.maximum(m, p[:, dx:dx + w])
    out = m[:h]
    for dy in range(1, k):
        out = np.maximum(out, m[dy:dy + h])
    return out


def tile_edge_widths(g):
    """Widths (px) of strong edges in a gray tile: local contrast / gradient."""
    gx = (g[1:-1, 2:] - g[1:-1, :-2]) / 2.0
    gy = (g[2:, 1:-1] - g[:-2, 1:-1]) / 2.0
    gm = np.hypot(gx, gy)
    c = g[1:-1, 1:-1]
    hi = _max_filter(g, 7)[1:-1, 1:-1]
    lo = -_max_filter(-g, 7)[1:-1, 1:-1]
    contrast = hi - lo
    peak = gm >= 0.5 * _max_filter(gm, 5)
    m = (contrast > 60) & peak & (gm > 10)
    return contrast[m] / gm[m]


SOFT_MIN_EDGES = 300          # edges needed before a tile is judged
SOFT_TILE_PX = 6.0            # tile median edge width that counts as soft
SOFT_FILE_SHARE = 0.55        # share of soft edges that makes a whole file "soft" (provisional)


def softness(g, tile=500):
    """File-level edge softness: share of sharp/soft edges plus the softest tiles."""
    H, W = g.shape
    widths, tiles = [], []
    for y in range(0, H - tile + 1, tile):
        for x in range(0, W - tile + 1, tile):
            w = tile_edge_widths(g[y:y + tile, x:x + tile])
            if len(w) >= SOFT_MIN_EDGES:
                widths.append(w)
                tiles.append((float(np.median(w)), x, y))
    if not widths:
        return None
    allw = np.concatenate(widths)
    tiles.sort(reverse=True)
    return dict(edges=int(len(allw)),
                median_px=round(float(np.median(allw)), 2),
                share_sharp=round(float(np.mean(allw <= 3)), 3),
                share_soft=round(float(np.mean(allw >= 6)), 3),
                soft=bool(np.mean(allw >= 6) >= SOFT_FILE_SHARE),
                softest=[dict(x=x, y=y, w=tile, h=tile, width_px=round(w, 1))
                         for w, x, y in tiles[:8] if w >= SOFT_TILE_PX])


def scan(path, canvas_ppi, warn_ppi=50.0, fail_ppi=35.0, tile=TILE):
    im = Image.open(path)
    im.draft("L", im.size)
    g = np.asarray(im.convert("L"), dtype=np.float32)
    H, W = g.shape
    flagged, judged = [], 0
    for y in range(0, H - tile + 1, tile):
        for x in range(0, W - tile + 1, tile):
            r = tile_block(g[y:y + tile, x:x + tile])
            if r is None:
                continue
            judged += 1
            p, s = r
            if s < MIN_SCORE:
                continue
            ppi = canvas_ppi / p
            if ppi < warn_ppi:
                flagged.append(dict(x=x, y=y, w=tile, h=tile, period_px=round(p, 2),
                                    score=round(s, 1), eff_ppi=round(ppi, 1),
                                    level="FAIL" if ppi < fail_ppi else "WARN"))
    return dict(canvas_ppi=canvas_ppi, size=(W, H), tiles_judged=judged,
                flagged=flagged, regions=merge_regions(flagged, tile),
                softness=softness(g))


def merge_regions(flagged, tile=TILE, tol=0.12):
    """Group touching flagged tiles with a similar block period into regions."""
    n = len(flagged)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        for j in range(i + 1, n):
            a, b = flagged[i], flagged[j]
            touch = abs(a["x"] - b["x"]) <= tile and abs(a["y"] - b["y"]) <= tile
            same = abs(a["period_px"] - b["period_px"]) / a["period_px"] <= tol
            if touch and same:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(flagged[i])
    out = []
    for g in groups.values():
        x0 = min(t["x"] for t in g); y0 = min(t["y"] for t in g)
        x1 = max(t["x"] + t["w"] for t in g); y1 = max(t["y"] + t["h"] for t in g)
        ppi = float(np.median([t["eff_ppi"] for t in g]))
        out.append(dict(x=x0, y=y0, w=x1 - x0, h=y1 - y0, tiles=len(g),
                        eff_ppi=round(ppi, 1),
                        level="FAIL" if any(t["level"] == "FAIL" for t in g) else "WARN"))
    return sorted(out, key=lambda r: (r["y"], r["x"]))


if __name__ == "__main__":
    import sys, json
    r = scan(sys.argv[1], float(sys.argv[2]))
    print(json.dumps({k: v for k, v in r.items() if k != "flagged"}))
    for g in r["regions"]:
        print(g)
