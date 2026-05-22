"""
FinGraph Dashboard — Home / Landing Page
=========================================
Entry point:  streamlit run dashboard/app.py
"""
import os

import requests
import streamlit as st

st.set_page_config(
    page_title="FinGraph",
    page_icon="🔗",
    layout="wide",
    initial_sidebar_state="expanded",
)

API_URL = os.getenv("FINGRAPH_API_URL", "http://localhost:8000")
if "api_url" not in st.session_state:
    st.session_state["api_url"] = API_URL

# ── Branding ───────────────────────────────────────────────────────────────────

st.title("FinGraph")
st.subheader("Taiwan Semiconductor Supply Chain Knowledge Graph")
st.markdown(
    "Query in **Chinese, English, or mixed** to discover which companies are impacted "
    "by any supply-chain event — with bilingual reasoning chains and interactive graph traversal."
)
st.divider()

# ── Health status ──────────────────────────────────────────────────────────────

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
        f"Cannot reach API at `{st.session_state['api_url']}`.  "
        "Start it with: **`uvicorn api.main:app --reload`**"
    )
except Exception as e:
    st.error(f"Health check failed: {e}")

st.divider()

# ── Navigation guide ───────────────────────────────────────────────────────────

st.markdown("### Navigate using the sidebar")

pages = [
    ("🔍", "Query",               "Ask natural language questions. Get ranked companies with bilingual reasoning."),
    ("🌐", "Graph Explorer",      "Browse nodes and edges interactively. Filter by type, country, confidence."),
    ("📰", "News Feed",           "Recent crawled events (EN + ZH). See extracted entities and supply chain impact."),
    ("🔗", "Relationship Manager","Upload supplier lists. Confirm or correct edges. Manually add relationships."),
    ("⚙️", "Pipeline Status",     "Monitor the ingestion pipeline. Trigger a run. View error logs."),
]

for icon, name, desc in pages:
    c1, c2 = st.columns([1, 6])
    with c1:
        st.markdown(f"## {icon}")
    with c2:
        st.markdown(f"**{name}**  \n{desc}")

st.divider()

# ── Settings ───────────────────────────────────────────────────────────────────

with st.sidebar:
    st.markdown("### Settings")
    new_url = st.text_input("API URL", value=st.session_state["api_url"])
    if new_url != st.session_state["api_url"]:
        st.session_state["api_url"] = new_url
        st.rerun()
    st.caption("Change if your API runs on a different host/port.")

st.caption("FinGraph · Portfolio project · Taiwan semiconductor supply chain knowledge graph")
