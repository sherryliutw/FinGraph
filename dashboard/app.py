"""
FinGraph Dashboard — entry point
================================
Run with:  streamlit run dashboard/app.py

Uses `st.navigation()` so the sidebar nav is built programmatically: admin
pages only appear when the visitor has supplied a valid admin token (via
`?admin=<token>` URL parameter, FINGRAPH_ADMIN_TOKEN env var, or an existing
session value). Without admin, the dashboard looks like a regular read-only
demo — no hint that any gated functionality exists.
"""
import os
import sys
from pathlib import Path

# Ensure the project root is importable. `streamlit run dashboard/app.py` puts
# the dashboard/ folder on sys.path (not the repo root), so the `dashboard`
# package import below would otherwise fail with ModuleNotFoundError. Pages run
# through st.navigation() in the same process, so this fixes them too.
_PROJECT_ROOT = str(Path(__file__).resolve().parent.parent)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import requests
import streamlit as st

from dashboard.utils import is_admin

st.set_page_config(
    page_title="FinGraph",
    page_icon="🔗",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Init session keys before any st.navigation call so adopting ?admin=<token>
# below takes effect on first render.
API_URL = os.getenv("FINGRAPH_API_URL", "http://localhost:8000")
if "api_url" not in st.session_state:
    st.session_state["api_url"] = API_URL

ADMIN_TOKEN_ENV = os.getenv("FINGRAPH_ADMIN_TOKEN", "")
try:
    _url_admin = st.query_params.get("admin")
except Exception:
    _url_admin = None
if _url_admin and not st.session_state.get("admin_token"):
    st.session_state["admin_token"] = _url_admin
elif ADMIN_TOKEN_ENV and not st.session_state.get("admin_token"):
    st.session_state["admin_token"] = ADMIN_TOKEN_ENV


# ── Home page (rendered when "Home" is selected) ──────────────────────────────

def _home_page() -> None:
    st.title("FinGraph")
    st.subheader("Taiwan Semiconductor Supply Chain Knowledge Graph")
    st.markdown(
        "Query in **Chinese, English, or mixed** to discover which companies are "
        "impacted by any supply-chain event — with bilingual reasoning chains "
        "and interactive graph traversal."
    )
    st.divider()

    # Live health status
    col_n, col_o, col_q = st.columns(3)
    try:
        r = requests.get(f"{st.session_state['api_url']}/health", timeout=5)
        h = r.json()
        with col_n:
            icon = "✅" if h["neo4j"]["ok"] else "❌"
            st.metric("Neo4j", f"{icon} {'Connected' if h['neo4j']['ok'] else 'Offline'}")
        with col_o:
            icon = "✅" if h["ollama"]["ok"] else "❌"
            st.metric("Ollama", f"{icon} {'Running' if h['ollama']['ok'] else 'Offline'}")
        with col_q:
            icon = "✅" if h["query_llm"]["ok"] else "❌"
            detail = h["query_llm"].get("detail") or ""
            st.metric("Query LLM", f"{icon} {detail}")
    except requests.exceptions.ConnectionError:
        st.warning(
            f"Cannot reach API at `{st.session_state['api_url']}`."
        )
    except Exception as exc:
        st.error(f"Health check failed: {exc}")

    st.divider()
    st.markdown("### Navigate using the sidebar")

    public_pages = [
        ("🔍", "Query",          "Ask natural language questions. Get ranked companies with bilingual reasoning."),
        ("🌐", "Graph Explorer", "Browse nodes and edges interactively. Filter by type, country, confidence."),
        ("📰", "News Feed",      "Recent crawled events (EN + ZH). See extracted entities and supply chain impact."),
    ]
    admin_pages = [
        ("🔗", "Relationship Manager", "Upload supplier lists. Confirm or correct edges. Manually add relationships."),
        ("⚙️", "Pipeline Status",      "Monitor the ingestion pipeline. Trigger a run. View error logs."),
    ]
    cards = public_pages + (admin_pages if is_admin() else [])

    for icon, name, desc in cards:
        c1, c2 = st.columns([1, 6])
        with c1:
            st.markdown(f"## {icon}")
        with c2:
            st.markdown(f"**{name}**  \n{desc}")

    st.divider()
    st.caption("FinGraph · Portfolio project · Taiwan semiconductor supply chain knowledge graph")


# ── Build navigation ──────────────────────────────────────────────────────────

home = st.Page(_home_page, title="Home", icon="🏠", default=True, url_path="home")
query_page         = st.Page("views/1_Query.py",          title="Query",          icon="🔍")
graph_explorer     = st.Page("views/2_Graph_Explorer.py", title="Graph Explorer", icon="🌐")
news_feed          = st.Page("views/3_News_Feed.py",      title="News Feed",      icon="📰")
relationship_mgr   = st.Page("views/4_Relationship_Manager.py", title="Relationship Manager", icon="🔗")
pipeline_status    = st.Page("views/5_Pipeline_Status.py",      title="Pipeline Status",      icon="⚙️")

pages: list = [home, query_page, graph_explorer, news_feed]
if is_admin():
    pages += [relationship_mgr, pipeline_status]

nav = st.navigation(pages)
nav.run()
