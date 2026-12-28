"""PreFlow page: compare a customer's original with our production file and show what changed.

Wired in ws_app.py with:   elif page == "reprint":  import reprint_page; reprint_page.render(_hero)
"""
import base64
import html
import io
import os
import shutil
import tempfile

import streamlit as st

import reprint_check as rc

VERDICT = {
    "fault": ("warn-box", "⚠️", "Our processing changed this file.",
              "The original is different from what we made. Do not reprint from this production file."),
    "review": ("warn-box", "👀", "Something looks different.",
               "Check the outlined areas. Planned changes, like converting a color, also show up here."),
    "match": ("result-box", "✅", "The art came through our process unchanged.",
              "If it looks wrong below, it came in that way. If it looks right below but printed wrong, check the RIP and printer."),
}


def _uri(im, quality=88):
    b = io.BytesIO()
    im.save(b, "JPEG", quality=quality)
    return "data:image/jpeg;base64," + base64.b64encode(b.getvalue()).decode()


def _pic(im, caption):
    st.markdown(f'<img src="{_uri(im)}" style="width:100%;border-radius:6px;">'
                f'<div style="font-size:0.78rem;color:#9e9e9e;text-align:center;margin:0.3rem 0 0.8rem 0;">{html.escape(caption)}</div>',
                unsafe_allow_html=True)


def render(_hero):
    _hero("WS Display · Reprint check", "Find out what went", "wrong", ".",
          "Drop in the customer's original and our production file. PreFlow compares them and shows what changed.")
    st.markdown('<span class="pf-card-row"></span>', unsafe_allow_html=True)
    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Customer's original**")
        up_a = st.file_uploader("Original PDF", type=["pdf"], key="rp_orig", label_visibility="collapsed")
    with c2:
        st.markdown("**Our production file**")
        up_b = st.file_uploader("Production PDF", type=["pdf"], key="rp_prod", label_visibility="collapsed")
    with st.expander("Add the Callas profile (optional)"):
        up_k = st.file_uploader("Callas profile", type=["kfpx"], key="rp_kfpx", label_visibility="collapsed")

    sig = (up_a.file_id, up_b.file_id) if up_a and up_b else None
    if st.button("▶  Compare files", type="primary", use_container_width=True, disabled=not sig):
        st.session_state.pop("rp_res", None)
        d = tempfile.mkdtemp(prefix="reprint_")
        try:
            pa, pb = os.path.join(d, "original.pdf"), os.path.join(d, "production.pdf")
            for path, up in ((pa, up_a), (pb, up_b)):
                with open(path, "wb") as fh:
                    fh.write(up.getbuffer())
            with st.spinner("Comparing the inks and the artwork… large files can take a minute."):
                st.session_state.rp_res = (sig, rc.check(pa, pb))
        except Exception as e:
            st.error(f"❌ {e}")
        finally:
            shutil.rmtree(d, True)

    saved = st.session_state.get("rp_res")
    if not saved or saved[0] != sig:
        return
    r = saved[1]
    st.divider()
    box, icon, head, sub = VERDICT[r["status"]]
    st.markdown(f'<div class="{box}"><b>{icon} {head}</b><br>{sub}</div>', unsafe_allow_html=True)
    for f in r["faults"]:
        st.markdown(f"- **{f}**")

    boxes = r["boxes"]
    if boxes:
        st.markdown(f"#### {len(boxes)} changed area{'s' if len(boxes) != 1 else ''}")
        for i, q in enumerate(boxes[:6], 1):
            a, b = st.columns(2)
            with a:
                _pic(rc.crop(r["original_img"], q), f"Area {i}: original")
            with b:
                _pic(rc.crop(r["production_img"], q), f"Area {i}: production")
        if len(boxes) > 6:
            st.caption(f"The {len(boxes) - 6} smaller areas are outlined in the full view.")
    st.markdown("#### Full view")
    a, b = st.columns(2)
    with a:
        _pic(r["original_img"], "Original")
    with b:
        _pic(rc.outline(r["production_img"], boxes), "Production" + (", changes outlined" if boxes else ""))

    if r["rows"]:
        st.markdown("#### Ink changes")
        st.table(r["rows"])
    if r["risks"] or r["notes"]:
        st.markdown("#### Good to know")
        for x in r["risks"]:
            st.markdown(f"- **In the original:** {x}")
        for x in r["notes"]:
            st.markdown(f"- {x}")
    if up_k:
        st.markdown("#### Callas profile")
        try:
            name, flags = rc.read_profile(up_k.getvalue())
            if flags:
                st.warning(f"{name} has {len(flags)} color swap{'s' if len(flags) != 1 else ''} that also change{'s' if len(flags) == 1 else ''} images:")
                for x in flags:
                    st.markdown(f"- {x}")
            else:
                st.success(f"{name}: every color swap skips images.")
        except Exception as e:
            st.error(f"This profile could not be read: {e}")
    st.caption("Compares page 1 only. It cannot see problems that start at the RIP or the printer.")
