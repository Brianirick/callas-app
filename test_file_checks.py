"""Check Everything on small files made here."""
import fitz
import file_checks as fk


def _pdf(path, size=(720, 360), font=None):
    d = fitz.open()
    p = d.new_page(width=size[0], height=size[1])
    p.draw_rect(fitz.Rect(50, 50, 300, 200), fill=(0, 0.4, 1, 0), color=None)
    if font:
        p.insert_text((60, 300), "Text", fontname=font)
    d.save(path)


def _run(path, tmp, prof=None):
    return {r["key"]: r for r in fk.run_all(str(path), str(tmp), prof)}


def test_clean_file(tmp_path):
    _pdf(tmp_path / "a.pdf")
    r = _run(tmp_path / "a.pdf", tmp_path, {"check_size": {"width_inch": 10, "height_inch": 5}})
    assert {k: v["status"] for k, v in r.items()} == {"preflight": "ok", "color": "ok", "fit": "ok", "pixelation": "ok"}
    assert fk.verdict(r.values()) == "ok"


def test_missing_font_and_no_template(tmp_path):
    _pdf(tmp_path / "a.pdf", font="helv")
    r = _run(tmp_path / "a.pdf", tmp_path)
    assert r["preflight"]["status"] == "look" and r["fit"]["status"] == "skip"
    assert fk.verdict(r.values()) == "look"


def test_no_template_is_not_a_full_pass(tmp_path):
    _pdf(tmp_path / "a.pdf")
    assert fk.verdict(_run(tmp_path / "a.pdf", tmp_path).values()) == "partial"


def test_one_failing_check_keeps_the_others(tmp_path, monkeypatch):
    _pdf(tmp_path / "a.pdf")
    monkeypatch.setattr(fk, "_color", lambda p: 1 / 0)
    r = _run(tmp_path / "a.pdf", tmp_path)
    assert r["color"]["status"] == "error" and r["pixelation"]["status"] == "ok"
    assert fk.verdict(r.values()) == "look"
