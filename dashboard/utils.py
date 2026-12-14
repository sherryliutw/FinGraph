"""
Shared utilities for the FinGraph Streamlit dashboard.

Provides:
  - API client (api_get / api_post) — reads API_URL from session_state
  - Node/edge label formatters (bilingual)
  - PyVis graph builders (query star, explorer full-graph)
  - Common UI helpers (error display, sidebar settings, confidence badge)
"""
from __future__ import annotations

import json
import os
import sys
import types as _types
from typing import Any

import requests
import streamlit as st
import streamlit.components.v1 as components

# ── Workaround: Anaconda/macOS _sqlite3 conflict ───────────────────────────────
# pyvis imports `IPython.display.IFrame` at module level, which chains through
# IPython → history.py → sqlite3, triggering a symbol-not-found crash on macOS
# with Anaconda Python.  Pre-registering a lightweight mock breaks that chain.
# The real IFrame is only needed for Jupyter `show()` — we never call that.
if "IPython.display" not in sys.modules:
    _ipython_pkg = sys.modules.setdefault("IPython", _types.ModuleType("IPython"))
    _display_mod = _types.ModuleType("IPython.display")
    _display_mod.IFrame = type(  # type: ignore[attr-defined]
        "IFrame", (), {"__init__": lambda self, *a, **kw: None}
    )
    sys.modules["IPython.display"] = _display_mod
    _ipython_pkg.display = _display_mod  # type: ignore[attr-defined]

from pyvis.network import Network

# ── API URL ────────────────────────────────────────────────────────────────────

DEFAULT_API_URL = os.getenv("FINGRAPH_API_URL", "http://localhost:8000")

# Optional admin token — populated either from FINGRAPH_ADMIN_TOKEN env var
# (the operator's machine) or from a ?admin=<token> URL parameter.
DEFAULT_ADMIN_TOKEN = os.getenv("FINGRAPH_ADMIN_TOKEN", "")


def _api_url() -> str:
    return st.session_state.get("api_url", DEFAULT_API_URL)


def _admin_token() -> str:
    return st.session_state.get("admin_token", DEFAULT_ADMIN_TOKEN)


def is_admin() -> bool:
    """True when the user has supplied an admin token (env, query param, or sidebar)."""
    return bool(_admin_token())


def _admin_headers() -> dict[str, str]:
    tok = _admin_token()
    return {"X-Admin-Token": tok} if tok else {}


# ── Visual constants ───────────────────────────────────────────────────────────

NODE_COLORS: dict[str, str] = {
    "Company":    "#1E88E5",   # blue
    "Technology": "#43A047",   # green
    "Event":      "#FB8C00",   # orange
    "Sector":     "#8E24AA",   # purple
    "Product":    "#E53935",   # red
    "ChainSegment": "#00ACC1", # teal
}
_DEFAULT_COLOR = "#546E7A"

IMPACT_COLORS: dict[str, str] = {
    "positive": "#43A047",
    "negative": "#E53935",
    "neutral":  "#757575",
}

DIRECTION_BADGES: dict[str, str] = {
    "positive": "🟢 Positive",
    "negative": "🔴 Negative",
    "neutral":  "⚪ Neutral",
}

MAGNITUDE_LABELS: dict[str, str] = {
    "high":   "★★★ High",
    "medium": "★★ Medium",
    "low":    "★ Low",
}

_CONF_COLORS = ["#E53935", "#FB8C00", "#FDD835", "#7CB342", "#2E7D32"]


def confidence_color(conf: float) -> str:
    return _CONF_COLORS[min(int(conf * 5), 4)]


# ── Label formatters ───────────────────────────────────────────────────────────

def format_node_label(props: dict, labels: list[str]) -> str:
    """Return a bilingual display label suitable for a pyvis node."""
    t = labels[0] if labels else ""

    if t == "Company":
        zh = props.get("canonical_name_zh") or ""
        en = props.get("canonical_name_en") or ""
        tw = props.get("ticker_tw") or props.get("ticker") or ""
        if zh and en:
            return f"{zh}\n({en}{', ' + tw if tw else ''})"
        return en or zh or "?"

    if t in ("Technology", "Sector"):
        zh = props.get("name_zh") or ""
        en = props.get("name_en") or ""
        if zh and en:
            return f"{zh}\n({en})"
        return en or zh or "?"

    if t == "Event":
        h = props.get("headline") or ""
        return (h[:50] + "…") if len(h) > 50 else h

    if t == "Product":
        return props.get("name") or "?"

    if t == "ChainSegment":
        return props.get("sub_category") or props.get("layer") or "?"

    # fallback
    return (
        props.get("canonical_name_en") or props.get("name_en") or
        props.get("headline") or "?"
    )


def format_company_inline(props: dict) -> str:
    """Single-line: '台積電 (TSMC, 2330.TW)'"""
    zh = props.get("canonical_name_zh") or ""
    en = props.get("canonical_name_en") or ""
    tk = props.get("ticker") or props.get("ticker_tw") or ""
    if zh and en:
        return f"{zh} ({en}{', ' + tk if tk else ''})"
    return en or zh or "?"


# ── API client ─────────────────────────────────────────────────────────────────

def api_get(path: str, params: dict | None = None) -> Any:
    url = _api_url()
    try:
        r = requests.get(f"{url}{path}", params=params, headers=_admin_headers(), timeout=30)
        r.raise_for_status()
        return r.json()
    except requests.exceptions.ConnectionError:
        return {"error": f"Cannot reach API at {url}. Start with: uvicorn api.main:app --reload"}
    except requests.exceptions.HTTPError:
        try:
            return r.json()
        except Exception:
            return {"error": r.text[:300]}
    except Exception as exc:
        return {"error": str(exc)}


def api_post(path: str, json_body: dict | None = None, files=None) -> Any:
    url = _api_url()
    headers = _admin_headers()
    try:
        if files:
            r = requests.post(f"{url}{path}", files=files, headers=headers, timeout=120)
        else:
            r = requests.post(f"{url}{path}", json=json_body, headers=headers, timeout=120)
        r.raise_for_status()
        return r.json()
    except requests.exceptions.ConnectionError:
        return {"error": f"Cannot reach API at {url}. Start with: uvicorn api.main:app --reload"}
    except requests.exceptions.HTTPError:
        try:
            return r.json()
        except Exception:
            return {"error": r.text[:300]}
    except Exception as exc:
        return {"error": str(exc)}


def show_api_error(result: Any) -> bool:
    """Display a Streamlit error if `result` is a dict with an 'error' key.
    Returns True if an error was shown so callers can st.stop()."""
    # FastAPI reports HTTP errors as {"detail": ...}
    error = isinstance(result, dict) and (result.get("error") or result.get("detail"))
    if error:
        st.error(f"**API error:** {error}")
        return True
    return False


# ── Sidebar settings (call at top of each page) ────────────────────────────────

def _adopt_admin_token_from_url() -> None:
    """If the URL has ?admin=<token>, copy it into session_state once per session."""
    try:
        params = st.query_params
        token = params.get("admin")
    except Exception:
        return
    if token and not st.session_state.get("admin_token"):
        st.session_state["admin_token"] = token


def render_sidebar_settings() -> None:
    """Sidebar settings expander. Visible to everyone, but the admin-token
    controls only render once the visitor is already authenticated, so casual
    visitors don't see any hint that admin functionality exists."""
    _adopt_admin_token_from_url()
    with st.sidebar:
        st.markdown("---")
        with st.expander("Settings", expanded=False):
            new_url = st.text_input(
                "API URL",
                value=st.session_state.get("api_url", DEFAULT_API_URL),
                key="_api_url_input",
            )
            if new_url != st.session_state.get("api_url", DEFAULT_API_URL):
                st.session_state["api_url"] = new_url
                st.rerun()

            if is_admin():
                st.success("Admin mode enabled")
                if st.button("Sign out", key="_admin_signout"):
                    st.session_state.pop("admin_token", None)
                    try:
                        st.query_params.clear()
                    except Exception:
                        pass
                    st.rerun()


# ── PyVis options ──────────────────────────────────────────────────────────────

_PYVIS_OPTS = json.dumps({
    "nodes": {
        "borderWidth": 2,
        "shadow": {"enabled": True},
        "font": {"size": 13, "color": "#ffffff", "multi": "html"},
    },
    "edges": {
        "arrows": {"to": {"enabled": True, "scaleFactor": 0.5}},
        "font": {"size": 10, "color": "#bbbbbb", "strokeWidth": 0},
        "smooth": {"type": "dynamic"},
    },
    "physics": {
        "enabled": True,
        "barnesHut": {
            "gravitationalConstant": -3000,
            "centralGravity": 0.3,
            "springLength": 160,
        },
        "stabilization": {"iterations": 80},
    },
    "interaction": {
        "hover": True,
        "tooltipDelay": 100,
        "navigationButtons": True,
        "zoomView": True,
    },
})


def render_graph(html: str, height: int = 500) -> None:
    """Embed a pyvis HTML graph inside Streamlit."""
    components.html(html, height=height, scrolling=False)


# ── Graph builder: Query page (star topology) ──────────────────────────────────

def build_query_graph(question: str, ranked_companies: list[dict]) -> str:
    net = Network(
        height="420px", width="100%", directed=True,
        notebook=False, bgcolor="#0e1117", font_color="#ffffff",
    )
    net.set_options(_PYVIS_OPTS)

    short_q = (question[:48] + "…") if len(question) > 48 else question
    net.add_node(
        "__event__", label=short_q,
        color="#FB8C00", size=42, shape="diamond",
        title=f"Query:\n{question}",
    )

    for c in ranked_companies:
        rank       = c.get("rank", "?")
        display    = c.get("display_name", "?")
        direction  = c.get("impact_direction", "neutral")
        magnitude  = c.get("impact_magnitude", "low")
        confidence = float(c.get("confidence", 0.0))
        reasoning  = c.get("reasoning", "")
        path_sum   = c.get("graph_path_summary") or ""

        nid   = f"co_{rank}"
        color = IMPACT_COLORS.get(direction, "#757575")
        size  = 20 + int(confidence * 28)
        tip   = (
            f"Rank #{rank}: {display}\n"
            f"{direction.title()} | {magnitude.title()} | {confidence:.0%}\n\n"
            f"{reasoning}"
            + (f"\n\nPath: {path_sum}" if path_sum else "")
        )

        net.add_node(nid, label=f"#{rank} {display}", color=color,
                     size=size, shape="dot", title=tip)
        net.add_edge(
            "__event__", nid,
            label=f"{direction[:3]} {confidence:.0%}",
            color=color, width=max(1.0, confidence * 5),
        )

    return net.generate_html()


# ── Graph builder: Explorer (full node + edge graph) ───────────────────────────

def _infer_label(props: dict) -> str:
    """Node type from its properties: /graph/edges returns endpoints without labels."""
    if "canonical_name_en" in props:
        return "Company"
    if "headline" in props:
        return "Event"
    if "layer" in props:
        return "ChainSegment"
    if "name_en" in props:
        return "Technology" if "domain" in props else "Sector"
    return "Product" if "name" in props else "Unknown"


def build_explorer_graph(
    nodes: list[dict],
    edges: list[dict],
    selected_name: str | None = None,
) -> str:
    net = Network(
        height="530px", width="100%", directed=True,
        notebook=False, bgcolor="#0e1117", font_color="#ffffff",
    )
    net.set_options(_PYVIS_OPTS)

    added: set[str] = set()

    def _node_key(props: dict) -> str:
        return (
            props.get("canonical_name_en") or props.get("name_en") or
            props.get("headline") or props.get("key") or props.get("name") or ""
        )

    for node in nodes:
        props      = node.get("properties", {})
        labels     = node.get("labels", [])
        label_type = labels[0] if labels else "Unknown"
        key        = _node_key(props) or node.get("element_id", "?")

        if key in added:
            continue

        display    = format_node_label(props, labels)
        color      = NODE_COLORS.get(label_type, _DEFAULT_COLOR)
        is_sel     = (key == selected_name)
        tip_lines  = [
            f"{k}: {v}" for k, v in props.items()
            if v and k not in ("aliases_en", "aliases_zh", "description_en", "description_zh", "body_text", "summary")
        ]
        net.add_node(
            key, label=display,
            color={"background": color, "border": "#FFEB3B" if is_sel else color},
            size=40 if is_sel else 26,
            title="\n".join(tip_lines[:12]),
            shape="dot",
        )
        added.add(key)

    for edge in edges:
        from_props = edge.get("from_node", {})
        to_props   = edge.get("to_node", {})
        edge_props = edge.get("properties", {})
        rel_type   = edge.get("type", "")

        fk = _node_key(from_props)
        tk = _node_key(to_props)
        if not fk or not tk:
            continue

        for k, p in [(fk, from_props), (tk, to_props)]:
            if k not in added:
                t = _infer_label(p)
                net.add_node(k, label=format_node_label(p, [t]),
                             color=NODE_COLORS.get(t, _DEFAULT_COLOR),
                             size=20, shape="dot", title=k)
                added.add(k)

        conf = float(edge_props.get("confidence", 1.0))
        comp = edge_props.get("component_category") or ""
        tip  = f"{fk} → {tk}\n{rel_type}  conf: {conf:.2f}" + (f"\n{comp}" if comp else "")
        net.add_edge(fk, tk, label=rel_type,
                     width=max(1.0, conf * 4),
                     color=confidence_color(conf),
                     title=tip)

    return net.generate_html()
