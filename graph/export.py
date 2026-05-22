"""
graph/export.py — Google Sheets backup export.

One-way, incremental: appends new/updated records to three sheets without
overwriting existing data.  Called as the final step of the daily pipeline
and via POST /export/sheets.

Required .env settings:
    GOOGLE_SERVICE_ACCOUNT_JSON   — path to service account JSON file
    GOOGLE_SHEETS_SPREADSHEET_ID  — target spreadsheet ID

Sheets written:
    Companies — Company nodes   (incremental: append canonical names not yet in sheet)
    Edges     — Relationships   (incremental: by date_verified >= last export)
    Events    — Event nodes     (incremental: by published_at >= last export)
    Meta      — Single-row timestamp tracking when the last export ran

Usage:
    from graph.connection import Neo4jConnection
    from graph.export import export_to_sheets

    with Neo4jConnection() as conn:
        stats = export_to_sheets(conn)
    print(stats.summary())
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import gspread
from google.oauth2.service_account import Credentials

from config.settings import settings
from graph.connection import Neo4jConnection

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────

_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]

# Sheet tab names
_SHEET_COMPANIES = "Companies"
_SHEET_EDGES     = "Edges"
_SHEET_EVENTS    = "Events"
_SHEET_META      = "Meta"

# Column headers for each sheet
_COMPANY_HEADERS = ["stock_code", "name_en", "name_zh", "ticker", "exchange", "country"]
_EDGE_HEADERS    = ["from_company", "to_company", "type", "component_category",
                    "confidence", "source", "date_verified"]
_EVENT_HEADERS   = ["headline", "date", "type", "source_url", "entities_mentioned"]
_META_HEADERS    = ["last_export_ts", "note"]

# Sentinel used as "since the beginning of time" for the first export
_EPOCH = "0000-01-01T00:00:00+00:00"


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class ExportStats:
    companies_added: int = 0
    edges_added: int = 0
    events_added: int = 0
    last_export_ts: str = ""
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def summary(self) -> str:
        status = "ok" if self.ok else f"{len(self.errors)} error(s)"
        return (
            f"Sheets export [{status}]: "
            f"companies+={self.companies_added}  "
            f"edges+={self.edges_added}  "
            f"events+={self.events_added}"
        )


# ── Auth + spreadsheet helpers ────────────────────────────────────────────────

def _build_gc() -> gspread.Client:
    """Authenticate to Google Sheets via service account."""
    if not settings.google_service_account_json:
        raise RuntimeError(
            "GOOGLE_SERVICE_ACCOUNT_JSON not set in .env — "
            "provide a path to the service account JSON file."
        )
    if not settings.google_sheets_spreadsheet_id:
        raise RuntimeError(
            "GOOGLE_SHEETS_SPREADSHEET_ID not set in .env."
        )
    creds = Credentials.from_service_account_file(
        settings.google_service_account_json,
        scopes=_SCOPES,
    )
    return gspread.authorize(creds)


def _get_or_create_ws(
    spreadsheet: gspread.Spreadsheet, title: str
) -> gspread.Worksheet:
    """Return an existing worksheet or create a new one."""
    try:
        return spreadsheet.worksheet(title)
    except gspread.WorksheetNotFound:
        return spreadsheet.add_worksheet(title=title, rows=1, cols=26)


# ── Meta sheet: last export timestamp ─────────────────────────────────────────

def _get_last_export_ts(spreadsheet: gspread.Spreadsheet) -> str:
    """
    Read the last export timestamp from the Meta sheet.
    Returns _EPOCH if the sheet has never been written.
    """
    ws = _get_or_create_ws(spreadsheet, _SHEET_META)
    values = ws.get_all_values()
    if len(values) < 2 or not values[1]:
        # First run — initialise with headers
        if not values:
            ws.append_row(_META_HEADERS)
        return _EPOCH
    ts = values[1][0].strip()
    return ts if ts else _EPOCH


def _set_last_export_ts(spreadsheet: gspread.Spreadsheet, ts: str) -> None:
    """Write the export timestamp to Meta!A2, appending the row if it doesn't exist yet."""
    ws = spreadsheet.worksheet(_SHEET_META)
    if len(ws.get_all_values()) < 2:
        ws.append_row([ts, "FinGraph automated export"])
    else:
        ws.update("A2:B2", [[ts, "FinGraph automated export"]])


# ── Sheet exporters ───────────────────────────────────────────────────────────

def _export_companies(
    conn: Neo4jConnection,
    spreadsheet: gspread.Spreadsheet,
) -> int:
    """
    Append Company nodes that are not yet in the Companies sheet.
    Incremental check: compares canonical_name_en values already in the sheet.
    Returns the number of rows added.
    """
    ws = _get_or_create_ws(spreadsheet, _SHEET_COMPANIES)
    all_values = ws.get_all_values()

    if not all_values:
        ws.append_row(_COMPANY_HEADERS)
        existing_names: set[str] = set()
    else:
        # name_en is column B (index 1 in 0-based sheet rows)
        existing_names = {
            row[1] for row in all_values[1:] if len(row) > 1 and row[1]
        }

    rows = conn.query("""
        MATCH (c:Company)
        RETURN
            coalesce(c.ticker_tw, '')         AS stock_code,
            coalesce(c.canonical_name_en, '') AS name_en,
            coalesce(c.canonical_name_zh, '') AS name_zh,
            coalesce(c.ticker, '')            AS ticker,
            coalesce(c.exchange, '')          AS exchange,
            coalesce(c.country, 'TW')         AS country
        ORDER BY c.canonical_name_en
    """)

    new_rows = [
        [
            r["stock_code"], r["name_en"], r["name_zh"],
            r["ticker"],     r["exchange"], r["country"],
        ]
        for r in rows
        if r["name_en"] and r["name_en"] not in existing_names
    ]

    if new_rows:
        ws.append_rows(new_rows, value_input_option="RAW")

    return len(new_rows)


def _export_edges(
    conn: Neo4jConnection,
    spreadsheet: gspread.Spreadsheet,
    since: str,
) -> int:
    """
    Append relationships updated since the last export.

    Edges with no date_verified are included on the first run only
    (when since == _EPOCH), via coalesce(r.date_verified, _EPOCH) >= _EPOCH.
    On subsequent runs they are skipped (coalesce gives _EPOCH < since).
    Returns the number of rows added.
    """
    ws = _get_or_create_ws(spreadsheet, _SHEET_EDGES)
    if not ws.get_all_values():
        ws.append_row(_EDGE_HEADERS)

    rows = conn.query("""
        MATCH (a)-[r]->(b)
        WHERE coalesce(r.date_verified, $epoch) >= $since
        RETURN
            coalesce(a.canonical_name_en, a.name_en, a.headline, '') AS from_node,
            coalesce(b.canonical_name_en, b.name_en, b.name, '')     AS to_node,
            type(r)                                                    AS rel_type,
            coalesce(r.component_category, '')                        AS component_category,
            coalesce(toString(r.confidence), '')                      AS confidence,
            coalesce(r.source, '')                                    AS source,
            coalesce(r.date_verified, '')                             AS date_verified
        ORDER BY r.date_verified DESC
    """, {"since": since, "epoch": _EPOCH})

    new_rows = [
        [
            r["from_node"],         r["to_node"],     r["rel_type"],
            r["component_category"], r["confidence"],  r["source"],
            r["date_verified"],
        ]
        for r in rows
    ]

    if new_rows:
        ws.append_rows(new_rows, value_input_option="RAW")

    return len(new_rows)


def _export_events(
    conn: Neo4jConnection,
    spreadsheet: gspread.Spreadsheet,
    since: str,
) -> int:
    """
    Append Event nodes published since the last export.
    Includes a comma-separated list of entities linked via TRIGGERED_BY.
    Returns the number of rows added.
    """
    ws = _get_or_create_ws(spreadsheet, _SHEET_EVENTS)
    if not ws.get_all_values():
        ws.append_row(_EVENT_HEADERS)

    rows = conn.query("""
        MATCH (e:Event)
        WHERE e.published_at >= $since
        OPTIONAL MATCH (e)-[:TRIGGERED_BY]->(entity)
        WITH e,
             collect(
                 coalesce(entity.canonical_name_en, entity.name_en, entity.name)
             ) AS entity_names
        RETURN
            coalesce(e.headline, '')     AS headline,
            coalesce(e.published_at, '') AS date,
            coalesce(e.event_type, '')   AS type,
            coalesce(e.source_url, '')   AS source_url,
            entity_names                 AS entities_list
        ORDER BY e.published_at DESC
    """, {"since": since})

    new_rows = [
        [
            r["headline"],
            r["date"],
            r["type"],
            r["source_url"],
            ", ".join(e for e in (r["entities_list"] or []) if e),
        ]
        for r in rows
    ]

    if new_rows:
        ws.append_rows(new_rows, value_input_option="RAW")

    return len(new_rows)


# ── Public entry point ────────────────────────────────────────────────────────

def export_to_sheets(conn: Neo4jConnection) -> ExportStats:
    """
    Incremental export of Companies, Edges, and Events to Google Sheets.

    Reads the last export timestamp from the Meta sheet, appends only
    new/updated records, then updates the timestamp on success.

    Raises RuntimeError if Google Sheets credentials are not configured.
    Individual sheet failures are captured in ExportStats.errors (so the
    other sheets still get exported even if one fails).
    """
    gc = _build_gc()
    spreadsheet = gc.open_by_key(settings.google_sheets_spreadsheet_id)

    since = _get_last_export_ts(spreadsheet)
    now_ts = datetime.now(timezone.utc).isoformat()

    logger.info(
        "Sheets export starting — incremental since %s",
        "beginning" if since == _EPOCH else since,
    )

    stats = ExportStats()

    try:
        stats.companies_added = _export_companies(conn, spreadsheet)
        logger.info("  Companies: +%d rows", stats.companies_added)
    except Exception as exc:
        logger.error("Companies export failed: %s", exc)
        stats.errors.append(f"companies: {exc}")

    try:
        stats.edges_added = _export_edges(conn, spreadsheet, since)
        logger.info("  Edges: +%d rows", stats.edges_added)
    except Exception as exc:
        logger.error("Edges export failed: %s", exc)
        stats.errors.append(f"edges: {exc}")

    try:
        stats.events_added = _export_events(conn, spreadsheet, since)
        logger.info("  Events: +%d rows", stats.events_added)
    except Exception as exc:
        logger.error("Events export failed: %s", exc)
        stats.errors.append(f"events: {exc}")

    # Only advance the timestamp if all three sheets exported without error.
    # If any sheet failed, re-running will retry from the same since point.
    if stats.ok:
        _set_last_export_ts(spreadsheet, now_ts)
        stats.last_export_ts = now_ts
    else:
        stats.last_export_ts = since

    logger.info(stats.summary())
    return stats
