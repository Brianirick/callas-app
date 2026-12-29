"""
ws_app.py
WS Display — CallasFlow
Streamlit app with profile runner and visual profile builder.

Run with:
    python -m streamlit run ws_app.py
"""

import streamlit as st
import tempfile, os, sys, json, importlib, copy
from pathlib import Path
import boto3

sys.path.insert(0, str(Path(__file__).parent))
import ws_pdf_tools as ws
importlib.reload(ws)

BASE_DIR      = Path(__file__).parent
PROFILES_DIR  = BASE_DIR / "profiles"
PROFILES_DIR.mkdir(exist_ok=True)

# S3 asset storage
S3_BUCKET         = "quickproof-database-2"
S3_OVERLAY_PREFIX = "Overlays-PDF/"
S3_CUTPATH_PREFIX = "Cutpaths-PDF/"

# Local temp cache for downloaded PDFs
_PDF_CACHE = Path(tempfile.gettempdir()) / "ws_pdf_cache"
OVERLAYS_DIR = _PDF_CACHE / "overlays"
CUTPATHS_DIR = _PDF_CACHE / "cutpaths"

GITHUB_REPO   = "Brianirick/callas-app"

def _github_upload(repo_path: str, file_bytes: bytes, commit_msg: str):
    """Commit a file to GitHub so it persists after Streamlit Cloud reboots.
    Requires GITHUB_TOKEN in st.secrets. Silently skips if token not configured."""
    try:
        token = st.secrets.get("GITHUB_TOKEN")
        if not token:
            return
        from github import Github
        g = Github(token)
        repo = g.get_repo(GITHUB_REPO)
        try:
            existing = repo.get_contents(repo_path)
            repo.update_file(repo_path, commit_msg, file_bytes, existing.sha)
        except Exception:
            repo.create_file(repo_path, commit_msg, file_bytes)
    except Exception as e:
        st.warning(f"GitHub sync skipped: {e}")

# ── Page config ────────────────────────────────────────────────────────────────
st.set_page_config(page_title="PreFlow", page_icon="🟣", layout="wide")

# ── Styles ─────────────────────────────────────────────────────────────────────
# Look: black canvas, graphite cards, violet accent (Umbrel-style). Colours:
#   #000 page · #191919 card · #292929 field · #3d3d3d border/hover · #fff / #ccc / #9e9e9e text
#   #5351f3 action violet · #a47bff accent text · radius: buttons/inputs 24px, cards 16px
st.markdown("""
<style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Orbitron:wght@500;600;700;800&display=swap');

    html, body, .stApp { font-family: 'Inter', system-ui, -apple-system, 'Segoe UI', sans-serif; }
    .stApp p, .stApp label, .stApp button, .stApp input, .stApp textarea, .stApp h1, .stApp h2, .stApp h3, .stApp h4,
    .stApp li, .stApp summary, .stApp [data-testid="stMarkdownContainer"], .stApp [data-testid="stMetricValue"]
    { font-family: 'Inter', system-ui, -apple-system, 'Segoe UI', sans-serif; }
    [data-testid="stIconMaterial"], .material-icons, .material-symbols-rounded, [class*="material-symbols"]
    { font-family: 'Material Symbols Rounded', 'Material Icons' !important; }
    .stApp { background-color: #000000; }
    [data-testid="stHeader"] { background: transparent; }
    .main .block-container { background-color: transparent; padding-top: 1.2rem; position: relative; z-index: 1; }
    section[data-testid="stSidebar"] { background-color: #0a0a0a; border-right: 1px solid rgba(255,255,255,0.08); }
    section[data-testid="stSidebar"] * { color: #e6e6e6 !important; }

    h1, h2, h3, h4, p, label, div { color: #f2f2f2; }
    h1, h2, h3, h4 { letter-spacing: -0.02em; font-weight: 600; }
    .stMarkdown p { color: #cccccc; }

    /* Violet haze behind the page, slowly breathing */
    .stApp::before {
        content: ''; display: block; position: fixed; z-index: 0; pointer-events: none;
        top: -240px; left: 50%; width: 760px; height: 540px; margin-left: -380px; border-radius: 50%;
        background: radial-gradient(closest-side, rgba(139,92,255,0.40), rgba(139,92,255,0));
        animation: pf-breathe 6s ease-in-out infinite;
    }

    /* Buttons: primary = violet fill, everything else = graphite pill */
    .stButton>button, .stDownloadButton>button {
        border-radius: 24px; padding: 0.5rem 1.4rem; font-weight: 500; font-size: 0.85rem;
        letter-spacing: 0; border: 1px solid transparent;
        transition: background-color .25s ease, transform .2s ease, box-shadow .3s ease, border-color .25s ease;
    }
    .stButton>button p, .stDownloadButton>button p { white-space: nowrap; overflow: visible; text-overflow: clip; }
    .stButton>button:hover, .stDownloadButton>button:hover { transform: translateY(-1px); }
    .stButton>button[kind="primary"] {
        background-color: #5351f3; color: #ffffff; border-color: #5351f3;
        box-shadow: 0 0 0 0 rgba(83,81,243,0.0);
    }
    .stButton>button[kind="primary"]:hover {
        background-color: #6664f7; border-color: #6664f7; color: #fff; box-shadow: 0 0 0 6px rgba(83,81,243,0.20);
    }
    .stButton>button[kind="secondary"], .stDownloadButton>button {
        background-color: #191919 !important; color: #f2f2f2 !important;
        border: 1px solid rgba(255,255,255,0.14) !important; box-shadow: none !important;
    }
    .stButton>button[kind="secondary"]:hover, .stDownloadButton>button:hover {
        background-color: #3d3d3d !important; color: #fff !important; border-color: rgba(255,255,255,0.35) !important;
    }
    .stButton>button:disabled, .stButton>button[disabled] {
        background-color: #111111 !important; color: #4a4a4a !important;
        border: 1px solid rgba(255,255,255,0.06) !important; box-shadow: none !important; opacity: 1 !important; transform: none;
    }

    .stSelectbox>div>div, .stTextArea textarea,
    .stTextInput [data-baseweb="input"], .stNumberInput [data-baseweb="input"] {
        background-color: #000000 !important; color: #f2f2f2 !important;
        border: 1px solid #3d3d3d !important; border-radius: 24px !important;
        transition: border-color .25s ease, box-shadow .25s ease;
    }
    .stTextInput [data-baseweb="base-input"], .stNumberInput [data-baseweb="base-input"] {
        background-color: transparent !important; border: none !important; border-radius: 24px !important;
    }
    .stTextInput input, .stNumberInput input { background-color: transparent !important; border: none !important; color: #f2f2f2 !important; }
    .stNumberInput button { background-color: transparent !important; border: none !important; }
    .stTextArea textarea { border-radius: 16px !important; }
    .stSelectbox>div>div:focus-within, .stTextInput [data-baseweb="input"]:focus-within, .stNumberInput [data-baseweb="input"]:focus-within,
    .stTextArea textarea:focus { border-color: #a47bff !important; box-shadow: 0 0 0 3px rgba(139,92,255,0.22) !important; }
    /* Text area: every selector Streamlit generates */
    .stTextArea, .stTextArea > div, .stTextArea > div > div,
    .stTextArea > label + div, .stTextArea > label + div > div { background-color: transparent !important; }
    [data-baseweb="textarea"], [data-baseweb="base-input"],
    [data-baseweb="textarea"] textarea, [data-baseweb="base-input"] textarea,
    textarea { background-color: #000000 !important; color: #f2f2f2 !important; }
    textarea::placeholder { color: #9e9e9e !important; }
    /* Selectbox: force light text on every selector Streamlit generates */
    .stSelectbox *, .stSelectbox *::before, .stSelectbox *::after { color: #f2f2f2 !important; }
    [data-baseweb="select"] { background-color: #000000 !important; border-radius: 24px !important; }
    [data-baseweb="select"] * { color: #f2f2f2 !important; background-color: #000000 !important; }
    [data-baseweb="select"] input { color: #f2f2f2 !important; }
    [data-baseweb="select"] [data-baseweb="single-value"] { color: #f2f2f2 !important; }
    [data-baseweb="select"] [class*="singleValue"] { color: #f2f2f2 !important; }
    [data-baseweb="select"] [class*="placeholder"] { color: #9e9e9e !important; }
    [data-baseweb="select"] svg { fill: #f2f2f2 !important; }
    [data-baseweb="popover"] { background-color: #191919 !important; border-radius: 16px !important; }
    [data-baseweb="menu"] { background-color: #191919 !important; }
    [data-baseweb="menu"] li { background-color: #191919 !important; color: #f2f2f2 !important; }
    [data-baseweb="menu"] li:hover { background-color: #3d3d3d !important; color: #fff !important; }
    [role="listbox"] { background-color: #191919 !important; }
    [role="option"] { background-color: #191919 !important; color: #f2f2f2 !important; }
    [role="option"]:hover { background-color: #3d3d3d !important; color: #fff !important; }

    .stFileUploader { background-color: #191919; border: 1px dashed #61635d; border-radius: 16px; padding: 0.5rem;
        transition: border-color .3s ease, background-color .3s ease; }
    .stFileUploader:hover { border-color: #a47bff; background-color: #17142b; }
    .stFileUploader label { color: #9e9e9e !important; }
    [data-testid="stFileUploaderDropzone"] { background-color: transparent !important; border: none !important; }
    [data-testid="stFileUploaderDropzone"] button { background-color: #5351f3 !important; color: white !important; border: none !important; border-radius: 24px !important; }
    [data-testid="stFileUploaderDropzone"] small,
    [data-testid="stFileUploaderDropzone"] span,
    [data-testid="stFileUploaderDropzoneInstructions"] small,
    [data-testid="stFileUploaderDropzoneInstructions"] span { color: #9e9e9e !important; }

    .streamlit-expanderHeader { background-color: #191919 !important; color: #f2f2f2 !important; border-radius: 16px; }
    .streamlit-expanderContent { background-color: #141414 !important; border: 1px solid rgba(255,255,255,0.06); border-radius: 0 0 16px 16px; }
    /* Newer Streamlit expander selectors */
    [data-testid="stExpander"] { background-color: #191919 !important; border: 1px solid rgba(255,255,255,0.08) !important; border-radius: 16px !important;
        transition: transform .35s cubic-bezier(.2,.7,.2,1), box-shadow .35s ease; }
    [data-testid="stExpander"]:hover { box-shadow: 0 10px 20px rgba(83,81,243,0.22); }
    [data-testid="stExpander"] details { background-color: #191919 !important; border-radius: 16px; }
    [data-testid="stExpander"] summary { background-color: #191919 !important; color: #f2f2f2 !important; border-radius: 16px; }
    [data-testid="stExpander"] summary:hover { background-color: #292929 !important; }
    [data-testid="stExpander"] summary * { color: #f2f2f2 !important; }
    [data-testid="stExpander"] summary svg { fill: #f2f2f2 !important; }
    [data-testid="stExpanderDetails"] { background-color: #141414 !important; color: #f2f2f2 !important; }
    [data-testid="stExpanderDetails"] * { color: #f2f2f2 !important; }

    hr { border-color: rgba(255,255,255,0.08) !important; }
    .stCaption, footer { color: #9e9e9e !important; }
    .stSpinner > div { border-top-color: #a47bff !important; }
    [data-testid="stAlert"] { border-radius: 16px !important; border: 1px solid rgba(255,255,255,0.08); }
    [data-testid="stAlert"]:has([data-testid="stAlertContentInfo"]) { background-color: rgba(139,92,255,0.10) !important; border-color: rgba(139,92,255,0.40) !important; }

    [data-testid="metric-container"] {
        background-color: #191919; border: 1px solid rgba(255,255,255,0.06);
        border-radius: 16px; padding: 1rem 1.25rem;
        transition: transform .35s cubic-bezier(.2,.7,.2,1), box-shadow .35s ease;
    }
    [data-testid="metric-container"]:hover { transform: translateY(-3px); box-shadow: 0 10px 20px rgba(83,81,243,0.25); }
    [data-testid="metric-container"] label { color: #9e9e9e !important; font-size: 0.75rem; letter-spacing: 0; }
    [data-testid="metric-container"] [data-testid="stMetricValue"] { color: #fff !important; font-size: 1.7rem !important; font-weight: 600; letter-spacing: -0.03em; }

    .result-box  { background: rgba(34,197,94,0.10);  border: 1px solid rgba(34,197,94,0.35);  padding: 1rem 1.25rem; border-radius: 16px; margin: 0.5rem 0; color: #f2f2f2; }
    .issue-box   { background: rgba(239,68,68,0.10);  border: 1px solid rgba(239,68,68,0.40);  padding: 1rem 1.25rem; border-radius: 16px; margin: 0.5rem 0; color: #f2f2f2; }
    .warn-box    { background: rgba(234,179,8,0.10);  border: 1px solid rgba(234,179,8,0.35);  padding: 1rem 1.25rem; border-radius: 16px; margin: 0.5rem 0; color: #f2f2f2; }
    .info-box    { background: rgba(139,92,255,0.10); border: 1px solid rgba(139,92,255,0.40); padding: 1rem 1.25rem; border-radius: 16px; margin: 0.5rem 0; color: #f2f2f2; }

    /* Step cards in builder */
    .step-card {
        background: #191919; border: 1px solid rgba(255,255,255,0.08);
        border-radius: 16px; padding: 0.85rem 1.1rem; margin: 0.4rem 0;
        transition: transform .35s cubic-bezier(.2,.7,.2,1), box-shadow .35s ease;
    }
    .step-card:hover { transform: translateY(-2px); box-shadow: 0 10px 20px rgba(83,81,243,0.22); }
    .step-num { color: #a47bff; font-weight: 700; font-size: 0.85rem; }
    .step-label { color: #f2f2f2; font-weight: 600; font-size: 0.9rem; }
    .step-params { color: #9e9e9e; font-size: 0.78rem; margin-top: 2px; }

    /* Tabs: graphite pills, selected = violet */
    .stTabs [data-baseweb="tab-list"] { background-color: transparent !important; border: none !important; padding: 0 !important; gap: 8px !important; }
    .stTabs [data-baseweb="tab"] {
        background-color: #191919 !important; color: #cccccc !important;
        border-radius: 24px !important; font-weight: 500 !important; font-size: 0.87rem !important;
        padding: 0.48rem 1.4rem !important; border: 1px solid rgba(255,255,255,0.10) !important;
        transition: background-color .25s ease, color .25s ease, box-shadow .3s ease !important;
    }
    .stTabs [data-baseweb="tab"]:hover { background-color: #3d3d3d !important; color: #fff !important; }
    .stTabs [aria-selected="true"] {
        background-color: #5351f3 !important; color: #ffffff !important; border-color: #5351f3 !important;
        box-shadow: 0 0 0 5px rgba(83,81,243,0.18) !important;
    }
    .stTabs [data-baseweb="tab-highlight"] { display: none !important; }
    .stTabs [data-baseweb="tab-border"]    { display: none !important; }
    .stTabs [data-baseweb="tab-panel"] { padding-top: 1.2rem !important; }


    /* Page width like the mockup */
    .main .block-container { max-width: 1200px; margin: 0 auto; padding-top: 1rem; }

    /* Floating nav pill: wordmark + page buttons in one graphite pill */
    .st-key-nav { max-width: 760px; margin: 0 auto; background: #191919; border-radius: 99px; padding: 6px 12px;
        box-shadow: 0 10px 24px rgba(83,81,243,0.30); }
    .st-key-nav [data-testid="stHorizontalBlock"] { gap: 4px; align-items: center; }
    .st-key-nav .stButton>button {
        background-color: transparent !important; border: none !important; box-shadow: none !important;
        border-radius: 99px; color: #ffffff !important; font-size: 0.8rem; padding: 0.4rem 0.9rem; width: 100%;
    }
    .st-key-nav .stButton>button p { color: #ffffff !important; }
    .st-key-nav .stButton>button:hover { background-color: #3d3d3d !important; transform: none; }
    .st-key-nav .stButton>button[kind="primary"] { background-color: #ffffff !important; }
    .st-key-nav .stButton>button[kind="primary"] p { color: #000000 !important; }
    .st-key-nav .stButton>button[kind="primary"]:hover { background-color: #e6e6e6 !important; }

    /* Hero headline */
    .pf-hero { padding: 2.6rem 0 0.4rem 0; animation: pf-rise .7s cubic-bezier(.2,.7,.2,1) both; }
    .pf-kicker { font-size: 12px; color: #9e9e9e; line-height: 1.2; margin-bottom: 14px; }
    .pf-hero h1 { margin: 0; font-size: 48px; font-weight: 600; line-height: 1.1; letter-spacing: -1.44px; max-width: 820px; color: #fff; text-wrap: balance; }
    .pf-hero h1 .pf-key { color: #a47bff; }
    .pf-sub { margin: 18px 0 0 0; font-size: 16px; line-height: 1.4; color: #cccccc; max-width: 600px; }
    @media (max-width: 700px) { .pf-hero h1 { font-size: 34px; letter-spacing: -1px; } }

    /* Section cards: put <span class="pf-card-row"></span> right before a st.columns() row to turn its columns into cards */
    [data-testid="stElementContainer"]:has(.pf-card-row) { display: none; }
    [data-testid="stElementContainer"]:has(.pf-card-row) + [data-testid="stHorizontalBlock"] { gap: 24px; margin-top: 1.5rem; align-items: stretch; }
    [data-testid="stElementContainer"]:has(.pf-card-row) + [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] {
        background: #191919; border-radius: 16px; padding: 24px; box-sizing: border-box;
        animation: pf-rise .7s cubic-bezier(.2,.7,.2,1) both;
        transition: transform .35s cubic-bezier(.2,.7,.2,1), box-shadow .35s ease;
    }
    [data-testid="stElementContainer"]:has(.pf-card-row) + [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:hover {
        transform: translateY(-3px); box-shadow: 0 10px 20px rgba(83,81,243,0.22);
    }

    [data-testid="stElementContainer"]:has(.pf-card-row) + [data-testid="stLayoutWrapper"] > [data-testid="stHorizontalBlock"] { gap: 24px; margin-top: 1.5rem; align-items: stretch; }
    [data-testid="stElementContainer"]:has(.pf-card-row) + [data-testid="stLayoutWrapper"] > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] {
        background: #191919; border-radius: 16px; padding: 24px; box-sizing: border-box;
        animation: pf-rise .7s cubic-bezier(.2,.7,.2,1) both;
        transition: transform .35s cubic-bezier(.2,.7,.2,1), box-shadow .35s ease;
    }
    [data-testid="stElementContainer"]:has(.pf-card-row) + [data-testid="stLayoutWrapper"] > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:hover {
        transform: translateY(-3px); box-shadow: 0 10px 20px rgba(83,81,243,0.22);
    }


    /* Keyed bordered containers become graphite cards */
    [class*="st-key-card-"] { background: #191919 !important; border: none !important; border-radius: 16px; padding: 24px !important; margin-top: 1.5rem; }
    [class*="st-key-card-"] [data-baseweb="input"], [class*="st-key-card-"] [data-baseweb="select"] > div, [class*="st-key-card-"] [data-baseweb="textarea"] { background-color: #000 !important; }


    /* Neon green pop accent: main actions only (violet stays for headlines, labels, glow) */
    .stButton>button[kind="primary"], [data-testid="stFileUploaderDropzone"] button, .stDownloadButton>button[kind="primary"] {
        background-color: transparent !important; border: 1.5px solid #39ff14 !important; color: #39ff14 !important;
    }
    .stButton>button[kind="primary"] p, [data-testid="stFileUploaderDropzone"] button *, .stDownloadButton>button[kind="primary"] p { color: #39ff14 !important; }
    .stButton>button[kind="primary"]:hover, [data-testid="stFileUploaderDropzone"] button:hover, .stDownloadButton>button[kind="primary"]:hover {
        background-color: rgba(57,255,20,0.12) !important; border-color: #7dff5e !important; box-shadow: 0 0 14px rgba(57,255,20,0.25) !important;
    }
    .stTabs [aria-selected="true"] { background-color: rgba(57,255,20,0.10) !important; border: 1.5px solid #39ff14 !important; color: #39ff14 !important; box-shadow: none !important; }
    .stTabs [aria-selected="true"] p { color: #39ff14 !important; }
    /* nav pill keeps white active state */
    .st-key-nav .stButton>button[kind="primary"] { background-color: #ffffff !important; border-color: #ffffff !important; box-shadow: none !important; }
    .st-key-nav .stButton>button[kind="primary"] p { color: #000 !important; }
    .st-key-nav .stButton>button[kind="primary"]:hover { background-color: #e6e6e6 !important; box-shadow: none !important; }


    /* Neon green glow on cards and boxes */
    [data-testid="stElementContainer"]:has(.pf-card-row) + [data-testid="stHorizontalBlock"] > [data-testid="stColumn"],
    [data-testid="stElementContainer"]:has(.pf-card-row) + [data-testid="stLayoutWrapper"] > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"],
    [class*="st-key-card-"] {
        box-shadow: 0 0 0 1px rgba(57,255,20,0.55), 0 0 36px rgba(57,255,20,0.22), inset 0 1px 0 rgba(57,255,20,0.7) !important;
    }
    [data-testid="stElementContainer"]:has(.pf-card-row) + [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:hover,
    [data-testid="stElementContainer"]:has(.pf-card-row) + [data-testid="stLayoutWrapper"] > [data-testid="stHorizontalBlock"] > [data-testid="stColumn"]:hover,
    [class*="st-key-card-"]:hover {
        box-shadow: 0 0 0 1px rgba(57,255,20,0.9), 0 0 56px rgba(57,255,20,0.38), inset 0 1px 0 rgba(57,255,20,0.9) !important;
    }
    .stFileUploader { border-color: rgba(57,255,20,0.55) !important; }
    .stFileUploader:hover { border-color: #39ff14 !important; background-color: rgba(57,255,20,0.06) !important; }
    .info-box { border-color: rgba(57,255,20,0.45) !important; box-shadow: 0 0 22px rgba(57,255,20,0.10); }


    /* Profile description + details */
    .info-box.pf-desc { border-left: 4px solid #39ff14 !important; font-size: 1.02rem; font-weight: 500; line-height: 1.4; letter-spacing: -0.2px; }
    .pf-desc-k { font-size: 0.62rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.12em; color: #39ff14; margin-bottom: 6px; }
    .pf-details { background: #000; border-radius: 14px; padding: 6px 14px; margin: 6px 0 10px 0; border: 1px solid rgba(57,255,20,0.25); }
    .pf-row { display: flex; gap: 12px; align-items: baseline; padding: 9px 0; border-bottom: 1px solid #292929; }
    .pf-row:last-child { border-bottom: none; }
    .pf-row-k { flex: 0 0 104px; font-size: 0.66rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.1em; color: #a47bff; }
    .pf-row-v { font-family: ui-monospace, 'SF Mono', Consolas, monospace; font-size: 0.8rem; color: #f2f2f2; word-break: break-all; }
    .pf-pill { display: inline-block; background: rgba(57,255,20,0.12); color: #39ff14; border: 1px solid rgba(57,255,20,0.5); border-radius: 99px; padding: 2px 12px; font-size: 0.72rem; font-weight: 600; margin: 2px 0 8px 0; }


    /* Alive background: slow drifting aurora + breathing nav glow */
    .stApp::after {
        content: ""; position: fixed; inset: -25%; z-index: 0; pointer-events: none;
        background:
            radial-gradient(circle at 18% 28%, rgba(124,58,237,0.30), transparent 38%),
            radial-gradient(circle at 82% 18%, rgba(57,255,20,0.11), transparent 32%),
            radial-gradient(circle at 62% 88%, rgba(83,81,243,0.26), transparent 40%),
            radial-gradient(circle at 30% 80%, rgba(57,255,20,0.07), transparent 30%);
        filter: blur(48px); animation: pf-drift 26s ease-in-out infinite alternate;
    }
    [data-testid="stMain"], [data-testid="stSidebar"] { position: relative; z-index: 1; }
    [data-testid="stAppViewContainer"], [data-testid="stMain"], [data-testid="stHeader"] { background: transparent !important; }
    @keyframes pf-drift {
        0%   { transform: translate3d(0, 0, 0) scale(1) rotate(0deg); }
        50%  { transform: translate3d(3%, -4%, 0) scale(1.08) rotate(6deg); }
        100% { transform: translate3d(-4%, 3%, 0) scale(1.14) rotate(-5deg); }
    }
    .st-key-nav { animation: pf-nav-breathe 5s ease-in-out infinite; }
    @keyframes pf-nav-breathe {
        0%, 100% { box-shadow: 0 10px 24px rgba(83,81,243,0.28); }
        50%      { box-shadow: 0 12px 44px rgba(124,58,237,0.60), 0 0 22px rgba(57,255,20,0.16); }
    }
    @media (prefers-reduced-motion: reduce) { .stApp::before, .stApp::after, .st-key-nav { animation: none !important; } }


    /* ===== Futuristic type + results ===== */
    .stButton>button, .stDownloadButton>button, [data-testid="stFileUploaderDropzone"] button {
        font-family: 'Orbitron', 'Inter', sans-serif !important; text-transform: uppercase; letter-spacing: 0.09em;
        font-size: 0.7rem !important; font-weight: 600 !important;
    }
    .stButton>button p, .stDownloadButton>button p { font-family: 'Orbitron', 'Inter', sans-serif !important; font-size: 0.7rem !important; font-weight: 600 !important; letter-spacing: 0.09em; text-transform: uppercase; }
    .st-key-nav .stButton>button, .st-key-nav .stButton>button p { font-size: 0.58rem !important; letter-spacing: 0.02em; }
    .st-key-nav .stButton>button { padding-left: 0.3rem !important; padding-right: 0.3rem !important; }
    .st-key-subnav { max-width: 1060px; margin: 0.4rem auto 0 auto; }
    .st-key-subnav [data-testid="stHorizontalBlock"] { gap: 8px; }
    .st-key-subnav > div > [data-testid="stHorizontalBlock"], .st-key-subnav > [data-testid="stHorizontalBlock"], .st-key-subnav > [data-testid="stLayoutWrapper"] > [data-testid="stHorizontalBlock"] { gap: 32px; }
    .pf-subnav-k { font-size: 0.78rem; font-weight: 600; color: #b79aff; padding-left: 0.4rem; }
    .st-key-subnav .stButton>button { padding: 0.35rem 0.4rem !important; }
    .st-key-subnav .stButton>button, .st-key-subnav .stButton>button p { font-size: 0.6rem !important; letter-spacing: 0.03em; }
    .stButton>button[kind="primary"]:not(.x), [data-testid="stFileUploaderDropzone"] button { text-shadow: none; box-shadow: none; }
    .st-key-nav .stButton>button[kind="primary"] { box-shadow: 0 0 16px rgba(255,255,255,0.25) !important; }
    .pf-kicker, .pf-desc-k, .pf-row-k, .pf-pill { font-family: 'Orbitron', 'Inter', sans-serif; }
    .pf-hero h1 { font-family: 'Inter', sans-serif; }

    /* Expanders = result panels with a neon status rail */
    [data-testid="stExpander"] { border: 1px solid rgba(57,255,20,0.22) !important; border-left: 4px solid #39ff14 !important; box-shadow: 0 0 18px rgba(57,255,20,0.06); transition: box-shadow .3s ease, border-color .3s ease; }
    [data-testid="stExpander"]:hover { box-shadow: 0 0 28px rgba(57,255,20,0.22) !important; border-color: rgba(57,255,20,0.6) !important; }
    [data-testid="stExpander"] summary p, [data-testid="stExpander"] summary span { font-family: 'Orbitron', 'Inter', sans-serif !important; font-size: 0.74rem !important; letter-spacing: 0.07em; font-weight: 600; text-transform: uppercase; }
    [data-testid="stExpander"] summary [data-testid="stIconMaterial"], [data-testid="stExpander"] summary span[class*="material"] { font-family: 'Material Symbols Rounded', 'Material Icons' !important; text-transform: none !important; letter-spacing: normal !important; font-size: 1.25rem !important; font-weight: 400 !important; }
    [data-testid="stExpanderDetails"] { background-color: #000 !important; border-top: 1px solid rgba(57,255,20,0.18); }
    [data-testid="stStatus"], [data-testid="stStatusWidget"] { border: 1px solid rgba(57,255,20,0.3) !important; border-radius: 16px !important; background: #0b0b0b !important; box-shadow: 0 0 22px rgba(57,255,20,0.10); }

    /* Metrics (Page Info etc.) = HUD readouts */
    [data-testid="metric-container"], [data-testid="stMetric"] { background: #000; border: 1px solid rgba(164,123,255,0.35); border-radius: 14px; padding: 14px 18px; }
    [data-testid="stMetricValue"] { font-family: 'Orbitron', 'Inter', sans-serif !important; font-weight: 700 !important; color: #39ff14 !important; text-shadow: 0 0 14px rgba(57,255,20,0.55); letter-spacing: 0.02em; }
    [data-testid="stMetricValue"] * { color: #39ff14 !important; }
    [data-testid="stMetricLabel"] p { font-family: 'Orbitron', 'Inter', sans-serif !important; font-size: 0.62rem !important; text-transform: uppercase; letter-spacing: 0.12em; color: #a47bff !important; }

    /* Result / issue / warn boxes: neon rail + glow */
    .result-box, .issue-box, .warn-box { border-left-width: 4px !important; font-weight: 500; }
    .result-box { border-color: #39ff14 !important; background: rgba(57,255,20,0.08) !important; box-shadow: 0 0 24px rgba(57,255,20,0.14); }
    .issue-box  { border-color: #ff3b5c !important; background: rgba(255,59,92,0.10) !important; box-shadow: 0 0 24px rgba(255,59,92,0.16); }
    .warn-box   { border-color: #ffb020 !important; background: rgba(255,176,32,0.09) !important; box-shadow: 0 0 24px rgba(255,176,32,0.14); }
    [data-testid="stAlert"] { border-radius: 14px !important; border-left: 4px solid currentColor !important; }


    /* Gentle entrance for new cards and results */
    [data-testid="metric-container"], [data-testid="stExpander"], .step-card,
    .result-box, .issue-box, .warn-box, .info-box, .stFileUploader {
        animation: pf-rise .6s cubic-bezier(.2,.7,.2,1) both;
    }
    @keyframes pf-rise { from { opacity: 0; transform: translateY(12px); } to { opacity: 1; transform: none; } }
    @keyframes pf-breathe { 0%,100% { opacity: .55; transform: scale(1); } 50% { opacity: .95; transform: scale(1.08); } }
    @media (prefers-reduced-motion: reduce) {
        .stApp::before, [data-testid="metric-container"], [data-testid="stExpander"], .step-card,
        .result-box, .issue-box, .warn-box, .info-box, .stFileUploader { animation: none !important; }
        .stButton>button, .stDownloadButton>button, [data-testid="metric-container"], .step-card { transition: none !important; }
    }
</style>
""", unsafe_allow_html=True)

# ── Hero (per-page headline, like the mockups) ─────────────────────────────────
def _hero(kicker: str, lead: str, accent: str, tail: str, sub: str):
    st.markdown(
        f'<div class="pf-hero"><div class="pf-kicker">{kicker}</div>'
        f'<h1>{lead} <em class="pf-key" style="font-style:normal">{accent}</em>{tail}</h1><p class="pf-sub">{sub}</p></div>',
        unsafe_allow_html=True)


# ── Helpers ────────────────────────────────────────────────────────────────────

def load_all_profiles():
    """Return dict of {display_name: (path, profile_dict)} for recipe profiles only."""
    profiles = {}
    for p in sorted(PROFILES_DIR.rglob("*.json")):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if data.get("type") == "recipe":
                profiles[data.get("name", p.stem)] = (p, data)
        except Exception:
            pass
    return profiles


def list_pdfs(directory: Path) -> list[str]:
    """Return sorted list of PDF filenames from a directory."""
    if not directory.exists():
        return []
    return sorted(p.name for p in directory.glob("*.pdf"))


@st.cache_resource
def _s3():
    """Return a boto3 S3 client using Streamlit secrets or default credential chain."""
    try:
        cfg = st.secrets.get("aws", {})
        print(f"[S3] secrets aws keys: {list(cfg.keys()) if cfg else 'none'}")
        if cfg.get("access_key_id"):
            client = boto3.client(
                "s3",
                aws_access_key_id=cfg["access_key_id"],
                aws_secret_access_key=cfg["secret_access_key"],
                region_name=cfg.get("region", "us-east-1"),
            )
            print("[S3] client created OK")
            return client
        print("[S3] no access_key_id found, falling back to default credentials")
        return boto3.client("s3")
    except Exception as e:
        print(f"[S3] client creation failed: {e}")
        return None


@st.cache_data(ttl=300)
def list_s3_pdfs(kind: str) -> list[str]:
    """List PDF filenames from S3 (kind = 'overlay' or 'cutpath')."""
    prefix = S3_OVERLAY_PREFIX if kind == "overlay" else S3_CUTPATH_PREFIX
    client = _s3()
    if not client:
        return []
    try:
        paginator = client.get_paginator("list_objects_v2")
        names = []
        for page in paginator.paginate(Bucket=S3_BUCKET, Prefix=prefix):
            for obj in page.get("Contents", []):
                name = obj["Key"][len(prefix):]
                if name.lower().endswith(".pdf") and name:
                    names.append(name)
        return sorted(names)
    except Exception:
        return []


def fetch_pdf_from_s3(filename: str, kind: str) -> Path | None:
    """Download a single PDF from S3 to the local temp cache. Returns local path or None."""
    if not filename:
        return None
    local_dir = OVERLAYS_DIR if kind == "overlay" else CUTPATHS_DIR
    local_dir.mkdir(parents=True, exist_ok=True)
    local_path = local_dir / filename
    local_path.parent.mkdir(parents=True, exist_ok=True)   # names may include a subfolder
    if local_path.exists():
        return local_path
    prefix = S3_OVERLAY_PREFIX if kind == "overlay" else S3_CUTPATH_PREFIX
    client = _s3()
    if not client:
        print(f"[S3 fetch] no client — skipping {filename}")
        return None
    try:
        client.download_file(S3_BUCKET, prefix + filename, str(local_path))
        return local_path
    except Exception as e:
        print(f"[S3 fetch error] {prefix + filename}: {e}")
        return None


def upload_pdf_to_s3(filename: str, data: bytes, kind: str) -> bool:
    """Upload a PDF to S3. Returns True on success."""
    prefix = S3_OVERLAY_PREFIX if kind == "overlay" else S3_CUTPATH_PREFIX
    client = _s3()
    if not client:
        return False
    try:
        client.put_object(Bucket=S3_BUCKET, Key=prefix + filename, Body=data)
        return True
    except Exception:
        return False


def save_profile_to_disk(profile: dict):
    safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in profile["name"])
    safe_name = safe_name.strip().replace(" ", "_").lower()
    path = PROFILES_DIR / f"{safe_name}.json"
    path.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    return path


def params_summary(step: dict) -> str:
    p = step.get("params", {})
    if not p:
        return ""
    return "  ·  " + ",  ".join(f"{k}: {v}" for k, v in p.items())


def page_info_expander(input_path: str):
    import fitz
    with st.expander("📐 Page Info", expanded=True):
        doc = fitz.open(input_path)
        cols = st.columns(min(len(doc), 5))
        for i, page in enumerate(doc):
            if i >= 5:
                st.caption(f"… and {len(doc)-5} more pages")
                break
            mb, tb = page.mediabox, page.trimbox
            with cols[i]:
                st.metric(f"Page {i+1}",
                          f"{mb.width/72:.2f}\" × {mb.height/72:.2f}\"",
                          delta=f"TrimBox: {tb.width/72:.2f}\" × {tb.height/72:.2f}\"" if tb != mb else "No TrimBox",
                          delta_color="off")
        doc.close()


def recipe_download_buttons(result: dict, stem: str):
    """Render all download buttons for a run_recipe() result dict."""
    outputs = [
        ("preflighted_pdf", f"{stem}_preflighted.pdf",  "application/pdf",  "⬇  Preflighted PDF"),
        ("original_jpeg",   f"{stem}_original.jpg",     "image/jpeg",       "⬇  Original JPEG"),
        ("overlay_pdf",     f"{stem}_overlay.pdf",      "application/pdf",  "⬇  Overlay PDF"),
        ("overlay_jpeg",    f"{stem}_overlay.jpg",      "image/jpeg",       "⬇  Overlay JPEG"),
        ("cutpath_pdf",     f"{stem}_cutpath.pdf",      "application/pdf",  "⬇  Cutpath PDF"),
        ("cutpath_jpeg",    f"{stem}_cutpath.jpg",      "image/jpeg",       "⬇  Cutpath JPEG"),
        ("finished_pdf",    f"{stem}_finished.pdf",     "application/pdf",  "⬇  Finished PDF"),
    ]
    cols = st.columns(2)
    col_idx = 0
    for key, fname, mime, label in outputs:
        val = result.get(key)
        if not val:
            continue
        # val can be a list (jpegs) or a single path string
        paths = val if isinstance(val, list) else [val]
        for path in paths:
            if path and os.path.exists(path):
                with open(path, "rb") as f:
                    cols[col_idx % 2].download_button(
                        label, f.read(), file_name=fname, mime=mime,
                        use_container_width=True,
                        key=f"dl_{key}_{col_idx}_{stem}"
                    )
                col_idx += 1


VIEWER3D_DIR = Path(__file__).parent / "viewer3d"
MESH_INFO = {  # mesh name -> display dimensions (W x H x D, inches)
    "tent-10ft": "121 × 121 × 132 in",
    "flag14-single": "14 ft",
    "flag14-double": "14 ft",
    "throw-4ft-3": "64 × 28 × 38 in",
    "throw-4ft-4": "64 × 29 × 43 in",
    "throw-6ft-3": "91 × 28 × 38 in",
    "throw-6ft-4": "95 × 29 × 46 in",
    "throw-8ft-3": "110 × 28 × 38 in",
    "throw-8ft-4": "109 × 29 × 43 in",
    "fitted-4ft-3-24": "51 × 31 × 27 in",
    "fitted-4ft-3-30": "49 × 32 × 31 in",
    "fitted-4ft-4-24": "51 × 31 × 27 in",
    "fitted-4ft-4-30": "49 × 32 × 31 in",
    "fitted-6ft-3": "73 × 30 × 30 in",
    "fitted-6ft-4": "73 × 30 × 30 in",
    "fitted-8ft-3": "96 × 30 × 30 in",
    "fitted-8ft-4": "96 × 30 × 30 in",
    "multi-4ft-3-24": "50 × 31 × 26 in",
    "multi-4ft-3-30": "50 × 31 × 31 in",
    "multi-4ft-4-24": "50 × 31 × 27 in",
    "multi-4ft-4-30": "50 × 31 × 31 in",
    "multi-6ft-3": "72 × 31 × 31 in",
    "multi-6ft-4": "72 × 31 × 31 in",
    "multi-8ft-3": "97 × 31 × 31 in",
    "multi-8ft-4": "97 × 31 × 31 in",
}


def _apply_gap_fill(im, npz_path):
    """Extend each UV panel's edge colors into the empty gaps between panels (uses a precomputed
    nearest-edge map shipped with the mesh), so seams/rims never sample the white gap."""
    import numpy as np
    z = np.load(npz_path)
    S = int(z["S"])
    gap = np.unpackbits(z["gap"])[:S * S].reshape(S, S).astype(bool)
    W, H = im.size
    a = np.asarray(im.convert("RGB")).copy()
    ys, xs = np.nonzero(gap)
    sy, sx = z["iy"].astype(np.int64), z["ix"].astype(np.int64)
    fy, fx = H / S, W / S
    for oy in range(int(np.ceil(fy))):
        for ox in range(int(np.ceil(fx))):
            dy = np.minimum((ys * fy).astype(np.int64) + oy, H - 1)
            dx = np.minimum((xs * fx).astype(np.int64) + ox, W - 1)
            ssy = np.minimum((sy * fy + fy / 2).astype(np.int64), H - 1)
            ssx = np.minimum((sx * fx + fx / 2).astype(np.int64), W - 1)
            a[dy, dx] = a[ssy, ssx]
    from PIL import Image
    return Image.fromarray(a)


def _proof_data_uri(path: str, max_edge: int = 2048, crop=None, fill=None) -> str:
    """Downscale the proof JPEG and return it as a data URI for the 3D viewer."""
    import base64, io
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    im = Image.open(path).convert("RGB")
    if crop:  # (left, top, right, bottom) as fractions of the page image
        w, h = im.size
        im = im.crop((int(crop[0] * w), int(crop[1] * h), int(crop[2] * w), int(crop[3] * h)))
    im.thumbnail((max_edge, max_edge))
    if fill and os.path.exists(fill):
        try:
            im = _apply_gap_fill(im, fill)
        except Exception:
            pass
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


# UV boxes of each tent side in tent-10ft.glb: (u0, u1, v_valance_bottom, v_seam, v_peak_top)
TENT_UV = {
    "front": (0.0587, 0.9408, 0.0192, 0.1751, 0.9462),
    "left":  (0.0653, 0.9355, 0.0171, 0.1757, 0.9588),
    "back":  (0.0534, 0.9466, 0.0159, 0.1756, 0.9546),
    "right": (0.0583, 0.9417, 0.0178, 0.1748, 0.9590),
}


# Printable (blue) left edge of the 10ft tent peak in the template: (inches up from page bottom, x in)
TENT_EDGE = [(14.0, 1.7), (17, 4.97), (20, 8.0), (23, 10.92), (26, 13.82), (29, 16.7), (32, 19.52), (35, 22.35),
             (38, 25.15), (41, 27.8), (44, 30.3), (47, 32.83), (50, 35.33), (53, 37.83), (56, 40.35), (59, 42.85),
             (62, 45.38), (65, 47.75), (68, 49.82), (71, 51.85), (74, 53.88), (77, 55.9), (80, 57.92), (83, 59.95),
             (86, 61.98), (86.5, 62.32), (87.03, 63.0)]


def _tent_texture_uri(path: str, crop, side: str, valance_in: float = 13.75, size: int = 2048,
                      page_h_in: float = 87.031) -> str:
    """Build the UV texture for one tent side from its flat 126 x 87 in proof JPEG.
    Plain linear mapping (no warping, so customer art is never distorted): the valance band
    (bottom 13.75 in, x 2.5..123.5) goes on the valance quad, the peak (x 1.4..124.6, above
    13.75 in) on the peak triangle. Both are padded outward so no seam shows at the edges."""
    import base64, io
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    full = Image.open(path).convert("RGB")
    W, H = full.size
    ppi, PAD = W / 126.0, 1.0
    vin = valance_in
    u0, u1, vb, vs, vt = TENT_UV[side]
    X0, X1 = u0 * size, u1 * size
    ys, yb, yt = (1 - vs) * size, (1 - vb) * size, (1 - vt) * size
    canvas = Image.new("RGB", (size, size), (128, 128, 128))
    # Peak
    ax0, ax1, ay1 = 1.4, 124.6, H / ppi
    sx, sy = (X1 - X0) / (ax1 - ax0), (ys - yt) / (ay1 - vin)
    cx0, cx1, cy0 = max(ax0 - PAD, 0), min(ax1 + PAD, 126.0), max(vin - PAD * 2, 0)
    crop_img = full.crop((int(cx0 * ppi), 0, int(cx1 * ppi), int(H - cy0 * ppi)))
    canvas.paste(crop_img.resize((int(round((cx1 - cx0) * sx)), int(round((ay1 - cy0) * sy))), Image.LANCZOS),
                 (int(round(X0 - (ax0 - cx0) * sx)), int(round(yt))))
    # Edge band: the printable triangle bows inward of the straight model edge, so art in that thin
    # band is unprinted (often white). Mirror the printable edge outward over it; nothing is stretched.
    import numpy as np
    ey = np.array([p[0] for p in TENT_EDGE])
    ex = np.array([p[1] for p in TENT_EDGE])
    arr = np.array(canvas)
    half_w, cxm = (X1 - X0) / 2.0, (X0 + X1) / 2.0
    for r in range(int(yt) + 1, int(ys)):
        t = (r - yt) / (ys - yt)
        ya = ay1 - t * (ay1 - vin)
        if ya < vin or ya > ey[-1]:
            continue
        xb = X0 + (np.interp(ya, ey, ex) - ax0) * sx      # printable left edge (canvas px)
        xs = cxm - half_w * t                             # straight model edge
        n = int(round(xb - xs))
        if n < 1:
            continue
        IN = 5   # mirror from a few px inside the edge so anti-aliased edge pixels are overwritten
        xi, xo = int(round(xb)) + IN, int(round(2 * cxm - xb)) - IN
        n = min(n + IN, xi - int(xs) + 1, 120)
        for k in range(1, n + 1):
            arr[r, xi - k] = arr[r, min(xi + k, size - 1)]
            arr[r, xo + k - 1] = arr[r, max(xo - k - 1, 0)]
    canvas = Image.fromarray(arr)
    # Valance (pasted over the peak's lower padding)
    vx0, vx1 = 2.5, 123.5
    vsx = (X1 - X0) / (vx1 - vx0)
    px0, px1 = vx0 - PAD * 0.5, vx1 + PAD * 0.5
    val = full.crop((int(px0 * ppi), int(H - vin * ppi), int(px1 * ppi), H))
    canvas.paste(val.resize((int(round((px1 - px0) * vsx)), int(round(yb - ys))), Image.LANCZOS),
                 (int(round(X0 - (vx0 - px0) * vsx)), int(round(ys))))
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _tent_side_map(n_pages: int) -> dict:
    """Which input page goes on which side of the tent (page order: Front, Right, Back, Left)."""
    if n_pages >= 4:
        return {"front": 0, "right": 1, "back": 2, "left": 3}
    if n_pages == 2:   # page 1 = Front + Back, page 2 = Right + Left
        return {"front": 0, "back": 0, "right": 1, "left": 1}
    return {"front": 0, "right": 0, "back": 0, "left": 0}   # one page = same art on all sides


def build_viewer_html(mesh: str, proofs, label: str, profile: dict = None):
    """Return the self-contained 3D viewer page (model + proof embedded) or None if unavailable."""
    import base64, json as _json
    profile = profile or {}
    proofs = proofs if isinstance(proofs, list) else [proofs]
    proofs = [p for p in proofs if p and os.path.exists(p)]
    is_flag = mesh.startswith("flag14")
    base = st.session_state.get("flag_base", "x") if is_flag else ""
    glb = VIEWER3D_DIR / (f"{mesh}-{base}.glb" if is_flag else f"{mesh}.glb")
    is_tent = mesh.startswith("tent")
    tpl = VIEWER3D_DIR / ("viewer_flag_template.html" if is_flag else "viewer_tent_template.html" if is_tent else "viewer_template.html")
    if not glb.exists() or not tpl.exists() or not proofs:
        return None
    glb_uri = "data:model/gltf-binary;base64," + base64.b64encode(glb.read_bytes()).decode()
    html = (tpl.read_text(encoding="utf-8")
            .replace("__GLB__", glb_uri)
            .replace("__PNAME__", label)
            .replace("__DIMS__", MESH_INFO.get(mesh, ""))
            .replace("__MESH__", mesh))
    if is_flag:
        # front = the proof as printed; back = side 2 (double: same page, right half) or a washed-out see-through copy (single)
        front = _proof_data_uri(proofs[0], max_edge=4096)
        if mesh.endswith("double"):
            back = front
        else:
            import base64 as _b64, io as _io
            from PIL import Image as _Im
            _im = _Im.open(proofs[0]).convert("RGB")
            _im.thumbnail((4096, 4096))
            _im = _Im.blend(_im, _Im.new("RGB", _im.size, (255, 255, 255)), 0.55)
            _buf = _io.BytesIO(); _im.save(_buf, "JPEG", quality=85)
            back = "data:image/jpeg;base64," + _b64.b64encode(_buf.getvalue()).decode()
        html = html.replace("__SIDES__", _json.dumps({"front": front, "back": back}))
    elif is_tent:
        cs = profile.get("check_size") or {}
        sides = {}
        for side, i in _tent_side_map(len(proofs)).items():
            sides[side] = _tent_texture_uri(proofs[i], None, side, page_h_in=float(cs.get('height_inch') or 87.031))
        html = html.replace("__SIDES__", _json.dumps(sides))
    else:
        html = html.replace("__JPG__", _proof_data_uri(proofs[0], fill=str(VIEWER3D_DIR / f"{mesh}.fill.npz")))
    return html


def _customerize(html: str) -> str:
    """Customer-facing version: no internal controls, no version tags, noindex, reference-only note."""
    html = html.replace("<title>3D Proof Viewer</title>", "<title>3D Proof Preview</title>\n<meta name=\"robots\" content=\"noindex,nofollow\">")
    html = html.replace("<title>Flag 3D Proof</title>", "<title>3D Proof Preview</title>\n<meta name=\"robots\" content=\"noindex,nofollow\">").replace("<h1>14ft Flag 3D Proof</h1>", "<h1>14ft Flag 3D Proof Preview</h1>")
    html = html.replace("<title>Tent 3D Proof</title>", "<title>3D Proof Preview</title>\n<meta name=\"robots\" content=\"noindex,nofollow\">")
    html = html.replace("<h1>3D Proof Viewer</h1>", "<h1>3D Proof Preview</h1>").replace("<h1>10ft Tent 3D Proof</h1>", "<h1>10ft Tent 3D Proof Preview</h1>")
    import re
    html = re.sub(r'<div class="hint">Drag to orbit[^<]*</div>', '<div class="hint">Drag to rotate · scroll or pinch to zoom</div>', html, count=1)
    css = ('<style>label.t:has(#wire),label.btn:has(#file){display:none!important}'
           '@media(max-width:560px){h1{font-size:16px}}</style>')
    disc = ('<p class="hint" style="order:99;margin:4px 0 0">3D preview for reference only. Colors, fabric drape and '
            'finishing are approximate. The approved flat proof is what we print.</p>')
    html = html.replace('<div class="w">', css + '<div class="w">' + disc, 1)
    return html


CUSTOMER_3D_BUCKET = "ws-quickproof-graphics"
CUSTOMER_3D_PREFIX = "{so}/3d/"        # key = prefix + <slug>-<token>.html  (sales order folder, like the proof JPEGs)


def publish_customer_3d(mesh: str, proofs, label: str, profile: dict, sales_order: str):
    """Build the customer page and upload it to S3. Returns (url, error)."""
    import re, secrets
    html = build_viewer_html(mesh, proofs, label, profile)
    if not html:
        return None, "3D model or proof image not found."
    html = _customerize(html)
    client = _s3()
    if not client:
        return None, "S3 is not connected."
    so = re.sub(r"[^A-Za-z0-9_-]", "", sales_order or "") or "unassigned"
    # bucket folders are named SO-<number>/ (e.g. SO-1001637/), so add the prefix to a bare number
    if so.isdigit():
        so = "SO-" + so
    elif so.upper().startswith("SO") and so[2:].lstrip("-_").isdigit():
        so = "SO-" + so[2:].lstrip("-_")
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", label or "proof").strip("-")[:60] or "proof"
    key = CUSTOMER_3D_PREFIX.format(so=so) + f"{slug}-{secrets.token_hex(4)}.html"
    try:
        client.put_object(Bucket=CUSTOMER_3D_BUCKET, Key=key, Body=html.encode("utf-8"),
                          ContentType="text/html; charset=utf-8", ContentDisposition="inline",
                          CacheControl="no-cache")
    except Exception as e:
        return None, f"Upload failed: {e}"
    from urllib.parse import quote
    region = getattr(getattr(client, "meta", None), "region_name", None) or "us-east-1"
    return f"https://{CUSTOMER_3D_BUCKET}.s3.{region}.amazonaws.com/{quote(key)}", None


def render_3d_viewer(mesh: str, proofs, label: str, profile: dict = None):
    import streamlit.components.v1 as components
    html = build_viewer_html(mesh, proofs, label, profile)
    if not html:
        st.warning(f"3D model not found: {mesh}")
        return
    components.html(html, height=700, scrolling=False)


if hasattr(st, "dialog"):
    @st.dialog("3D Proof", width="large")
    def show_3d_dialog(mesh: str, proofs, label: str, profile: dict = None):
        render_3d_viewer(mesh, proofs, label, profile)
else:
    def show_3d_dialog(mesh: str, proofs, label: str, profile: dict = None):
        with st.expander("3D Proof", expanded=True):
            render_3d_viewer(mesh, proofs, label, profile)


if hasattr(st, "dialog"):
    @st.dialog("Customer 3D link")
    def show_publish_dialog(mesh: str, proofs, label: str, profile: dict = None, default_so: str = ""):
        st.caption("Publishes a customer-facing 3D page to S3 and gives you a link to send. "
                   "Reference only - the approved flat proof governs production.")
        so = st.text_input("Sales order #", value=default_so, key="c3d_so")
        if st.button("Publish 3D page", type="primary", key="c3d_go"):
            with st.spinner("Building and uploading..."):
                url, err = publish_customer_3d(mesh, proofs, label, profile or {}, so)
            if err:
                st.error(err)
            else:
                st.success("Published. Copy the link below.")
                st.code(url, language=None)
else:
    def show_publish_dialog(*a, **k):
        st.info("Customer 3D link needs a newer Streamlit (st.dialog).")


def success_banner(operation: str):
    st.markdown(f"""
    <div style="background:rgba(34,197,94,0.1); border:1px solid rgba(34,197,94,0.3);
                border-radius:10px; padding:1rem 1.25rem; margin:1rem 0;
                display:flex; align-items:center; gap:0.75rem;">
        <div style="font-size:1.5rem;">✅</div>
        <div>
            <div style="color:#22c55e; font-weight:700; font-size:0.95rem;">Processing Complete</div>
            <div style="color:#9e9e9e; font-size:0.8rem; margin-top:2px;">{operation}</div>
        </div>
    </div>""", unsafe_allow_html=True)


# ── Sidebar ────────────────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("""
    <div style="padding:0.6rem 0 1rem 0; border-bottom:1px solid rgba(255,255,255,0.08); margin-bottom:1rem;">
        <div style="font-size:0.65rem; color:#a47bff; letter-spacing:0.14em; text-transform:uppercase; font-weight:700;">PDF AUTOMATION SUITE</div>
        <div style="font-size:0.62rem; color:#9e9e9e; margin-top:2px;">v2.0 &nbsp;·&nbsp; WS Display</div>
    </div>
    """, unsafe_allow_html=True)

    st.divider()
    st.markdown("**Poppler path**")
    poppler_path = st.text_input("Poppler bin folder", value=ws.POPPLER_BIN,
                                  help="Path to Poppler bin containing pdftocairo.exe",
                                  label_visibility="collapsed")
    ws.POPPLER_BIN = poppler_path

    st.divider()
    # S3 connection status
    _s3_client = _s3()
    if _s3_client:
        st.success("S3 ✅ connected")
    else:
        st.error("S3 ❌ no client — check secrets")
        # Show what keys are present for diagnosis
        try:
            _aws_cfg = st.secrets.get("aws", {})
            st.caption(f"aws keys: {list(_aws_cfg.keys()) if _aws_cfg else 'none'}")
        except Exception as _e:
            st.caption(f"secrets error: {_e}")

    st.divider()
    st.markdown("**Asset Directories**")
    ov_count  = len(list_s3_pdfs("overlay"))
    cp_count  = len(list_s3_pdfs("cutpath"))
    pf_count  = len(list(PROFILES_DIR.glob("*.json")))
    st.markdown(f"""
    <div style="font-size:0.78rem; color:#9e9e9e; line-height:2;">
        📂 Profiles: <b style="color:#f2f2f2;">{pf_count}</b><br>
        🖼 Overlays: <b style="color:#f2f2f2;">{ov_count}</b><br>
        ✂️ Cutpaths: <b style="color:#f2f2f2;">{cp_count}</b>
    </div>
    """, unsafe_allow_html=True)
    if ov_count == 0:
        st.caption("⚠ No overlays found in S3 (quickproof-database-2/Overlays-PDF/)")
    if cp_count == 0:
        st.caption("⚠ No cutpaths found in S3 (quickproof-database-2/Cutpaths-PDF/)")


# ── Navigation buttons ─────────────────────────────────────────────────────────
if "page" not in st.session_state:
    st.session_state.page = "run"

_cur = st.session_state.page
try:
    _nav_box = st.container(key="nav")
except TypeError:            # older Streamlit without container keys: plain container, no pill
    _nav_box = st.container()
with _nav_box:
    nav0, nav1, nav2, nav3 = st.columns([0.8, 1.2, 1.2, 1.2])
    with nav0:
        st.markdown('<div style="font-size:0.85rem;font-weight:700;letter-spacing:-0.3px;padding:0 0 0 0.9rem;margin-top:-0.45rem;line-height:2.4;">PreFlow</div>', unsafe_allow_html=True)
    with nav1:
        if st.button("▶  Run Profile", use_container_width=True, type="primary" if _cur=="run" else "secondary"):
            st.session_state.page = "run"
            st.rerun()
    with nav2:
        if st.button("🔧  Build Profile", use_container_width=True, type="primary" if _cur=="build" else "secondary"):
            st.session_state.page = "build"
            st.rerun()
    with nav3:
        if st.button("🔍  File Check", use_container_width=True, type="primary" if _cur not in ("run", "build") else "secondary"):
            st.session_state.page = "everything"
            st.rerun()

# File Check sub-menu. To add a check: one line here, plus its page at the bottom of this file.
CHECKS = [
    ("Before production", [("everything", "Check Everything", 1.45), ("preflight", "Preflight", 1.0), ("color", "Color", 0.8),
                           ("pixelation", "Pixelation", 1.05), ("fit", "Fit to Template", 1.35)]),
    ("After production", [("reprint", "Reprint Check", 1.3)]),
]
if _cur not in ("run", "build"):
    try:
        _sub_box = st.container(key="subnav")
    except TypeError:
        _sub_box = st.container()
    with _sub_box:
        _groups = st.columns([sum(c[2] for c in g[1]) for g in CHECKS])
        for _gcol, (_gname, _items) in zip(_groups, CHECKS):
            with _gcol:
                st.markdown(f'<div class="pf-subnav-k">{_gname}</div>', unsafe_allow_html=True)
                for _c, (_key, _label, _) in zip(st.columns([c[2] for c in _items]), _items):
                    with _c:
                        if st.button(_label, key="sub_" + _key, use_container_width=True, type="primary" if _cur == _key else "secondary"):
                            st.session_state.page = _key
                            st.rerun()

page = st.session_state.page

# ══════════════════════════════════════════════════════════════════════════════
# PAGE: RUN PROFILE
# ══════════════════════════════════════════════════════════════════════════════
if page == "run":
    _hero("WS Display · Production workflow", "Get every file", "press-ready", " before it reaches the floor.",
          "Pick a profile, drop the customer's art, and PreFlow proofs, finishes and flags what needs a human look.")
    all_profiles = load_all_profiles()

    if not all_profiles:
        st.info("No profiles found in the profiles/ folder. Use the **Build Profile** tab to create one.")
    else:
        st.markdown('<span class="pf-card-row"></span>', unsafe_allow_html=True)
        left, right = st.columns([1, 2])

        with left:
            st.markdown('<div style="font-size:0.72rem; color:#a47bff; text-transform:uppercase; letter-spacing:0.1em; font-weight:700; margin-bottom:0.4rem;">Select Profile</div>', unsafe_allow_html=True)
            profile_name = st.selectbox("Profile", list(all_profiles.keys()), label_visibility="collapsed")
            _, profile_data = all_profiles[profile_name]

            # Description card
            desc = profile_data.get("description", "")
            cat  = profile_data.get("category", "")
            if desc:
                st.markdown(f'<div class="info-box pf-desc"><div class="pf-desc-k">About this profile</div>{desc}</div>', unsafe_allow_html=True)

            # Profile details summary card
            _cs  = profile_data.get("check_size")
            _fin = profile_data.get("finishing")
            _ov  = profile_data.get("overlay")
            _cp  = profile_data.get("cutpath")
            _pf  = profile_data.get("preflight")
            _rows = []
            if _pf:  _rows.append(("Preflight", _pf))
            if _cs:  _rows.append(("Size check", f'{_cs.get("width_inch","")} × {_cs.get("height_inch","")} in (±{_cs.get("tolerance_inch","")})'))
            if _fin: _rows.append(("Finishing", _fin))
            if _ov:  _rows.append(("Overlay", _ov))
            if _cp:  _rows.append(("Cut path", _cp))
            if _rows:
                _icons = {"Preflight": "🔍", "Size check": "📐", "Finishing": "✨", "Overlay": "🖼", "Cut path": "✂️"}
                _detail_html = "".join(
                    f'<div class="pf-row"><span class="pf-row-k">{_icons.get(k, "")} {k}</span>'
                    f'<span class="pf-row-v">{v}</span></div>'
                    for k, v in _rows
                )
                st.markdown(f'<div class="pf-details">{_detail_html}</div>', unsafe_allow_html=True)

            # Step summary
            steps = profile_data.get("steps", [])
            st.markdown(f'<span class="pf-pill">{len(steps)} step{"s" if len(steps)!=1 else ""}</span>', unsafe_allow_html=True)
            for i, s in enumerate(steps):
                op_meta = ws.AVAILABLE_OPS.get(s["op"], {})
                label = op_meta.get("label", s["op"])
                params_str = params_summary(s)
                st.markdown(f"""
                <div class="step-card">
                    <span class="step-num">{i+1}.</span>&nbsp;
                    <span class="step-label">{label}</span>
                    <div class="step-params">{params_str}</div>
                </div>""", unsafe_allow_html=True)

        with right:
            st.markdown('<div style="font-size:0.75rem; color:#9e9e9e; text-transform:uppercase; letter-spacing:0.08em; font-weight:600; margin-bottom:0.5rem;">Upload PDF</div>', unsafe_allow_html=True)
            uploaded = st.file_uploader("Drop your PDF here", type=["pdf"], label_visibility="collapsed")

            if uploaded:
                st.markdown(f"**File:** `{uploaded.name}`  |  **Size:** {uploaded.size/1024:.1f} KB")

                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                    tmp.write(uploaded.read())
                    input_path = tmp.name

                page_info_expander(input_path)
                st.divider()

                is_recipe = profile_data.get("type") == "recipe"
                # Auto-run whenever file or profile changes
                run_key = f"{uploaded.name}|{profile_name}"
                if st.session_state.get("run_key") != run_key:
                    st.session_state.run_key    = run_key
                    st.session_state.run_result = None
                    st.session_state.run_stem   = None
                    with st.status(f"Processing {profile_name}…", expanded=True) as _status:
                        try:
                            stem = Path(uploaded.name).stem
                            if is_recipe:
                                # Pre-fetch overlay/cutpath from S3 into temp cache
                                _ov = profile_data.get("overlay") or ""
                                _cp = profile_data.get("cutpath") or ""
                                if _ov:
                                    _ov_local = fetch_pdf_from_s3(_ov, "overlay")
                                    if _ov_local:
                                        st.write(f"✅ Overlay fetched: {_ov}")
                                    else:
                                        st.write(f"⚠️ Could not fetch overlay from S3: {_ov}")
                                if _cp:
                                    _cp_local = fetch_pdf_from_s3(_cp, "cutpath")
                                    if _cp_local:
                                        st.write(f"✅ Cutpath fetched: {_cp}")
                                    else:
                                        st.write(f"⚠️ Could not fetch cutpath from S3: {_cp}")
                                _icp = profile_data.get("impose_cutpath") or ""
                                if _icp:
                                    _icp_local = fetch_pdf_from_s3(_icp, "cutpath")
                                    if _icp_local:
                                        st.write(f"✅ Impose cutpath fetched: {_icp}")
                                    else:
                                        st.write(f"⚠️ Could not fetch impose cutpath from S3: {_icp}")
                                _fin_d = profile_data.get("finishing")
                                _lcp = ((_fin_d.get("cutpath") if isinstance(_fin_d, dict) else "")
                                        or (profile_data.get("labels") or {}).get("cutpath") or "")
                                if _lcp:
                                    _lcp_local = fetch_pdf_from_s3(_lcp, "cutpath")
                                    if _lcp_local:
                                        st.write(f"✅ Label cutpath fetched: {_lcp}")
                                    else:
                                        st.write(f"⚠️ Could not fetch label cutpath from S3: {_lcp}")
                                _fcp = profile_data.get("finishing_cutpath") or ""
                                if _fcp:
                                    _fcp_local = fetch_pdf_from_s3(_fcp, "cutpath")
                                    if _fcp_local:
                                        st.write(f"✅ Finishing cutpath fetched: {_fcp}")
                                    else:
                                        st.write(f"⚠️ Could not fetch finishing cutpath from S3: {_fcp}")
                                result = ws.run_recipe(input_path, profile_data,
                                                       profiles_dir=str(PROFILES_DIR),
                                                       overlays_dir=str(OVERLAYS_DIR),
                                                       cutpaths_dir=str(CUTPATHS_DIR),
                                                       status_cb=lambda msg: st.write(msg))
                                st.session_state.run_result = result
                                st.session_state.run_stem   = stem
                            else:
                                st.write("⚙️ Running finishing profile…")
                                output_path = tempfile.mktemp(suffix=".pdf")
                                ws.run_profile(input_path, output_path, profile_data)
                                st.write("✅ Done!")
                                st.session_state.run_result = {"finished_pdf": output_path}
                                st.session_state.run_stem   = Path(uploaded.name).stem
                            _status.update(label=f"✅ {profile_name} complete!", state="complete", expanded=False)
                        except Exception as e:
                            import traceback as _tb
                            print(_tb.format_exc())
                            _status.update(label="❌ Error", state="error")
                            st.error(f"Error: {e}")

                # Always render results if they exist for this file+profile combo
                if st.session_state.get("run_result"):
                    result = st.session_state.run_result
                    # Page size check results
                    sz_results = result.get("check_size_results", [])
                    if sz_results:
                        all_pass = all(r.get("passed", True) for r in sz_results)
                        label = "✅ Page Size Check" if all_pass else "❌ Page Size Check"
                        with st.expander(label, expanded=not all_pass):
                            for r in sz_results:
                                icon = "✅" if r.get("passed", True) else "❌"
                                st.markdown(f"{icon}  {r['message']}")
                    # Template elements stay in the file and print, so warn the user
                    _fpdf = result.get("finished_pdf")
                    if _fpdf and os.path.exists(_fpdf):
                        try:
                            _tpl = ws.find_template_spot_names(_fpdf)
                        except Exception:
                            _tpl = []
                        if _tpl:
                            with st.expander("⚠️ Template Elements", expanded=True):
                                st.warning("File contains template elements: " + ", ".join(_tpl)
                                           + " — these areas will print. Remove template elements before uploading if unintended.")
                    success_banner(f"{profile_name} complete")
                    recipe_download_buttons(result, st.session_state.run_stem)
                    _mesh = profile_data.get("mesh")
                    _pj = result.get("original_jpeg")
                    _pj = _pj if isinstance(_pj, list) else ([_pj] if _pj else [])
                    if _mesh and any(p and os.path.exists(p) for p in _pj):
                        if _mesh.startswith("flag14"):
                            st.radio("Flag base", ["x", "spike"], format_func=lambda v: "X base" if v == "x" else "Spike base",
                                     horizontal=True, key="flag_base")
                        _c3a, _c3b = st.columns(2)
                        with _c3a:
                            if st.button("🧊  3D Proof", use_container_width=True, key="btn_3d_proof"):
                                show_3d_dialog(_mesh, _pj, st.session_state.run_stem or profile_name, profile_data)
                        with _c3b:
                            if st.button("🔗  Customer 3D link", use_container_width=True, key="btn_3d_link"):
                                import re as _re
                                _m = _re.search(r"\d{5,}", st.session_state.run_stem or "")
                                show_publish_dialog(_mesh, _pj, st.session_state.run_stem or profile_name,
                                                    profile_data, ("SO-" + _m.group(0)) if _m else "")


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: BUILD PROFILE  (recipe-based)
# ══════════════════════════════════════════════════════════════════════════════
elif page == "build":
    _hero("WS Display · Recipes", "Build a recipe once.", "Run it", " everywhere.",
          "Chain preflight, finishing, overlays and cutpaths into a profile PreFlow can run on every order.")
    try:
        _bcard = st.container(border=True, key="card-build")
    except TypeError:
        _bcard = st.container(border=True)
    _bcard.__enter__()

    # ── Sub-mode toggle ────────────────────────────────────────────────────────
    if "bp_mode" not in st.session_state:
        st.session_state.bp_mode = "recipe"
    _bmode = st.session_state.bp_mode
    _bm1, _bm2, _bm_sp = st.columns([1.1, 1.8, 5])
    with _bm1:
        if st.button("📋  Recipe", use_container_width=True,
                     type="primary" if _bmode == "recipe" else "secondary",
                     key="bm_recipe"):
            st.session_state.bp_mode = "recipe"
            st.rerun()
    with _bm2:
        if st.button("🔩  Finishing Profile", use_container_width=True,
                     type="primary" if _bmode == "finishing" else "secondary",
                     key="bm_finishing"):
            st.session_state.bp_mode = "finishing"
            st.rerun()
    st.markdown('<div style="margin-bottom:0.25rem;"></div>', unsafe_allow_html=True)

    # ══════════════════════════════════════════════════════════════════════════
    # FINISHING PROFILE BUILDER
    # ══════════════════════════════════════════════════════════════════════════
    if _bmode == "finishing":

        # Init session state
        for _k, _v in [("fp_steps", []), ("fp_name", "New Finishing Profile"),
                       ("fp_desc", ""), ("fp_op_type", "fixup")]:
            if _k not in st.session_state:
                st.session_state[_k] = _v

        # Load existing finishing profile
        _all_fps = {
            data.get("name", p.stem): (p, data)
            for p in sorted(PROFILES_DIR.glob("*.json"))
            if (data := json.loads(p.read_text(encoding="utf-8")))
            and data.get("type") != "recipe"
        }
        _fl1, _fl2 = st.columns([4, 1])
        with _fl1:
            _fp_load_choice = st.selectbox("Load existing finishing profile",
                                           ["— start fresh —"] + list(_all_fps.keys()),
                                           label_visibility="collapsed", key="fp_load_sel")
        with _fl2:
            if st.button("Load →", use_container_width=True, key="fp_load_btn") \
               and _fp_load_choice != "— start fresh —":
                _, _fpdata = _all_fps[_fp_load_choice]
                st.session_state.fp_name  = _fpdata.get("name", "")
                st.session_state.fp_desc  = _fpdata.get("description", "")
                st.session_state.fp_steps = _fpdata.get("steps", [])
                st.rerun()

        st.divider()

        # Name / Description
        _fn1, _fn2 = st.columns([1, 2])
        with _fn1:
            st.session_state.fp_name = st.text_input(
                "Profile Name", value=st.session_state.fp_name, key="fp_name_inp")
        with _fn2:
            st.session_state.fp_desc = st.text_input(
                "Description",  value=st.session_state.fp_desc, key="fp_desc_inp")

        st.markdown('<div style="margin-top:0.4rem;"></div>', unsafe_allow_html=True)

        # ── Two-column builder ─────────────────────────────────────────────────
        _add_col, _steps_col = st.columns([1, 1.2])

        with _add_col:
            st.markdown(
                '<div style="font-size:0.68rem; color:#a47bff; text-transform:uppercase;'
                'letter-spacing:0.12em; font-weight:700; margin-bottom:0.6rem;">➕ Add Step</div>',
                unsafe_allow_html=True
            )
            _ta, _tb = st.columns(2)
            with _ta:
                if st.button("🔧 Fixup", use_container_width=True, key="fp_t_fixup",
                             type="primary" if st.session_state.fp_op_type == "fixup" else "secondary"):
                    st.session_state.fp_op_type = "fixup"
                    st.rerun()
            with _tb:
                if st.button("🔍 Check", use_container_width=True, key="fp_t_check",
                             type="primary" if st.session_state.fp_op_type == "check" else "secondary"):
                    st.session_state.fp_op_type = "check"
                    st.rerun()

            _catalog = ws.AVAILABLE_OPS if st.session_state.fp_op_type == "fixup" else ws.AVAILABLE_CHECKS
            _cats    = sorted({v["category"] for v in _catalog.values()})
            _sel_cat = st.selectbox("Category", ["All"] + _cats, key="fp_cat_sel")

            _ops_filtered = {k: v for k, v in _catalog.items()
                             if _sel_cat == "All" or v["category"] == _sel_cat}
            _op_ids    = list(_ops_filtered.keys())
            _op_labels = [_ops_filtered[k]["label"] for k in _op_ids]

            if not _op_ids:
                st.caption("No operations in this category.")
            else:
                _sel_op_idx = st.selectbox("Operation", range(len(_op_ids)),
                                           format_func=lambda i: _op_labels[i],
                                           key="fp_op_sel")
                _sel_op_id   = _op_ids[_sel_op_idx]
                _sel_op_meta = _ops_filtered[_sel_op_id]
                st.markdown(
                    f'<div style="font-size:0.71rem; color:#9e9e9e; margin-bottom:0.35rem;">'
                    f'{_sel_op_meta.get("description","")}</div>',
                    unsafe_allow_html=True
                )

                # Dynamic param inputs
                _pvals = {}
                for _pm in _sel_op_meta.get("params", []):
                    _pk = f"fp_p_{_sel_op_id}_{_pm['name']}"
                    if _pm["type"] == "float":
                        _pvals[_pm["name"]] = st.number_input(
                            _pm["label"], value=float(_pm.get("default", 0.0)),
                            step=float(_pm.get("step", 0.01)), format="%.4f", key=_pk)
                    elif _pm["type"] == "int":
                        _pvals[_pm["name"]] = int(st.number_input(
                            _pm["label"], value=int(_pm.get("default", 0)), step=1, key=_pk))
                    elif _pm["type"] == "select":
                        _opts = _pm["options"]
                        _def_idx = _opts.index(_pm["default"]) if _pm.get("default") in _opts else 0
                        _pvals[_pm["name"]] = st.selectbox(_pm["label"], _opts, index=_def_idx, key=_pk)
                    elif _pm["type"] == "bool":
                        _pvals[_pm["name"]] = st.checkbox(
                            _pm["label"], value=bool(_pm.get("default", False)), key=_pk)
                    else:
                        _pvals[_pm["name"]] = st.text_input(
                            _pm["label"], value=str(_pm.get("default", "")), key=_pk)

                _btn_lbl = ("🔧 Add Fixup Step" if st.session_state.fp_op_type == "fixup"
                            else "🔍 Add Check Step")
                if st.button(_btn_lbl, use_container_width=True, type="primary", key="fp_add_btn"):
                    _new_step = {"op": _sel_op_id}
                    if st.session_state.fp_op_type == "check":
                        _new_step["type"] = "check"
                    if _pvals:
                        _new_step["params"] = _pvals
                    st.session_state.fp_steps.append(_new_step)
                    st.rerun()

        with _steps_col:
            st.markdown(
                '<div style="font-size:0.68rem; color:#a47bff; text-transform:uppercase;'
                'letter-spacing:0.12em; font-weight:700; margin-bottom:0.6rem;">📋 Profile Steps</div>',
                unsafe_allow_html=True
            )
            if not st.session_state.fp_steps:
                st.caption("No steps yet — add one from the left.")
            else:
                for _si, _step in enumerate(st.session_state.fp_steps):
                    _is_chk   = _step.get("type") == "check"
                    _cat_ref  = ws.AVAILABLE_CHECKS if _is_chk else ws.AVAILABLE_OPS
                    _sm       = _cat_ref.get(_step["op"], {})
                    _slabel   = _sm.get("label", _step["op"])
                    _badge_c  = "#a47bff" if _is_chk else "#f97316"
                    _badge_t  = "CHECK"   if _is_chk else "FIXUP"
                    _pstr     = (", ".join(f"{k}={v}" for k, v in _step["params"].items())
                                 if _step.get("params") else "")
                    _rc1, _rup, _rdn, _rc2 = st.columns([6, 0.6, 0.6, 0.7])
                    with _rc1:
                        st.markdown(
                            f'<div style="background:#3d3d3d;border-radius:6px;padding:7px 11px;'
                            f'margin-bottom:5px;border-left:3px solid {_badge_c};">'
                            f'<span style="font-size:0.60rem;color:{_badge_c};text-transform:uppercase;'
                            f'font-weight:700;letter-spacing:0.1em;">{_badge_t}</span>'
                            f'<span style="font-size:0.72rem;color:#f2f2f2;margin-left:8px;font-weight:600;">'
                            f'{_si+1}. {_slabel}</span>'
                            + (f'<div style="font-size:0.64rem;color:#9e9e9e;margin-top:2px;">{_pstr}</div>'
                               if _pstr else "")
                            + "</div>",
                            unsafe_allow_html=True
                        )
                    with _rup:
                        if st.button("↑", key=f"fp_up_{_si}", help="Move up",
                                     type="primary", disabled=_si == 0):
                            _s = st.session_state.fp_steps
                            _s[_si - 1], _s[_si] = _s[_si], _s[_si - 1]
                            st.rerun()
                    with _rdn:
                        if st.button("↓", key=f"fp_dn_{_si}", help="Move down",
                                     type="primary",
                                     disabled=_si == len(st.session_state.fp_steps) - 1):
                            _s = st.session_state.fp_steps
                            _s[_si + 1], _s[_si] = _s[_si], _s[_si + 1]
                            st.rerun()
                    with _rc2:
                        if st.button("✕", key=f"fp_rm_{_si}", help="Remove",
                                     type="primary"):
                            st.session_state.fp_steps.pop(_si)
                            st.rerun()

            st.markdown('<div style="margin-top:0.7rem;"></div>', unsafe_allow_html=True)
            _fsv, _fcl = st.columns([3, 1])
            with _fsv:
                if st.button("💾  Save Profile", use_container_width=True, key="fp_save_btn",
                             disabled=not st.session_state.fp_steps):
                    if not st.session_state.fp_name.strip():
                        st.error("Give the profile a name first.")
                    else:
                        _saved = save_profile_to_disk({
                            "name":        st.session_state.fp_name.strip(),
                            "description": st.session_state.fp_desc.strip(),
                            "steps":       st.session_state.fp_steps,
                        })
                        st.success(f"Saved → {_saved.name}")
            with _fcl:
                if st.button("🗑  Clear", use_container_width=True, key="fp_clear_btn"):
                    st.session_state.fp_steps = []
                    st.session_state.fp_name  = "New Finishing Profile"
                    st.session_state.fp_desc  = ""
                    st.rerun()

        # ── Test run ─────────────────────────────────────────────────────────
        if st.session_state.fp_steps:
            st.divider()
            st.markdown("#### Test Run")
            _fp_up = st.file_uploader("Upload a PDF to test this profile",
                                      type=["pdf"], key="fp_test_up")
            if _fp_up:
                _fptest_key = f"fptest|{_fp_up.name}|{st.session_state.fp_name}"
                if st.session_state.get("fptest_key") != _fptest_key:
                    st.session_state.fptest_key    = _fptest_key
                    st.session_state.fptest_result = None

                if st.button("▶  Test Profile", use_container_width=True, key="fp_run_btn"):
                    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as _ti:
                        _ti.write(_fp_up.read())
                        _t_in = _ti.name
                    _t_out = tempfile.mktemp(suffix=".pdf")
                    with st.spinner("Running profile…"):
                        try:
                            _fpr = ws.run_profile(_t_in, _t_out, {
                                "name":  st.session_state.fp_name,
                                "steps": st.session_state.fp_steps,
                            })
                            st.session_state.fptest_result = _fpr
                        except Exception as _fpe:
                            st.error(f"❌ {_fpe}")

                if st.session_state.get("fptest_result"):
                    _fpr = st.session_state.fptest_result
                    success_banner("Profile test complete")
                    _fp_out = _fpr.get("output_path")
                    if _fp_out and Path(_fp_out).exists():
                        _stem = Path(_fp_up.name).stem
                        st.download_button(
                            "⬇  Download Finished PDF",
                            data=open(_fp_out, "rb").read(),
                            file_name=f"{_stem}_finished.pdf",
                            mime="application/pdf",
                            use_container_width=True,
                            key="fp_dl_btn",
                        )
                    _chk_res = _fpr.get("check_results", [])
                    if _chk_res:
                        st.markdown("**Check Results:**")
                        for _chk in _chk_res:
                            _all_pass = all(r.get("passed", True) for r in _chk["results"])
                            with st.expander(f"{'✅' if _all_pass else '❌'}  {_chk['label']}"):
                                for _cr in _chk["results"]:
                                    st.markdown(
                                        f"{'✅' if _cr.get('passed', True) else '❌'}  {_cr['message']}")

        st.stop()   # don't render recipe builder below

    # ═══════════════════════════════════════════════════════════════════════════
    # RECIPE BUILDER (existing)
    # ═══════════════════════════════════════════════════════════════════════════

    # ── Discover available assets ──────────────────────────────────────────────
    finishing_profiles = {
        data.get("name", p.stem): p.stem
        for p in sorted(PROFILES_DIR.glob("*.json"))
        if (data := json.loads(p.read_text(encoding="utf-8")))
        and data.get("type") != "recipe"   # don't nest recipes
    }
    overlay_files  = ["— none —"] + list_s3_pdfs("overlay")
    cutpath_files  = ["— none —"] + list_s3_pdfs("cutpath")
    finishing_opts = ["— none —"] + list(finishing_profiles.keys())

    # ── Session state ──────────────────────────────────────────────────────────
    for k, v in [("rb_name","New Recipe"), ("rb_desc",""), ("rb_preflight","60-50-50-100"),
                 ("rb_finishing","— none —"), ("rb_finishing_dict", None),
                 ("rb_overlay","— none —"),
                 ("rb_cutpath","— none —"), ("rb_impose_cutpath","— none —"),
                 ("rb_check_size", True),
                 ("rb_width", 0.0), ("rb_height", 0.0), ("rb_tol", 0.1),
                 ("rb_labels", None), ("rb_impose_draft", None),
                 ("rb_impose_loaded_from", None), ("rb_file_stem", "")]:
        if k not in st.session_state:
            st.session_state[k] = v

    # ── Load existing recipe ───────────────────────────────────────────────────
    all_recipes = {
        data.get("name", p.stem): (p, data)
        for p in sorted(PROFILES_DIR.glob("*.json"))
        if (data := json.loads(p.read_text(encoding="utf-8")))
        and data.get("type") == "recipe"
    }
    load_opts = ["— start fresh —"] + list(all_recipes.keys())
    load_choice = st.selectbox("Load existing recipe", load_opts,
                               label_visibility="collapsed")

    # Reset all fields when user selects "— start fresh —"
    if load_choice == "— start fresh —" and st.session_state.get("rb_last_load") not in (None, "— start fresh —"):
        st.session_state.rb_last_load = "— start fresh —"
        for _k, _v in [("rb_name","New Recipe"), ("rb_desc",""), ("rb_preflight","60-50-50-100"),
                       ("rb_finishing","— none —"), ("rb_finishing_dict", None),
                       ("rb_overlay","— none —"), ("rb_cutpath","— none —"),
                       ("rb_check_size", False), ("rb_width", 0.0), ("rb_height", 0.0), ("rb_tol", 0.1),
                       ("rb_labels", None), ("rb_impose_draft", None), ("rb_impose_loaded_from", None),
                       ("rb_file_stem", "")]:
            st.session_state[_k] = _v
        st.rerun()

    # Auto-load whenever the dropdown selection changes
    if load_choice != "— start fresh —" and st.session_state.get("rb_last_load") != load_choice:
        st.session_state.rb_last_load = load_choice
        _rpath, rdata = all_recipes[load_choice]
        st.session_state.rb_file_stem = _rpath.stem
        _ = _rpath
        st.session_state.rb_name       = rdata.get("name", "")
        st.session_state.rb_desc       = rdata.get("description", "")
        # normalise legacy keys
        _pf_raw = rdata.get("preflight") or "60-50-50-100"
        _pf_map = {"100k": "60-50-50-100", "75x3": "75-75-75-100"}
        st.session_state.rb_preflight  = _pf_map.get(_pf_raw, _pf_raw)
        # Map stored finishing back to display
        fin_raw = rdata.get("finishing", "")
        if isinstance(fin_raw, dict):
            # Auto-generated dict finishing (hem, thru-cut, etc.)
            st.session_state.rb_finishing_dict = fin_raw
            st.session_state.rb_finishing      = "— none —"
        else:
            st.session_state.rb_finishing_dict = None
            fin_name = next((n for n, s in finishing_profiles.items() if s == fin_raw), "— none —")
            st.session_state.rb_finishing      = fin_name
        # Case-insensitive match for overlay/cutpath filenames
        _ov_raw = rdata.get("overlay") or ""
        _cp_raw = rdata.get("cutpath") or ""
        ov_map  = {f.lower(): f for f in overlay_files}
        cp_map  = {f.lower(): f for f in cutpath_files}
        st.session_state.rb_overlay = ov_map.get(_ov_raw.lower(), "— none —")
        st.session_state.rb_cutpath = cp_map.get(_cp_raw.lower(), "— none —")
        _icp_raw = rdata.get("impose_cutpath") or ""
        st.session_state.rb_impose_cutpath = cp_map.get(_icp_raw.lower(), "— none —")
        _sz = rdata.get("check_size") or {}
        st.session_state.rb_check_size = bool(_sz)
        st.session_state.rb_width      = float(_sz.get("width_inch", 0.0))
        st.session_state.rb_height     = float(_sz.get("height_inch", 0.0))
        st.session_state.rb_tol        = float(_sz.get("tolerance_inch", 1.0))
        # Top-level labels (works alongside any finishing type)
        st.session_state.rb_labels     = rdata.get("labels") or None
        st.rerun()

    st.divider()

    # ── Recipe fields ──────────────────────────────────────────────────────────
    nm_col, desc_col = st.columns([1, 2])
    with nm_col:
        st.text_input("Recipe Name", key="rb_name")
    with desc_col:
        st.text_input("Description", key="rb_desc")


    st.markdown('<div style="margin-top:1rem;"></div>', unsafe_allow_html=True)

    def _stage_header(icon, label, tooltip=""):
        st.markdown(
            f'<div style="font-size:0.68rem; color:#a47bff; text-transform:uppercase; '
            f'letter-spacing:0.12em; font-weight:700; margin-bottom:0.3rem;">{icon} {label}</div>',
            unsafe_allow_html=True
        )

    c_pf, c_fin, c_ov, c_cp = st.columns(4)

    with c_pf:
        _stage_header("🔍", "Preflight", "Black ink standard")
        st.selectbox(
            "Preflight", ["60-50-50-100", "75-75-75-100", "— skip —"],
            key="rb_preflight", label_visibility="collapsed",
            help="60-50-50-100 = WS Display standard · 75-75-75-100 = rich black"
        )
        st.markdown(
            '<div style="font-size:0.72rem; color:#9e9e9e; margin-top:0.3rem;">'
            '60-50-50-100 = WS standard<br>75-75-75-100 = rich black</div>',
            unsafe_allow_html=True
        )

    with c_fin:
        _stage_header("⚙️", "Finishing", "Python finishing profile")
        st.selectbox("Finishing", finishing_opts, key="rb_finishing", label_visibility="collapsed")
        if st.session_state.rb_finishing != "— none —":
            _sel_fin_stem = finishing_profiles.get(st.session_state.rb_finishing, "")
            st.markdown(
                f'<div style="font-size:0.72rem; color:#9e9e9e; margin-top:0.3rem;">'
                f'{_sel_fin_stem}.json</div>',
                unsafe_allow_html=True
            )
            # ── Impose profile editor ─────────────────────────────────────────
            _sel_fin_path = PROFILES_DIR / f"{_sel_fin_stem}.json"
            if _sel_fin_path.exists():
                _sel_fin_data = json.loads(_sel_fin_path.read_text(encoding="utf-8"))
                if _sel_fin_data.get("type") == "impose":
                    # Load into draft when switching profiles
                    if st.session_state.get("rb_impose_loaded_from") != _sel_fin_stem:
                        st.session_state.rb_impose_draft       = copy.deepcopy(_sel_fin_data)
                        st.session_state.rb_impose_loaded_from = _sel_fin_stem
                    _imp = st.session_state.rb_impose_draft or {}
                    with st.expander("⚙️ Edit impose settings", expanded=False):
                        # Output sheet size
                        _osz = _imp.get("output_size_in", [90, 106])
                        _oi1, _oi2 = st.columns(2)
                        with _oi1:
                            _out_w = st.number_input("Sheet width (in)", value=float(_osz[0]),
                                                     min_value=1.0, step=0.5, key="imp_out_w")
                        with _oi2:
                            _out_h = st.number_input("Sheet height (in)", value=float(_osz[1]),
                                                     min_value=1.0, step=0.5, key="imp_out_h")
                        _imp["output_size_in"] = [_out_w, _out_h]

                        # Per-panel editors
                        _PANEL_DOTS = ["🔴", "🟢", "🔵", "🟠", "🟣", "🩵"]
                        _panels = list(_imp.get("panels", []))
                        _new_panels = []
                        for _pi, _pan in enumerate(_panels):
                            _pname = _pan.get("name", f"Panel {_pi+1}")
                            _dot   = _PANEL_DOTS[_pi % len(_PANEL_DOTS)]
                            with st.expander(f"{_dot} {_pname}", expanded=True):
                                _pn_col, _pr_col = st.columns([2, 1])
                                with _pn_col:
                                    _new_pname = st.text_input("Name", value=_pname,
                                                               key=f"imp_p{_pi}_name")
                                with _pr_col:
                                    _rot_opts = [0, 90, 180, 270]
                                    _rot_cur  = int(_pan.get("rotate", 0))
                                    _new_rot  = st.selectbox(
                                        "Rotation (°)", _rot_opts,
                                        index=_rot_opts.index(_rot_cur) if _rot_cur in _rot_opts else 0,
                                        key=f"imp_p{_pi}_rot",
                                        help="CCW degrees. 270 = -90° (most common for throws)"
                                    )
                                st.markdown(
                                    '<div style="font-size:0.72rem;color:#9e9e9e;margin-bottom:2px;">'
                                    'Source crop — inches from lower-left of artwork</div>',
                                    unsafe_allow_html=True
                                )
                                _src = _pan.get("src_in", [0, 0, 1, 1])
                                _s1, _s2, _s3, _s4 = st.columns(4)
                                with _s1:
                                    _sx = st.number_input("X", value=float(_src[0]), step=0.25, format="%.3f", key=f"imp_p{_pi}_sx")
                                with _s2:
                                    _sy = st.number_input("Y", value=float(_src[1]), step=0.25, format="%.3f", key=f"imp_p{_pi}_sy")
                                with _s3:
                                    _sw = st.number_input("W", value=float(_src[2]), step=0.25, format="%.3f", key=f"imp_p{_pi}_sw")
                                with _s4:
                                    _sh = st.number_input("H", value=float(_src[3]), step=0.25, format="%.3f", key=f"imp_p{_pi}_sh")
                                st.markdown(
                                    '<div style="font-size:0.72rem;color:#9e9e9e;margin-bottom:2px;">'
                                    'Destination — inches from lower-left of output sheet</div>',
                                    unsafe_allow_html=True
                                )
                                _dst = _pan.get("dst_in", [0, 0, 1, 1])
                                _d1, _d2, _d3, _d4 = st.columns(4)
                                with _d1:
                                    _dx = st.number_input("X", value=float(_dst[0]), step=0.25, format="%.3f", key=f"imp_p{_pi}_dx")
                                with _d2:
                                    _dy = st.number_input("Y", value=float(_dst[1]), step=0.25, format="%.3f", key=f"imp_p{_pi}_dy")
                                with _d3:
                                    _dw = st.number_input("W", value=float(_dst[2]), step=0.25, format="%.3f", key=f"imp_p{_pi}_dw")
                                with _d4:
                                    _dh = st.number_input("H", value=float(_dst[3]), step=0.25, format="%.3f", key=f"imp_p{_pi}_dh")
                                _new_panels.append({
                                    **_pan,
                                    "name":   _new_pname,
                                    "src_in": [_sx, _sy, _sw, _sh],
                                    "dst_in": [_dx, _dy, _dw, _dh],
                                    "rotate": int(_new_rot),
                                })
                        _imp["panels"] = _new_panels
                        st.session_state.rb_impose_draft = _imp

                        # ── Source crop preview ──────────────────────────────
                        st.divider()
                        st.markdown(
                            '<div style="font-size:0.8rem;color:#9e9e9e;margin-bottom:4px;">'
                            '👁 Preview source crops</div>',
                            unsafe_allow_html=True
                        )
                        _prev_up = st.file_uploader(
                            "Upload source artwork PDF to see crop regions",
                            type=["pdf"], key="imp_preview_pdf",
                            label_visibility="collapsed"
                        )
                        if _prev_up:
                            import tempfile, io
                            _prev_tmp = tempfile.mktemp(suffix=".pdf")
                            with open(_prev_tmp, "wb") as _pf:
                                _pf.write(_prev_up.read())
                            _prev_jpg = tempfile.mktemp(suffix=".jpg")
                            try:
                                ws.preview_impose_crops(
                                    _prev_tmp,
                                    st.session_state.rb_impose_draft.get("panels", []),
                                    _prev_jpg
                                )
                                st.image(_prev_jpg,
                                         caption="Source artwork — crop regions per panel",
                                         use_container_width=True)
                            except Exception as _pe:
                                st.warning(f"Preview failed: {_pe}")

                        # Add / remove panels
                        _add_col, _rem_col = st.columns(2)
                        with _add_col:
                            if st.button("➕ Add panel", key="imp_add_panel"):
                                _imp["panels"].append({
                                    "name": f"panel_{len(_new_panels)+1}",
                                    "src_in": [0, 0, 10, 10],
                                    "dst_in": [0, 0, 10, 10],
                                    "rotate": 0
                                })
                                st.rerun()
                        with _rem_col:
                            if len(_new_panels) > 1 and st.button("➖ Remove last", key="imp_rem_panel"):
                                _imp["panels"] = _imp["panels"][:-1]
                                st.rerun()

                        # Save as new finishing profile
                        st.divider()
                        _save_col1, _save_col2, _save_col3 = st.columns([3, 1, 1])
                        with _save_col1:
                            _imp_save_name = st.text_input(
                                "Save as finishing profile",
                                value=_imp.get("name", _sel_fin_stem),
                                key="imp_save_name",
                                help="Enter a new name to duplicate, or same name to overwrite"
                            )
                        with _save_col2:
                            st.markdown('<div style="margin-top:1.65rem;"></div>', unsafe_allow_html=True)
                            if st.button("💾 Save", key="imp_save_btn"):
                                _imp_to_save = copy.deepcopy(_imp)
                                _imp_to_save["name"] = _imp_save_name
                                _imp_to_save["type"] = "impose"
                                _save_path = PROFILES_DIR / f"{_imp_save_name}.json"
                                _save_path.write_text(
                                    json.dumps(_imp_to_save, indent=2), encoding="utf-8"
                                )
                                st.success(f"Saved: {_imp_save_name}.json")
                                st.session_state.rb_impose_loaded_from = None
                                st.rerun()
                        with _save_col3:
                            st.markdown('<div style="margin-top:1.65rem;"></div>', unsafe_allow_html=True)
                            _dl_imp = copy.deepcopy(_imp)
                            _dl_imp["name"] = _imp_save_name
                            _dl_imp["type"] = "impose"
                            st.download_button(
                                "⬇️ JSON",
                                data=json.dumps(_dl_imp, indent=2),
                                file_name=f"{_imp_save_name}.json",
                                mime="application/json",
                                key="imp_dl_btn",
                                help="Download this profile as JSON — commit it to GitHub to make it permanent",
                                use_container_width=True,
                            )
            # Impose cutpath selector — shown whenever an impose finishing is selected
            st.markdown(
                '<div style="font-size:0.72rem; color:#9e9e9e; margin-top:0.5rem;">✂️ Impose Cutpath</div>',
                unsafe_allow_html=True
            )
            st.selectbox(
                "Impose Cutpath", cutpath_files, key="rb_impose_cutpath",
                label_visibility="collapsed",
                help="Full-sheet cutpath PDF positioned for the imposed layout. Stamped on top of the artwork after imposition."
            )
        else:
            # Inline finishing type selector — lets user pick flag_label without duplicating a profile
            _inline_types = ["— none —", "flag_label"]
            _cur_inline = (st.session_state.rb_finishing_dict or {}).get("type", "— none —") \
                          if st.session_state.get("rb_finishing_dict") else "— none —"
            _inline_sel = st.selectbox(
                "Inline type", _inline_types,
                index=_inline_types.index(_cur_inline) if _cur_inline in _inline_types else 0,
                key="rb_inline_ftype", label_visibility="collapsed"
            )
            if _inline_sel == "flag_label" and _cur_inline != "flag_label":
                # Initialize a default flag_label dict
                st.session_state.rb_finishing_dict = {
                    "type": "flag_label",
                    "placeholder": "ORDER #00000",
                    "labels": [
                        {"anchor": "LowerLeft",  "x_pt": 5.0,  "y_pt": 160.0, "rotation": 90, "size": 24.0},
                        {"anchor": "LowerRight", "x_pt": -5.0, "y_pt": 160.0, "rotation": 90, "size": 24.0},
                    ],
                    "cutpath": ""
                }
                st.rerun()
            elif _inline_sel == "— none —" and _cur_inline == "flag_label":
                st.session_state.rb_finishing_dict = None
                st.rerun()
        if st.session_state.get("rb_finishing_dict"):
            _fd    = st.session_state.rb_finishing_dict
            _ftype = _fd.get("type","")
            _top   = _fd.get("top_inch", 0)
            _bot   = _fd.get("bottom_inch", 0)
            _label = f"{_ftype} · {_top}\" ↑ / {_bot}\" ↓" if _top or _bot else _ftype
            st.markdown(
                f'<div style="font-size:0.72rem; color:#4ade80; margin-top:0.3rem;">⚙️ {_label}</div>',
                unsafe_allow_html=True
            )
            if _ftype == "flag_label":
                _ph_val = st.text_input(
                    "Order label text",
                    value=_fd.get("placeholder", "ORDER #00000"),
                    key="rb_flag_placeholder",
                    help="Placeholder text printed on the flag edge labels (e.g. ORDER #12345)"
                )
                _updated_fd = dict(_fd)
                _changed = False
                if _ph_val != _fd.get("placeholder", "ORDER #00000"):
                    _updated_fd["placeholder"] = _ph_val
                    _changed = True
                # ── Per-label position editor ───────────────────────────────
                _labels = list(_fd.get("labels", []))
                if _labels:
                    with st.expander("📍 Label positions", expanded=False):
                        _new_labels = []
                        for _li, _lbl in enumerate(_labels):
                            _anc = _lbl.get("anchor", f"Label {_li+1}")
                            st.markdown(
                                f'<div style="font-size:0.72rem;color:#9e9e9e;margin-bottom:4px;">'
                                f'{"⬅" if _anc=="LowerLeft" else "➡"} {_anc}</div>',
                                unsafe_allow_html=True
                            )
                            _c1, _c2, _c3, _c4 = st.columns(4)
                            with _c1:
                                _new_x = st.number_input(
                                    "X offset (pt)", value=float(_lbl.get("x_pt", 5)),
                                    step=1.0, key=f"rb_lbl_{_li}_x",
                                    help="Distance from edge in points (negative = from right)"
                                )
                            with _c2:
                                _new_y = st.number_input(
                                    "Y from bottom (pt)", value=float(_lbl.get("y_pt", 185)),
                                    step=1.0, key=f"rb_lbl_{_li}_y",
                                    help="Distance up from page bottom in points"
                                )
                            with _c3:
                                _new_sz = st.number_input(
                                    "Font size (pt)", value=float(_lbl.get("size", 28)),
                                    min_value=6.0, max_value=72.0, step=1.0,
                                    key=f"rb_lbl_{_li}_sz"
                                )
                            with _c4:
                                _new_rot = st.number_input(
                                    "Rotation (°)", value=int(_lbl.get("rotation", 90)),
                                    min_value=0, max_value=270, step=90,
                                    key=f"rb_lbl_{_li}_rot",
                                    help="0 = normal left-to-right, 90 = vertical (for flag edges)"
                                )
                            _new_lbl = {**_lbl, "x_pt": _new_x, "y_pt": _new_y,
                                        "size": _new_sz, "rotation": int(_new_rot)}
                            _new_labels.append(_new_lbl)
                            if _new_lbl != _lbl:
                                _changed = True
                        if _changed:
                            _updated_fd["labels"] = _new_labels
                if _changed:
                    st.session_state.rb_finishing_dict = _updated_fd

    with c_ov:
        _stage_header("🖼", "Overlay", "Template overlay PDF")
        st.selectbox("Overlay", overlay_files, key="rb_overlay", label_visibility="collapsed")
    with c_cp:
        _stage_header("✂️", "Cutpath", "Die cut path PDF")
        st.selectbox("Cutpath", cutpath_files, key="rb_cutpath", label_visibility="collapsed")

    # ── Page size check ────────────────────────────────────────────────────────
    st.markdown('<div style="margin-top:0.75rem;"></div>', unsafe_allow_html=True)
    _chk_header, _chk_rest = st.columns([1, 3])
    with _chk_header:
        st.checkbox("📐  Check page size", key="rb_check_size")
    if st.session_state.rb_check_size:
        with _chk_rest:
            _sz1, _sz2, _sz3 = st.columns(3)
            with _sz1:
                st.number_input("Width (in)", min_value=0.0, step=0.25, format="%.2f", key="rb_width")
            with _sz2:
                st.number_input("Height (in)", min_value=0.0, step=0.25, format="%.2f", key="rb_height")
            with _sz3:
                st.number_input("Tolerance (in)", min_value=0.0, step=0.05, format="%.2f", key="rb_tol")

    # ── Order Labels (independent of finishing type) ───────────────────────────
    st.markdown('<div style="margin-top:0.75rem;"></div>', unsafe_allow_html=True)
    _lbl_hdr, _lbl_rest = st.columns([1, 3])
    with _lbl_hdr:
        _lbl_on = st.checkbox("🏷  Order labels", key="rb_labels_on",
                              value=bool(st.session_state.get("rb_labels")))
    if _lbl_on:
        if not st.session_state.get("rb_labels"):
            st.session_state.rb_labels = {
                "placeholder": "ORDER #00000",
                "labels": [
                    {"anchor": "LowerLeft",  "x_pt": 5.0,  "y_pt": 160.0, "rotation": 90, "size": 24.0},
                    {"anchor": "LowerRight", "x_pt": -5.0, "y_pt": 160.0, "rotation": 90, "size": 24.0},
                ],
                "cutpath": ""
            }
        with _lbl_rest:
            _lc = st.session_state.rb_labels
            _lc_changed = False
            _new_lc = dict(_lc)
            _ph = st.text_input("Order label text", value=_lc.get("placeholder", "ORDER #00000"),
                                key="rb_lbl_placeholder",
                                help="Text stamped on each label (e.g. ORDER #12345)")
            if _ph != _lc.get("placeholder", "ORDER #00000"):
                _new_lc["placeholder"] = _ph; _lc_changed = True
            _lcp = st.selectbox("Finishing cutpath (flag shape mask)",
                                ["— none —"] + [f for f in cutpath_files if f != "— none —"],
                                index=0 if not _lc.get("cutpath") else
                                      next((i+1 for i,f in enumerate(
                                          [x for x in cutpath_files if x != "— none —"])
                                          if f == _lc.get("cutpath")), 0),
                                key="rb_lbl_cutpath",
                                help="Flag-shaped mask PDF stamped before labels (leave blank for non-flag products)")
            _new_cp = _lcp if _lcp != "— none —" else ""
            if _new_cp != _lc.get("cutpath", ""):
                _new_lc["cutpath"] = _new_cp; _lc_changed = True
            with st.expander("📍 Label positions", expanded=False):
                _new_lbls = []
                for _li, _lbl in enumerate(_lc.get("labels", [])):
                    _anc = _lbl.get("anchor", f"Label {_li+1}")
                    st.markdown(
                        f'<div style="font-size:0.72rem;color:#9e9e9e;margin-bottom:4px;">'
                        f'{"⬅" if _anc=="LowerLeft" else "➡"} {_anc}</div>',
                        unsafe_allow_html=True)
                    _lc1, _lc2, _lc3, _lc4 = st.columns(4)
                    with _lc1:
                        _nx = st.number_input("X offset (pt)", value=float(_lbl.get("x_pt", 5)),
                                              step=1.0, key=f"rb_tl_{_li}_x")
                    with _lc2:
                        _ny = st.number_input("Y from bottom (pt)", value=float(_lbl.get("y_pt", 160)),
                                              step=1.0, key=f"rb_tl_{_li}_y")
                    with _lc3:
                        _ns = st.number_input("Font size (pt)", value=float(_lbl.get("size", 24)),
                                              min_value=6.0, max_value=72.0, step=1.0,
                                              key=f"rb_tl_{_li}_sz")
                    with _lc4:
                        _nr = st.number_input("Rotation (°)", value=int(_lbl.get("rotation", 90)),
                                              min_value=0, max_value=270, step=90,
                                              key=f"rb_tl_{_li}_rot",
                                              help="0=horizontal, 90=vertical")
                    _nl = {**_lbl, "x_pt": _nx, "y_pt": _ny, "size": _ns, "rotation": int(_nr)}
                    _new_lbls.append(_nl)
                    if _nl != _lbl: _lc_changed = True
                if _lc_changed: _new_lc["labels"] = _new_lbls
            if _lc_changed:
                st.session_state.rb_labels = _new_lc
    else:
        if st.session_state.get("rb_labels"):
            st.session_state.rb_labels = None

    # ── Upload new overlay / cutpath ───────────────────────────────────────────
    with st.expander("📤  Upload New Overlay / Cutpath"):
        up_col1, up_col2 = st.columns(2)
        with up_col1:
            st.caption("Overlay PDF")
            ov_upload = st.file_uploader("Upload overlay", type=["pdf"],
                                         key="ov_uploader", label_visibility="collapsed")
            if ov_upload and st.button("Save Overlay", key="save_ov"):
                data = ov_upload.read()
                if upload_pdf_to_s3(ov_upload.name, data, "overlay"):
                    # Also write to local cache so it's immediately usable
                    OVERLAYS_DIR.mkdir(parents=True, exist_ok=True)
                    (OVERLAYS_DIR / ov_upload.name).write_bytes(data)
                    list_s3_pdfs.clear()
                    st.success(f"Uploaded {ov_upload.name} to S3")
                else:
                    st.error("S3 upload failed — check AWS credentials in secrets")
                st.rerun()
        with up_col2:
            st.caption("Cutpath PDF")
            cp_upload = st.file_uploader("Upload cutpath", type=["pdf"],
                                         key="cp_uploader", label_visibility="collapsed")
            if cp_upload and st.button("Save Cutpath", key="save_cp"):
                data = cp_upload.read()
                if upload_pdf_to_s3(cp_upload.name, data, "cutpath"):
                    CUTPATHS_DIR.mkdir(parents=True, exist_ok=True)
                    (CUTPATHS_DIR / cp_upload.name).write_bytes(data)
                    list_s3_pdfs.clear()
                    st.success(f"Uploaded {cp_upload.name} to S3")
                else:
                    st.error("S3 upload failed — check AWS credentials in secrets")
                st.rerun()

    # ── Recipe preview ─────────────────────────────────────────────────────────
    st.divider()
    stages_defined = [
        s for s in [
            st.session_state.rb_preflight  if st.session_state.rb_preflight  != "— skip —" else None,
            (f"check {st.session_state.rb_width}×{st.session_state.rb_height}in"
             if st.session_state.rb_check_size and st.session_state.rb_width and st.session_state.rb_height
             else None),
            st.session_state.rb_finishing  if st.session_state.rb_finishing  != "— none —" else None,
            st.session_state.rb_overlay    if st.session_state.rb_overlay    != "— none —" else None,
            st.session_state.rb_cutpath    if st.session_state.rb_cutpath    != "— none —" else None,
            st.session_state.rb_impose_cutpath if st.session_state.rb_impose_cutpath != "— none —" else None,
        ] if s
    ]
    st.markdown(
        f'<div style="font-size:0.75rem; color:#9e9e9e; margin-bottom:0.5rem;">'
        f'Pipeline: <b style="color:#f2f2f2;">'
        + " → ".join(stages_defined or ["(nothing selected)"])
        + "</b></div>",
        unsafe_allow_html=True
    )

    # ── Save + Test ────────────────────────────────────────────────────────────
    _save_name      = st.session_state.rb_name.strip()
    _name_exists    = bool(_save_name and _save_name in all_recipes)
    _confirm_active = st.session_state.get("rb_confirm_overwrite") == _save_name

    # Reset confirmation if the name changed
    if st.session_state.get("rb_confirm_overwrite") and st.session_state.get("rb_confirm_overwrite") != _save_name:
        st.session_state.rb_confirm_overwrite = None

    def _do_save():
        recipe_to_save = {
            "type":        "recipe",
            "name":        _save_name,
            "description": st.session_state.rb_desc.strip(),
            "preflight":   st.session_state.rb_preflight if st.session_state.rb_preflight != "— skip —" else None,
            "check_size":  {
                "width_inch":     st.session_state.rb_width,
                "height_inch":    st.session_state.rb_height,
                "tolerance_inch": st.session_state.rb_tol,
            } if st.session_state.rb_check_size and st.session_state.rb_width and st.session_state.rb_height else None,
            "finishing":   (finishing_profiles.get(st.session_state.rb_finishing)
                           if st.session_state.rb_finishing != "— none —"
                           else st.session_state.get("rb_finishing_dict")),
            "overlay":     st.session_state.rb_overlay if st.session_state.rb_overlay != "— none —" else None,
            "cutpath":        st.session_state.rb_cutpath if st.session_state.rb_cutpath != "— none —" else None,
            "impose_cutpath": st.session_state.rb_impose_cutpath if st.session_state.rb_impose_cutpath != "— none —" else None,
            "labels":         st.session_state.get("rb_labels") or None,
        }
        saved = save_profile_to_disk(recipe_to_save)
        st.session_state.rb_confirm_overwrite = None
        st.session_state.rb_last_load = _save_name
        st.success(f"Saved → {saved.name}")

    sv_col, dl_col, cl_col = st.columns([3, 1, 1])
    with sv_col:
        if not _save_name:
            st.button("💾  Save Recipe", use_container_width=True, disabled=True)
        elif _name_exists and not _confirm_active:
            # First click — arm the confirmation
            if st.button("💾  Save Recipe", use_container_width=True, disabled=not stages_defined):
                st.session_state.rb_confirm_overwrite = _save_name
                st.rerun()
        elif _name_exists and _confirm_active:
            # Confirmation armed — show overwrite button
            st.warning(f"⚠️ **{_save_name}** already exists. Click below to confirm overwrite.")
            if st.button("⚠️  Yes, Overwrite", use_container_width=True, type="primary"):
                _do_save()
        else:
            # New name — save directly
            if st.button("💾  Save Recipe", use_container_width=True, type="primary", disabled=not stages_defined):
                _do_save()
    with dl_col:
        _dl_recipe = {
            "type":        "recipe",
            "name":        _save_name,
            "description": st.session_state.get("rb_desc", "").strip(),
            "preflight":   st.session_state.rb_preflight if st.session_state.rb_preflight != "— skip —" else None,
            "finishing":   finishing_profiles.get(st.session_state.rb_finishing) if st.session_state.rb_finishing != "— none —" else None,
            "overlay":     st.session_state.rb_overlay if st.session_state.rb_overlay != "— none —" else None,
            "cutpath":     st.session_state.rb_cutpath if st.session_state.rb_cutpath != "— none —" else None,
            "impose_cutpath": st.session_state.rb_impose_cutpath if st.session_state.rb_impose_cutpath != "— none —" else None,
        }
        _dl_stem = st.session_state.get("rb_file_stem") or _save_name or "recipe"
        st.download_button(
            "⬇️ JSON",
            data=json.dumps(_dl_recipe, indent=2),
            file_name=f"{_dl_stem}.json",
            mime="application/json",
            key="recipe_dl_btn",
            help="Download recipe as JSON — put it in profiles/ and push to GitHub to make it permanent",
            use_container_width=True,
            disabled=not _save_name,
        )
    with cl_col:
        if st.button("🗑  Clear", use_container_width=True):
            for k, v in [("rb_name","New Recipe"), ("rb_desc",""), ("rb_preflight","60-50-50-100"), ("rb_impose_cutpath","— none —"),
                         ("rb_finishing","— none —"), ("rb_overlay","— none —"), ("rb_cutpath","— none —"),
                         ("rb_check_size", True), ("rb_width", 0.0), ("rb_height", 0.0), ("rb_tol", 0.1)]:
                st.session_state[k] = v
            st.rerun()

    # ── Test run ───────────────────────────────────────────────────────────────
    if stages_defined:
        st.divider()
        st.markdown("#### Test Run")
        test_up = st.file_uploader("Upload a PDF to test this recipe",
                                   type=["pdf"], key="recipe_test_upload")
        if test_up:
            # Clear stored result if file changes
            btest_key = f"btest|{test_up.name}|{st.session_state.rb_name}"
            if st.session_state.get("btest_key") != btest_key:
                st.session_state.btest_key    = btest_key
                st.session_state.btest_result = None
                st.session_state.btest_stem   = None

            if st.button("▶  Test Recipe", use_container_width=True):
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp_in:
                    tmp_in.write(test_up.read())
                    t_in = tmp_in.name
                test_recipe = {
                    "type":      "recipe",
                    "name":      st.session_state.rb_name,
                    "preflight": st.session_state.rb_preflight if st.session_state.rb_preflight != "— skip —" else None,
                    "finishing": (finishing_profiles.get(st.session_state.rb_finishing)
                                  if st.session_state.rb_finishing != "— none —"
                                  else st.session_state.get("rb_finishing_dict")),
                    "overlay":   st.session_state.rb_overlay  if st.session_state.rb_overlay  != "— none —" else None,
                    "cutpath":   st.session_state.rb_cutpath  if st.session_state.rb_cutpath  != "— none —" else None,
                    "labels":    st.session_state.get("rb_labels") or None,
                }
                with st.spinner("Running recipe…"):
                    try:
                        # Pre-fetch overlay/cutpath from S3 into temp cache
                        _ov = test_recipe.get("overlay") or ""
                        _cp = test_recipe.get("cutpath") or ""
                        if _ov:
                            fetch_pdf_from_s3(_ov, "overlay")
                        if _cp:
                            fetch_pdf_from_s3(_cp, "cutpath")
                        _tf = test_recipe.get("finishing")
                        for _x in (test_recipe.get("impose_cutpath"), test_recipe.get("finishing_cutpath"),
                                   (_tf.get("cutpath") if isinstance(_tf, dict) else None),
                                   (test_recipe.get("labels") or {}).get("cutpath")):
                            if _x:
                                fetch_pdf_from_s3(_x, "cutpath")
                        result = ws.run_recipe(t_in, test_recipe,
                                               profiles_dir=str(PROFILES_DIR),
                                               overlays_dir=str(OVERLAYS_DIR),
                                               cutpaths_dir=str(CUTPATHS_DIR))
                        st.session_state.btest_result = result
                        st.session_state.btest_stem   = Path(test_up.name).stem
                    except Exception as e:
                        st.error(f"❌ {e}")

            if st.session_state.get("btest_result"):
                success_banner("Recipe test complete")
                recipe_download_buttons(st.session_state.btest_result,
                                        st.session_state.btest_stem)


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: PREFLIGHT CHECK
# ══════════════════════════════════════════════════════════════════════════════
    _bcard.__exit__(None, None, None)

elif page == "preflight":
    _hero("WS Display · Preflight", "Know what's in the file", "before", " it prints.",
          "Checks spot colors, page geometry and your black standard.")
    st.markdown('<span class="pf-card-row"></span>', unsafe_allow_html=True)
    pf_col1, pf_col2 = st.columns([1, 2])

    with pf_col1:
        st.markdown("#### Options")
        black_target = st.selectbox("Black ink target", ["60-50-50-100", "75-75-75-100"],
                                    help="60-50-50-100 = WS Display standard. 75-75-75-100 = rich black.")
        st.markdown('<div style="font-size:0.8rem; color:#9e9e9e; margin-top:0.5rem;">Checks for spot colors, page geometry issues, and validates against your black standard.</div>', unsafe_allow_html=True)

    with pf_col2:
        st.markdown('<div style="font-size:0.75rem; color:#9e9e9e; text-transform:uppercase; letter-spacing:0.08em; font-weight:600; margin-bottom:0.5rem;">Upload PDF</div>', unsafe_allow_html=True)
        pf_uploaded = st.file_uploader("Drop PDF here for preflight", type=["pdf"], key="pf_upload", label_visibility="collapsed")

        if pf_uploaded:
            st.markdown(f"**File:** `{pf_uploaded.name}`  |  **Size:** {pf_uploaded.size/1024:.1f} KB")
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp_pf:
                tmp_pf.write(pf_uploaded.read())
                pf_input = tmp_pf.name

            page_info_expander(pf_input)
            st.divider()

            if st.button("▶  Run Preflight", use_container_width=True):
                with st.spinner("Running preflight…"):
                    try:
                        report = ws.preflight_report(pf_input)
                        st.subheader("📋 Preflight Report")
                        c1, c2, c3 = st.columns(3)
                        c1.metric("Pages", report["pages"])
                        c2.metric("Spot Colors", len(report["spot_colors"]))
                        c3.metric("Status", "✅ PASS" if report["pass"] else "❌ FAIL")

                        if report["spot_colors"]:
                            st.markdown("**Spot Colors Found:**")
                            for name, label in report["spot_colors"].items():
                                icon = "🔴" if label and "Template" in label else "✂️" if label == "Cut Contour" else "🟡"
                                st.markdown(f"{icon} `{name}` — {label}")

                        for issue in report.get("issues", []):
                            st.markdown(f'<div class="issue-box">❌ {issue}</div>', unsafe_allow_html=True)
                        for warn in report.get("warnings", []):
                            st.markdown(f'<div class="warn-box">⚠️ {warn}</div>', unsafe_allow_html=True)

                        if report["pass"] and not report.get("warnings"):
                            st.markdown('<div class="result-box">✅ File passed all preflight checks.</div>', unsafe_allow_html=True)
                    except Exception as e:
                        st.error(f"❌ {e}")


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: PIXELATION CHECK
# ══════════════════════════════════════════════════════════════════════════════
elif page == "pixelation":
    _hero("WS Display · Artwork quality", "Catch", "low-res art", " before it prints.",
          "Layered PDFs get an exact ppi per image. Flattened files get a softness and blocky-pixel scan, with actual-size crops for you to judge.")
    st.markdown('<span class="pf-card-row"></span>', unsafe_allow_html=True)
    px_c1, px_c2 = st.columns([1, 2])
    with px_c1:
        px_warn = st.number_input("WARN below (ppi)", 10, 300, 50, 5)
        px_fail = st.number_input("FAIL below (ppi)", 5, 300, 35, 5)
        px_width = st.number_input("Document width (in)", 0.0, 500.0, 0.0, 1.0,
                                   help="Only needed for JPG/PNG/TIFF without a DPI tag. Leave 0 for PDFs.")
        px_crop_in = st.number_input("Crop size (in)", 2.0, 20.0, 6.0, 1.0)
        px_max = st.number_input("Max crops", 1, 40, 12, 1)
    with px_c2:
        px_up = st.file_uploader("Drop a PDF, JPG, PNG or TIFF", type=["pdf", "jpg", "jpeg", "png", "tif", "tiff"],
                                 key="px_upload", label_visibility="collapsed")
        if px_up:
            st.markdown(f"**File:** `{px_up.name}`  |  **Size:** {px_up.size/1024/1024:.1f} MB")
            if st.button("▶  Run Pixelation Check", use_container_width=True):
                import io, zipfile, shutil
                with st.spinner("Checking…"):
                    px_dir = tempfile.mkdtemp(prefix="pixcheck_")
                    try:
                        import file_checks as _fk
                        px_raw = os.path.join(px_dir, "in.bin")
                        with open(px_raw, "wb") as _fh:
                            _fh.write(px_up.getbuffer())
                        info, crops = _fk.pixelation(px_raw, px_dir, float(px_width), float(px_warn), float(px_fail),
                                                     float(px_crop_in), int(px_max))
                        st.session_state.px_result = (info, [(n, d, r) for n, d, r in crops], px_up.name)
                    except Exception as e:
                        st.session_state.pop("px_result", None)
                        st.error(f"❌ {getattr(e, 'detail', e)}")
                    finally:
                        shutil.rmtree(px_dir, True)

    if st.session_state.get("px_result"):
        info, crops, _name = st.session_state.px_result
        st.divider()
        _res = info["result"]
        _msg = {"OK": ("result-box", "✅ No low-resolution or pixelation problems found."),
                "REVIEW": ("warn-box", "👀 Needs a human look: check the crops below."),
                "WARN": ("warn-box", "⚠️ Some art is below the WARN resolution."),
                "FAIL": ("issue-box", "❌ Art below the FAIL resolution.")}[_res]
        st.markdown(f'<div class="{_msg[0]}">{_msg[1]}</div>', unsafe_allow_html=True)
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Result", _res)
        m2.metric("Mode", info["mode"])
        m3.metric("Canvas ppi", info["canvas_ppi"] if info["canvas_ppi"] else "n/a")
        if info.get("signals"):
            m4.metric("Soft edges", f'{info["softness"]["share_soft"]*100:.0f}%',
                      help="Share of strong edges 6+ px wide. About 55%+ means the art as a whole is soft/blurry.")
            st.caption(f'Soft art: **{"yes" if info["signals"]["soft_art"] else "no"}**  ·  '
                       f'Blocky areas found: **{info["signals"]["block_areas"]}**')
        else:
            m4.metric("Images flagged", len(info["findings"]))
        if crops:
            st.markdown("**Crops (actual size, 100%)**")
            cols = st.columns(3)
            for i, (n, data, r) in enumerate(crops):
                with cols[i % 3]:
                    cap = f'{n} · {r["level"]} · {r["source"]}'
                    if r.get("eff_ppi"):
                        cap += f' · {r["eff_ppi"]} ppi'
                    if r.get("edge_width_in"):
                        cap += f' · edge {r["edge_width_in"]} in'
                    # inline data-URI (not st.image): Streamlit's temp media files go stale on rerun
                    import base64, html as _html
                    _b64img = base64.b64encode(data).decode()
                    _pos = "at " + str(r["x_in"]) + ", " + str(r["y_in"]) + " in"
                    _cap = _html.escape(cap + " · " + _pos)
                    st.markdown(
                        '<img src="data:image/jpeg;base64,' + _b64img + '" style="width:100%;border-radius:4px;">'
                        '<div style="font-size:0.75rem;color:#9e9e9e;text-align:center;margin:0.25rem 0 0.9rem 0;">'
                        + _cap + '</div>',
                        unsafe_allow_html=True)
            import io, zipfile
            _zb = io.BytesIO()
            with zipfile.ZipFile(_zb, "w", zipfile.ZIP_DEFLATED) as _z:
                for n, data, r in crops:
                    _z.writestr(n, data)
                _z.writestr("report.json", json.dumps(dict(result=info["result"], mode=info["mode"],
                                                          crops=[c[2] for c in crops]), indent=2))
            st.download_button("⬇  Download crops (pic1.jpg, pic2.jpg …)", _zb.getvalue(),
                               file_name="pixelation-crops.zip", mime="application/zip")
        with st.expander("Full report"):
            import readable_report as _rr
            _rr.show(_rr.pixelation(info), {k: v for k, v in info.items() if k != "is_pdf"}, "pixelation")


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: COLOR CHECK (RGB / Pantone)
# ══════════════════════════════════════════════════════════════════════════════
elif page == "everything":
    import everything_page
    everything_page.render(_hero, PROFILES_DIR, lambda name: fetch_pdf_from_s3(name, "overlay"))


elif page == "color":
    import color_page
    color_page.render(_hero)


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: FIT TO TEMPLATE (scale a slightly small file up, keeping the safe area)
# ══════════════════════════════════════════════════════════════════════════════
elif page == "fit":
    import fit_page
    fit_page.render(_hero, PROFILES_DIR, lambda name: fetch_pdf_from_s3(name, "overlay"))


# ══════════════════════════════════════════════════════════════════════════════
# PAGE: REPRINT CHECK (customer original against our production file)
# ══════════════════════════════════════════════════════════════════════════════
elif page == "reprint":
    import reprint_page
    reprint_page.render(_hero)
