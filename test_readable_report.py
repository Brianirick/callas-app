"""The plain-English full reports."""
import readable_report as rr

BASE = dict(mode="flattened-pdf", canvas_ppi=72.0, thresholds=dict(warn_ppi=50.0, fail_ppi=35.0),
            softness=dict(share_soft=0.084, soft=False), signals=dict(soft_art=False, block_areas=1))


def _text(r):
    return rr.to_html(r)


def test_pixelation_review():
    f = [dict(x_in=0, y_in=14.22, w_in=85.33, h_in=71.11, eff_ppi=27.2, level="REVIEW", source="block-scan")]
    t = _text(rr.pixelation(dict(BASE, result="REVIEW", findings=f)))
    for w in ("1 area may be blocky", "72 ppi", "about 27.2 ppi", "0&quot; from left, 14.2&quot; from top", "Warn below 50 ppi"):
        assert w in t, w


def test_pixelation_clean_layered_and_soft():
    t = _text(rr.pixelation(dict(BASE, result="OK", findings=[], mode="layered-pdf", canvas_ppi=None, softness=None, signals=None)))
    assert "Nothing low-res" in t and "Areas found" not in t
    f = [dict(x_in=1, y_in=1, w_in=2, h_in=2, edge_width_in=0.111, level="REVIEW", source="softness")]
    assert "Looks blurry" in _text(rr.pixelation(dict(BASE, result="REVIEW", findings=f)))
    f = [dict(x_in=1, y_in=1, w_in=2, h_in=2, eff_ppi=20, level="FAIL", source="placed-image")]
    assert "Too low-res" in _text(rr.pixelation(dict(BASE, result="FAIL", findings=f)))


def test_color_escapes_names():
    i = dict(rgb_level="rgb", pantone_issues=[{}], pages=1, pages_with_rgb=[1], rgb_images=2, rgb_nonneutral_ops=0, rgb_shadings=0,
             spots=[dict(name="Cyan", status="info", reason="x"), dict(name="<b>P 1 U</b>", status="warn", reason="Uncoated")])
    t = _text(rr.color(i))
    assert "&lt;b&gt;P 1 U" in t and "<b>P" not in t and "Cyan" not in t and "1 Pantone color needs a look" in t


def test_fit():
    t = _text(rr.fit(dict(status="flag", reason="Too big", src_in=[143.75, 90], target_in=[115, 82.5],
                          blocking=[dict(kind="text", layer=None, at_in=[1, 2, 3, 4])], blocking_count=1)))
    assert "143.75&quot; x 90&quot;" in t and "1 object" in t and "Text" in t
    assert "No safe area" in _text(rr.fit(dict(status="flag", reason="No safe area")))


def test_round_numbers_keep_their_zeros():
    assert [rr._n(v, d) for v, d in ((40, 0), (0, 0), (100, 0), (150.0, 1), (0, 1), (27.25, 1), (90, 2))] == ["40", "0", "100", "150", "0", "27.2", "90"]
    for share, want in ((0.4, "(40%"), (0.0, "(under 1%"), (0.084, "(8%")):
        t = _text(rr.pixelation(dict(BASE, result="OK", findings=[], softness=dict(share_soft=share, soft=False))))
        assert want in t, want


ROWS = [{"Original": "100% PANTONE 130 C", "Production": "100% PANTONE 130 C + 100% PANTONE 293 C"},
        {"Original": "100% Black", "Production": "60% Cyan + 50% Magenta + 50% Yellow + 100% Black"},
        {"Original": "100% PANTONE 293 C", "Production": "no ink"}]
COPY = [dict(type="copied", source="PANTONE 130 C", over="PANTONE 293 C", sure=True)]


def _why(r, swaps=None):
    return rr.reprint_html(rr.reprint(r, swaps))


def test_reprint_cause_is_only_certain_with_the_matching_profile():
    r = dict(events=COPY, rows=ROWS, fixable=True)
    t = _why(r)
    assert "293 C plate was replaced with a copy of the PANTONE 130 C" in t and "Most likely our rich black fix" in t and "disappears" in t
    t = _why(r, ["Correct: 0/0/0/100 to 60/50/50/100"])
    assert "Most likely" not in t and "The same change is in this file" in t
    assert "no swap that explains it" in _why(r, []) and "Most likely" in _why(r, [])


def test_reprint_without_black_change_or_known_direction():
    t = _why(dict(events=[dict(COPY[0], sure=False)], rows=[], fixable=False))
    assert "became the same plate" in t and "rich black" not in t and "Run the customer" in t
    assert "is empty in our production file" in _why(dict(events=[dict(type="empty", ink="PMS 1")], rows=[], fixable=True))
    assert rr.reprint(dict(events=[], rows=[])) is None


def test_compare_images_finds_which_ink_was_overwritten(tmp_path):
    import numpy as np, pikepdf, zlib, reprint_check as rc
    pdf = pikepdf.new()

    def im(a):
        dn = pikepdf.Array([pikepdf.Name.DeviceN, pikepdf.Array([pikepdf.Name("/Ink A"), pikepdf.Name("/Ink B")]), pikepdf.Name.DeviceCMYK,
                            pikepdf.Dictionary(FunctionType=2, Domain=[0, 1], N=1)])
        return ("Im0", pikepdf.Stream(pdf, zlib.compress(a.tobytes()), Width=a.shape[1], Height=a.shape[0], BitsPerComponent=8,
                                      ColorSpace=dn, Filter=pikepdf.Name.FlateDecode))
    a = np.zeros((8, 8, 2), np.uint8); a[:4, :, 0] = 255; a[4:, :, 1] = 255
    for keep, lost in ((0, 1), (1, 0)):
        b = a.copy(); b[..., lost] = a[..., keep]
        ev = []; rc.compare_images(im(a), im(b), [], [], ev)
        assert ev == [dict(type="copied", source="Ink " + "AB"[keep], over="Ink " + "AB"[lost], sure=True)]
