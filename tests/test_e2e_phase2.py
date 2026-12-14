"""
tests/test_e2e_phase2.py — FastAPI end-to-end tests via httpx AsyncClient.

Tests the full request chain:
  POST /pipeline/trigger  →  GET /pipeline/status  →  POST /query
  →  GET /graph/nodes  →  POST /export/sheets

All external I/O (Neo4j, Ollama, LLM APIs, Google Sheets, yfinance) is mocked.
Background tasks complete inline with the httpx ASGI transport.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

import api.main as _api_main
from api.main import app

pytestmark = pytest.mark.anyio


# Pin to asyncio — trio is not installed in this environment
@pytest.fixture
def anyio_backend():
    return "asyncio"


# ── Fake pipeline stats ────────────────────────────────────────────────────────

@dataclass
class _FakeStats:
    articles_crawled: int = 8
    articles_new: int = 5
    articles_deduplicated: int = 3
    extractions_ok: int = 4
    extractions_empty: int = 1
    resolution_total: int = 0
    resolution_hits: int = 0
    resolution_misses: int = 0
    nodes_upserted: int = 6
    edges_created: int = 4
    edges_updated: int = 1
    mapper_errors: int = 0
    export_ok: bool = False
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return "FakeStats(ok)"


# ── Fake query result ──────────────────────────────────────────────────────────

_TSMC_RESULT = {
    "rank": 1,
    "display_name": "台積電 (TSMC, 2330.TW)",
    "impact_direction": "positive",
    "impact_magnitude": "high",
    "confidence": 0.92,
    "reasoning": "台積電為全球最大晶圓代工廠，受益於AI晶片需求增長。",
    "graph_path_summary": "NVIDIA → CoWoS → 台積電",
}
_ASE_RESULT = {
    "rank": 2,
    "display_name": "ASE Technology Holding (3711.TW)",
    "impact_direction": "positive",
    "impact_magnitude": "medium",
    "confidence": 0.75,
    "reasoning": "封裝測試需求同步成長。",
    "graph_path_summary": "NVIDIA → Advanced Packaging → ASE",
}

_FAKE_QUERY_RESULT = {
    "ranking": {
        "event_recap": "台積電供應鏈相關公司分析",
        "ranked_companies": [_TSMC_RESULT, _ASE_RESULT],
        "no_results_reason": None,
    },
    "companies": ["Taiwan Semiconductor Manufacturing Co", "ASE Technology Holding"],
}


# ── Fixtures ───────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def reset_pipeline_state(tmp_path, monkeypatch):
    """Reset module-level pipeline state to idle before and after every test.
    Also redirect state persistence to a tmp file so the repo isn't polluted."""
    clean = {"status": "idle", "last_run_at": None, "last_stats": None}
    _api_main._pipeline_state.update(clean)
    monkeypatch.setattr(
        _api_main.settings, "pipeline_state_path", str(tmp_path / "pipeline_state.json")
    )
    yield
    _api_main._pipeline_state.update(clean)


@pytest.fixture(autouse=True)
def disable_admin_token(monkeypatch):
    """Default to no admin token so the existing test surface stays read-write.
    Individual admin-gate tests override this with their own monkeypatch."""
    monkeypatch.setattr(_api_main.settings, "admin_token", "")


@pytest.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        yield ac


def _make_conn_mock(query_side_effects: list | None = None) -> MagicMock:
    """
    Build a Neo4jConnection mock that works as a context manager.
    query() returns items from query_side_effects in order.
    """
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    conn.is_healthy.return_value = True
    conn.write.return_value = None
    if query_side_effects is not None:
        conn.query.side_effect = list(query_side_effects)
    else:
        conn.query.return_value = []
    return conn


def _neo4j_cls(conn: MagicMock) -> MagicMock:
    """Return a class-level mock whose return_value is `conn`."""
    cls = MagicMock()
    cls.return_value = conn
    return cls


def _node_rows(names: list[str]) -> list[dict]:
    """Build fake Neo4j data rows for browse_nodes data query."""
    return [
        {
            "element_id": f"elem-{i}",
            "labels": ["Company"],
            "props": {
                "canonical_name_en": name,
                "canonical_name_zh": f"中文名{i}",
                "ticker_tw": str(2330 + i),
                "exchange": "TWSE",
            },
        }
        for i, name in enumerate(names)
    ]


# ── Pipeline trigger ───────────────────────────────────────────────────────────

class TestPipelineTrigger:
    async def test_trigger_returns_started(self, client):
        with patch("pipeline.run.run", return_value=_FakeStats()):
            resp = await client.post(
                "/pipeline/trigger",
                json={"max_articles_per_source": 2, "skip_export": True},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "started"
        assert "background" in body["message"].lower() or "poll" in body["message"].lower()

    async def test_trigger_rejects_concurrent_run(self, client):
        # Force state to running before the request
        _api_main._pipeline_state["status"] = "running"
        resp = await client.post(
            "/pipeline/trigger",
            json={"skip_export": True},
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "already_running"

    async def test_pipeline_state_is_completed_after_trigger(self, client):
        """
        With httpx ASGI transport the background task completes inline.
        After the trigger POST returns, state should already be 'completed'.
        """
        with patch("pipeline.run.run", return_value=_FakeStats()):
            await client.post(
                "/pipeline/trigger",
                json={"max_articles_per_source": 2, "skip_export": True},
            )
        assert _api_main._pipeline_state["status"] == "completed"

    async def test_pipeline_state_is_failed_when_run_raises(self, client):
        with patch("pipeline.run.run", side_effect=RuntimeError("DB down")):
            await client.post(
                "/pipeline/trigger",
                json={"skip_export": True},
            )
        assert _api_main._pipeline_state["status"] == "failed"


# ── Pipeline status ────────────────────────────────────────────────────────────

class TestPipelineStatus:
    async def test_status_idle_on_clean_state(self, client):
        resp = await client.get("/pipeline/status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "idle"
        assert body["last_run_at"] is None
        assert body["last_stats"] is None

    async def test_status_completed_reports_stats(self, client):
        with patch("pipeline.run.run", return_value=_FakeStats()):
            await client.post(
                "/pipeline/trigger",
                json={"max_articles_per_source": 2, "skip_export": True},
            )

        resp = await client.get("/pipeline/status")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "completed"
        assert body["last_run_at"] is not None
        stats = body["last_stats"]
        assert stats["articles_crawled"] == 8
        assert stats["articles_new"] == 5
        assert stats["nodes_upserted"] == 6
        assert stats["edges_created"] == 4
        assert stats["errors"] == []

    async def test_status_failed_reports_error(self, client):
        with patch("pipeline.run.run", side_effect=RuntimeError("crash")):
            await client.post("/pipeline/trigger", json={"skip_export": True})

        resp = await client.get("/pipeline/status")
        body = resp.json()
        assert body["status"] == "failed"
        assert "crash" in body["last_stats"]["errors"][0]

    async def test_polling_pattern_reaches_terminal_state(self, client):
        """Simulate a polling loop — should resolve in a single poll after trigger."""
        with patch("pipeline.run.run", return_value=_FakeStats()):
            await client.post(
                "/pipeline/trigger",
                json={"max_articles_per_source": 1, "skip_export": True},
            )

        for _ in range(5):  # at most 5 polls
            resp = await client.get("/pipeline/status")
            status = resp.json()["status"]
            if status in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)

        assert status == "completed"


# ── Query endpoint ─────────────────────────────────────────────────────────────

class TestQueryEndpoint:
    async def test_query_returns_200(self, client):
        with patch("api.main.run_query", return_value=_FAKE_QUERY_RESULT):
            resp = await client.post(
                "/query",
                json={"question": "台積電供應鏈有哪些公司？"},
            )
        assert resp.status_code == 200

    async def test_query_echoes_question(self, client):
        q = "台積電供應鏈有哪些公司？"
        with patch("api.main.run_query", return_value=_FAKE_QUERY_RESULT):
            resp = await client.post("/query", json={"question": q})
        assert resp.json()["question"] == q

    async def test_query_returns_ranked_companies(self, client):
        with patch("api.main.run_query", return_value=_FAKE_QUERY_RESULT):
            resp = await client.post(
                "/query",
                json={"question": "台積電供應鏈有哪些公司？"},
            )
        companies = resp.json()["ranked_companies"]
        assert len(companies) == 2

    async def test_query_bilingual_display_names(self, client):
        """display_name must contain both Chinese and English components."""
        with patch("api.main.run_query", return_value=_FAKE_QUERY_RESULT):
            resp = await client.post(
                "/query",
                json={"question": "台積電供應鏈有哪些公司？"},
            )
        companies = resp.json()["ranked_companies"]
        # First result should have Chinese characters and ASCII ticker
        tsmc_name = companies[0]["display_name"]
        assert "台積電" in tsmc_name
        assert "TSMC" in tsmc_name
        assert "2330" in tsmc_name

    async def test_query_ranked_company_schema(self, client):
        """Every ranked company must have all required fields."""
        with patch("api.main.run_query", return_value=_FAKE_QUERY_RESULT):
            resp = await client.post(
                "/query",
                json={"question": "台積電供應鏈有哪些公司？"},
            )
        for co in resp.json()["ranked_companies"]:
            assert "rank" in co
            assert "display_name" in co
            assert "impact_direction" in co
            assert "impact_magnitude" in co
            assert "confidence" in co
            assert "reasoning" in co
            assert co["impact_direction"] in ("positive", "negative", "neutral")
            assert co["impact_magnitude"] in ("high", "medium", "low")
            assert 0.0 <= co["confidence"] <= 1.0

    async def test_query_returns_event_recap(self, client):
        with patch("api.main.run_query", return_value=_FAKE_QUERY_RESULT):
            resp = await client.post(
                "/query",
                json={"question": "台積電供應鏈有哪些公司？"},
            )
        assert resp.json()["event_recap"] == "台積電供應鏈相關公司分析"

    async def test_query_graph_candidates_count(self, client):
        with patch("api.main.run_query", return_value=_FAKE_QUERY_RESULT):
            resp = await client.post(
                "/query",
                json={"question": "台積電供應鏈有哪些公司？"},
            )
        # "companies" list has 2 items in the fake result
        assert resp.json()["graph_candidates_found"] == 2

    async def test_query_use_graph_false(self, client):
        """use_graph=False should be forwarded to run_query."""
        with patch("api.main.run_query", return_value=_FAKE_QUERY_RESULT) as mock_rq:
            await client.post(
                "/query",
                json={"question": "test", "use_graph": False},
            )
        _, kwargs = mock_rq.call_args
        assert kwargs["use_graph"] is False

    async def test_query_engine_error_returns_500(self, client):
        with patch("api.main.run_query", side_effect=RuntimeError("LLM unreachable")):
            resp = await client.post(
                "/query",
                json={"question": "台積電供應鏈有哪些公司？"},
            )
        assert resp.status_code == 500
        assert "Query engine error" in resp.json()["detail"]


# ── Graph nodes endpoint ───────────────────────────────────────────────────────

class TestGraphNodes:
    def _browse_conn(self, names: list[str]) -> MagicMock:
        """Return a conn mock for browse_nodes (count → data queries)."""
        return _make_conn_mock(
            query_side_effects=[
                [{"total": len(names)}],
                _node_rows(names),
            ]
        )

    async def test_nodes_returns_200(self, client):
        conn = self._browse_conn(["Taiwan Semiconductor Manufacturing Co"])
        with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
            resp = await client.get("/graph/nodes")
        assert resp.status_code == 200

    async def test_nodes_response_schema(self, client):
        conn = self._browse_conn(["TSMC", "ASE Technology"])
        with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
            resp = await client.get("/graph/nodes")
        body = resp.json()
        assert "total" in body
        assert "page" in body
        assert "limit" in body
        assert "nodes" in body

    async def test_nodes_contains_new_entities(self, client):
        """After pipeline ingestion, nodes should be present in the graph."""
        names = [
            "Taiwan Semiconductor Manufacturing Co",
            "ASE Technology Holding",
            "MediaTek Inc",
        ]
        conn = self._browse_conn(names)
        with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
            resp = await client.get("/graph/nodes")
        body = resp.json()
        assert body["total"] == 3
        assert len(body["nodes"]) == 3

    async def test_nodes_entity_has_bilingual_properties(self, client):
        conn = self._browse_conn(["Taiwan Semiconductor Manufacturing Co"])
        with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
            resp = await client.get("/graph/nodes")
        node = resp.json()["nodes"][0]
        props = node["properties"]
        assert "canonical_name_en" in props
        assert "canonical_name_zh" in props
        assert props["canonical_name_en"] == "Taiwan Semiconductor Manufacturing Co"

    async def test_nodes_type_filter_company(self, client):
        conn = self._browse_conn(["TSMC"])
        with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
            resp = await client.get("/graph/nodes?type=Company")
        assert resp.status_code == 200

    async def test_nodes_search_filters_by_name(self, client):
        conn = self._browse_conn(["Taiwan Semiconductor Manufacturing Co"])
        with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
            resp = await client.get("/graph/nodes?search=TSMC")
        assert resp.status_code == 200
        # Search param should have been forwarded to the Neo4j query
        called_params = conn.query.call_args_list[0][0][1]
        assert called_params["search"] == "TSMC"

    async def test_nodes_invalid_type_returns_400(self, client):
        resp = await client.get("/graph/nodes?type=InvalidLabel")
        assert resp.status_code == 400
        assert "InvalidLabel" in resp.json()["detail"]

    async def test_nodes_empty_graph_returns_zero_total(self, client):
        conn = self._browse_conn([])
        with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
            resp = await client.get("/graph/nodes")
        body = resp.json()
        assert body["total"] == 0
        assert body["nodes"] == []

    async def test_nodes_pagination_params_forwarded(self, client):
        conn = self._browse_conn(["TSMC"])
        with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
            resp = await client.get("/graph/nodes?page=2&limit=5")
        assert resp.status_code == 200
        body = resp.json()
        assert body["page"] == 2
        assert body["limit"] == 5
        # SKIP should be (page-1)*limit = 5
        data_params = conn.query.call_args_list[1][0][1]
        assert data_params["skip"] == 5


# ── Export endpoint ────────────────────────────────────────────────────────────

class TestExportSheets:
    async def test_export_returns_501_when_not_configured(self, client):
        """If Google Sheets env vars are missing, expect 501."""
        with patch.object(_api_main.settings, "google_service_account_json", ""):
            with patch.object(_api_main.settings, "google_sheets_spreadsheet_id", ""):
                resp = await client.post("/export/sheets")
        assert resp.status_code == 501
        assert "GOOGLE_SERVICE_ACCOUNT_JSON" in resp.json()["detail"]

    async def test_export_succeeds_with_mocked_gspread(self, client):
        """With credentials configured and export_to_sheets mocked, expect 200."""
        mock_export = MagicMock(return_value=None)
        conn = _make_conn_mock()

        with patch.object(_api_main.settings, "google_service_account_json", "/fake/sa.json"):
            with patch.object(_api_main.settings, "google_sheets_spreadsheet_id", "fake-sheet-id"):
                with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
                    with patch("graph.export.export_to_sheets", mock_export):
                        resp = await client.post("/export/sheets")

        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "completed" in body["message"].lower()

    async def test_export_calls_export_to_sheets_once(self, client):
        mock_export = MagicMock(return_value=None)
        conn = _make_conn_mock()

        with patch.object(_api_main.settings, "google_service_account_json", "/fake/sa.json"):
            with patch.object(_api_main.settings, "google_sheets_spreadsheet_id", "fake-sheet-id"):
                with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
                    with patch("graph.export.export_to_sheets", mock_export):
                        await client.post("/export/sheets")

        mock_export.assert_called_once()

    async def test_export_returns_500_on_sheets_error(self, client):
        conn = _make_conn_mock()

        with patch.object(_api_main.settings, "google_service_account_json", "/fake/sa.json"):
            with patch.object(_api_main.settings, "google_sheets_spreadsheet_id", "fake-sheet-id"):
                with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
                    with patch(
                        "graph.export.export_to_sheets",
                        side_effect=RuntimeError("Sheets quota exceeded"),
                    ):
                        resp = await client.post("/export/sheets")

        assert resp.status_code == 500
        assert "quota exceeded" in resp.json()["detail"]


# ── Full chain ─────────────────────────────────────────────────────────────────

class TestFullChain:
    """
    Single test that exercises the complete Phase 2 flow through the API:
      1. POST /pipeline/trigger  — ingest articles (mocked pipeline)
      2. GET  /pipeline/status   — confirm completed + stats
      3. POST /query             — NL query in Chinese → ranked companies
      4. GET  /graph/nodes       — verify entities exist
      5. POST /export/sheets     — export to Sheets (mocked gspread)
    """

    async def test_full_phase2_chain(self, client):
        # ── 1. Trigger pipeline ─────────────────────────────────────────────

        with patch("pipeline.run.run", return_value=_FakeStats()):
            trigger_resp = await client.post(
                "/pipeline/trigger",
                json={"max_articles_per_source": 3, "skip_export": True},
            )

        assert trigger_resp.status_code == 200
        assert trigger_resp.json()["status"] == "started"

        # ── 2. Poll status until terminal ───────────────────────────────────

        final_status = None
        for _ in range(10):
            status_resp = await client.get("/pipeline/status")
            assert status_resp.status_code == 200
            final_status = status_resp.json()["status"]
            if final_status in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)

        assert final_status == "completed", f"Pipeline ended in state: {final_status}"

        stats = status_resp.json()["last_stats"]
        assert stats["articles_crawled"] == 8
        assert stats["nodes_upserted"] == 6
        assert stats["edges_created"] == 4
        assert stats["errors"] == []

        # ── 3. Query in Chinese ─────────────────────────────────────────────

        with patch("api.main.run_query", return_value=_FAKE_QUERY_RESULT):
            query_resp = await client.post(
                "/query",
                json={"question": "台積電供應鏈有哪些公司？", "min_confidence": 0.5},
            )

        assert query_resp.status_code == 200
        query_body = query_resp.json()
        assert query_body["question"] == "台積電供應鏈有哪些公司？"
        assert len(query_body["ranked_companies"]) == 2

        # Verify bilingual names
        first = query_body["ranked_companies"][0]
        assert "台積電" in first["display_name"]
        assert "TSMC" in first["display_name"]
        assert first["impact_direction"] == "positive"
        assert first["confidence"] >= 0.5

        second = query_body["ranked_companies"][1]
        assert second["rank"] == 2
        assert "ASE" in second["display_name"]

        # ── 4. Browse nodes — entities exist in graph ───────────────────────

        company_names = [
            "Taiwan Semiconductor Manufacturing Co",
            "ASE Technology Holding",
            "MediaTek Inc",
            "NVIDIA Corp",
        ]
        browse_conn = _make_conn_mock(
            query_side_effects=[
                [{"total": len(company_names)}],
                _node_rows(company_names),
            ]
        )
        with patch("api.main.Neo4jConnection", _neo4j_cls(browse_conn)):
            nodes_resp = await client.get("/graph/nodes?type=Company&limit=20")

        assert nodes_resp.status_code == 200
        nodes_body = nodes_resp.json()
        assert nodes_body["total"] == 4
        assert len(nodes_body["nodes"]) == 4

        node_names_en = [n["properties"]["canonical_name_en"] for n in nodes_body["nodes"]]
        assert "Taiwan Semiconductor Manufacturing Co" in node_names_en
        assert "ASE Technology Holding" in node_names_en

        # All nodes should have bilingual properties set
        for node in nodes_body["nodes"]:
            assert "canonical_name_en" in node["properties"]
            assert "canonical_name_zh" in node["properties"]

        # ── 5. Export to Google Sheets ──────────────────────────────────────

        mock_export = MagicMock(return_value=None)
        export_conn = _make_conn_mock()

        with patch.object(_api_main.settings, "google_service_account_json", "/srv/sa.json"):
            with patch.object(_api_main.settings, "google_sheets_spreadsheet_id", "abc123"):
                with patch("api.main.Neo4jConnection", _neo4j_cls(export_conn)):
                    with patch("graph.export.export_to_sheets", mock_export):
                        export_resp = await client.post("/export/sheets")

        assert export_resp.status_code == 200
        assert export_resp.json()["success"] is True
        mock_export.assert_called_once()


# ── Admin gate ─────────────────────────────────────────────────────────────────

class TestAdminGate:
    """When ADMIN_TOKEN is set, write endpoints require X-Admin-Token."""

    _TOKEN = "secret-admin-token-xyz"

    @pytest.fixture(autouse=True)
    def set_admin_token(self, monkeypatch):
        monkeypatch.setattr(_api_main.settings, "admin_token", self._TOKEN)

    async def test_trigger_without_token_is_401(self, client):
        resp = await client.post("/pipeline/trigger", json={"skip_export": True})
        assert resp.status_code == 401
        assert "Admin" in resp.json()["detail"]

    async def test_trigger_with_wrong_token_is_401(self, client):
        resp = await client.post(
            "/pipeline/trigger",
            json={"skip_export": True},
            headers={"X-Admin-Token": "wrong"},
        )
        assert resp.status_code == 401

    async def test_trigger_with_correct_token_succeeds(self, client):
        with patch("pipeline.run.run", return_value=_FakeStats()):
            resp = await client.post(
                "/pipeline/trigger",
                json={"skip_export": True},
                headers={"X-Admin-Token": self._TOKEN},
            )
        assert resp.status_code == 200
        assert resp.json()["status"] == "started"

    async def test_upload_without_token_is_401(self, client):
        resp = await client.post(
            "/upload/supplier-list",
            files={"file": ("test.csv", b"supplier,customer\nA,B\n", "text/csv")},
        )
        assert resp.status_code == 401

    async def test_confirm_without_token_is_401(self, client):
        resp = await client.post(
            "/graph/node/TSMC/confirm",
            json={"to_node_id": "Apple", "rel_type": "SUPPLIES_TO",
                  "new_confidence": 0.9, "action": "confirm"},
        )
        assert resp.status_code == 401

    async def test_export_without_token_is_401(self, client):
        resp = await client.post("/export/sheets")
        assert resp.status_code == 401

    async def test_read_endpoints_remain_public(self, client):
        """Read-only endpoints don't require a token even when one is set."""
        # /pipeline/status
        resp = await client.get("/pipeline/status")
        assert resp.status_code == 200

        # /query (mock the engine)
        with patch("api.main.run_query", return_value=_FAKE_QUERY_RESULT):
            resp = await client.post("/query", json={"question": "test"})
        assert resp.status_code == 200

        # /graph/nodes
        conn = _make_conn_mock(query_side_effects=[[{"total": 0}], []])
        with patch("api.main.Neo4jConnection", _neo4j_cls(conn)):
            resp = await client.get("/graph/nodes")
        assert resp.status_code == 200


# ── Pipeline state persistence ─────────────────────────────────────────────────

class TestPipelineStatePersistence:
    async def test_state_written_to_disk_after_completion(self, client):
        with patch("pipeline.run.run", return_value=_FakeStats()):
            await client.post(
                "/pipeline/trigger",
                json={"max_articles_per_source": 1, "skip_export": True},
            )

        from pathlib import Path
        path = Path(_api_main.settings.pipeline_state_path)
        assert path.exists(), "state file should be written on completion"
        import json as _json
        data = _json.loads(path.read_text())
        assert data["status"] == "completed"
        assert data["last_stats"]["articles_crawled"] == 8

    async def test_load_on_startup_coerces_stale_running_to_failed(self, tmp_path):
        """A leftover 'running' status from a killed process should become 'failed'."""
        import json as _json

        state_file = tmp_path / "pipeline_state.json"
        state_file.write_text(_json.dumps({
            "status": "running",
            "last_run_at": "2026-05-01T00:00:00+00:00",
            "last_stats": {"articles_crawled": 0, "errors": []},
        }))

        # Point the loader at our stale file and re-run it.
        original_path = _api_main.settings.pipeline_state_path
        original_state = dict(_api_main._pipeline_state)
        try:
            _api_main.settings.pipeline_state_path = str(state_file)
            _api_main._pipeline_state.update({"status": "idle", "last_run_at": None, "last_stats": None})
            _api_main._load_pipeline_state()
            assert _api_main._pipeline_state["status"] == "failed"
            errs = _api_main._pipeline_state["last_stats"]["errors"]
            assert any("restart" in e.lower() for e in errs)
        finally:
            _api_main.settings.pipeline_state_path = original_path
            _api_main._pipeline_state.clear()
            _api_main._pipeline_state.update(original_state)

    async def test_load_on_startup_preserves_completed_state(self, tmp_path):
        import json as _json

        state_file = tmp_path / "pipeline_state.json"
        state_file.write_text(_json.dumps({
            "status": "completed",
            "last_run_at": "2026-05-01T00:00:00+00:00",
            "last_stats": {"articles_crawled": 42, "errors": []},
        }))

        original_path = _api_main.settings.pipeline_state_path
        original_state = dict(_api_main._pipeline_state)
        try:
            _api_main.settings.pipeline_state_path = str(state_file)
            _api_main._pipeline_state.update({"status": "idle", "last_run_at": None, "last_stats": None})
            _api_main._load_pipeline_state()
            assert _api_main._pipeline_state["status"] == "completed"
            assert _api_main._pipeline_state["last_stats"]["articles_crawled"] == 42
        finally:
            _api_main.settings.pipeline_state_path = original_path
            _api_main._pipeline_state.clear()
            _api_main._pipeline_state.update(original_state)
