"""News gate, AI signal light, and the supplier lookup in the query engine (all I/O mocked)."""
import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from graph.queries import signal_light
from models.article import Article
from models.nodes import NewsCategory
from pipeline.llm_extraction import ArticleExtractor
from pipeline.query import traverse_graph

ARTICLE = Article(
    title="US tightens chip export limits", source="t", url="https://x.test/1",
    published_at=datetime(2026, 12, 1, tzinfo=timezone.utc), body_text="...", language="en",
)
EXTRACTION = json.dumps({
    "companies": [{"mention": "NVIDIA", "ticker": "NVDA"}],
    "event_type": "product_launch", "summary": "NVIDIA launched a GPU.",
})


def _process(*replies):
    with patch("pipeline.llm_extraction._call_llm", side_effect=replies) as llm:
        return ArticleExtractor().process(ARTICLE), llm.call_count


def test_product_runs_full_extraction():
    result, calls = _process('{"category": "product"}', EXTRACTION, "[]")
    assert calls == 3
    assert result.events[0].category is NewsCategory.PRODUCT
    assert result.companies and result.relationships


@pytest.mark.parametrize("category", ["company_policy", "national_policy"])
def test_policy_stores_event_without_downstream_edges(category):
    result, calls = _process(json.dumps(
        {"category": category, "ai_outlook": -0.5, "summary": "Limits tightened."}))
    assert calls == 1
    event = result.events[0]
    assert (event.category.value, event.sentiment_score) == (category, -0.5)
    assert not result.companies and not result.relationships


@pytest.mark.parametrize("reply", [
    '{"category": "other"}', '{"category": "sports"}', "not json", RuntimeError("down")])
def test_other_and_failures_write_nothing(reply):
    result, calls = _process(reply)
    assert calls == 1 and not result.events and not result.companies


@pytest.mark.parametrize("score,events,light", [
    (0.4, 5, "red"), (0.15, 5, "yellow-red"), (0.0, 5, "green"), (-0.15, 5, "green"),
    (-0.3, 5, "yellow-blue"), (-0.41, 5, "blue"),
    (0.9, 4, "insufficient_data"), (None, 0, "insufficient_data")])
def test_signal_light(score, events, light):
    assert signal_light(score, events) == light


def test_query_reaches_suppliers_of_demand_company():
    def query(cypher, params):
        if "supplier_name_en" in cypher:
            return [{"supplier_name_en": "Quanta", "ticker_tw": "2382", "confidence": 0.9}]
        if "$alias" in cypher:
            return [{"canonical_name_en": "NVIDIA"}]
        return []
    conn = MagicMock(query=query)
    found = traverse_graph({"demand_companies": [{"canonical_name_en": "NVIDIA"}]}, conn)
    assert [(c["canonical_name_en"], c["path_confidence"]) for c in found] == [("Quanta", 0.9)]


def test_signal_endpoint():
    from fastapi.testclient import TestClient

    import api.main as m
    conn = MagicMock()
    conn.__enter__.return_value.query.return_value = [{"score": 0.2, "events": 6}]
    with patch.object(m, "Neo4jConnection", return_value=conn):
        body = TestClient(m.app).get("/signal").json()
    assert body == {"light": "yellow-red", "score": 0.2, "events": 6, "days": 30}


def test_dedup_drops_same_story_under_another_url():
    from pipeline.daily_flow import _dedup_within_batch
    copy = Article(**{**ARTICLE.model_dump(exclude={"content_hash"}), "url": "https://x.test/1?from=b"})
    other = Article(**{**ARTICLE.model_dump(exclude={"content_hash"}), "title": "Different"})
    assert _dedup_within_batch([ARTICLE, copy, other]) == [ARTICLE, other]
