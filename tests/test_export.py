"""
tests/test_export.py — Unit tests for graph/export.py.

All Google Sheets and Neo4j calls are mocked.  No network I/O.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch, call

import pytest

import graph.export as export_module
from graph.export import (
    _EPOCH,
    _COMPANY_HEADERS,
    _EDGE_HEADERS,
    _EVENT_HEADERS,
    _META_HEADERS,
    _export_companies,
    _export_edges,
    _export_events,
    _get_last_export_ts,
    _set_last_export_ts,
    export_to_sheets,
    ExportStats,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_worksheet(existing_rows: list[list] | None = None) -> MagicMock:
    """Return a mock Worksheet whose get_all_values() returns existing_rows."""
    ws = MagicMock()
    ws.get_all_values.return_value = existing_rows if existing_rows is not None else []
    return ws


def _make_spreadsheet(sheet_map: dict[str, MagicMock] | None = None) -> MagicMock:
    """Return a mock Spreadsheet whose worksheet() dispatches from sheet_map."""
    sheet_map = sheet_map or {}
    sp = MagicMock()

    def _worksheet(title: str) -> MagicMock:
        if title in sheet_map:
            return sheet_map[title]
        from gspread import WorksheetNotFound
        raise WorksheetNotFound(title)

    sp.worksheet.side_effect = _worksheet
    sp.add_worksheet.side_effect = lambda title, rows, cols: sheet_map.setdefault(
        title, _make_worksheet()
    )
    return sp


def _make_conn(rows: list[dict]) -> MagicMock:
    """Return a mock Neo4jConnection whose query() always returns rows."""
    conn = MagicMock()
    conn.query.return_value = rows
    return conn


# ── ExportStats ───────────────────────────────────────────────────────────────

class TestExportStats:
    def test_ok_when_no_errors(self):
        stats = ExportStats(companies_added=3, edges_added=5, events_added=1)
        assert stats.ok is True

    def test_not_ok_when_errors(self):
        stats = ExportStats(errors=["companies: boom"])
        assert stats.ok is False

    def test_summary_ok(self):
        stats = ExportStats(companies_added=2, edges_added=4, events_added=0)
        summary = stats.summary()
        assert "ok" in summary
        assert "companies+=2" in summary
        assert "edges+=4" in summary
        assert "events+=0" in summary

    def test_summary_errors(self):
        stats = ExportStats(errors=["edges: timeout", "events: boom"])
        assert "2 error(s)" in stats.summary()


# ── _get_last_export_ts ───────────────────────────────────────────────────────

class TestGetLastExportTs:
    def test_returns_epoch_on_empty_sheet(self):
        ws = _make_worksheet([])  # no rows at all
        sp = _make_spreadsheet({"Meta": ws})
        result = _get_last_export_ts(sp)
        assert result == _EPOCH
        ws.append_row.assert_called_once_with(_META_HEADERS)

    def test_returns_epoch_when_only_header_row(self):
        ws = _make_worksheet([_META_HEADERS])  # header row, no data
        sp = _make_spreadsheet({"Meta": ws})
        result = _get_last_export_ts(sp)
        assert result == _EPOCH

    def test_returns_stored_timestamp(self):
        ts = "2026-03-26T00:00:00+00:00"
        ws = _make_worksheet([_META_HEADERS, [ts, "FinGraph automated export"]])
        sp = _make_spreadsheet({"Meta": ws})
        result = _get_last_export_ts(sp)
        assert result == ts

    def test_returns_epoch_when_timestamp_cell_empty(self):
        ws = _make_worksheet([_META_HEADERS, ["", ""]])
        sp = _make_spreadsheet({"Meta": ws})
        result = _get_last_export_ts(sp)
        assert result == _EPOCH


# ── _set_last_export_ts ───────────────────────────────────────────────────────

class TestSetLastExportTs:
    def test_appends_row_on_first_run(self):
        ts = "2026-03-27T00:00:00+00:00"
        ws = _make_worksheet([_META_HEADERS])  # only header, no data row yet
        sp = MagicMock()
        sp.worksheet.return_value = ws
        _set_last_export_ts(sp, ts)
        ws.append_row.assert_called_once_with([ts, "FinGraph automated export"])

    def test_updates_existing_row(self):
        ts = "2026-03-27T00:00:00+00:00"
        ws = _make_worksheet([_META_HEADERS, ["2026-03-26T00:00:00+00:00", "old"]])
        sp = MagicMock()
        sp.worksheet.return_value = ws
        _set_last_export_ts(sp, ts)
        ws.update.assert_called_once_with("A2:B2", [[ts, "FinGraph automated export"]])


# ── _export_companies ─────────────────────────────────────────────────────────

class TestExportCompanies:
    def _tsmc_row(self) -> dict:
        return {
            "stock_code": "2330",
            "name_en": "Taiwan Semiconductor Manufacturing Co",
            "name_zh": "台灣積體電路製造",
            "ticker": "TSM",
            "exchange": "NYSE",
            "country": "TW",
        }

    def _ase_row(self) -> dict:
        return {
            "stock_code": "2311",
            "name_en": "ASE Technology Holding",
            "name_zh": "日月光投控",
            "ticker": "",
            "exchange": "TWSE",
            "country": "TW",
        }

    def test_writes_header_and_data_on_empty_sheet(self):
        ws = _make_worksheet([])  # empty sheet
        sp = _make_spreadsheet({"Companies": ws})
        conn = _make_conn([self._tsmc_row()])

        added = _export_companies(conn, sp)

        assert added == 1
        ws.append_row.assert_called_once_with(_COMPANY_HEADERS)
        rows_written = ws.append_rows.call_args[0][0]
        assert len(rows_written) == 1
        assert rows_written[0] == [
            "2330",
            "Taiwan Semiconductor Manufacturing Co",
            "台灣積體電路製造",
            "TSM",
            "NYSE",
            "TW",
        ]

    def test_bilingual_names_and_tickers_are_correct(self):
        ws = _make_worksheet([])
        sp = _make_spreadsheet({"Companies": ws})
        conn = _make_conn([self._tsmc_row(), self._ase_row()])

        added = _export_companies(conn, sp)

        assert added == 2
        rows_written = ws.append_rows.call_args[0][0]
        # verify TSMC row
        tsmc = rows_written[0]
        assert tsmc[0] == "2330"          # stock_code
        assert tsmc[1] == "Taiwan Semiconductor Manufacturing Co"  # name_en
        assert tsmc[2] == "台灣積體電路製造"  # name_zh
        assert tsmc[3] == "TSM"            # ticker
        assert tsmc[4] == "NYSE"           # exchange
        # verify ASE row
        ase = rows_written[1]
        assert ase[1] == "ASE Technology Holding"
        assert ase[2] == "日月光投控"
        assert ase[3] == ""               # empty ticker is preserved

    def test_skips_companies_already_in_sheet(self):
        existing = [
            _COMPANY_HEADERS,
            ["2330", "Taiwan Semiconductor Manufacturing Co", "台灣積體電路製造", "TSM", "NYSE", "TW"],
        ]
        ws = _make_worksheet(existing)
        sp = _make_spreadsheet({"Companies": ws})
        conn = _make_conn([self._tsmc_row(), self._ase_row()])

        added = _export_companies(conn, sp)

        assert added == 1
        rows_written = ws.append_rows.call_args[0][0]
        assert rows_written[0][1] == "ASE Technology Holding"

    def test_empty_neo4j_result_returns_zero(self):
        ws = _make_worksheet([_COMPANY_HEADERS])
        sp = _make_spreadsheet({"Companies": ws})
        conn = _make_conn([])

        added = _export_companies(conn, sp)

        assert added == 0
        ws.append_rows.assert_not_called()

    def test_skips_rows_with_empty_name_en(self):
        row = {**self._tsmc_row(), "name_en": ""}
        ws = _make_worksheet([])
        sp = _make_spreadsheet({"Companies": ws})
        conn = _make_conn([row])

        added = _export_companies(conn, sp)

        assert added == 0
        ws.append_rows.assert_not_called()


# ── _export_edges ─────────────────────────────────────────────────────────────

class TestExportEdges:
    def _supplies_row(self) -> dict:
        return {
            "from_node": "Taiwan Semiconductor Manufacturing Co",
            "to_node": "Apple Inc",
            "rel_type": "SUPPLIES_TO",
            "component_category": "Logic IC",
            "confidence": "0.85",
            "source": "https://example.com/article1",
            "date_verified": "2026-03-25T12:00:00+00:00",
        }

    def test_writes_header_on_empty_sheet(self):
        ws = _make_worksheet([])
        sp = _make_spreadsheet({"Edges": ws})
        conn = _make_conn([self._supplies_row()])

        _export_edges(conn, sp, _EPOCH)

        ws.append_row.assert_called_once_with(_EDGE_HEADERS)

    def test_confidence_and_source_are_included(self):
        ws = _make_worksheet([_EDGE_HEADERS])
        sp = _make_spreadsheet({"Edges": ws})
        conn = _make_conn([self._supplies_row()])

        added = _export_edges(conn, sp, _EPOCH)

        assert added == 1
        row = ws.append_rows.call_args[0][0][0]
        assert row[0] == "Taiwan Semiconductor Manufacturing Co"  # from_node
        assert row[1] == "Apple Inc"                             # to_node
        assert row[2] == "SUPPLIES_TO"                           # rel_type
        assert row[3] == "Logic IC"                              # component_category
        assert row[4] == "0.85"                                  # confidence
        assert row[5] == "https://example.com/article1"          # source
        assert row[6] == "2026-03-25T12:00:00+00:00"            # date_verified

    def test_passes_since_to_neo4j_query(self):
        ws = _make_worksheet([_EDGE_HEADERS])
        sp = _make_spreadsheet({"Edges": ws})
        conn = _make_conn([])
        since = "2026-03-20T00:00:00+00:00"

        _export_edges(conn, sp, since)

        query_kwargs = conn.query.call_args[0][1]  # second positional arg = params dict
        assert query_kwargs["since"] == since
        assert query_kwargs["epoch"] == _EPOCH

    def test_empty_neo4j_result_returns_zero(self):
        ws = _make_worksheet([_EDGE_HEADERS])
        sp = _make_spreadsheet({"Edges": ws})
        conn = _make_conn([])

        added = _export_edges(conn, sp, _EPOCH)

        assert added == 0
        ws.append_rows.assert_not_called()

    def test_incremental_since_parameter_propagated(self):
        """Verify the since timestamp is forwarded, not silently replaced."""
        ws = _make_worksheet([_EDGE_HEADERS])
        sp = _make_spreadsheet({"Edges": ws})
        conn = _make_conn([])
        since = "2026-01-15T08:00:00+00:00"

        _export_edges(conn, sp, since)

        params = conn.query.call_args[0][1]
        assert params["since"] == since


# ── _export_events ────────────────────────────────────────────────────────────

class TestExportEvents:
    def _event_row(self) -> dict:
        return {
            "headline": "TSMC raises guidance on AI chip demand",
            "date": "2026-03-25T08:00:00+00:00",
            "type": "EARNINGS",
            "source_url": "https://example.com/tsmc-guidance",
            "entities_list": ["Taiwan Semiconductor Manufacturing Co", "NVIDIA Corp"],
        }

    def test_writes_header_on_empty_sheet(self):
        ws = _make_worksheet([])
        sp = _make_spreadsheet({"Events": ws})
        conn = _make_conn([self._event_row()])

        _export_events(conn, sp, _EPOCH)

        ws.append_row.assert_called_once_with(_EVENT_HEADERS)

    def test_entities_joined_as_csv(self):
        ws = _make_worksheet([_EVENT_HEADERS])
        sp = _make_spreadsheet({"Events": ws})
        conn = _make_conn([self._event_row()])

        added = _export_events(conn, sp, _EPOCH)

        assert added == 1
        row = ws.append_rows.call_args[0][0][0]
        assert row[4] == "Taiwan Semiconductor Manufacturing Co, NVIDIA Corp"

    def test_passes_since_to_neo4j_query(self):
        ws = _make_worksheet([_EVENT_HEADERS])
        sp = _make_spreadsheet({"Events": ws})
        conn = _make_conn([])
        since = "2026-03-20T00:00:00+00:00"

        _export_events(conn, sp, since)

        params = conn.query.call_args[0][1]
        assert params["since"] == since

    def test_empty_entities_list_is_empty_string(self):
        row = {**self._event_row(), "entities_list": []}
        ws = _make_worksheet([_EVENT_HEADERS])
        sp = _make_spreadsheet({"Events": ws})
        conn = _make_conn([row])

        _export_events(conn, sp, _EPOCH)

        written_row = ws.append_rows.call_args[0][0][0]
        assert written_row[4] == ""

    def test_none_entities_list_is_empty_string(self):
        row = {**self._event_row(), "entities_list": None}
        ws = _make_worksheet([_EVENT_HEADERS])
        sp = _make_spreadsheet({"Events": ws})
        conn = _make_conn([row])

        _export_events(conn, sp, _EPOCH)

        written_row = ws.append_rows.call_args[0][0][0]
        assert written_row[4] == ""

    def test_empty_neo4j_result_returns_zero(self):
        ws = _make_worksheet([_EVENT_HEADERS])
        sp = _make_spreadsheet({"Events": ws})
        conn = _make_conn([])

        added = _export_events(conn, sp, _EPOCH)

        assert added == 0
        ws.append_rows.assert_not_called()


# ── export_to_sheets (integration) ───────────────────────────────────────────

class TestExportToSheets:
    """Tests for the public entry point.  _build_gc is always mocked."""

    def _make_full_spreadsheet(self) -> tuple[MagicMock, dict[str, MagicMock]]:
        """Return (spreadsheet, sheets_by_name) with all four worksheets pre-populated."""
        sheets = {
            "Meta":      _make_worksheet([_META_HEADERS]),
            "Companies": _make_worksheet([_COMPANY_HEADERS]),
            "Edges":     _make_worksheet([_EDGE_HEADERS]),
            "Events":    _make_worksheet([_EVENT_HEADERS]),
        }
        sp = _make_spreadsheet(sheets)
        return sp, sheets

    def test_advances_timestamp_on_full_success(self):
        sp, _ = self._make_full_spreadsheet()
        conn = _make_conn([])

        with patch.object(export_module, "_build_gc") as mock_gc:
            mock_gc.return_value.open_by_key.return_value = sp
            stats = export_to_sheets(conn)

        assert stats.ok
        assert stats.last_export_ts != _EPOCH and stats.last_export_ts != ""

    def test_does_not_advance_timestamp_on_partial_failure(self):
        sp, sheets = self._make_full_spreadsheet()
        sheets["Companies"].get_all_values.side_effect = RuntimeError("network error")
        conn = _make_conn([])

        with patch.object(export_module, "_build_gc") as mock_gc:
            mock_gc.return_value.open_by_key.return_value = sp
            stats = export_to_sheets(conn)

        assert not stats.ok
        assert "companies" in stats.errors[0]
        # timestamp is frozen at since (no update call)
        meta_ws = sheets["Meta"]
        meta_ws.update.assert_not_called()

    def test_counts_reported_correctly(self):
        sp, _ = self._make_full_spreadsheet()
        company_row = {
            "stock_code": "2330", "name_en": "TSMC", "name_zh": "台積電",
            "ticker": "TSM", "exchange": "NYSE", "country": "TW",
        }
        edge_row = {
            "from_node": "TSMC", "to_node": "Apple Inc", "rel_type": "SUPPLIES_TO",
            "component_category": "", "confidence": "0.9", "source": "url",
            "date_verified": "2026-03-25T00:00:00+00:00",
        }
        event_row = {
            "headline": "TSMC beats earnings", "date": "2026-03-25T00:00:00+00:00",
            "type": "EARNINGS", "source_url": "url", "entities_list": ["TSMC"],
        }

        conn = MagicMock()
        conn.query.side_effect = [[company_row], [edge_row], [event_row]]

        with patch.object(export_module, "_build_gc") as mock_gc:
            mock_gc.return_value.open_by_key.return_value = sp
            stats = export_to_sheets(conn)

        assert stats.companies_added == 1
        assert stats.edges_added == 1
        assert stats.events_added == 1

    def test_handles_all_empty_result_sets_gracefully(self):
        sp, _ = self._make_full_spreadsheet()
        conn = _make_conn([])

        with patch.object(export_module, "_build_gc") as mock_gc:
            mock_gc.return_value.open_by_key.return_value = sp
            stats = export_to_sheets(conn)

        assert stats.ok
        assert stats.companies_added == 0
        assert stats.edges_added == 0
        assert stats.events_added == 0

    def test_edges_and_events_still_run_after_companies_failure(self):
        """Individual sheet failures must not abort the other sheets."""
        sp, sheets = self._make_full_spreadsheet()
        sheets["Companies"].get_all_values.side_effect = RuntimeError("companies boom")
        conn = _make_conn([])

        with patch.object(export_module, "_build_gc") as mock_gc:
            mock_gc.return_value.open_by_key.return_value = sp
            stats = export_to_sheets(conn)

        # Edges and Events queries were still attempted
        assert conn.query.call_count == 2  # edges + events (companies failed before query)

    def test_incremental_since_read_from_meta_sheet(self):
        """export_to_sheets must read since from Meta and pass it to edge/event queries."""
        ts = "2026-03-20T00:00:00+00:00"
        sheets = {
            "Meta":      _make_worksheet([_META_HEADERS, [ts, "FinGraph automated export"]]),
            "Companies": _make_worksheet([_COMPANY_HEADERS]),
            "Edges":     _make_worksheet([_EDGE_HEADERS]),
            "Events":    _make_worksheet([_EVENT_HEADERS]),
        }
        sp = _make_spreadsheet(sheets)
        conn = _make_conn([])

        with patch.object(export_module, "_build_gc") as mock_gc:
            mock_gc.return_value.open_by_key.return_value = sp
            export_to_sheets(conn)

        # Both edge and event queries should have received since=ts
        edge_params = conn.query.call_args_list[1][0][1]  # 2nd call = edges
        event_params = conn.query.call_args_list[2][0][1]  # 3rd call = events
        assert edge_params["since"] == ts
        assert event_params["since"] == ts
