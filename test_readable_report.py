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
