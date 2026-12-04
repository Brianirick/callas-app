"""Tests for callas_api.py.  Run:  python -m pytest tests -q"""

import json, os, sys
from pathlib import Path

import fitz
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
KEY = "test-key"


def make_pdf(path, w_in=10, h_in=8, pages=1, color=(1, 0, 0)):
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=w_in * 72, height=h_in * 72)
        page.draw_rect(page.rect, color=color, fill=color)
        page.insert_text((20, 40), f"page {i + 1}")
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture
def client(tmp_path, monkeypatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "banner-10x8.json").write_text(json.dumps({
        "type": "recipe", "name": "banner-10x8", "preflight": "60-50-50-100",
        "check_size": {"width_inch": 10, "height_inch": 8},
    }))
    (profiles / "no-finish.json").write_text(json.dumps({"type": "recipe", "name": "no-finish"}))
    monkeypatch.setenv("CALLAS_API_KEY", KEY)
    monkeypatch.setenv("CALLAS_PROFILES_DIR", str(profiles))
    import importlib, callas_api
    importlib.reload(callas_api)
    from fastapi.testclient import TestClient
    return TestClient(callas_api.app)


def post(client, url, files, data=None, key=KEY):
    opened = {k: (Path(v).name, open(v, "rb"), "application/pdf") for k, v in files.items()}
    try:
        return client.post(url, files=opened, data=data or {}, headers={"X-Api-Key": key})
    finally:
        for _, fh, _ in opened.values():
            fh.close()


def report(resp):
    return json.loads(resp.headers["X-Preflight-Report"])


def test_unicode_logging_survives_cp1252_stdout():
    import subprocess
    env = dict(os.environ, PYTHONIOENCODING="cp1252")
    r = subprocess.run([sys.executable, "-c", "import callas_api; print('→')"],
                       cwd=Path(__file__).parent.parent, env=env, capture_output=True)
    assert r.returncode == 0, r.stderr.decode(errors="replace")


def test_health(client):
    assert client.get("/health").json() == {"ok": True}


def test_rejects_bad_api_key(client, tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf")
    assert post(client, "/preflight", {"file": pdf}, {"product": "banner-10x8"}, key="wrong").status_code == 401


def test_preflight_passes_correct_size(client, tmp_path):
    resp = post(client, "/preflight", {"file": make_pdf(tmp_path / "a.pdf")}, {"product": "banner-10x8"})
    assert resp.status_code == 200
    r = report(resp)
    assert r["doc_errors"] == 0 and r["pdf_encrypted"] is False and r["doc_size"] > 0
    assert fitz.open(stream=resp.content, filetype="pdf").page_count == 1


def test_preflight_fails_wrong_size(client, tmp_path):
    resp = post(client, "/preflight", {"file": make_pdf(tmp_path / "a.pdf", 12, 8)}, {"product": "banner-10x8"})
    r = report(resp)
    assert r["doc_errors"] == 1 and "width mismatch" in r["doc_errors_list"][0]


def test_preflight_variable_size_overrides_recipe(client, tmp_path):
    resp = post(client, "/preflight", {"file": make_pdf(tmp_path / "a.pdf", 12, 6)},
                {"product": "banner-10x8", "width_in": "12", "height_in": "6"})
    assert report(resp)["doc_errors"] == 0


def test_preflight_unknown_product_is_error(client, tmp_path):
    r = report(post(client, "/preflight", {"file": make_pdf(tmp_path / "a.pdf")}, {"product": "nope"}))
    assert r["doc_errors"] == 1 and "No callas-app recipe" in r["doc_errors_list"][0]


def test_preflight_encrypted(client, tmp_path):
    src = make_pdf(tmp_path / "plain.pdf")
    enc = tmp_path / "enc.pdf"
    doc = fitz.open(str(src))
    doc.save(str(enc), encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
    doc.close()
    assert report(post(client, "/preflight", {"file": enc}, {"product": "banner-10x8"}))["pdf_encrypted"] is True


def add_spots(path, names):
    """Reference a Separation colour space per name from page 1, as WS templates do."""
    doc = fitz.open(str(path))
    kind, res = doc.xref_get_key(doc[0].xref, "Resources")
    res_xref = int(res.split()[0]) if kind == "xref" else doc[0].xref
    prefix = "" if kind == "xref" else "Resources/"
    for i, name in enumerate(names):
        xref = doc.get_new_xref()
        doc.update_object(xref, f"[/Separation /{name.replace(' ', '#20')} /DeviceCMYK "
                                "<</FunctionType 2 /Domain [0 1] /C0 [0 0 0 0] /C1 [1 0 0 0] /N 1>>]")
        doc.xref_set_key(res_xref, f"{prefix}ColorSpace/CS{i}", f"{xref} 0 R")
    doc.saveIncr()
    doc.close()
    return path


def test_preflight_template_elements_warn(client, tmp_path):
    pdf = add_spots(make_pdf(tmp_path / "t.pdf"), ["Blue Template Layer", "Red Template Layer", "PANTONE 185 C"])
    r = report(post(client, "/preflight", {"file": pdf}, {"product": "no-finish"}))
    assert r["doc_errors"] == 0 and r["doc_warnings"] == 1
    assert "Blue Template Layer, Red Template Layer" in r["doc_warnings_list"][0]
    # KFPX names QuickProof's ProofMessage.GetWarningMessage matches on
    assert r["doc_warning_list"] == [{"name": "Blue Template Color Used"}, {"name": "Red Template Color Used"}]


def test_preflight_clean_file_no_warnings(client, tmp_path):
    pdf = add_spots(make_pdf(tmp_path / "c.pdf"), ["PANTONE 185 C"])
    r = report(post(client, "/preflight", {"file": pdf}, {"product": "no-finish"}))
    assert r["doc_warnings"] == 0 and r["doc_warnings_list"] == [] and r["doc_warning_list"] == []


def test_upload_pdf_renamed_ai_passes_through(client, tmp_path):
    ai = tmp_path / "art.ai"
    make_pdf(tmp_path / "a.pdf").rename(ai)
    resp = post(client, "/preflight", {"file": ai}, {"product": "banner-10x8"})
    assert resp.status_code == 200 and report(resp)["doc_errors"] == 0


def test_upload_unreadable_file_is_422(client, tmp_path):
    txt = tmp_path / "notes.pdf"
    txt.write_text("just some text")
    assert post(client, "/preflight", {"file": txt}, {"product": "banner-10x8"}).status_code == 422


def test_upload_eps_converted(client, tmp_path):
    import ws_pdf_tools
    if not ws_pdf_tools._find_ghostscript():
        pytest.skip("Ghostscript not installed")
    eps = tmp_path / "art.eps"
    eps.write_text("%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 720 576\n"
                   "0 0 1 0 setcmykcolor 0 0 720 576 rectfill showpage\n%%EOF\n")
    resp = post(client, "/preflight", {"file": eps}, {"product": "banner-10x8"})
    assert resp.status_code == 200 and report(resp)["doc_errors"] == 0


def test_split_returns_requested_page(client, tmp_path):
    resp = post(client, "/split", {"file": make_pdf(tmp_path / "m.pdf", pages=3)}, {"page": "2"})
    doc = fitz.open(stream=resp.content, filetype="pdf")
    assert doc.page_count == 1 and "page 2" in doc[0].get_text()


def test_split_out_of_range(client, tmp_path):
    assert post(client, "/split", {"file": make_pdf(tmp_path / "m.pdf", pages=2)}, {"page": "5"}).status_code == 400


@pytest.mark.parametrize("placement", ["Center", "TopCenter"])
def test_overlay(client, tmp_path, placement):
    art = make_pdf(tmp_path / "art.pdf", 10, 8)
    ov = make_pdf(tmp_path / "ov.pdf", 10, 4, color=(0, 0, 1))
    resp = post(client, "/overlay", {"file": art, "overlay": ov}, {"placement": placement})
    assert resp.status_code == 200
    page = fitz.open(stream=resp.content, filetype="pdf")[0]
    pix = page.get_pixmap(dpi=10)
    top, bottom = pix.pixel(pix.width // 2, 2), pix.pixel(pix.width // 2, pix.height - 3)
    blue = lambda px: px[2] > 200 and px[0] < 60
    # Centered 10x4 overlay on 10x8 art leaves red top and bottom bands; TopCenter covers the top
    assert blue(top) == (placement == "TopCenter") and not blue(bottom)


def test_overlay_rejects_bad_placement(client, tmp_path):
    art = make_pdf(tmp_path / "art.pdf")
    assert post(client, "/overlay", {"file": art, "overlay": art}, {"placement": "Left"}).status_code == 400


@pytest.mark.parametrize("kind", ["overlay", "cutpath"])
def test_overlay_cut_to_size_template(client, tmp_path, kind):
    art = make_pdf(tmp_path / "art.pdf", 24, 12, color=(1, 1, 1))
    resp = post(client, "/overlay", {"file": art}, {"width_in": "24", "height_in": "12", "kind": kind})
    assert resp.status_code == 200
    page = fitz.open(stream=resp.content, filetype="pdf")[0]
    assert (round(page.rect.width), round(page.rect.height)) == (24 * 72, 12 * 72)
    pix = page.get_pixmap(dpi=72)
    magenta = lambda px: px[0] > 200 and px[1] < 80 and px[2] > 200
    assert magenta(pix.pixel(pix.width // 2, 0))                          # the cut line on the trim
    assert not magenta(pix.pixel(pix.width // 2, pix.height // 2))
    assert ("Cut to size 24 x 12 in" in page.get_text()) == (kind == "overlay")


def test_overlay_draws_and_names_the_finishing(client, tmp_path):
    art = make_pdf(tmp_path / "art.pdf", 96, 48, color=(1, 1, 1))
    fin = json.dumps({"fin": "pole", "size": "2.5 in", "where": "Top and bottom"})
    page = fitz.open(stream=post(client, "/overlay", {"file": art},
                                 {"width_in": "96", "height_in": "48", "finishing": fin}).content, filetype="pdf")[0]
    assert "Pole pocket 2.5 in, top and bottom" in page.get_text()
    pix = page.get_pixmap(dpi=72)
    green = lambda px: px[1] > px[0] + 40 and px[1] > px[2] + 40
    assert green(pix.pixel(pix.width // 3, int(2.5 * 72)))                 # the top pocket's fold, 2.5 in down


def test_overlay_grommets_on_the_cutpath(client, tmp_path):
    art = make_pdf(tmp_path / "art.pdf", 48, 24, color=(1, 1, 1))
    fin = json.dumps({"fin": "grommet-black", "where": "4 corners"})
    page = fitz.open(stream=post(client, "/overlay", {"file": art},
                                 {"width_in": "48", "height_in": "24", "kind": "cutpath", "finishing": fin}).content, filetype="pdf")[0]
    pix = page.get_pixmap(dpi=72)
    magenta = lambda px: px[0] > 200 and px[1] < 80 and px[2] > 200
    assert magenta(pix.pixel(54 + 18, 54)) and "Black grommets" not in page.get_text()   # a hole's ring, 0.75 in from the corner; no words on a cutpath


def test_read_finishing_holds_to_known_kinds():
    import callas_api as c
    assert c.read_finishing('{"fin":"velcro-hook","where":"Custom","note":"  left  edge "}') == {"fin": "velcro-hook", "where": "Custom", "note": "left edge"}
    assert c.finishing_words(c.read_finishing('{"fin":"velcro-hook","where":"Custom","note":"left edge"}')) == "Velcro hook (rough side), custom: left edge"
    for bad in [None, "", "x", "[]", '{"fin":"glitter"}', '{"fin":"pole","size":"big"}', '{"fin":"pole","size":"40 in"}']:
        assert c.read_finishing(bad) is None, bad
    assert "note" not in c.read_finishing('{"fin":"pole","where":"Top","note":"ignored"}')
    assert len(c._grommets("Every 2 ft (standard)", 96 * 72, 48 * 72)) == 4 + 2 * 3 + 2 * 1   # corners + 3 between on top/bottom + 1 on each side
    assert c._edges("All 4 sides") == ["top", "bottom", "left", "right"] and c._edges("Left and right") == ["left", "right"] and c._edges("Custom") == []


def test_overlay_without_file_needs_a_size(client, tmp_path):
    art = make_pdf(tmp_path / "art.pdf")
    assert post(client, "/overlay", {"file": art}).status_code == 400
    assert post(client, "/overlay", {"file": art}, {"width_in": "24", "height_in": "-1"}).status_code == 400
    assert post(client, "/overlay", {"file": art}, {"width_in": "24", "height_in": "12", "kind": "x"}).status_code == 400


@pytest.mark.parametrize("sku,target", [("VIN-SCRIM", "75-75-75-100"), ("UV-FENCEMESH", "75-75-75-100"), ("BACKLIT-FILM", "75-75-75-100"),
                                        ("FAB-STRETCH", "60-50-50-100"), ("FAB-BACKLIT", "60-50-50-100"), ("FAB-BW", "60-50-50-100"), ("FAB-MESH", "60-50-50-100")])
def test_custom_size_recipes_take_the_order_size(sku, target):
    # each square-foot material of the store (wsdisplay-web data/custom-print.json): size and finishing come per order
    real = Path(__file__).parent.parent / "profiles" / f"{sku}-custom.json"
    r = json.loads(real.read_text())
    assert r["type"] == "recipe" and r["name"] == f"{sku}-custom" and not r["check_size"] and r["preflight"] == target
    assert r["finishing"] == "HG-Scrim-bleed" and not r["overlay"] and not r["cutpath"]
    assert (real.parent / "HG-Scrim-bleed.json").exists()


def test_jpeg(client, tmp_path):
    resp = post(client, "/jpeg", {"file": make_pdf(tmp_path / "a.pdf")}, {"dpi": "32"})
    assert resp.status_code == 200 and resp.content[:2] == b"\xff\xd8"


def test_spot_to_cmyk_returns_pdf(client, tmp_path):
    resp = post(client, "/spot-to-cmyk", {"file": make_pdf(tmp_path / "a.pdf")})
    assert resp.status_code == 200 and resp.content[:4] == b"%PDF"


def test_finish_without_finishing_returns_art(client, tmp_path):
    resp = post(client, "/finish", {"file": make_pdf(tmp_path / "a.pdf")}, {"product": "no-finish", "order_name": "SO1"})
    assert resp.status_code == 200 and fitz.open(stream=resp.content, filetype="pdf").page_count == 1


def test_finish_unknown_product_404(client, tmp_path):
    assert post(client, "/finish", {"file": make_pdf(tmp_path / "a.pdf")}, {"product": "nope"}).status_code == 404


def test_recipe_check(client):
    h = {"X-Api-Key": KEY}
    r = client.get("/recipe", params={"product": "Banner-10x8", "location": "California"}, headers=h)
    assert r.status_code == 200 and r.json() == {"product": "Banner-10x8"}
    assert client.get("/recipe", params={"product": "nope"}, headers=h).status_code == 404
    assert client.get("/recipe", params={"product": "banner-10x8"}, headers={"X-Api-Key": "bad"}).status_code == 401


@pytest.fixture
def client3d(client):
    import callas_api
    for name, mesh in (("throw", "throw-6ft-3"), ("tent", "tent-10ft"), ("flag", "flag14-single"),
                       ("escape", "../secrets")):
        (callas_api.PROFILES_DIR / f"{name}.json").write_text(
            json.dumps({"type": "recipe", "name": name, "mesh": mesh}))
    return client


def glb_json(data):
    import struct
    magic, version, total, n, kind = struct.unpack_from("<4sIIII", data)
    assert (magic, version, total, kind) == (b"glTF", 2, len(data), 0x4E4F534A)
    g, blob = json.loads(data[20:20 + n]), data[28 + n:]
    assert g["buffers"][0]["byteLength"] == len(blob)
    for v in g["bufferViews"]:
        assert v["byteOffset"] % 4 == 0 and v["byteOffset"] + v["byteLength"] <= len(blob)
    assert all(a["bufferView"] < len(g["bufferViews"]) for a in g["accessors"])
    return g, blob


def center_pixel(g, blob, material):
    import io
    from PIL import Image
    m = next(x for x in g["materials"] if x["name"] == material)
    v = g["bufferViews"][g["images"][m["pbrMetallicRoughness"]["baseColorTexture"]["index"]]["bufferView"]]
    im = Image.open(io.BytesIO(blob[v["byteOffset"]:v["byteOffset"] + v["byteLength"]]))
    return tuple(c > 128 for c in im.getpixel((im.width // 2, im.height // 2)))


def test_model3d_every_mesh_builds(tmp_path):
    import proof3d
    from PIL import Image
    jpg = tmp_path / "a.jpg"
    Image.new("RGB", (1260, 870), (255, 0, 0)).save(jpg)
    for mesh in proof3d.MESH_INFO:
        assert proof3d.has_mesh(mesh), mesh
        glb_json(proof3d.build_glb(mesh, [str(jpg)]))


def test_model3d_glb_carries_art(client3d, tmp_path):
    resp = post(client3d, "/model3d", {"file": make_pdf(tmp_path / "a.pdf", 126.5, 62.25)},
                {"product": "throw", "format": "glb"})
    assert resp.status_code == 200
    assert center_pixel(*glb_json(resp.content), "art") == (True, False, False)


def test_model3d_tent_pages_map_to_sides(client3d, tmp_path):
    doc = fitz.open()
    for c in [(1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 0)]:   # Front, Right, Back, Left
        p = doc.new_page(width=126 * 72, height=87.031 * 72)
        p.draw_rect(p.rect, color=c, fill=c)
    doc.save(str(tmp_path / "t.pdf"))
    g, blob = glb_json(post(client3d, "/model3d", {"file": tmp_path / "t.pdf"},
                            {"product": "tent", "format": "glb"}).content)
    assert {s: center_pixel(g, blob, s) for s in ("front", "right", "back", "left")} == {
        "front": (True, False, False), "right": (False, True, False),
        "back": (False, False, True), "left": (True, True, False)}
    frame = next(m for m in g["meshes"] if m["name"] == "frame")
    assert g["materials"][frame["primitives"][0]["material"]]["name"] == "frame"


def test_model3d_flag_front_is_art_back_is_washed_out(client3d, tmp_path):
    resp = post(client3d, "/model3d", {"file": make_pdf(tmp_path / "f.pdf", 30, 160)},
                {"product": "flag", "format": "glb"})
    g, blob = glb_json(resp.content)
    assert center_pixel(g, blob, "front") == (True, False, False)
    assert center_pixel(g, blob, "back") == (True, True, True)    # red blended 55% toward white
    pole = next(m for m in g["meshes"] if m["name"] == "pole")
    assert g["materials"][pole["primitives"][0]["material"]]["name"] == "frame"


@pytest.mark.parametrize("product", ["throw", "tent", "flag"])
def test_model3d_html(client3d, tmp_path, product):
    resp = post(client3d, "/model3d", {"file": make_pdf(tmp_path / "a.pdf", 126, 87.031)}, {"product": product})
    assert resp.status_code == 200 and resp.headers["content-type"].startswith("text/html")
    for token in ("__GLB__", "__JPG__", "__SIDES__", "__PNAME__", "__DIMS__", "__MESH__"):
        assert token not in resp.text


def test_model3d_label_is_escaped(tmp_path):
    import proof3d
    from PIL import Image
    jpg = tmp_path / "a.jpg"
    Image.new("RGB", (100, 50)).save(jpg)
    page = proof3d.build_viewer_html("throw-6ft-3", [str(jpg)], '"</script><img src=x>')
    assert "<img src=x>" not in page and "&quot;&lt;/script&gt;" in page


@pytest.mark.parametrize("product", ["no-finish", "unknown", "escape"])
def test_model3d_without_mesh_is_204(client3d, tmp_path, product):
    assert post(client3d, "/model3d", {"file": make_pdf(tmp_path / "a.pdf")}, {"product": product}).status_code == 204


def test_model3d_bad_format_and_key(client3d, tmp_path):
    pdf = make_pdf(tmp_path / "a.pdf")
    assert post(client3d, "/model3d", {"file": pdf}, {"product": "throw", "format": "obj"}).status_code == 400
    assert post(client3d, "/model3d", {"file": pdf}, {"product": "throw"}, key="wrong").status_code == 401


def test_finish_missing_cutpath_is_error_not_a_file_without_it(client, tmp_path, monkeypatch):
    import callas_api
    (callas_api.PROFILES_DIR / "cut.json").write_text(
        json.dumps({"type": "recipe", "name": "cut", "impose_cutpath": "missing-CP.pdf"}))
    monkeypatch.setattr(callas_api, "CUTPATHS_DIR", tmp_path / "cutpaths")

    def no_s3(*a, **k):
        raise RuntimeError("Unable to locate credentials")
    monkeypatch.setattr(callas_api.boto3, "client", no_s3)
    assert post(client, "/finish", {"file": make_pdf(tmp_path / "a.pdf")}, {"product": "cut"}).status_code == 502


# The production file of a custom-size piece (Brian and Kerwin, Dec 4 2026): no bleed; a hem adds its size on every edge;
# a pole pocket adds its size + 0.5 in at each pocket edge; grommet marks 0.75 in in, at most 24 in apart (Brian's 10 x 2 ft: 12)
def _finish_custom(client, tmp_path, w, h, fin):
    art = make_pdf(tmp_path / "art.pdf", w, h, color=(0, 0.6, 0.9))
    data = {"product": "VIN-SCRIM-custom", "width_in": str(w), "height_in": str(h)}
    if fin:
        data["finishing"] = json.dumps(fin)
    r = post(client, "/finish", {"file": art}, data)
    assert r.status_code == 200, r.text
    return fitz.open(stream=r.content, filetype="pdf")[0]


def test_finish_custom_grommets_match_brians_10x2(client, tmp_path):
    page = _finish_custom(client, tmp_path, 120, 24, {"fin": "grommet-brass", "where": "Every 2 ft (standard)"})
    assert (round(page.rect.width / 72, 3), round(page.rect.height / 72, 3)) == (122, 26)        # set in a 1 in hem, as Brian’s file
    marks = [d for d in page.get_drawings() if d["rect"].width < 12 and d["rect"].height < 12]
    centres = sorted((round((d["rect"].x0 + d["rect"].x1) / 144, 2), round((d["rect"].y0 + d["rect"].y1) / 144, 2)) for d in marks)
    assert len(centres) == 12
    assert {x for x, _ in centres} == {1.75, 25.45, 49.15, 72.85, 96.55, 120.25} and {y for _, y in centres} == {1.75, 24.25}   # Brian’s, measured
    assert all(abs(d["rect"].width - 9) < 0.5 for d in marks)                                    # 1/8 in circles
    # Dec 5: as PreFlow, a black stroke with a cyan fill, so a mark shows on black art too
    assert all(d["color"] == (0, 0, 0) and d["fill"][0] < 0.1 and d["fill"][2] > 0.9 for d in marks)


def test_finish_custom_hem_adds_its_size_on_every_edge(client, tmp_path):
    page = _finish_custom(client, tmp_path, 48, 96, {"fin": "hem", "size": "0.5 in"})
    assert (round(page.rect.width / 72, 3), round(page.rect.height / 72, 3)) == (49, 97)
    tb = page.trimbox
    assert (round(tb.x0 / 72, 3), round(tb.y0 / 72, 3), round(tb.width / 72, 3), round(tb.height / 72, 3)) == (0.5, 0.5, 48, 96)


def test_finish_custom_pocket_adds_size_and_the_fold(client, tmp_path):
    page = _finish_custom(client, tmp_path, 48, 96, {"fin": "pole", "size": "3 in", "where": "Top and bottom"})
    assert (round(page.rect.width / 72, 3), round(page.rect.height / 72, 3)) == (48, 103)          # 96 + 3.5 + 3.5
    page = _finish_custom(client, tmp_path, 48, 96, {"fin": "pole", "size": "4 in", "where": "Left and right"})
    assert (round(page.rect.width / 72, 3), round(page.rect.height / 72, 3)) == (57, 96)           # 48 + 4.5 + 4.5
    assert round(page.trimbox.x0 / 72, 3) == 4.5


def test_finish_custom_cut_adds_nothing(client, tmp_path):
    for fin in ({"fin": "cut"}, None):
        page = _finish_custom(client, tmp_path, 30, 40, fin)
        assert (round(page.rect.width / 72, 3), round(page.rect.height / 72, 3)) == (30, 40)


def test_finish_custom_velcro_adds_1in_at_its_edges(client, tmp_path):   # Orlando, Dec 5 2026
    for where, size, x0, y0 in (("All 4 sides", (32, 42), 1, 1), ("Top", (30, 41), 0, 1),
                                ("Left and right", (32, 40), 1, 0), ("Custom", (32, 42), 1, 1)):
        page = _finish_custom(client, tmp_path, 30, 40, {"fin": "velcro-hook", "where": where})
        assert (round(page.rect.width / 72, 3), round(page.rect.height / 72, 3)) == size, where
        assert (round(page.trimbox.x0 / 72, 3), round(page.trimbox.y0 / 72, 3)) == (x0, y0), where


def test_finish_custom_size_is_held(client, tmp_path):
    art = make_pdf(tmp_path / "art.pdf")
    for data in ({"width_in": "48"}, {"width_in": "0", "height_in": "10"}, {"width_in": "2000", "height_in": "10"}):
        assert post(client, "/finish", {"file": art}, dict(data, product="VIN-SCRIM-custom")).status_code == 400
