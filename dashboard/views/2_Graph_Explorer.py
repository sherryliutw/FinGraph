"""
Page 2 — Graph Explorer
========================
Browse the full knowledge graph interactively:
  - Filter by node type, search (EN/ZH/ticker), country, confidence
  - Interactive pyvis graph of nodes + edges
  - Select any node to inspect its connections
"""
import streamlit as st

from dashboard.utils import (
    NODE_COLORS,
    api_get,
    build_explorer_graph,
    format_company_inline,
    format_node_label,
    render_graph,
    render_sidebar_settings,
    show_api_error,
)

st.set_page_config(page_title="Graph Explorer — FinGraph", page_icon="🌐", layout="wide")
render_sidebar_settings()

st.title("🌐 Graph Explorer")
st.caption("Browse nodes and edges. Select a node to highlight its connections.")

# ── Sidebar filters ────────────────────────────────────────────────────────────

with st.sidebar:
    st.header("Filters")

    node_type = st.selectbox(
        "Node type",
        ["All", "Company", "Technology", "Sector", "Event", "Product"],
    )
    search = st.text_input("Search (EN / ZH / ticker)", placeholder="e.g. TSMC or 台積電 or 2330")

    country_filter = st.radio("Company country", ["All", "Taiwan (TW)", "Global"])

    st.markdown("---")
    edge_type = st.selectbox(
        "Show edges of type",
        ["All", "SUPPLIES_TO", "SPECIALIZES_IN", "MANUFACTURES",
         "REQUIRES", "COMPETES_WITH", "PARTNERS_WITH", "BELONGS_TO",
         "TRIGGERED_BY", "IMPACTS"],
    )
    min_conf = st.slider("Min. edge confidence", 0.0, 1.0, 0.3, 0.05)

    st.markdown("---")
    node_limit  = st.slider("Max nodes", 10, 100, 40, 10)
    edge_limit  = st.slider("Max edges", 20, 100, 80, 20)

# ── Fetch data ─────────────────────────────────────────────────────────────────

node_params: dict = {"limit": node_limit, "page": 1}
if node_type != "All":
    node_params["type"] = node_type
if search.strip():
    node_params["search"] = search.strip()

edge_params: dict = {"min_confidence": min_conf, "limit": edge_limit, "page": 1}
if edge_type != "All":
    edge_params["type"] = edge_type

with st.spinner("Loading graph data…"):
    nodes_resp = api_get("/graph/nodes", node_params)
    edges_resp = api_get("/graph/edges", edge_params)

if show_api_error(nodes_resp) or show_api_error(edges_resp):
    st.stop()

nodes = nodes_resp.get("nodes", [])
edges = edges_resp.get("edges", [])
total_nodes = nodes_resp.get("total", 0)
total_edges = edges_resp.get("total", 0)

# Country filter (client-side, only meaningful for Company nodes)
if country_filter == "Taiwan (TW)":
    nodes = [n for n in nodes if n.get("properties", {}).get("country") == "TW"]
elif country_filter == "Global":
    nodes = [n for n in nodes if n.get("properties", {}).get("country") not in ("TW", None, "")]

# ── Stats row ──────────────────────────────────────────────────────────────────

c1, c2, c3, c4 = st.columns(4)
c1.metric("Nodes shown", len(nodes), help=f"Total in graph: {total_nodes}")
c2.metric("Edges shown", len(edges), help=f"Total matching: {total_edges}")
c3.metric("Node type", node_type)
c4.metric("Min confidence", f"{min_conf:.0%}")

# ── Node selection for highlighting ───────────────────────────────────────────

node_names: list[str] = []
for n in nodes:
    props  = n.get("properties", {})
    labels = n.get("labels", [])
    key    = (
        props.get("canonical_name_en") or props.get("name_en") or
        props.get("headline") or n.get("element_id", "")
    )
    if key:
        node_names.append(key)

selected_name: str | None = None
if node_names:
    selected_label = st.selectbox(
        "Highlight a node (optional)",
        ["— none —"] + sorted(node_names),
        key="explorer_selected",
    )
    if selected_label != "— none —":
        selected_name = selected_label

# ── Graph ──────────────────────────────────────────────────────────────────────

if not nodes and not edges:
    st.info("No nodes found with the current filters. Try widening your search.")
else:
    html = build_explorer_graph(nodes, edges, selected_name=selected_name)
    render_graph(html, height=550)

    # Legend
    cols = st.columns(len(NODE_COLORS))
    for col, (label, color) in zip(cols, NODE_COLORS.items()):
        col.markdown(
            f"<span style='display:inline-block;width:12px;height:12px;"
            f"background:{color};border-radius:50%;margin-right:4px'></span>{label}",
            unsafe_allow_html=True,
        )

# ── Selected node details ──────────────────────────────────────────────────────

if selected_name:
    st.divider()
    st.subheader(f"Node details: {selected_name}")

    # Find the node
    sel_node = next(
        (n for n in nodes
         if (n.get("properties", {}).get("canonical_name_en") == selected_name or
             n.get("properties", {}).get("name_en") == selected_name or
             n.get("properties", {}).get("headline") == selected_name)),
        None,
    )
    if sel_node:
        props  = sel_node.get("properties", {})
        labels = sel_node.get("labels", [])

        col_a, col_b = st.columns(2)
        with col_a:
            st.markdown(f"**Type:** {', '.join(labels)}")
            if "Company" in labels:
                st.markdown(f"**Display:** {format_company_inline(props)}")
            for k in ("country", "exchange", "ticker", "ticker_tw", "market_cap_range", "domain"):
                if props.get(k):
                    st.markdown(f"**{k}:** {props[k]}")
        with col_b:
            for k in ("description_en", "description_zh", "summary", "headline"):
                if props.get(k):
                    st.markdown(f"**{k}:** {props[k][:300]}")
                    break

    # Edges connected to this node (filter from loaded edges)
    connected = [
        e for e in edges
        if (
            e.get("from_node", {}).get("canonical_name_en") == selected_name or
            e.get("from_node", {}).get("name_en") == selected_name or
            e.get("to_node", {}).get("canonical_name_en") == selected_name or
            e.get("to_node", {}).get("name_en") == selected_name
        )
    ]
    if connected:
        st.markdown(f"**{len(connected)} edge(s) connected** (from the loaded edge set):")
        for edge in connected[:20]:
            from_p = edge.get("from_node", {})
            to_p   = edge.get("to_node", {})
            ep     = edge.get("properties", {})
            conf   = float(ep.get("confidence", 1.0))
            fn = from_p.get("canonical_name_en") or from_p.get("name_en") or "?"
            tn = to_p.get("canonical_name_en")   or to_p.get("name_en")   or "?"
            st.markdown(
                f"  `{fn}` **—[{edge['type']}]→** `{tn}` "
                f"| conf: {conf:.2f}"
                + (f" | {ep.get('component_category')}" if ep.get("component_category") else "")
            )
    else:
        st.caption("No loaded edges touch this node. Try widening the edge filter or increasing max edges.")
