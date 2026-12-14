"""
Page 5 — Pipeline Status
=========================
Monitor the ingestion pipeline:
  - GET /pipeline/status → status badge + last-run stats
  - POST /pipeline/trigger → start a run in background
  - Auto-refresh while running
  - Error log display
"""
import time

import streamlit as st

from dashboard.utils import (
    api_get,
    api_post,
    render_sidebar_settings,
    show_api_error,
)

st.set_page_config(page_title="Pipeline Status — FinGraph", page_icon="⚙️", layout="wide")
render_sidebar_settings()

st.title("⚙️ Pipeline Status")
st.caption(
    "Monitor and control the daily ingestion pipeline. "
    "Trigger a run manually, then watch progress update here."
)

# ── Auto-refresh control ───────────────────────────────────────────────────────

auto_refresh = st.toggle("Auto-refresh every 10 s (while running)", value=False)

# ── Fetch current status ───────────────────────────────────────────────────────

resp = api_get("/pipeline/status")
if show_api_error(resp):
    st.stop()

status     = resp.get("status", "unknown")
last_run   = resp.get("last_run_at") or "—"
last_stats = resp.get("last_stats") or {}

# ── Status badge ───────────────────────────────────────────────────────────────

_STATUS_COLORS = {
    "idle":      ("⚪", "grey"),
    "running":   ("🔄", "blue"),
    "completed": ("✅", "green"),
    "failed":    ("❌", "red"),
    "unknown":   ("❓", "grey"),
}
icon, color = _STATUS_COLORS.get(status, ("❓", "grey"))

st.markdown(
    f"<h2 style='color:{color}'>{icon} {status.upper()}</h2>",
    unsafe_allow_html=True,
)
st.caption(f"Last run started: **{last_run[:16] + ' UTC' if last_run != '—' else '—'}**")

if status == "running":
    st.info("Pipeline is running in the background. Results will appear when complete.")
    if auto_refresh:
        time.sleep(10)
        st.rerun()

# ── Stats metrics ──────────────────────────────────────────────────────────────

if last_stats:
    st.divider()
    st.subheader("Last Run Statistics")

    row1 = st.columns(4)
    row1[0].metric("Articles crawled",      last_stats.get("articles_crawled", 0))
    row1[1].metric("New (after dedup)",      last_stats.get("articles_new", 0))
    row1[2].metric("Extractions OK",         last_stats.get("extractions_ok", 0))
    row1[3].metric("Extractions empty",      last_stats.get("extractions_empty", 0))

    row2 = st.columns(4)
    row2[0].metric("Nodes upserted",         last_stats.get("nodes_upserted", 0))
    row2[1].metric("Edges created",          last_stats.get("edges_created", 0))
    row2[2].metric("Edges updated",          last_stats.get("edges_updated", 0))
    row2[3].metric("Mapper errors",          last_stats.get("mapper_errors", 0))

    export_ok = last_stats.get("export_ok", False)
    st.markdown(f"**Google Sheets export:** {'✅ completed' if export_ok else '—'}")

    errors = last_stats.get("errors", [])
    if errors:
        st.divider()
        st.subheader("Error Log")
        for err in errors:
            st.error(err)

# ── Trigger panel ──────────────────────────────────────────────────────────────

st.divider()
st.subheader("Trigger Pipeline")

if status == "running":
    st.warning("A pipeline run is already in progress. Wait for it to complete before triggering another.")
else:
    with st.form("trigger_form"):
        col_a, col_b = st.columns(2)
        with col_a:
            max_articles = st.number_input(
                "Max articles per source (0 = unlimited)",
                min_value=0, max_value=500, value=0, step=5,
                help="Set a small number (e.g. 5) for a quick smoke-test.",
            )
        with col_b:
            skip_export = st.toggle(
                "Skip Google Sheets export",
                value=True,
                help="Uncheck only if GOOGLE_SERVICE_ACCOUNT_JSON is configured.",
            )

        st.caption(
            "The pipeline will run in the background. "
            "This page will show progress on the next refresh. "
            "Typical duration: 5-30 min depending on article volume and Ollama speed."
        )
        trigger_btn = st.form_submit_button("Trigger Pipeline Now", type="primary")

    if trigger_btn:
        payload: dict = {"skip_export": skip_export}
        if max_articles > 0:
            payload["max_articles_per_source"] = max_articles

        with st.spinner("Sending trigger request…"):
            result = api_post("/pipeline/trigger", payload)

        if show_api_error(result):
            pass
        elif result.get("status") == "already_running":
            st.warning(result.get("message", "Pipeline is already running."))
        else:
            st.success(result.get("message", "Pipeline started."))
            st.rerun()

# ── Quick links ────────────────────────────────────────────────────────────────

st.divider()
col_q, col_g = st.columns(2)
with col_q:
    st.markdown("**After ingestion**")
    st.markdown(
        "Head to [Query](./Query) to ask questions about newly ingested events, "
        "or [Graph Explorer](./Graph_Explorer) to browse the updated graph."
    )
with col_g:
    st.markdown("**Manual trigger via CLI**")
    st.code("python -m pipeline.run --max 5", language="bash")
    st.caption("Use this if Prefect SQLite conflicts occur on your machine.")
