"""
Page 3 — News Feed
==================
Recent crawled events from EN + ZH sources:
  - Filter by language, event type, source
  - Show extracted entities as tags
  - Click an event to see supply chain impact via TRIGGERED_BY edges
"""
import re

import streamlit as st

from dashboard.utils import (
    api_get,
    build_explorer_graph,
    render_graph,
    render_sidebar_settings,
    show_api_error,
)

st.set_page_config(page_title="News Feed — FinGraph", page_icon="📰", layout="wide")
render_sidebar_settings()

st.title("📰 News Feed")
st.caption("Recent crawled events from English and Chinese sources.")

_LIGHTS = {
    "red": "🔴 紅燈 Overheating",
    "yellow-red": "🟠 黃紅燈 Warming",
    "green": "🟢 綠燈 Stable",
    "yellow-blue": "🟡 黃藍燈 Cooling",
    "blue": "🔵 藍燈 Downturn",
}
signal = api_get("/signal")
if not show_api_error(signal) and "light" in signal:
    st.metric(
        "AI 景氣燈號",
        _LIGHTS.get(signal["light"], "⚪ Not enough data"),
        help="Average outlook of company and national policy news, not investment advice.",
    )
    st.caption(f"{signal['events']} policy events in the last {signal['days']} days")

# English keywords — matched with regex word boundaries to avoid substring traps
# (e.g. "ai" shouldn't match "rem*ai*ns", "ase" shouldn't match "incre*ase*").
_EN_KEYWORDS = (
    # AI / compute
    "ai", "artificial intelligence", "gpu", "neural", "llm",
    "machine learning", "deep learning", "transformer", "inference",
    # semiconductor / hardware
    "chip", "chips", "semiconductor", "wafer", "foundry", "packaging",
    "lithography", "euv", "ic design", "asic", "fpga", "soc",
    "hbm", "dram", "nand", "substrate",
    "nm", "node",  # "5nm", "advanced node"
    # companies / common tickers
    "nvidia", "tsmc", "amd", "intel", "asml", "mediatek", "samsung",
    "broadcom", "qualcomm", "ase", "umc", "micron",
)

# Chinese keywords — substring match (CJK has no word boundaries)
_ZH_KEYWORDS = (
    "半導體", "晶片", "晶圓", "封裝", "先進製程", "人工智慧", "伺服器",
    "記憶體", "台積電", "聯發科", "光刻", "光罩", "矽智財", "代工",
    "封測", "晶圓代工", "晶圓廠", "IC設計",
)

_EN_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(kw) for kw in _EN_KEYWORDS) + r")\b",
    re.IGNORECASE,
)


def _is_ai_semi_event(props: dict) -> bool:
    """True if the headline or summary mentions AI / semiconductor terms."""
    text = (props.get("headline") or "") + " " + (props.get("summary") or "")
    if _EN_PATTERN.search(text):
        return True
    return any(kw in text for kw in _ZH_KEYWORDS)


# ── Sidebar filters ────────────────────────────────────────────────────────────

with st.sidebar:
    st.header("Filters")
    topic_filter = st.radio(
        "Topic",
        ["AI / Semiconductor", "All events"],
        help="Filter to events mentioning AI or semiconductor supply-chain terms.",
    )
    lang_filter = st.radio("Language", ["All", "English (en)", "Chinese (zh)"])
    event_types = [
        "All", "product_launch", "regulation", "earnings",
        "M&A", "partnership", "scandal", "supply_chain_shift",
    ]
    type_filter  = st.selectbox("Event type", event_types)
    category_filter = st.selectbox(
        "News category", ["All", "product", "company_policy", "national_policy"]
    )
    max_events   = st.slider("Max events shown", 10, 100, 30, 10)

# ── Fetch events ───────────────────────────────────────────────────────────────

params: dict = {"type": "Event", "limit": max_events, "page": 1}
if lang_filter != "All":
    # language is "en" or "zh" — use as search hint (client-side filtered below)
    pass  # no direct language param in /graph/nodes; filter client-side

with st.spinner("Loading events…"):
    resp = api_get("/graph/nodes", params)

if show_api_error(resp):
    st.stop()

events_raw = resp.get("nodes", [])

# Client-side language + type filter
lang_code = None
if lang_filter == "English (en)":
    lang_code = "en"
elif lang_filter == "Chinese (zh)":
    lang_code = "zh"

events = []
for e in events_raw:
    p = e.get("properties", {})
    if lang_code and p.get("language") != lang_code:
        continue
    if type_filter != "All" and p.get("event_type") != type_filter:
        continue
    if category_filter != "All" and p.get("category") != category_filter:
        continue
    if topic_filter == "AI / Semiconductor" and not _is_ai_semi_event(p):
        continue
    events.append(e)

# Sort by published_at descending (None values last)
events.sort(key=lambda e: e.get("properties", {}).get("published_at") or "", reverse=True)

# ── Pre-fetch TRIGGERED_BY edges for impact lookup ─────────────────────────────

with st.spinner("Loading supply chain connections…"):
    edges_resp = api_get("/graph/edges", {"type": "TRIGGERED_BY", "limit": 200})

triggered_edges = edges_resp.get("edges", []) if not show_api_error(edges_resp) else []

# Map source_url → list of triggered node names
url_to_targets: dict[str, list[str]] = {}
for edge in triggered_edges:
    from_p = edge.get("from_node", {})
    to_p   = edge.get("to_node", {})
    src    = from_p.get("source_url") or ""
    tgt    = (
        to_p.get("canonical_name_en") or to_p.get("name_en") or
        to_p.get("name") or to_p.get("headline") or ""
    )
    if src and tgt:
        url_to_targets.setdefault(src, []).append(tgt)

# ── Summary stats ──────────────────────────────────────────────────────────────

c1, c2, c3 = st.columns(3)
c1.metric("Events shown", len(events), help=f"Total fetched: {len(events_raw)}")
en_count = sum(1 for e in events if e.get("properties", {}).get("language") == "en")
zh_count = sum(1 for e in events if e.get("properties", {}).get("language") == "zh")
c2.metric("English / Chinese", f"{en_count} / {zh_count}")
c3.metric("With TRIGGERED_BY links", len(url_to_targets))

st.divider()

# ── Event list ─────────────────────────────────────────────────────────────────

if not events:
    st.info("No events found. Run the pipeline to ingest articles: **Pipeline Status → Trigger Pipeline**.")
    st.stop()

_TYPE_ICONS = {
    "product_launch":      "🚀",
    "regulation":          "📋",
    "earnings":            "💹",
    "M&A":                 "🤝",
    "partnership":         "🤝",
    "scandal":             "⚠️",
    "supply_chain_shift":  "🔄",
}
_LANG_FLAGS = {"en": "🇺🇸", "zh": "🇹🇼"}

for event_node in events:
    p          = event_node.get("properties", {})
    headline   = p.get("headline") or "(no headline)"
    summary    = p.get("summary") or ""
    source_url = p.get("source_url") or ""
    pub_at     = p.get("published_at") or ""
    language   = p.get("language") or ""
    evt_type   = p.get("event_type") or "unknown"
    sentiment  = p.get("sentiment_score")

    lang_flag  = _LANG_FLAGS.get(language, "🌐")
    type_icon  = _TYPE_ICONS.get(evt_type, "📰")
    pub_short  = pub_at[:10] if pub_at else "—"

    header = f"{lang_flag} {type_icon} **{headline[:90]}{'…' if len(headline) > 90 else ''}** `{pub_short}`"

    with st.expander(header, expanded=False):
        col_l, col_r = st.columns([3, 1])
        with col_l:
            if summary:
                st.markdown(f"_{summary}_")
            if source_url:
                st.markdown(f"[View source]({source_url})")
        with col_r:
            st.markdown(f"**Language:** {lang_flag} {language.upper()}")
            st.markdown(f"**Type:** {evt_type}")
            if p.get("category"):
                st.markdown(f"**Category:** {p['category']}")
            if sentiment is not None:
                direction = "Positive" if sentiment > 0.1 else ("Negative" if sentiment < -0.1 else "Neutral")
                st.markdown(f"**Sentiment:** {direction} ({sentiment:+.2f})")
            if pub_at:
                st.markdown(f"**Published:** {pub_at[:16]} UTC")

        # TRIGGERED_BY targets
        targets = url_to_targets.get(source_url, [])
        if targets:
            st.markdown("**Entities triggered:**")
            tag_html = " ".join(
                f"<span style='background:#1E88E5;color:#fff;padding:2px 8px;"
                f"border-radius:10px;margin:2px;display:inline-block;font-size:0.82em'>"
                f"{t}</span>"
                for t in targets[:15]
            )
            st.markdown(tag_html, unsafe_allow_html=True)
        else:
            st.caption("No supply chain links recorded for this event yet.")

# ── Impact graph for a selected event ─────────────────────────────────────────

st.divider()
st.subheader("Impact Graph")
st.caption("Select an event to visualise its supply chain connections.")

headline_options = [
    (e.get("properties", {}).get("headline") or "?")[:80]
    for e in events
    if url_to_targets.get(e.get("properties", {}).get("source_url") or "")
]

if not headline_options:
    st.info("No events with recorded supply chain links yet. Ingest more articles first.")
else:
    sel_headline = st.selectbox("Event", headline_options)

    # Find matching event
    sel_event = next(
        (e for e in events if (e.get("properties", {}).get("headline") or "")[:80] == sel_headline),
        None,
    )
    if sel_event:
        sel_url = sel_event.get("properties", {}).get("source_url") or ""

        # Build mini graph: event node + triggered entities
        pseudo_nodes = [sel_event]
        pseudo_edges = [
            edge for edge in triggered_edges
            if (edge.get("from_node", {}).get("source_url") or "") == sel_url
        ]

        # Add target entity nodes (may not be in events list)
        added_targets: set[str] = set()
        for edge in pseudo_edges:
            to_p = edge.get("to_node", {})
            key  = to_p.get("canonical_name_en") or to_p.get("name_en") or ""
            if key and key not in added_targets:
                pseudo_nodes.append({
                    "element_id": key,
                    "labels": ["Company"],
                    "properties": to_p,
                })
                added_targets.add(key)

        html = build_explorer_graph(pseudo_nodes, pseudo_edges)
        render_graph(html, height=380)
