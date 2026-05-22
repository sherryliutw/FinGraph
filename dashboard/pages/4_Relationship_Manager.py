"""
Page 4 — Relationship Manager
==============================
Four tabs:
  Upload   — POST /upload/supplier-list (CSV or PDF)
  Browse   — GET /graph/edges with filters and sort
  Confirm  — POST /graph/node/{id}/confirm to update confidence
  Add      — Manually add one SUPPLIES_TO edge (generates CSV → upload endpoint)
"""
import io

import streamlit as st

from dashboard.utils import (
    api_get,
    api_post,
    render_sidebar_settings,
    show_api_error,
)

st.set_page_config(
    page_title="Relationship Manager — FinGraph", page_icon="🔗", layout="wide"
)
render_sidebar_settings()

st.title("🔗 Relationship Manager")

tab_upload, tab_browse, tab_confirm, tab_add = st.tabs(
    ["📤 Upload Supplier List", "📋 Browse Edges", "✅ Confirm / Correct", "➕ Add Relationship"]
)

# ─────────────────────────────────────────────────────────────────────────────
# Tab 1 — Upload
# ─────────────────────────────────────────────────────────────────────────────

with tab_upload:
    st.subheader("Upload a Supplier List")
    st.markdown(
        "Upload a **CSV** or **PDF** file containing supplier-customer relationships. "
        "The system will extract pairs, resolve entities against the graph, "
        "and write `SUPPLIES_TO` edges with confidence **0.85**."
    )

    with st.expander("Expected CSV format", expanded=False):
        st.code(
            "supplier,customer,component,component_zh\n"
            "TSMC,Apple,5nm SoC fabrication,5奈米SoC代工\n"
            "ASE Technology,Qualcomm,advanced packaging,先進封裝\n",
            language="csv",
        )
        st.caption(
            "Column names are case-insensitive. Accepted aliases: "
            "`supplier_name`, `customer_name`, `buyer`, `product`, `part`."
        )

    uploaded = st.file_uploader(
        "Choose a CSV or PDF file", type=["csv", "pdf"], key="supplier_upload"
    )

    if uploaded:
        st.info(f"Selected: **{uploaded.name}** ({uploaded.size:,} bytes)")
        if st.button("Upload and Extract", type="primary"):
            with st.spinner("Extracting relationships and writing to Neo4j…"):
                result = api_post(
                    "/upload/supplier-list",
                    files={"file": (uploaded.name, uploaded.getvalue(), uploaded.type)},
                )

            if show_api_error(result):
                st.stop()

            col_a, col_b = st.columns(2)
            col_a.metric("Edges extracted", result.get("edges_extracted", 0))
            col_b.metric("Edges written to Neo4j", result.get("edges_written", 0))

            edges = result.get("edges", [])
            if edges:
                st.markdown("**Extracted relationships:**")
                rows = []
                for e in edges:
                    rows.append({
                        "Supplier":           e.get("supplier_name", ""),
                        "Customer":           e.get("customer_name", ""),
                        "Component":          e.get("component_category") or "—",
                        "Component (ZH)":     e.get("component_category_zh") or "—",
                        "Confidence":         f"{e.get('confidence', 0.85):.2f}",
                    })
                st.dataframe(rows, use_container_width=True)

            warnings = result.get("warnings", [])
            if warnings:
                with st.expander(f"{len(warnings)} warning(s)"):
                    for w in warnings:
                        st.warning(w)


# ─────────────────────────────────────────────────────────────────────────────
# Tab 2 — Browse
# ─────────────────────────────────────────────────────────────────────────────

with tab_browse:
    st.subheader("Browse Edges")

    col_f1, col_f2, col_f3 = st.columns(3)
    with col_f1:
        edge_type_browse = st.selectbox(
            "Relationship type",
            ["All", "SUPPLIES_TO", "SPECIALIZES_IN", "MANUFACTURES",
             "REQUIRES", "COMPETES_WITH", "PARTNERS_WITH",
             "BELONGS_TO", "TRIGGERED_BY", "IMPACTS"],
            key="browse_edge_type",
        )
    with col_f2:
        min_conf_browse = st.slider("Min. confidence", 0.0, 1.0, 0.0, 0.05, key="browse_min_conf")
    with col_f3:
        page_browse = st.number_input("Page", 1, 100, 1, key="browse_page")

    limit_browse = st.select_slider("Results per page", [10, 20, 50, 100], value=20, key="browse_limit")

    params: dict = {
        "min_confidence": min_conf_browse,
        "page": page_browse,
        "limit": limit_browse,
    }
    if edge_type_browse != "All":
        params["type"] = edge_type_browse

    with st.spinner("Loading edges…"):
        resp = api_get("/graph/edges", params)

    if not show_api_error(resp):
        edges_data = resp.get("edges", [])
        total      = resp.get("total", 0)
        st.caption(f"Showing page {page_browse} of results. Total matching: **{total}**")

        if not edges_data:
            st.info("No edges found with these filters.")
        else:
            rows = []
            for edge in edges_data:
                from_p = edge.get("from_node", {})
                to_p   = edge.get("to_node", {})
                ep     = edge.get("properties", {})
                from_display = (
                    from_p.get("canonical_name_en") or from_p.get("name_en") or
                    from_p.get("headline") or "?"
                )
                to_display = (
                    to_p.get("canonical_name_en") or to_p.get("name_en") or
                    to_p.get("headline") or "?"
                )
                rows.append({
                    "Type":            edge.get("type", ""),
                    "From":            from_display,
                    "To":              to_display,
                    "Confidence":      ep.get("confidence", "—"),
                    "Component":       ep.get("component_category") or "—",
                    "Source":          ep.get("source") or "—",
                    "Date Verified":   (ep.get("date_verified") or "")[:10] or "—",
                })
            st.dataframe(rows, use_container_width=True)


# ─────────────────────────────────────────────────────────────────────────────
# Tab 3 — Confirm / Correct
# ─────────────────────────────────────────────────────────────────────────────

with tab_confirm:
    st.subheader("Confirm or Correct a Relationship")
    st.markdown(
        "Update the confidence score on an existing edge. "
        "Use **Confirm** when a source corroborates the relationship; "
        "use **Correct** when the edge is wrong or overstated."
    )

    with st.form("confirm_form"):
        from_node = st.text_input(
            "Source node (canonical_name_en)",
            placeholder="e.g. Taiwan Semiconductor Manufacturing",
        )
        to_node = st.text_input(
            "Target node (canonical_name_en)",
            placeholder="e.g. Apple",
        )
        rel_type = st.selectbox(
            "Relationship type",
            ["SUPPLIES_TO", "SPECIALIZES_IN", "MANUFACTURES", "REQUIRES",
             "COMPETES_WITH", "PARTNERS_WITH", "BELONGS_TO"],
        )
        new_confidence = st.slider("New confidence", 0.0, 1.0, 0.9, 0.05)
        action = st.radio("Action", ["confirm", "correct"], horizontal=True)
        confirm_btn = st.form_submit_button("Update Edge", type="primary")

    if confirm_btn:
        if not from_node.strip() or not to_node.strip():
            st.warning("Both source and target node names are required.")
        else:
            with st.spinner("Updating…"):
                result = api_post(
                    f"/graph/node/{from_node.strip()}/confirm",
                    {
                        "to_node_id": to_node.strip(),
                        "rel_type": rel_type,
                        "new_confidence": new_confidence,
                        "action": action,
                    },
                )
            if show_api_error(result):
                pass
            else:
                st.success(result.get("message", "Edge updated."))
                st.metric("Edges updated", result.get("updated", 0))


# ─────────────────────────────────────────────────────────────────────────────
# Tab 4 — Manually Add
# ─────────────────────────────────────────────────────────────────────────────

with tab_add:
    st.subheader("Manually Add a Relationship")
    st.markdown(
        "Define a single supplier → customer relationship. The system will generate "
        "a one-row CSV and send it through the standard upload flow "
        "(entity resolution → `SUPPLIES_TO` edge, confidence **0.85**)."
    )

    with st.form("add_form"):
        c1, c2 = st.columns(2)
        with c1:
            supplier_name = st.text_input(
                "Supplier company",
                placeholder="e.g. Taiwan Semiconductor Manufacturing or 台積電",
            )
            component_en = st.text_input(
                "Component / product category (EN)",
                placeholder="e.g. 5nm SoC fabrication",
            )
        with c2:
            customer_name = st.text_input(
                "Customer company",
                placeholder="e.g. Apple or 蘋果",
            )
            component_zh = st.text_input(
                "Component category (ZH, optional)",
                placeholder="e.g. 5奈米SoC代工",
            )

        add_btn = st.form_submit_button("Add Relationship", type="primary")

    if add_btn:
        if not supplier_name.strip() or not customer_name.strip():
            st.warning("Both supplier and customer names are required.")
        else:
            # Build a 1-row CSV in memory
            csv_rows = ["supplier,customer,component,component_zh"]
            csv_rows.append(
                f'"{supplier_name.strip()}","{customer_name.strip()}",'
                f'"{component_en.strip()}","{component_zh.strip()}"'
            )
            csv_bytes = "\n".join(csv_rows).encode("utf-8")

            with st.spinner("Submitting relationship…"):
                result = api_post(
                    "/upload/supplier-list",
                    files={"file": ("manual_entry.csv", csv_bytes, "text/csv")},
                )

            if show_api_error(result):
                pass
            else:
                written = result.get("edges_written", 0)
                if written > 0:
                    st.success(
                        f"Relationship added: **{supplier_name}** → **{customer_name}**  "
                        f"(confidence 0.85)"
                    )
                else:
                    warnings = result.get("warnings", [])
                    st.warning(
                        "Edge not written. Entity resolution may have failed. "
                        "Check the warnings below."
                    )
                    for w in warnings:
                        st.caption(f"⚠ {w}")
