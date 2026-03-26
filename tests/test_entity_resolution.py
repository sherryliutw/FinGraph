"""
Tests for pipeline/entity_resolution.py

All Neo4j and Ollama calls are mocked so tests run fully offline.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from pipeline.entity_resolution import (
    CONFIDENCE_TIER1,
    CONFIDENCE_TIER2,
    CONFIDENCE_TIER3,
    EntityResolver,
    ResolutionResult,
    ResolutionTier,
    TWSEDictionary,
    _is_likely_zh,
    _normalise,
    _parse_llm_response,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def mock_conn():
    """A Neo4j connection mock that returns empty results by default."""
    conn = MagicMock()
    conn.query.return_value = []
    conn.write.return_value = []
    return conn


@pytest.fixture()
def resolver(mock_conn):
    """EntityResolver with LLM disabled (offline)."""
    return EntityResolver(mock_conn, llm_enabled=False)


@pytest.fixture()
def resolver_with_llm(mock_conn):
    """EntityResolver with LLM enabled (Ollama will be mocked per-test)."""
    return EntityResolver(mock_conn, llm_enabled=True)


# ── Unit: helpers ─────────────────────────────────────────────────────────────

class TestHelpers:
    def test_normalise_strips_and_lowercases(self):
        assert _normalise("  TSMC  ") == "tsmc"
        assert _normalise("台積電") == "台積電"

    def test_is_likely_zh_detects_cjk(self):
        assert _is_likely_zh("台積電") is True
        assert _is_likely_zh("TSMC") is False
        assert _is_likely_zh("MediaTek 聯發科") is True
        assert _is_likely_zh("Apple") is False

    def test_parse_llm_response_valid(self):
        raw = json_dumps([
            {"mention": "台積", "resolved_id": "2330", "is_taiwan": True,
             "canonical_name_en": "Taiwan Semiconductor Manufacturing",
             "canonical_name_zh": "台積電"},
        ])
        parsed = _parse_llm_response(raw, ["台積"])
        assert len(parsed) == 1
        assert parsed[0]["resolved_id"] == "2330"

    def test_parse_llm_response_strips_markdown_fence(self):
        raw = "```json\n[{\"mention\":\"NVDA\",\"resolved_id\":\"NVDA\",\"is_taiwan\":false,\"canonical_name_en\":\"NVIDIA\",\"canonical_name_zh\":\"輝達\"}]\n```"
        parsed = _parse_llm_response(raw, ["NVDA"])
        assert parsed[0]["resolved_id"] == "NVDA"

    def test_parse_llm_response_returns_stubs_on_bad_json(self):
        parsed = _parse_llm_response("this is not json at all", ["台積", "NVDA"])
        assert len(parsed) == 2
        assert all(p["resolved_id"] is None for p in parsed)

    def test_parse_llm_response_non_array_returns_stubs(self):
        parsed = _parse_llm_response('{"mention":"台積"}', ["台積"])
        assert parsed[0]["resolved_id"] is None


# ── Unit: TWSEDictionary ──────────────────────────────────────────────────────

class TestTWSEDictionary:
    """
    These tests exercise the in-memory lookup index.
    The dictionary loads from the CSV that was downloaded in Step 4.
    """

    def test_lookup_by_ticker_tw(self):
        d = TWSEDictionary()
        result = d.lookup("2330")
        assert result is not None
        assert result["ticker_tw"] == "2330"

    def test_lookup_by_canonical_name_zh(self):
        d = TWSEDictionary()
        result = d.lookup("台積電")
        assert result is not None
        assert result["ticker_tw"] == "2330"

    def test_lookup_by_canonical_name_en(self):
        d = TWSEDictionary()
        result = d.lookup("Taiwan Semiconductor Manufacturing")
        assert result is not None
        assert result["ticker_tw"] == "2330"

    def test_lookup_by_alias_en(self):
        d = TWSEDictionary()
        result = d.lookup("TSMC")
        assert result is not None
        assert result["ticker_tw"] == "2330"

    def test_lookup_by_alias_zh(self):
        d = TWSEDictionary()
        result = d.lookup("台積")  # alias_zh of 2330
        assert result is not None
        assert result["ticker_tw"] == "2330"

    def test_lookup_case_insensitive_en(self):
        d = TWSEDictionary()
        assert d.lookup("tsmc") is not None
        assert d.lookup("TSMC") is not None

    def test_lookup_mediatek(self):
        d = TWSEDictionary()
        result = d.lookup("MediaTek")
        assert result is not None
        assert result["ticker_tw"] == "2454"

    def test_lookup_global_company_by_ticker(self):
        d = TWSEDictionary()
        result = d.lookup("NVDA")
        assert result is not None
        assert result["canonical_name_en"] == "NVIDIA"
        assert result["ticker_tw"] is None

    def test_lookup_global_company_by_alias_zh(self):
        d = TWSEDictionary()
        result = d.lookup("蘋果")
        assert result is not None
        assert result["canonical_name_en"] == "Apple"

    def test_lookup_global_company_by_alias_en(self):
        d = TWSEDictionary()
        result = d.lookup("Google")
        assert result is not None
        assert result["canonical_name_en"] == "Alphabet"

    def test_lookup_returns_none_for_unknown(self):
        d = TWSEDictionary()
        assert d.lookup("xyzzy_unknown_company_99999") is None

    def test_add_alias_registers_new_key(self):
        d = TWSEDictionary()
        canonical = {"canonical_name_en": "TSMC", "canonical_name_zh": "台積電",
                     "ticker_tw": "2330", "ticker": "2330.TW", "exchange": "TWSE"}
        d.add_alias("台灣晶圓代工", canonical)
        result = d.lookup("台灣晶圓代工")
        assert result is not None
        assert result["ticker_tw"] == "2330"

    def test_ticker_tw_format(self):
        """ticker_tw.TW should also resolve."""
        d = TWSEDictionary()
        result = d.lookup("2330.tw")  # normalised lowercase
        assert result is not None


# ── Integration: EntityResolver tier routing ──────────────────────────────────

class TestEntityResolverTiers:

    def test_tier1_resolves_tsmc_zh(self, resolver):
        results = resolver.resolve_batch(["台積電"])
        r = results[0]
        assert r.resolved is True
        assert r.tier == ResolutionTier.TWSE_DICT
        assert r.confidence == CONFIDENCE_TIER1
        assert r.ticker_tw == "2330"

    def test_tier1_resolves_tsmc_en_alias(self, resolver):
        r = resolver.resolve_mention("TSMC")
        assert r.resolved is True
        assert r.tier == ResolutionTier.TWSE_DICT
        assert r.ticker_tw == "2330"

    def test_tier1_resolves_global_company(self, resolver):
        r = resolver.resolve_mention("NVDA")
        assert r.resolved is True
        assert r.tier == ResolutionTier.TWSE_DICT
        assert r.canonical_name_en == "NVIDIA"

    def test_tier1_resolves_google_alias(self, resolver):
        r = resolver.resolve_mention("Google")
        assert r.resolved is True
        assert r.canonical_name_en == "Alphabet"

    def test_unknown_falls_through_to_unresolved_when_llm_off(self, resolver):
        r = resolver.resolve_mention("nonexistent_xyz_corp_99")
        assert r.resolved is False
        assert r.tier == ResolutionTier.UNRESOLVED
        assert r.confidence == 0.0

    def test_tier2_called_when_tier1_misses(self, mock_conn, resolver):
        """
        Tier-2 is the Neo4j alias query. When tier 1 misses, find_company_by_alias
        is invoked on the connection.
        """
        # Simulate Neo4j returning a match
        mock_conn.query.return_value = [{
            "canonical_name_en": "Foxconn",
            "canonical_name_zh": "鴻海精密工業",
            "ticker": "2317.TW",
            "ticker_tw": "2317",
            "exchange": "TWSE",
            "country": "TW",
            "aliases_en": [],
            "aliases_zh": [],
        }]
        r = resolver.resolve_mention("鴻海集團旗下")
        assert r.resolved is True
        assert r.tier == ResolutionTier.NEO4J_ALIAS
        assert r.confidence == CONFIDENCE_TIER2
        assert r.ticker_tw == "2317"

    def test_batch_deduplicates_mentions(self, resolver):
        """Duplicate mentions should appear in output but only resolved once."""
        results = resolver.resolve_batch(["台積電", "台積電", "TSMC"])
        assert len(results) == 3  # one per input (including duplicate)
        assert results[0].ticker_tw == "2330"
        assert results[1].ticker_tw == "2330"
        assert results[2].ticker_tw == "2330"

    def test_batch_mixed_resolution(self, resolver):
        """Mix of resolvable and unresolvable in one batch."""
        results = resolver.resolve_batch(["TSMC", "unknown_xyz_company"])
        assert results[0].resolved is True
        assert results[1].resolved is False

    def test_resolution_result_str_resolved(self, resolver):
        r = resolver.resolve_mention("TSMC")
        assert "TWSE_DICT" in str(r)
        assert "2330" in str(r)

    def test_resolution_result_str_unresolved(self, resolver):
        r = resolver.resolve_mention("xyzzy_nonexistent")
        assert "UNRESOLVED" in str(r)


# ── Integration: Tier 3 LLM path ─────────────────────────────────────────────

class TestEntityResolverLLM:

    def _make_llm_response(self, items: list[dict]) -> dict:
        """Build a fake Ollama response dict."""
        import json
        return {"message": {"content": json.dumps(items, ensure_ascii=False)}}

    @patch("pipeline.entity_resolution.ollama.chat")
    def test_tier3_resolves_via_llm(self, mock_chat, mock_conn, resolver_with_llm):
        """LLM returns a valid resolution; Neo4j confirms it exists."""
        company_data = [{
            "canonical_name_en": "Hon Hai Precision Industry",
            "canonical_name_zh": "鴻海精密工業",
            "ticker": "2317.TW",
            "ticker_tw": "2317",
            "exchange": "TWSE",
            "country": "TW",
            "aliases_en": ["Foxconn"],
            "aliases_zh": [],
        }]
        mock_chat.return_value = self._make_llm_response([{
            "mention": "鴻海旗下",
            "resolved_id": "2317",
            "is_taiwan": True,
            "canonical_name_en": "Hon Hai Precision Industry",
            "canonical_name_zh": "鴻海精密工業",
        }])
        # Tier-2 misses on "鴻海旗下"; LLM verification call with "2317" succeeds
        mock_conn.query.side_effect = lambda cypher, params=None: (
            company_data if (params or {}).get("alias") == "2317" else []
        )

        r = resolver_with_llm.resolve_mention("鴻海旗下", context="鴻海旗下供應商受益")
        assert r.resolved is True
        assert r.tier == ResolutionTier.LLM_FALLBACK
        assert r.confidence == CONFIDENCE_TIER3
        assert r.ticker_tw == "2317"

    @patch("pipeline.entity_resolution.ollama.chat")
    def test_tier3_writes_alias_back_to_neo4j(self, mock_chat, mock_conn, resolver_with_llm):
        """After tier-3 resolves, the mention should be registered as a new alias."""
        company_data = [{
            "canonical_name_en": "Taiwan Semiconductor Manufacturing",
            "canonical_name_zh": "台積電",
            "ticker": "2330.TW",
            "ticker_tw": "2330",
            "exchange": "TWSE",
            "country": "TW",
            "aliases_en": [],
            "aliases_zh": [],
        }]
        mock_chat.return_value = self._make_llm_response([{
            "mention": "台灣晶片王",
            "resolved_id": "2330",
            "is_taiwan": True,
            "canonical_name_en": "Taiwan Semiconductor Manufacturing",
            "canonical_name_zh": "台積電",
        }])
        # Tier-2 misses on the novel mention; LLM verification with "2330" hits
        mock_conn.query.side_effect = lambda cypher, params=None: (
            company_data if (params or {}).get("alias") == "2330" else []
        )

        resolver_with_llm.resolve_mention("台灣晶片王")

        # alias write-back: conn.write should have been called for the new alias
        assert mock_conn.write.called

    @patch("pipeline.entity_resolution.ollama.chat")
    def test_tier3_new_alias_indexed_in_memory(self, mock_chat, mock_conn, resolver_with_llm):
        """After LLM resolution, the new alias should hit tier-1 next time."""
        company_data = [{
            "canonical_name_en": "Taiwan Semiconductor Manufacturing",
            "canonical_name_zh": "台積電",
            "ticker": "2330.TW",
            "ticker_tw": "2330",
            "exchange": "TWSE",
            "country": "TW",
            "aliases_en": [],
            "aliases_zh": [],
        }]
        mock_chat.return_value = self._make_llm_response([{
            "mention": "全球最大晶圓廠",
            "resolved_id": "2330",
            "is_taiwan": True,
            "canonical_name_en": "Taiwan Semiconductor Manufacturing",
            "canonical_name_zh": "台積電",
        }])
        # Tier-2 misses on the novel mention; LLM verification with "2330" hits
        mock_conn.query.side_effect = lambda cypher, params=None: (
            company_data if (params or {}).get("alias") == "2330" else []
        )

        # First call: resolved by LLM (tier 3)
        r1 = resolver_with_llm.resolve_mention("全球最大晶圓廠")
        assert r1.tier == ResolutionTier.LLM_FALLBACK

        # Second call: should now hit tier 1 (in-memory dict)
        mock_conn.query.reset_mock()
        mock_chat.reset_mock()
        r2 = resolver_with_llm.resolve_mention("全球最大晶圓廠")
        assert r2.tier == ResolutionTier.TWSE_DICT
        assert r2.confidence == CONFIDENCE_TIER1
        mock_chat.assert_not_called()

    @patch("pipeline.entity_resolution.ollama.chat")
    def test_tier3_null_resolved_id_stays_unresolved(self, mock_chat, mock_conn, resolver_with_llm):
        """If LLM returns null for resolved_id, result should be unresolved."""
        mock_chat.return_value = self._make_llm_response([{
            "mention": "某神秘公司",
            "resolved_id": None,
            "is_taiwan": False,
            "canonical_name_en": None,
            "canonical_name_zh": None,
        }])
        r = resolver_with_llm.resolve_mention("某神秘公司")
        assert r.resolved is False
        assert r.tier == ResolutionTier.UNRESOLVED

    @patch("pipeline.entity_resolution.ollama.chat")
    def test_tier3_ollama_failure_returns_unresolved(self, mock_chat, mock_conn, resolver_with_llm):
        """If Ollama raises, the batch should return unresolved (not crash)."""
        mock_chat.side_effect = ConnectionError("Ollama not running")
        r = resolver_with_llm.resolve_mention("unknown_thing_123")
        assert r.resolved is False

    @patch("pipeline.entity_resolution.ollama.chat")
    def test_tier3_batch_single_llm_call(self, mock_chat, mock_conn, resolver_with_llm):
        """Multiple unknowns → exactly ONE Ollama call (batch efficiency)."""
        mock_chat.return_value = self._make_llm_response([
            {"mention": "unk1", "resolved_id": None},
            {"mention": "unk2", "resolved_id": None},
            {"mention": "unk3", "resolved_id": None},
        ])
        resolver_with_llm.resolve_batch(["unk1", "unk2", "unk3"])
        assert mock_chat.call_count == 1  # single batch call, not 3


# ── Confidence constants ───────────────────────────────────────────────────────

class TestConfidenceConstants:
    def test_tier_order(self):
        assert CONFIDENCE_TIER1 > CONFIDENCE_TIER2 > CONFIDENCE_TIER3 > 0


# ── helpers needed by tests ───────────────────────────────────────────────────

import json as _json_mod

def json_dumps(obj) -> str:
    return _json_mod.dumps(obj, ensure_ascii=False)
