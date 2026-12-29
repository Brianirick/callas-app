"""Reprint Check: compare a customer's original PDF with our production PDF (page 1), and read .kfpx profiles.

check(original, production) -> dict used by reprint_page.py. Reads only, changes no file.
Needs pikepdf, numpy, Pillow, scipy and poppler's pdftoppm.
"""
import hashlib, os, shutil, subprocess, tempfile, zlib
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pikepdf
from PIL import Image, ImageDraw
from scipy import ndimage

Image.MAX_IMAGE_PIXELS = None
PROCESS = {'Cyan', 'Magenta', 'Yellow', 'Black'}
IGNORE = PROCESS | {'All', 'None'}


def nm(o):
    return str(o).lstrip('/')


def cs_info(cs, depth=0):
    """(family, ink names) of a color space."""
    if cs is None or depth > 4:
        return 'none', []
    if not isinstance(cs, pikepdf.Array):
        n = nm(cs)
        return n, {'DeviceCMYK': ['Cyan', 'Magenta', 'Yellow', 'Black'], 'DeviceGray': ['Gray'],
                   'DeviceRGB': ['Red', 'Green', 'Blue']}.get(n, [])
    fam = nm(cs[0])
    if fam == 'DeviceN':
        return fam, [nm(x) for x in cs[1]]
    if fam == 'Separation':
        return fam, [nm(cs[1])]
    if fam == 'ICCBased':
        n = int(cs[1].get('/N', 0))
        return f'ICCBased({n})', {4: ['Cyan', 'Magenta', 'Yellow', 'Black'], 3: ['Red', 'Green', 'Blue'], 1: ['Gray']}.get(n, [])
    if fam == 'Indexed':
        base, inks = cs_info(cs[1], depth + 1)
        return f'Indexed/{base}', inks
    return fam, []


def alt_of(cs):
    a = cs[2]
    if not isinstance(a, pikepdf.Array):
        return nm(a)
    if nm(a[0]) == 'ICCBased' and '/Alternate' in a[1]:
        x = a[1].Alternate
        return 'ICC, ' + (nm(x[0]) if isinstance(x, pikepdf.Array) else nm(x))
    return nm(a[0])


def walk(res, images, spots, seen):
    """Images and spot inks in a resource dictionary, forms included."""
    if res is None:
        return
    for cs in dict(res.get('/ColorSpace', {})).values():
        note_spots(cs, spots)
    for name, xo in dict(res.get('/XObject', {})).items():
        if xo.objgen != (0, 0) and xo.objgen in seen:
            continue
        seen.add(xo.objgen)
        if xo.get('/Subtype') == '/Image':
            images.append((nm(name), xo))
            note_spots(xo.get('/ColorSpace'), spots)
        elif xo.get('/Subtype') == '/Form':
            walk(xo.get('/Resources'), images, spots, seen)


def note_spots(cs, spots):
    if not isinstance(cs, pikepdf.Array):
        return
    fam = nm(cs[0])
    if fam == 'Separation' and nm(cs[1]) not in IGNORE:
        spots[nm(cs[1])] = alt_of(cs)
    elif fam == 'DeviceN':
        for x in cs[1]:
            if nm(x) not in IGNORE:
                spots.setdefault(nm(x), 'DeviceN')
        if len(cs) > 4 and '/Colorants' in cs[4]:
            for v in dict(cs[4].Colorants).values():
                note_spots(v, spots)
    elif fam == 'Indexed':
        note_spots(cs[1], spots)


def describe(path):
    p = pikepdf.open(path)
    page = p.pages[0]
    images, spots = [], {}
    walk(page.obj.get('/Resources'), images, spots, set())
    unit = float(page.obj.get('/UserUnit', 1))
    def box(k):
        b = page.obj.get(k)
        return None if b is None else tuple(round(float(x) * unit / 72, 3) for x in b)
    d = dict(pdf=p, pages=len(p.pages), media=box('/MediaBox'), trim=box('/TrimBox'), images=images, spots=spots,
             producer=str(p.docinfo.get('/Producer', '')), created=str(p.docinfo.get('/CreationDate', '')),
             modified=str(p.docinfo.get('/ModDate', '')))
    return d


def raw_hash(im):
    return hashlib.sha256(im.read_raw_bytes()).hexdigest()


def sample(im, max_side=3600):
    """A sampled array (rows, cols, channels) read as a stream, or None with a reason."""
    if im.get('/ImageMask', False):
        return None, 'image mask'
    f = im.get('/Filter')
    fs = [nm(x) for x in f] if isinstance(f, pikepdf.Array) else ([nm(f)] if f is not None else [])
    if fs != ['FlateDecode'] or int(im.get('/BitsPerComponent', 8)) != 8:
        return None, f'filter {fs}, {im.get("/BitsPerComponent")} bit'
    dp = im.get('/DecodeParms')
    if isinstance(dp, pikepdf.Array):
        dp = dp[0] if len(dp) else None
    if isinstance(dp, pikepdf.Dictionary) and int(dp.get('/Predictor', 1)) != 1:
        return None, 'predictor-coded'
    fam, inks = cs_info(im.get('/ColorSpace'))
    n = 1 if fam.startswith('Indexed') else len(inks)
    if not n or fam.startswith('Indexed'):
        return None, f'color space {fam}'
    W, H = int(im.Width), int(im.Height)
    rb, step = W * n, max(1, max(W, H) // max_side)
    dec, buf, rows, y = zlib.decompressobj(), bytearray(), [], 0
    raw = im.read_raw_bytes()
    chunk = max(rb * 64, 1 << 20)
    def take():
        nonlocal y, buf
        k = len(buf) // rb
        if k:
            a = np.frombuffer(bytes(buf[:k * rb]), np.uint8).reshape(k, W, n)
            rows.append(a[(-y) % step::step, ::step].copy())
            y += k
            buf = buf[k * rb:]
    for i in range(0, len(raw), 1 << 16):
        x = raw[i:i + (1 << 16)]
        while x:
            buf += dec.decompress(x, chunk)
            x = dec.unconsumed_tail
            if len(buf) >= chunk:
                take()
    buf += dec.flush()
    take()
    return np.vstack(rows), None


def fmt(v, inks):
    parts = [f'{round(int(x) / 2.55)}% {i}' for x, i in zip(v, inks) if x]
    return ' + '.join(parts) or 'no ink'


def compare_images(a, b, out, rows, events=None):
    events = [] if events is None else events
    (na, ia), (nb, ib) = a, b
    (fa, inka), (fb, inkb) = cs_info(ia.get('/ColorSpace')), cs_info(ib.get('/ColorSpace'))
    out.append(f'IMAGE {na}: {int(ia.Width)}x{int(ia.Height)} {fa} [{", ".join(inka)}]')
    if raw_hash(ia) == raw_hash(ib) and fa == fb and inka == inkb:
        out.append('  OK    image data is identical, byte for byte')
        return
    if (int(ia.Width), int(ia.Height)) != (int(ib.Width), int(ib.Height)):
        out.append(f'  NOTE  pixel size changed to {int(ib.Width)}x{int(ib.Height)}: ink values not compared, use the picture')
        return
    if inka != inkb:
        out.append(f'  NOTE  inks changed to {fb} [{", ".join(inkb)}]: check this was a planned conversion')
    A, why = sample(ia)
    B, why2 = sample(ib)
    if A is None or B is None:
        out.append(f'  NOTE  ink values not read ({why or why2}): use the picture and Acrobat Output Preview')
        return
    if inka == inkb and np.array_equal(A, B):
        out.append('  OK    ink values are the same (sampled)')
        return
    # a production channel that is now a copy of another, though the originals differed
    for i in range(len(inkb)):
        for j in range(i + 1, len(inkb)):
            if B[..., i].any() and np.array_equal(B[..., i], B[..., j]):
                same_before = (inkb[i] in inka and inkb[j] in inka and
                               np.array_equal(A[..., inka.index(inkb[i])], A[..., inka.index(inkb[j])]))
                if not same_before:
                    out.append(f'  FAULT {inkb[i]} and {inkb[j]} hold the same data in production, but not in the original: one was copied over the other')
                    # the ink that still matches the original is the source; the other one was overwritten
                    kept = [inkb[c] in inka and np.array_equal(B[..., c], A[..., inka.index(inkb[c])]) for c in (i, j)]
                    src, dst = (j, i) if kept == [False, True] else (i, j)
                    events.append(dict(type='copied', source=inkb[src], over=inkb[dst], sure=kept.count(True) == 1))
    for k, ink in enumerate(inka):
        if A[..., k].any() and ink in inkb and not B[..., inkb.index(ink)].any():
            out.append(f'  FAULT {ink} is used in the original and empty in production')
            events.append(dict(type='empty', ink=ink))
    if inka == inkb:
        ch = [i for k, i in enumerate(inka) if (A[..., k] != B[..., k]).any()]
        out.append(f'  CHANGE inks with changed values: {", ".join(ch)}')
    m = (A != B).any(-1) if inka == inkb else np.ones(A.shape[:2], bool)
    if inka != inkb:  # converted: report where each original spot ink went
        m &= A[..., [k for k, i in enumerate(inka) if i not in IGNORE]].any(-1) if set(inka) - IGNORE else m
    if m.any():
        pairs = np.concatenate([A[m], B[m]], 1)
        if len(pairs) > 2_000_000:
            pairs = pairs[:: len(pairs) // 2_000_000 + 1]
        u, c = np.unique(pairs, axis=0, return_counts=True)
        n = A.shape[2]
        for t in np.argsort(-c)[:8]:
            share = 100 * c[t] / c.sum()
            if share >= 1:
                rows.append({'Original': fmt(u[t][:n], inka), 'Production': fmt(u[t][n:], inkb), 'Share of change': f'{share:.0f}%'})


def _poppler():
    exe = shutil.which('pdftoppm')
    if exe:
        return exe
    try:                                   # Windows: the Poppler folder set in PreFlow's sidebar
        import ws_pdf_tools as ws
        p = os.path.join(ws.POPPLER_BIN or '', 'pdftoppm.exe')
        if os.path.exists(p):
            return p
    except Exception:
        pass
    raise RuntimeError('Poppler (pdftoppm) was not found.')


def render(path, width=2400):
    with tempfile.TemporaryDirectory() as d:
        subprocess.run([_poppler(), '-f', '1', '-l', '1', '-singlefile', '-scale-to-x', str(width), '-scale-to-y', '-1',
                        '-png', path, os.path.join(d, 'p')], check=True, stderr=subprocess.DEVNULL)
        return Image.open(os.path.join(d, 'p.png')).convert('RGB').copy()


def changed_areas(a, b):
    """Boxes (x0, y0, x1, y1) that visibly differ; thin cut lines and edge noise are dropped."""
    k = a.width / 1500
    size = (1500, max(1, round(a.height / k)))
    diff = np.abs(np.asarray(a.resize(size), int) - np.asarray(b.resize(size), int)).max(-1)
    solid = ndimage.binary_opening(diff > 30, iterations=1)
    lab, _ = ndimage.label(ndimage.binary_dilation(solid, iterations=8))
    boxes = [(xs.start, ys.start, xs.stop, ys.stop) for ys, xs in ndimage.find_objects(lab)]
    boxes.sort(key=lambda q: -(q[2] - q[0]) * (q[3] - q[1]))
    return [tuple(int(v * k) for v in q) for q in boxes]


def outline(im, boxes, color=(57, 255, 20)):
    m = im.copy()
    d = ImageDraw.Draw(m)
    w = max(4, im.width // 300)
    for x0, y0, x1, y1 in boxes:
        d.rectangle([x0 - w, y0 - w, x1 + w, y1 + w], outline=color, width=w)
    return m


def crop(im, box, pad=0.12):
    x0, y0, x1, y1 = box
    p = int(max(x1 - x0, y1 - y0) * pad)
    c = im.crop((max(0, x0 - p), max(0, y0 - p), min(im.width, x1 + p), min(im.height, y1 + p)))
    k = 1000 / c.width                     # small areas are enlarged so the close-up fills its column
    return c.resize((1000, max(1, round(c.height * k))), Image.LANCZOS) if k > 1 else c


def check(original, production):
    A, B = describe(original), describe(production)
    faults, notes, rows, log, events = [], [], [], [], []
    broken, fixable = 0, True
    if A['media'] != B['media']:
        notes.append(f'Page size changed: {A["media"][2:]} in to {B["media"][2:]} in.')
    gone, new = sorted(set(A['spots']) - set(B['spots'])), sorted(set(B['spots']) - set(A['spots']))
    if gone:
        notes.append(f'Spot colors no longer in production: {", ".join(gone)}.')
    if new:
        notes.append(f'Added in production: {", ".join(new)}. A cut path here is normal.')
    risks = []
    for n, im in A['images']:
        fam, inks = cs_info(im.get('/ColorSpace'))
        sp = [i for i in inks if i not in IGNORE and i not in ('Red', 'Green', 'Blue', 'Gray')]
        if sp:
            risks.append(f'Pantone or spot colors inside a flattened image: {", ".join(sp)}.')
        if 'RGB' in fam or fam == 'ICCBased(3)' or 'Lab' in fam:
            risks.append(f'Image {n} is {"Lab" if "Lab" in fam else "RGB"}, not CMYK.')
    left = list(B['images'])
    for im in A['images']:
        size = (int(im[1].Width), int(im[1].Height))
        hit = next((x for x in left if (int(x[1].Width), int(x[1].Height)) == size), left[0] if left else None)
        if hit is None:
            notes.append(f'Image {im[0]} has no match in production.')
            continue
        left.remove(hit)
        n0 = len(log)
        compare_images(im, hit, log, rows, events)
        if any('FAULT' in x for x in log[n0:]):
            broken += 1
            same = (int(hit[1].Width), int(hit[1].Height)) == size
            fixable = fixable and same
    for x in log:
        if x.strip().startswith('FAULT'):
            t = x.strip()[5:].strip()
            faults.append(t[0].upper() + t[1:] + '.')
        elif x.strip().startswith('NOTE'):
            t = x.strip()[4:].strip()
            notes.append(t[0].upper() + t[1:] + '.')
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(render, (original, production))
    aligned = abs(a.height - b.height) <= 0.01 * a.height
    b = b.resize(a.size)
    boxes = changed_areas(a, b) if aligned else []
    if not aligned:
        notes.append('The page shapes differ, so changed areas could not be outlined.')
    if A['pages'] > 1 or B['pages'] > 1:
        notes.append('Only page 1 was compared.')
    status = 'fault' if faults else 'review' if (boxes or not aligned) else 'match'
    return dict(status=status, fixable=bool(broken) and fixable and aligned, faults=faults, notes=notes, risks=risks, rows=rows, boxes=boxes, log=log, events=events,
                original_img=a, production_img=b,
                spots=(sorted(A['spots']), sorted(B['spots'])), size=(A['media'], B['media']))


def make_fixed(original, production, out):
    """Write `out`: the production PDF with the customer's own image data put back in the damaged images.

    Everything else in the production file (cut path, page size) stays. The result is checked against the
    original before it is offered; returns (ok, message).
    """
    A, B = describe(original), describe(production)
    left, done = list(B['images']), 0
    for im in A['images']:
        size = (int(im[1].Width), int(im[1].Height))
        hit = next((x for x in left if (int(x[1].Width), int(x[1].Height)) == size), None)
        if hit is None:
            continue
        left.remove(hit)
        log = []
        compare_images(im, hit, log, [])
        if not any('FAULT' in x for x in log):
            continue
        src, dst = B['pdf'].copy_foreign(im[1]), hit[1]
        dst.write(src.read_raw_bytes(), filter=src.get('/Filter'), decode_parms=src.get('/DecodeParms'))
        for k in ('/ColorSpace', '/BitsPerComponent', '/Decode', '/Intent', '/SMask', '/Mask'):
            if k in src:
                dst[k] = src[k]
            elif k in dst:
                del dst[k]
        done += 1
    if not done:
        return False, 'There was no damaged image to replace.'
    B['pdf'].save(out)
    r = check(original, out)
    lost = set(B['spots']) - set(r['spots'][1])
    if r['faults'] or r['boxes'] or lost or r['size'][1] != B['media']:
        os.remove(out)
        return False, 'The repaired file did not pass its own check, so it is not offered. Run the original through the process again.'
    return True, 'The repaired file was compared with the original again and the artwork matches.'


def read_profile(data):
    """(profile name, color swaps that also run on images) from the bytes of a Callas .kfpx."""
    root = ET.fromstring(data)
    t = lambda e, k: (e.findtext(k) or '').strip()
    name = next((t(p, 'name') for p in root.iter('profile') if p.find('name') is not None), 'profile')
    flags = []
    for fx in root.iter('fixup'):
        if fx.find('name') is None:
            continue
        for c in fx.iter('fcfg'):
            v = [(x.text or '').strip() for x in c.iter('fparam')]
            if t(c, 'ffeat') == 'MapColors' and len(v) > 14 and v[14] != 'VectorAndText':
                flags.append(f'{t(fx, "name")}: {"/".join(v[1:5])} to {"/".join(v[8:12])}')
            elif t(c, 'ffeat') == 'MapSpotColors' and len(v) > 9 and v[9] != 'VectorAndText':
                flags.append(f'{t(fx, "name")}: spot colors matching {v[0]}')
    return name, flags
