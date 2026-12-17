"""Tests for fit_check.py - synthetic overlay + customer files (no fixtures)."""
import io

import fitz
import numpy as np
import pytest
from PIL import Image

import fit_check as fc

W_IN, H_IN, SAFE_IN = 40.0, 50.0, 3.0


@pytest.fixture()
def overlay(tmp_path):
    d = fitz.open()
    pg = d.new_page(width=W_IN * 72, height=H_IN * 72)
    pg.draw_rect(pg.rect, fill=(0.07, 0.75, 0.95), color=None)                          # blue = risky zone
    m = SAFE_IN * 72
    pg.draw_rect(fitz.Rect(m, m, W_IN * 72 - m, H_IN * 72 - m), fill=(0.98, 0.93, 0.12), color=None, radius=0.05)
    p = tmp_path / "ov.pdf"
    d.save(p)
    return str(p)


def _customer(tmp_path, k=0.93, logo_top_in=6.0, extra=None, name="c.pdf", layer=None):
    w, h = W_IN * 72 * k, H_IN * 72 * k
    d = fitz.open()
    pg = d.new_page(width=w, height=h)
    b = io.BytesIO()
    Image.fromarray((np.random.rand(40, 40, 3) * 255).astype("uint8")).save(b, "PNG")
    pg.insert_image(fitz.Rect(0, 0, w, h), stream=b.getvalue())                         # background image
    pg.draw_rect(fitz.Rect(w * 0.35, logo_top_in * 72, w * 0.65, logo_top_in * 72 + 200), fill=(0.1, 0.2, 0.8))
    if extra:
        pg.draw_rect(fitz.Rect(*extra), fill=(1, 0, 0))
    p = tmp_path / name
    d.save(p)
    return str(p)


def test_safe_area_found(overlay):
    s = fc.find_safe_area(overlay)
    x0, y0, x1, y1 = s["rect"]
    assert abs(x0 / 72 - SAFE_IN) < 0.2 and abs((x1 - x0) / 72 - (W_IN - 2 * SAFE_IN)) < 0.3


def test_scaled_when_safe(tmp_path, overlay):
    src = _customer(tmp_path)
    out = str(tmp_path / "o.pdf")
    r = fc.fit_to_template(src, out, overlay, W_IN, H_IN)
    assert r["status"] == "scaled" and 7 < r["scale_pct"] < 8
    pg = fitz.open(out)[0]
    assert abs(pg.rect.width / 72 - W_IN) < 0.01 and abs(pg.rect.height / 72 - H_IN) < 0.01


def test_blocked_when_important_element_would_leave_safe_area(tmp_path, overlay):
    src = _customer(tmp_path, extra=(20, 800, 120, 900))          # small red block near the left edge
    r = fc.fit_to_template(src, str(tmp_path / "o.pdf"), overlay, W_IN, H_IN)
    assert r["status"] == "flag" and r["blocking_count"] >= 1 and r["max_safe_pct"] < r["scale_pct"]
    assert not (tmp_path / "o.pdf").exists()


def test_background_may_run_past_safe_area(tmp_path, overlay):
    # only the full-page background image reaches the margins -> still scales
    r = fc.fit_to_template(_customer(tmp_path), str(tmp_path / "o.pdf"), overlay, W_IN, H_IN)
    assert r["status"] == "scaled" and r["background_objects"] >= 1


def test_over_limit_is_flagged(tmp_path, overlay):
    r = fc.fit_to_template(_customer(tmp_path, k=0.85), str(tmp_path / "o.pdf"), overlay, W_IN, H_IN)
    assert r["status"] == "flag" and "limit" in r["reason"]


def test_right_size_untouched(tmp_path, overlay):
    r = fc.fit_to_template(_customer(tmp_path, k=1.0), str(tmp_path / "o.pdf"), overlay, W_IN, H_IN)
    assert r["status"] == "ok"


def test_larger_file_not_scaled(tmp_path, overlay):
    r = fc.fit_to_template(_customer(tmp_path, k=1.2), str(tmp_path / "o.pdf"), overlay, W_IN, H_IN)
    assert r["status"] == "flag" and "larger" in r["reason"]


def test_layers_and_template_layer(tmp_path, overlay):
    w, h = W_IN * 72 * 0.95, H_IN * 72 * 0.95
    d = fitz.open()
    pg = d.new_page(width=w, height=h)
    art = d.add_ocg("YOUR ARTWORK", on=True)
    tpl = d.add_ocg("TEMPLATE", on=True)
    pg.draw_rect(fitz.Rect(w * 0.4, 600, w * 0.6, 800), fill=(0, 0.5, 0), oc=art)
    pg.draw_rect(fitz.Rect(5, 5, 60, 60), fill=(1, 1, 0), oc=tpl)            # template mark at the edge: ignored
    src = tmp_path / "L.pdf"
    d.save(src)
    out = str(tmp_path / "Lo.pdf")
    r = fc.fit_to_template(str(src), out, overlay, W_IN, H_IN)
    assert r["status"] == "scaled"
    assert sorted(o["name"] for o in fitz.open(out).get_ocgs().values()) == ["TEMPLATE", "YOUR ARTWORK"]


def test_no_yellow_in_overlay(tmp_path):
    d = fitz.open()
    d.new_page(width=300, height=300).draw_rect(fitz.Rect(0, 0, 300, 300), fill=(0, 0, 1))
    p = tmp_path / "n.pdf"
    d.save(p)
    assert fc.find_safe_area(str(p)) is None
