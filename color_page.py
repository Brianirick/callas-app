"""PreFlow page: RGB / Pantone color check (demo of the customer upload flow).

Wired in ws_app.py with:   elif page == "color":  import color_page; color_page.render(_hero)
"""
import base64
import html
import io
import os
import shutil
import tempfile

import streamlit as st

import color_check as cc
import readable_report as rr


def _jpeg_uri(im, quality=90):
    b = io.BytesIO()
    im.save(b, "JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()


def _img(im, caption):
    # inline data-URI (not st.image): Streamlit's temp media files go stale on rerun
    st.markdown(
        f'<img src="{_jpeg_uri(im)}" style="width:100%;border-radius:6px;">'
        f'<div style="font-size:0.78rem;color:#9e9e9e;text-align:center;margin:0.3rem 0 0.8rem 0;">'
        f'{html.escape(caption)}</div>', unsafe_allow_html=True)


def _reset():
    old = st.session_state.pop("cc_dir", None)
    if old:
        shutil.rmtree(old, True)
    for k in ("cc_info", "cc_prev", "cc_prev_args", "cc_conv", "cc_conv_info", "cc_conv_after", "cc_choice"):
        st.session_state.pop(k, None)


def render(_hero):
    _hero("WS Display · Color", "See how your", "color", " will really print.",
          "Large-format presses run CMYK inks only. Flag RGB art and non-coated Pantones at upload, "
          "show the customer how it will print, and let them convert to GRACoL 2013 CMYK.")
    icc, standin = cc.find_icc()
    st.markdown('<span class="pf-card-row"></span>', unsafe_allow_html=True)
    c1, c2 = st.columns([1, 2])
    with c1:
        st.markdown("**Print condition**")
        if icc and not standin:
            st.success("GRACoL 2013 CRPC6 loaded")
        elif icc:
            st.warning("Stand-in CMYK profile in use. Put GRACoL2013_CRPC6.icc in the `color` folder "
                       "(or set GRACOL_ICC) - colors below are NOT yet GRACoL.")
        else:
            st.error("No CMYK ICC profile found.")
        intent = st.selectbox("Rendering intent", [1, 0, 2, 3], index=0,
                              format_func=lambda v: {0: "Perceptual", 1: "Relative colorimetric",
                                                     2: "Saturation", 3: "Absolute colorimetric"}[v],
                              help="Relative colorimetric + black point compensation matches Adobe's default.")
        bpc = st.checkbox("Black point compensation", True)
        material = st.selectbox("Print on", list(cc.MATERIALS), format_func=lambda k: cc.MATERIALS[k],
                                help="Switches the print simulation between materials. Stretch Poly Blend uses the "
                                     "measured ICC profile once StretchPolyBlend.icc is in the color folder; until then "
                                     "it is a demo approximation.")
        if material == "stretch":
            mi = cc.material_profile_info()
            if mi:
                st.success("Measured profile: " + (mi.get("media") or "Stretch Poly Blend")
                           + (f" - calibrated {mi['modified']}" if mi.get("modified") else ""))
            with st.expander("Update fabric profile"):
                st.caption("Upload a new PrintFactory .pmm (or a CMYK printer .icc). The current profile is archived.")
                newp = st.file_uploader("New profile", key="cc_newprofile", label_visibility="collapsed")
                if newp and st.button("Install profile", key="cc_install"):
                    try:
                        m = cc.install_material_profile(newp.getvalue(), newp.name)
                        st.session_state.pop("cc_prev", None)
                        st.success("Installed " + (m.get("media") or newp.name) + ". Run Color Check again.")
                    except Exception as e:
                        st.error(f"❌ {e}")
        prev_px = st.select_slider("Preview size (px)", [800, 1200, 1600, 2400], value=1600)
    with c2:
        up = st.file_uploader("Drop a customer PDF", type=["pdf"], key="cc_upload",
                              label_visibility="collapsed")
        if up:
            st.markdown(f"**File:** `{up.name}`  |  **Size:** {up.size/1024/1024:.1f} MB")
            if st.button("▶  Run Color Check", use_container_width=True):
                _reset()
                d = tempfile.mkdtemp(prefix="colorcheck_")
                st.session_state.cc_dir = d
                src = os.path.join(d, "in.pdf")
                with open(src, "wb") as fh:
                    fh.write(up.getbuffer())
                try:
                    with st.spinner("Checking color…"):
                        info = cc.analyze(src)
                        st.session_state.cc_info = info
                        st.session_state.cc_src = src
                        st.session_state.cc_name = up.name
                        if info["rgb_level"] == "rgb":
                            st.session_state.cc_prev_args = (icc, int(prev_px), intent, bpc)
                            st.session_state.cc_prev = {f"page|{material}": cc.preview(
                                src, icc, 0, int(prev_px), intent, bpc, scope="page", material=material)}
                except Exception as e:
                    _reset()
                    st.error(f"❌ {e}")

    info = st.session_state.get("cc_info")
    if not info:
        return
    st.divider()
    msg = cc.customer_message(info)
    lvl = info["rgb_level"]

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Color mode", {"rgb": "RGB", "neutral_only": "RGB black", "none": "No RGB"}[lvl])
    m2.metric("RGB images", info["rgb_images"])
    m3.metric("RGB vector colors", info["rgb_nonneutral_ops"] + info["rgb_shadings"])
    m4.metric("Pantone issues", len(info["pantone_issues"]))

    if not msg and lvl == "none":
        st.markdown('<div class="result-box">✅ No RGB colors found - nothing to flag.</div>', unsafe_allow_html=True)
        if info["spots"]:
            st.caption("Pantone coated colors will print as close CMYK matches.")
    elif lvl == "neutral_only":
        st.markdown('<div class="info-box">ℹ️ Only RGB black / grey text found. It converts to pure K black '
                    'automatically - no customer message needed.</div>', unsafe_allow_html=True)
    if msg:
        st.caption("What the customer sees at upload")
        for title, body in msg["parts"]:
            st.markdown(f'<div class="warn-box"><b>⚠️ {html.escape(title)}</b><br>{html.escape(body)}</div>',
                        unsafe_allow_html=True)

    # ── choice + comparison ─────────────────────────────────────────────
    prevs = st.session_state.get("cc_prev")
    if lvl == "rgb" and prevs:
        if next(iter(prevs.values()))["standin"]:
            st.warning("Preview uses the stand-in profile - not GRACoL yet.")
        b1, b2 = st.columns(2)
        with b1:
            if st.button("🎨  Convert to CMYK for new proofs", use_container_width=True, type="primary"):
                st.session_state.cc_choice = "convert"
                try:
                    with st.spinner("Converting to GRACoL 2013 CMYK…"):
                        out = os.path.join(st.session_state.cc_dir, "cmyk.pdf")
                        cinfo = cc.convert_to_cmyk(st.session_state.cc_src, out, icc, intent, bpc)
                        st.session_state.cc_conv = out
                        st.session_state.cc_conv_info = cinfo
                        st.session_state.cc_conv_after = cc.analyze(out)
                except Exception as e:
                    st.session_state.pop("cc_conv", None)
                    st.error(f"❌ Conversion failed: {e}")
        with b2:
            if st.button("➡️  Continue with RGB and compare", use_container_width=True):
                st.session_state.cc_choice = "compare"

        choice = st.session_state.get("cc_choice")
        if choice == "compare" or st.session_state.get("cc_conv"):
            st.markdown("#### Screen vs. press")
            mode = st.radio("Simulate", ["Whole page (RGB + Pantone colors)", "RGB artwork only"],
                            horizontal=True, key="cc_scope",
                            help="Photoshop's CMYK conversion changes Pantone colors too, so 'Whole page' matches it. "
                                 "'RGB artwork only' shows Pantone and CMYK areas as uploaded.")
            scope = "page" if mode.startswith("Whole") else "rgb"
            pk = f"{scope}|{material}"
            if pk not in prevs:
                a_icc, a_px, a_int, a_bpc = st.session_state.cc_prev_args
                with st.spinner("Simulating print…"):
                    prevs[pk] = cc.preview(st.session_state.cc_src, a_icc, 0, a_px, a_int, a_bpc,
                                           scope=scope, material=material)
            prev = prevs[pk]
            mlabel = cc.MATERIALS[material] if material == "stretch" else "GRACoL 2013 CMYK"
            if prev.get("approx"):
                st.info("Stretch Poly Blend is a demo approximation (GRACoL plus a fabric look). Upload the PrintFactory "
                        "PMM under 'Update fabric profile' for the real simulation.")
            l, r = st.columns(2)
            with l:
                _img(prev["original"], "As uploaded (RGB) - how it looks on a screen")
            with r:
                _img(prev["printed"], f"As it will print - {mlabel} simulation")
            if scope == "page":
                txt = (f'Across the whole page, <b>{prev["pct_noticeable"]}%</b> shifts noticeably and '
                       f'<b>{prev["pct_strong"]}%</b> shifts strongly when printed (RGB art and Pantone colors '
                       f'both converted to GRACoL CMYK).')
            else:
                txt = (f'RGB artwork covers about <b>{prev["pct_rgb_area"]}%</b> of this page. Of that, '
                       f'<b>{prev["pct_noticeable"]}%</b> shifts noticeably and <b>{prev["pct_strong"]}%</b> shifts '
                       f'strongly when printed. Pantone and CMYK areas are shown as uploaded.')
            st.markdown(f'<div class="info-box">{txt} Nothing on a screen will match the printed result '
                        f'exactly, but the CMYK version is much closer.</div>', unsafe_allow_html=True)
            if prev.get("zoom_original") is not None:
                st.markdown("**Zoom: the area that shifts most**")
                zl, zr = st.columns(2)
                with zl:
                    _img(prev["zoom_original"], "As uploaded (RGB, screen)")
                with zr:
                    _img(prev["zoom_printed"], f"As it will print ({mlabel})")
            with st.expander("Where the colors shift (orange = noticeable, red = strong)"):
                _img(prev["heat"], "Shift map")

    conv = st.session_state.get("cc_conv")
    if conv and os.path.exists(conv):
        after, cinfo = st.session_state.cc_conv_after, st.session_state.cc_conv_info
        st.markdown("#### Converted file")
        if after["rgb_level"] == "none":
            st.markdown('<div class="result-box">✅ No RGB left in the converted PDF. Layers, fonts and spot '
                        'colors were kept.</div>', unsafe_allow_html=True)
        else:
            st.markdown('<div class="warn-box">⚠️ Some RGB items could not be converted safely and were left as-is '
                        '(the RIP converts them): ' + html.escape(", ".join(cinfo.get("skipped", [])) or "see report")
                        + '</div>', unsafe_allow_html=True)
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Images converted", cinfo["images"])
        k2.metric("Colors converted", cinfo["ops"])
        k3.metric("Gradients converted", cinfo["shadings"])
        k4.metric("Left as RGB", len(cinfo.get("skipped", [])))
        stem = os.path.splitext(st.session_state.get("cc_name", "file.pdf"))[0]
        with open(conv, "rb") as fh:
            st.download_button("⬇  Download CMYK PDF", fh.read(), file_name=f"{stem}_CMYK.pdf",
                               mime="application/pdf")

    # ── Pantone ─────────────────────────────────────────────────────────
    if info["spots"]:
        st.markdown("#### Spot colors")
        for s in info["spots"]:
            icon = {"ok": "✅", "warn": "⚠️", "info": "ℹ️"}[s["status"]]
            tag = {"close": "🟢 close match", "slight": "🟡 slight shift", "out": "🔴 out of gamut"}.get(s.get("gamut"), "")
            extra = f"  `{tag} · shift ΔE {s['de']}`" if tag else ""
            st.markdown(f"{icon}  **{s['name']}** - {s['reason']}{extra}")
    with st.expander("Full report"):
        rr.show(rr.color(info), {k: v for k, v in info.items() if k != "image_examples"}, "color")
