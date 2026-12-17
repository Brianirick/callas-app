"""Tests for color_check.py - builds tiny PDFs on the fly (no fixtures)."""
import fitz
import pytest

pikepdf = pytest.importorskip("pikepdf", reason="pikepdf is only used to build test PDFs")
from pikepdf import Array, Dictionary, Name  # noqa: E402

import color_check as cc


def _sep(pdf, name, cmyk):
    fn = Dictionary(FunctionType=2, Domain=[0, 1], C0=[0, 0, 0, 0], C1=cmyk, N=1)
    return Array([Name.Separation, Name("/" + name), Name.DeviceCMYK, fn])


def _pdf(tmp_path, content: bytes, spots=None, ocg=False):
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(300, 200))
    page = pdf.pages[0]
    res = Dictionary()
    if spots:
        res.ColorSpace = Dictionary({"/S%d" % i: _sep(pdf, n, [0, 0.9, 0.7, 0]) for i, n in enumerate(spots)})
    page.Resources = res
    page.Contents = pdf.make_stream(content)
    p = tmp_path / "t.pdf"
    pdf.save(p)
    return str(p)


def test_cmyk_file_is_clean(tmp_path):
    a = cc.analyze(_pdf(tmp_path, b"0.2 0.8 0.9 0 k 10 10 100 100 re f"))
    assert a["rgb_level"] == "none" and a["spots"] == []


def test_rgb_vector_detected(tmp_path):
    a = cc.analyze(_pdf(tmp_path, b"0 1 0 rg 10 10 100 100 re f"))
    assert a["rgb_level"] == "rgb" and a["pages_with_rgb"] == [1]


def test_rgb_black_only_is_neutral(tmp_path):
    a = cc.analyze(_pdf(tmp_path, b"0 0 0 rg 10 10 100 100 re f"))
    assert a["rgb_level"] == "neutral_only"
    assert cc.customer_message(a) is None


def test_q_restores_color_space(tmp_path):
    # RGB only inside q..Q; afterwards fill is CMYK again
    a = cc.analyze(_pdf(tmp_path, b"q 1 0 0 rg 0 0 5 5 re f Q 0 0 0 1 k 10 10 5 5 re f"))
    assert a["rgb_vector_ops"] == 1


@pytest.mark.parametrize("name,status", [
    ("PANTONE 185 C", "ok"), ("PANTONE Process Blue C", "ok"), ("PANTONE 185 U", "warn"),
    ("PANTONE 185 M", "warn"), ("PANTONE 871 C", "warn"), ("PANTONE 805 C", "warn"),
    ("PANTONE 17-1463 TCX", "warn"), ("PANTONE 185", "warn"),
    ("Cut Contour", "info"), ("Blue Template Layer", "info"), ("Brand Red", "info"),
])
def test_pantone_rules(name, status):
    assert cc.classify_spot(name)["status"] == status


def test_spots_listed_with_issues(tmp_path):
    a = cc.analyze(_pdf(tmp_path, b"/S0 cs 1 scn 0 0 5 5 re f /S1 cs 1 scn 9 9 5 5 re f",
                        spots=["PANTONE 185 C", "PANTONE 185 U"]))
    assert {s["name"]: s["status"] for s in a["spots"]} == {"PANTONE 185 C": "ok", "PANTONE 185 U": "warn"}
    assert [s["name"] for s in a["pantone_issues"]] == ["PANTONE 185 U"]


def test_native_convert_vectors_and_black(tmp_path):
    src = _pdf(tmp_path, b"0 1 0 rg 10 10 100 100 re f 0 0 0 rg 20 20 5 5 re f")
    out = str(tmp_path / "o.pdf")
    info = cc.convert_native(src, out)
    assert info["ops"] == 2
    assert cc.analyze(out)["rgb_level"] == "none"
    with pikepdf.open(out) as pdf:
        data = pikepdf.unparse_content_stream(pikepdf.parse_content_stream(pdf.pages[0]))
    assert b"0 0 0 1 k" in data        # RGB black became pure K


def test_native_convert_keeps_layers_and_spots(tmp_path):
    doc = fitz.open()
    pg = doc.new_page(width=300, height=200)
    oc = doc.add_ocg("Cut", on=True)
    pg.draw_rect(fitz.Rect(10, 10, 100, 100), color=None, fill=(0, 0, 1), oc=oc)
    p = tmp_path / "l.pdf"
    doc.save(p)
    out = str(tmp_path / "lo.pdf")
    cc.convert_native(str(p), out)
    assert len(fitz.open(out).get_ocgs()) == 1
    assert cc.analyze(out)["rgb_level"] == "none"


def test_native_convert_image_and_gradient(tmp_path):
    from PIL import Image
    import io
    b = io.BytesIO()
    Image.new("RGB", (40, 20), (0, 200, 40)).save(b, "PNG")
    doc = fitz.open()
    pg = doc.new_page(width=300, height=200)
    pg.insert_image(fitz.Rect(10, 10, 110, 60), stream=b.getvalue())
    p = tmp_path / "i.pdf"
    doc.save(p)
    out = str(tmp_path / "io.pdf")
    info = cc.convert_native(str(p), out)
    assert info["images"] == 1
    assert [x[5] for x in fitz.open(out)[0].get_images(full=True)] == ["DeviceCMYK"]


def test_gradient_converted(tmp_path):
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(300, 200))
    fn = pdf.make_indirect(Dictionary(FunctionType=2, Domain=[0, 1], C0=[1, 0, 0], C1=[0, 0, 1], N=1))
    sh = pdf.make_indirect(Dictionary(ShadingType=2, ColorSpace=Name.DeviceRGB, Coords=[0, 0, 300, 0],
                                      Function=fn, Extend=[True, True]))
    pg = pdf.pages[0]
    pg.Resources = Dictionary(Shading=Dictionary(Sh1=sh))
    pg.Contents = pdf.make_stream(b"/Sh1 sh")
    src = str(tmp_path / "g.pdf")
    pdf.save(src)
    assert cc.analyze(src)["rgb_shadings"] == 1
    out = str(tmp_path / "go.pdf")
    assert cc.convert_native(src, out)["shadings"] == 1
    assert cc.analyze(out)["rgb_level"] == "none"


def test_preview_shifts_saturated_green(tmp_path):
    p = cc.preview(_pdf(tmp_path, b"0 1 0 rg 0 0 300 200 re f"), max_px=200)
    assert p["pct_strong"] > 90          # pure RGB green is far outside GRACoL
    q = cc.preview(_pdf(tmp_path, b"0.5 0.5 0.5 rg 0 0 300 200 re f"), max_px=200)
    assert q["pct_strong"] == 0


def test_preview_rgb_scope_ignores_cmyk_areas(tmp_path):
    # left half RGB green, right half CMYK: only the RGB half is simulated / counted
    p = cc.preview(_pdf(tmp_path, b"0 1 0 rg 0 0 150 200 re f 0 1 0 0 k 150 0 150 200 re f"), max_px=300)
    assert 40 <= p["pct_rgb_area"] <= 60
    assert p["pct_strong"] > 90


def _lab_sep(pdf, name, lab):
    fn = Dictionary(FunctionType=2, Domain=[0, 1], C0=[100, 0, 0], C1=lab, N=1)
    return Array([Name.Separation, Name("/" + name), Array([Name.Lab, Dictionary(WhitePoint=[0.9642, 1, 0.8249], Range=[-128, 127, -128, 127])]), fn])


def test_spot_gamut(tmp_path):
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(300, 200))
    pg = pdf.pages[0]
    pg.Resources = Dictionary(ColorSpace=Dictionary({
        "/A": _lab_sep(pdf, "PANTONE 2428 C", [65.5, 29.1, 61.0]),
        "/B": _lab_sep(pdf, "PANTONE Reflex Blue C", [14.9, 31.9, -67.1])}))
    pg.Contents = pdf.make_stream(b"/A cs 1 scn 0 0 5 5 re f /B cs 1 scn 9 9 5 5 re f")
    p = tmp_path / "g.pdf"
    pdf.save(p)
    a = cc.analyze(str(p))
    by = {s["name"]: s for s in a["spots"]}
    if cc.find_icc()[1]:
        pytest.skip("needs the real GRACoL profile")
    assert by["PANTONE 2428 C"]["gamut"] == "close" and by["PANTONE 2428 C"]["status"] == "ok"
    assert by["PANTONE Reflex Blue C"]["gamut"] == "out" and by["PANTONE Reflex Blue C"]["status"] == "warn"
    assert "duller" in cc.customer_message(a)["parts"][-1][1]


def test_preview_page_scope_shifts_spots(tmp_path):
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(300, 200))
    pg = pdf.pages[0]
    pg.Resources = Dictionary(ColorSpace=Dictionary({"/B": _lab_sep(pdf, "PANTONE Reflex Blue C", [14.9, 31.9, -67.1])}))
    pg.Contents = pdf.make_stream(b"/B cs 1 scn 0 0 300 200 re f")
    p = str(tmp_path / "s.pdf")
    pdf.save(p)
    assert cc.preview(p, max_px=200, scope="rgb")["pct_strong"] == 0
    assert cc.preview(p, max_px=200, scope="page")["pct_noticeable"] > 90


def test_stretch_material_is_duller_than_paper(tmp_path):
    src = _pdf(tmp_path, b"0 0 1 0 k 0 0 300 200 re f")
    a = cc.preview(src, max_px=100, scope="page", material="paper")
    b = cc.preview(src, max_px=100, scope="page", material="stretch")
    assert b["approx"] and not a["approx"]
    assert b["mean_de"] > a["mean_de"]


def test_install_profile_from_pmm(tmp_path, monkeypatch):
    import io, zipfile
    icc = open(cc.find_icc()[0], "rb").read()
    if not cc._icc_ok(icc):
        pytest.skip("needs the real GRACoL profile")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Visual Match > X.icc", icc)
        z.writestr("VISU CMYK - test.icc", icc)
        z.writestr("PrinterCalibration.xml", "<PrinterCalibration><Media>** Fabric **</Media><Mode>m</Mode>"
                   "<Times><Modification>2026-10-09T00:00:00</Modification></Times></PrinterCalibration>")
    monkeypatch.setattr(cc, "HERE", tmp_path)
    m = cc.install_material_profile(buf.getvalue(), "x.pmm")
    assert m["media"] == "Fabric" and m["source_entry"].startswith("VISU")
    assert cc.find_material_icc("stretch")
    cc.install_material_profile(buf.getvalue(), "y.pmm")          # second install archives the first
    assert len(list((tmp_path / "color" / "archive").glob("*.icc"))) == 1
    with pytest.raises(ValueError):
        cc.install_material_profile(b"junk" * 100, "bad")
