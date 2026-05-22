"""
Page 1 — Query
==============
Natural language supply chain query:
  text input → POST /query → ranked companies + pyvis graph
"""
from datetime import date

import streamlit as st

from dashboard.utils import (
    DIRECTION_BADGES,
    MAGNITUDE_LABELS,
    api_post,
    build_query_graph,
    render_graph,
    render_sidebar_settings,
    show_api_error,
)

st.set_page_config(page_title="Query — FinGraph", page_icon="🔍", layout="wide")
render_sidebar_settings()

st.title("🔍 Supply Chain Query")
st.caption(
    "Ask in Chinese, English, or mixed — e.g. "
    "*\"NVIDIA released a new GPU, which Taiwan companies benefit?\"* or "
    "*\"台積電的主要客戶有哪些？\"*"
)

# ── Input form ────────────────────────────────────────────────────────────────

with st.form("query_form"):
    question = st.text_area(
        "Your question",
        placeholder=(
            "NVIDIA released new Blackwell GPUs — which Taiwan supply chain companies will benefit?\n"
            "或：台積電的先進封裝技術對哪些公司有影響？"
        ),
        height=110,
    )

    with st.expander("Advanced options"):
        c1, c2, c3 = st.columns(3)
        with c1:
            min_conf = st.slider("Min. edge confidence", 0.0, 1.0, 0.0, 0.05,
                                 help="Filter graph paths below this confidence threshold")
        with c2:
            max_hops = st.number_input("Max traversal hops", 1, 6, 3,
                                       help="Maximum graph hops from event to company")
        with c3:
            use_graph = st.toggle("Use graph traversal", value=True,
                                  help="Disable to rely purely on LLM knowledge (useful when graph is sparse)")

    submitted = st.form_submit_button("Search", type="primary", use_container_width=True)

# ── Query execution ───────────────────────────────────────────────────────────

if submitted and question.strip():
    with st.spinner("Parsing intent → traversing graph → ranking companies…"):
        result = api_post("/query", {
            "question": question.strip(),
            "min_confidence": float(min_conf),
            "max_hops": int(max_hops),
            "use_graph": use_graph,
        })

    if show_api_error(result):
        st.stop()

    st.session_state["last_query_result"] = result
    st.session_state["last_question"] = question.strip()
    st.session_state["feedback_votes"] = {}

elif submitted and not question.strip():
    st.warning("Please enter a question before searching.")

# ── Render results (from session_state so feedback buttons don't lose context) ─

if "last_query_result" in st.session_state:
    result   = st.session_state["last_query_result"]
    last_q   = st.session_state.get("last_question", "")
    votes    = st.session_state.setdefault("feedback_votes", {})

    event_recap = result.get("event_recap")
    ranked      = result.get("ranked_companies") or []
    no_reason   = result.get("no_results_reason")
    candidates  = result.get("graph_candidates_found", 0)

    if event_recap:
        st.info(f"**Event interpreted as:** {event_recap}")

    col_stat1, col_stat2 = st.columns(2)
    with col_stat1:
        st.metric("Graph candidates found", candidates)
    with col_stat2:
        st.metric("Companies ranked", len(ranked))

    if no_reason:
        st.warning(f"No companies ranked: {no_reason}")
        if not result.get("use_graph", True):
            st.caption("Tip: the graph is still sparse — enable traversal once more articles are ingested.")
        st.stop()

    if not ranked:
        st.warning("The ranking model returned no companies.")
        st.stop()

    # ── Ranked company list ──────────────────────────────────────────────────

    st.subheader("Ranked Companies")

    for company in ranked:
        rank       = company.get("rank", "?")
        display    = company.get("display_name") or "?"
        direction  = company.get("impact_direction", "neutral")
        magnitude  = company.get("impact_magnitude", "low")
        confidence = float(company.get("confidence", 0.0))
        reasoning  = company.get("reasoning") or ""
        path_sum   = company.get("graph_path_summary") or ""

        badge    = DIRECTION_BADGES.get(direction, "⚪ Neutral")
        mag_lbl  = MAGNITUDE_LABELS.get(magnitude, "★ Low")
        conf_pct = f"{confidence:.0%}"

        header = f"#{rank}  **{display}**  ·  {badge}  ·  {mag_lbl}  ·  conf: {conf_pct}"
        with st.expander(header, expanded=(isinstance(rank, int) and rank <= 3)):
            st.markdown(f"**Reasoning:** {reasoning}")
            if path_sum:
                st.caption(f"Graph path: {path_sum}")

            # ── Feedback buttons ─────────────────────────────────────────────
            prior_vote = votes.get(display)
            if prior_vote:
                st.caption(f"Your feedback: {'👍' if prior_vote == 'up' else '👎'} recorded")
            else:
                fb_col1, fb_col2, fb_col3 = st.columns([1, 1, 8])
                with fb_col1:
                    if st.button("👍", key=f"up_{rank}", help="Correct — boost confidence"):
                        fb = api_post("/feedback", {
                            "display_name": display,
                            "vote": "up",
                            "question": last_q,
                        })
                        if "error" not in fb:
                            votes[display] = "up"
                            st.rerun()
                        else:
                            st.error(fb["error"])
                with fb_col2:
                    if st.button("👎", key=f"down_{rank}", help="Wrong — flag for review"):
                        fb = api_post("/feedback", {
                            "display_name": display,
                            "vote": "down",
                            "question": last_q,
                        })
                        if "error" not in fb:
                            votes[display] = "down"
                            st.rerun()
                        else:
                            st.error(fb["error"])

    # ── Traversal graph ──────────────────────────────────────────────────────

    st.subheader("Traversal Graph")
    st.caption(
        "Node colour: 🟢 positive impact · 🔴 negative · ⚪ neutral. "
        "Node size proportional to confidence. Hover for details."
    )
    html = build_query_graph(last_q, ranked)
    render_graph(html, height=450)

    # ── Price Tracking ───────────────────────────────────────────────────────

    st.subheader("Post-Event Price Tracking")
    st.caption(
        "Fetch stock price movements for ranked companies after the event date. "
        "Compares each stock to its market baseline (^TWII for TW, ^GSPC for US)."
    )

    pt_col1, pt_col2 = st.columns([2, 1])
    with pt_col1:
        event_date = st.date_input(
            "Event date",
            value=date.today(),
            help="Set to the date of the news event you queried about",
            key="price_event_date",
        )
    with pt_col2:
        st.write("")  # vertical alignment spacer
        st.write("")
        fetch_prices = st.button("Fetch Prices", type="secondary", key="fetch_prices_btn")

    if fetch_prices:
        display_names = [c.get("display_name") for c in ranked if c.get("display_name")]
        with st.spinner("Fetching price data from yfinance…"):
            price_result = api_post("/market/prices", {
                "display_names": display_names,
                "start_date": event_date.isoformat(),
            })

        if show_api_error(price_result):
            pass
        else:
            st.session_state["price_data"] = price_result

    if "price_data" in st.session_state:
        pd_result = st.session_state["price_data"]
        companies_pd = pd_result.get("companies") or []

        # Build a flat table: company × day offset
        rows = []
        for co in companies_pd:
            name = co.get("canonical_name_en", "?")
            ticker = co.get("yf_ticker") or "—"
            err = co.get("error")
            if err:
                rows.append({"Company": name, "Ticker": ticker,
                              "+1d": "—", "+3d": "—", "+7d": "—",
                              "vs Mkt +1d": "—", "vs Mkt +3d": "—", "vs Mkt +7d": "—",
                              "Note": err})
                continue

            pts = {dp["days"]: dp for dp in (co.get("data_points") or [])}

            def _fmt(dp, key):
                v = dp.get(key) if dp else None
                if v is None:
                    return "n/a"
                sign = "+" if v > 0 else ""
                return f"{sign}{v:.1f}%"

            rows.append({
                "Company": name,
                "Ticker": ticker,
                "+1d": _fmt(pts.get(1), "change_pct"),
                "+3d": _fmt(pts.get(3), "change_pct"),
                "+7d": _fmt(pts.get(7), "change_pct"),
                "vs Mkt +1d": _fmt(pts.get(1), "vs_market_pct"),
                "vs Mkt +3d": _fmt(pts.get(3), "vs_market_pct"),
                "vs Mkt +7d": _fmt(pts.get(7), "vs_market_pct"),
                "Note": f"Base {co.get('base_price', '?')} on {co.get('base_date', '?')}",
            })

        if rows:
            import pandas as pd
            st.dataframe(
                pd.DataFrame(rows).set_index("Company"),
                use_container_width=True,
            )
