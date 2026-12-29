"""PreFlow page: scale a slightly-undersized customer file up to the template (within a limit),
only when every important element stays in the safe area read from the product's overlay.

Wired in ws_app.py with:   elif page == "fit":  import fit_page; fit_page.render(_hero, PROFILES_DIR, fetch_overlay)
"""
import base64
import html
import io
import json
import os
import shutil
import tempfile
from pathlib import Path

import streamlit as st

import fit_check as fc
import readable_report as rr


def _jpeg_uri(im, quality=88):
    b = io.BytesIO()
    im.save(b, "JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()


def _profiles(profiles_dir):
    out = {}
    for p in sorted(Path(profiles_dir).glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        cs = d.get("check_size") or {}
        if isinstance(d, dict) and d.get("overlay") and cs.get("width_inch") and cs.get("height_inch"):
            out[d.get("name") or p.stem] = d
    return out


def _reset():
    old = st.session_state.pop("fit_dir", None)
    if old:
        shutil.rmtree(old, True)
    for k in ("fit_res", "fit_out", "fit_prevs", "fit_args", "fit_name"):
        st.session_state.pop(k, None)


def render(_hero, profiles_dir, fetch_overlay):
    _hero("WS Display · Fit to template", "Fix a file that's a little", "small", ".",
          "If a customer file is a few percent under the template size, scale it up proportionally - but only "
          "when logos, text and smaller images still land inside the yellow safe area.")
    profs = _profiles(profiles_dir)
    st.markdown('<span class="pf-card-row"></span>', unsafe_allow_html=True)
    c1, c2 = st.columns([1, 2])
    overlay_path = None
    with c1:
        st.markdown("**Template**")
        if not profs:
            st.error("No profiles with a size check and an overlay were found.")
            return
        name = st.selectbox("Profile", list(profs), label_visibility="collapsed")
        prof = profs[name]
        cs = prof["check_size"]
        W, H, tol = float(cs["width_inch"]), float(cs["height_inch"]), float(cs.get("tolerance_inch", 1.0))
        st.caption(f"Template size {W:g}\" × {H:g}\"  |  size tolerance ±{tol:g}\"  |  overlay `{prof['overlay']}`")
        max_pct = st.number_input("Largest scale-up allowed (%)", 1.0, 25.0, 11.0, 0.5)
        up_ov = st.file_uploader("Use a different overlay (testing)", type=["pdf"], key="fit_ov")
        if up_ov is not None:
            overlay_path = os.path.join(tempfile.gettempdir(), "fit_overlay_" + up_ov.name)
            with open(overlay_path, "wb") as fh:
                fh.write(up_ov.getbuffer())
        else:
            p = fetch_overlay(prof["overlay"])
            overlay_path = str(p) if p else None
        if overlay_path:
            sa = fc.find_safe_area(overlay_path)
            if sa:
                x0, y0, x1, y1 = sa["rect"]
                st.success(f"Safe area found: {(x1 - x0) / 72:.1f}\" × {(y1 - y0) / 72:.1f}\"")
            else:
                st.error("No yellow safe area found in this overlay.")
        else:
            st.error("Overlay not available (S3 not reachable). Upload it above to test.")
    with c2:
        up = st.file_uploader("Drop a customer PDF", type=["pdf"], key="fit_upload", label_visibility="collapsed")
        if up:
            st.markdown(f"**File:** `{up.name}`  |  **Size:** {up.size / 1024 / 1024:.1f} MB")
            if overlay_path and st.button("▶  Check and scale", use_container_width=True):
                _reset()
                d = tempfile.mkdtemp(prefix="fit_")
                st.session_state.fit_dir = d
                src, out = os.path.join(d, "in.pdf"), os.path.join(d, "scaled.pdf")
                with open(src, "wb") as fh:
                    fh.write(up.getbuffer())
                try:
                    with st.spinner("Reading the file and checking the safe area…"):
                        res = fc.fit_to_template(src, out, overlay_path, W, H, tol, float(max_pct))
                        st.session_state.fit_res = res
                        st.session_state.fit_name = up.name
                        if res.get("scale") and res["status"] != "ok":
                            st.session_state.fit_args = (src, overlay_path, W, H, res["scale"])
                            st.session_state.fit_prevs = {}
                        if res["status"] == "scaled":
                            st.session_state.fit_out = out
                except Exception as e:
                    _reset()
                    st.error(f"❌ {e}")

    res = st.session_state.get("fit_res")
    if not res:
        return
    st.divider()
    box = {"scaled": "result-box", "ok": "result-box", "flag": "warn-box"}[res["status"]]
    icon = {"scaled": "✅", "ok": "✅", "flag": "⚠️"}[res["status"]]
    st.markdown(f'<div class="{box}">{icon} {html.escape(res.get("reason", ""))}</div>', unsafe_allow_html=True)
    m1, m2, m3, m4 = st.columns(4)
    if res.get("src_in"):
        m1.metric("File size", f"{res['src_in'][0]:g}\" × {res['src_in'][1]:g}\"")
    m2.metric("Template", f"{res['target_in'][0]:g}\" × {res['target_in'][1]:g}\"")
    if res.get("scale_pct") is not None:
        m3.metric("Scale needed", f"+{res['scale_pct']}%")
    if res.get("important_objects") is not None:
        m4.metric("Objects checked", res["important_objects"])

    if res.get("blocking"):
        st.markdown("**Objects that would leave the safe area** (outlined red in the preview)")
        for b in res["blocking"]:
            a = b["at_in"]
            st.markdown(f"- {b['kind']}{' on layer ' + b['layer'] if b['layer'] else ''} at "
                        f"{a[0]}\", {a[1]}\" to {a[2]}\", {a[3]}\" (after scaling)")
        if res.get("blocking_count", 0) > len(res["blocking"]):
            st.caption(f"…and {res['blocking_count'] - len(res['blocking'])} more.")
    if res.get("crop_in") and max(res["crop_in"]) > 0.05:
        st.info(f"Because the proportions differ, about {res['crop_in'][0]}\" of width and {res['crop_in'][1]}\" of "
                "height will be trimmed off the edges of the page.")

    args = st.session_state.get("fit_args")
    if args:
        st.markdown("#### Before and after")
        show_ov = st.checkbox("Show template overlay", True, key="fit_show_ov")
        src_, ov_, W_, H_, s_ = args
        cache = st.session_state.fit_prevs

        def _pv(scale, which):
            k = (which, show_ov)
            if k not in cache:
                cache[k] = fc.preview(src_, ov_, W_, H_, scale, show_overlay=show_ov)
            return cache[k]

        cl, cr = st.columns(2)
        cap = '<div style="font-size:0.78rem;color:#9e9e9e;text-align:center;margin:0.3rem 0 0.8rem 0;">{}</div>'
        with cl:
            st.markdown(f'<img src="{_jpeg_uri(_pv(1.0, "before"))}" style="width:100%;border-radius:6px;">'
                        + cap.format("As uploaded, placed on the template (100%)"), unsafe_allow_html=True)
        with cr:
            st.markdown(f'<img src="{_jpeg_uri(_pv(s_, "after"))}" style="width:100%;border-radius:6px;">'
                        + cap.format(("After scaling +%s%%" % res.get("scale_pct")) if res["status"] == "scaled"
                                     else "What scaling +%s%% would do" % res.get("scale_pct")), unsafe_allow_html=True)
        st.caption("Overlay shown at 50%, as on a proof. Red outline = object outside the yellow safe area.")
    out = st.session_state.get("fit_out")
    if out and os.path.exists(out):
        if res.get("ppi_change_pct"):
            st.caption(f"Images lose about {abs(res['ppi_change_pct'])}% of their effective resolution when scaled up. "
                       "Layers, spot colors and fonts are untouched.")
        stem = os.path.splitext(st.session_state.get("fit_name", "file.pdf"))[0]
        with open(out, "rb") as fh:
            st.download_button("⬇  Download scaled PDF", fh.read(), file_name=f"{stem}_scaled.pdf", mime="application/pdf")
    with st.expander("Full report"):
        rr.show(rr.fit(res), res, "fit")
