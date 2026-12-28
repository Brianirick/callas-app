"""PreFlow page: run every pre-production check on a customer file at once.

Wired in ws_app.py with:   elif page == "everything":  import everything_page; everything_page.render(_hero, PROFILES_DIR, fetch_overlay)
"""
import base64
import html
import os
import shutil
import tempfile

import streamlit as st

import file_checks as fk
import fit_page

ICON = {"ok": "✅", "look": "👀", "stop": "⛔", "skip": "➖", "error": "⚠️"}
VERDICT = {
    "ok": ("result-box", "✅ This file is ready for production.", "Every check passed."),
    "partial": ("result-box", "✅ Nothing to flag so far.", "Pick a template and run it again to check the size too."),
    "look": ("warn-box", "👀 This file needs a look.", "Review the items below before it goes to production."),
    "stop": ("issue-box", "⛔ Stop. This file has a problem.", "Fix it, or ask the customer for a new file."),
}
OPEN = {"preflight": "Open Preflight", "color": "Open Color", "fit": "Open Fit to Template", "pixelation": "Open Pixelation"}


def render(_hero, profiles_dir, fetch_overlay):
    _hero("WS Display · Check everything", "One file.", "Every check", ".",
          "Drop in a customer's PDF and PreFlow looks at the setup, color, size and resolution in one go.")
    profs = fit_page._profiles(profiles_dir)
    st.markdown('<span class="pf-card-row"></span>', unsafe_allow_html=True)
    c1, c2 = st.columns([1, 2])
    with c1:
        st.markdown("**Template (optional)**")
        name = st.selectbox("Template", ["No template"] + list(profs), key="ev_prof", label_visibility="collapsed")
        st.caption("Pick one to check the size too.")
    with c2:
        st.markdown("**Customer's file**")
        up = st.file_uploader("Customer PDF", type=["pdf"], key="ev_up", label_visibility="collapsed")
    prof = profs.get(name)
    sig = (up.file_id, name) if up else None

    if st.button("▶  Check everything", type="primary", use_container_width=True, disabled=not up):
        st.session_state.pop("ev_res", None)
        d = tempfile.mkdtemp(prefix="everything_")
        try:
            src = os.path.join(d, "in.pdf")
            with open(src, "wb") as fh:
                fh.write(up.getbuffer())
            ov = fetch_overlay(prof["overlay"]) if prof else None
            res = []
            bar = st.progress(0.05, text="Checking the file setup…")
            after = {1: "Checking the color…", 2: "Checking the size…",
                     3: "Looking for low-res and blurry art. Very large files can take a minute…"}
            for r in fk.run_all(src, d, prof, str(ov) if ov else None):
                if r["file"]:
                    with open(r["file"], "rb") as fh:
                        r["file"] = fh.read()
                res.append(r)
                if len(res) in after:
                    bar.progress(len(res) * 0.25, text=after[len(res)])
            bar.empty()
            st.session_state.ev_res = (sig, res)
        except Exception as e:
            st.error(f"❌ {e}")
        finally:
            shutil.rmtree(d, True)

    saved = st.session_state.get("ev_res")
    if not saved or saved[0] != sig:
        return
    res = saved[1]
    cls, head, sub = VERDICT[fk.verdict(res)]
    st.markdown(f'<div class="{cls}"><b>{head}</b><br>{sub}</div>', unsafe_allow_html=True)
    for row in (res[:2], res[2:]):
        cols = st.columns(2)
        for col, r in zip(cols, row):
            with col, st.container(border=True):
                st.markdown(f"#### {ICON[r['status']]} {r['title']}")
                st.markdown(f"**{r['summary']}**")
                for x in r["details"]:
                    st.markdown(f"- {x}")
                for n, data, q in r["crops"][:3]:
                    b64 = base64.b64encode(data).decode()
                    cap = html.escape(f"At {q['x_in']}, {q['y_in']} in, actual size")
                    st.markdown(f'<img src="data:image/jpeg;base64,{b64}" style="display:block;max-width:100%;max-height:260px;border-radius:6px;">'
                                f'<div style="font-size:0.78rem;color:#9e9e9e;margin:0.3rem 0 0.8rem 0;">{cap}</div>', unsafe_allow_html=True)
                if r["file"]:
                    stem = os.path.splitext(up.name)[0]
                    st.download_button("⬇  Download scaled PDF", r["file"], file_name=f"{stem}_scaled.pdf", mime="application/pdf", key="ev_dl")
                if r["status"] not in ("ok", "skip"):
                    if st.button(OPEN[r["key"]], key="ev_open_" + r["key"]):
                        st.session_state.page = r["key"]
                        st.rerun()
    st.caption("This checks the file, not the print. Someone should still look at the proof.")
