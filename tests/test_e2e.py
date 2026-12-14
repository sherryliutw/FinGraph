"""
End-to-end integration tests — tests/test_e2e.py
=================================================
Validates the full FinGraph pipeline and query engine with three sample
articles. All external services (Ollama, Neo4j, Claude API) are mocked so
the test suite runs entirely offline in CI.

Coverage:
  1. Article fixtures are valid Pydantic models with correct content_hash
  2. ArticleExtractor parses Ollama JSON → ExtractionResult (EN + ZH articles)
  3. RelationshipMapper issues correct MERGE writes for nodes and edges
  4. Deduplication filters articles already present in Neo4j
  5. Full pipeline chain: 3 articles → extraction → resolution → mapping
  6. Query engine: intent parsing, graph traversal, ranking + explanation
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, call, patch

import logging

import pytest

from models.article import Article
from models.extraction import ExtractionResult
from models.nodes import Company, Event, EventType, Technology, Product
from models.relationships import ConfidenceSource, RelType, Relationship
from pipeline.llm_extraction import ArticleExtractor
from pipeline.relationship_mapper import RelationshipMapper
from pipeline.entity_resolution import EntityResolver


# ═══════════════════════════════════════════════════════════════════════════════
# TEST FIXTURES — three realistic articles
# ═══════════════════════════════════════════════════════════════════════════════

#: Article 1 — English: NVIDIA GPU launch
ARTICLE_EN_NVIDIA = Article(
    title="NVIDIA Announces H200 GPU for AI Data Centres",
    source="Reuters",
    url="https://reuters.com/technology/nvidia-h200-gpu-2026-03-01",
    published_at=datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc),
    body_text=(
        "NVIDIA Corporation unveiled the H200 Tensor Core GPU, its most powerful "
        "data-centre accelerator yet, designed for large language model training. "
        "The chip is fabricated by Taiwan Semiconductor Manufacturing Company (TSMC) "
        "on its advanced 4nm process node and uses HBM3e memory from SK Hynix. "
        "Advanced packaging is handled by ASE Technology Holding (日月光投控). "
        "Analysts expect strong demand across cloud hyperscalers including Microsoft and Google."
    ),
    language="en",
)

#: Article 2 — Chinese: TSMC 3nm mass production
ARTICLE_ZH_TSMC = Article(
    title="台積電宣布3奈米製程進入量產，蘋果首批客戶",
    source="鉅亨網",
    url="https://news.cnyes.com/news/id/5987316",
    published_at=datetime(2026, 3, 2, 8, 30, tzinfo=timezone.utc),
    body_text=(
        "台灣積體電路製造公司（台積電，股票代號2330）今日宣布，3奈米（N3）製程技術正式進入量產階段，"
        "蘋果公司（Apple）成為首批採用客戶，預計用於下一代iPhone的A18晶片。"
        "台積電表示，3奈米製程的電晶體密度較4奈米提升約60%，功耗降低約35%。"
        "封裝測試方面，日月光投控（ASE Technology，股票代號2311）將協助處理先進封裝業務。"
        "法人預估台積電今年營收將成長逾20%。"
    ),
    language="zh",
)

#: Article 3 — English: Apple supply chain shift
ARTICLE_EN_APPLE = Article(
    title="Apple Shifts iPhone Component Orders Toward Taiwan Suppliers",
    source="Seeking Alpha",
    url="https://seekingalpha.com/article/apple-taiwan-suppliers-2026",
    published_at=datetime(2026, 3, 3, 14, 0, tzinfo=timezone.utc),
    body_text=(
        "Apple Inc is increasing component orders from Taiwan-based suppliers for its "
        "next-generation iPhone lineup. Industry sources report that Largan Precision "
        "(大立光, 3008.TW) will supply the periscope lens modules, while Zhen Ding Technology "
        "(臻鼎科技, 4958.TW) handles flexible PCB orders. "
        "MediaTek (聯發科, 2454.TW) is supplying Wi-Fi 7 connectivity chips. "
        "The shift reflects Apple's strategy to diversify away from Korean component vendors."
    ),
    language="en",
)

ALL_ARTICLES = [ARTICLE_EN_NVIDIA, ARTICLE_ZH_TSMC, ARTICLE_EN_APPLE]


# ═══════════════════════════════════════════════════════════════════════════════
# MOCK OLLAMA RESPONSES — deterministic JSON for each article
# ═══════════════════════════════════════════════════════════════════════════════

# ── NVIDIA article ────────────────────────────────────────────────────────────

_NVIDIA_ENTITY_EXTRACTION = json.dumps({
    "companies": [
        {"mention": "NVIDIA",     "name_zh": "輝達",   "ticker": "NVDA", "sentiment": "positive"},
        {"mention": "TSMC",       "name_zh": "台積電", "ticker": "2330", "sentiment": "positive"},
        {"mention": "ASE Technology Holding", "name_zh": "日月光投控", "ticker": "2311", "sentiment": "positive"},
        {"mention": "Microsoft",  "name_zh": "微軟",   "ticker": "MSFT", "sentiment": "neutral"},
    ],
    "products": [
        {"name": "H200 GPU", "company": "NVIDIA"},
    ],
    "technologies": [
        {"name_en": "advanced chip fabrication", "name_zh": "先進晶片製程", "domain": "semiconductor"},
        {"name_en": "HBM3e memory",              "name_zh": "高頻寬記憶體", "domain": "semiconductor"},
    ],
    "event_type": "product_launch",
    "sentiment_overall": 0.75,
    "sentiment_per_company": [
        {"mention": "NVIDIA", "score": 0.9},
        {"mention": "TSMC",   "score": 0.7},
        {"mention": "ASE Technology Holding", "score": 0.6},
    ],
    "summary": "NVIDIA launched the H200 GPU for AI data centres, fabricated by TSMC on 4nm.",
})

_NVIDIA_TECH_LINKAGE = json.dumps([
    {"name_en": "advanced chip fabrication", "name_zh": "先進晶片製程", "domain": "semiconductor"},
    {"name_en": "advanced packaging",        "name_zh": "先進封裝",     "domain": "packaging"},
    {"name_en": "HBM3e memory",              "name_zh": "高頻寬記憶體", "domain": "semiconductor"},
])

# ── TSMC article (ZH) ─────────────────────────────────────────────────────────

_TSMC_ENTITY_EXTRACTION = json.dumps({
    "companies": [
        {"mention": "台積電",   "name_zh": "台積電",   "ticker": "2330", "sentiment": "positive"},
        {"mention": "Apple",    "name_zh": "蘋果",     "ticker": "AAPL", "sentiment": "positive"},
        {"mention": "日月光投控","name_zh": "日月光投控","ticker": "2311", "sentiment": "positive"},
    ],
    "products": [
        {"name": "A18 chip", "company": "Apple"},
    ],
    "technologies": [
        {"name_en": "3nm chip fabrication", "name_zh": "3奈米製程", "domain": "semiconductor"},
    ],
    "event_type": "product_launch",
    "sentiment_overall": 0.85,
    "sentiment_per_company": [
        {"mention": "台積電",    "score": 0.9},
        {"mention": "Apple",     "score": 0.7},
        {"mention": "日月光投控","score": 0.6},
    ],
    "summary": "TSMC announced mass production of its 3nm process node, with Apple as lead customer.",
})

_TSMC_TECH_LINKAGE = json.dumps([
    {"name_en": "3nm chip fabrication", "name_zh": "3奈米製程", "domain": "semiconductor"},
    {"name_en": "advanced packaging",   "name_zh": "先進封裝",   "domain": "packaging"},
    {"name_en": "EUV lithography",      "name_zh": "EUV光刻",    "domain": "semiconductor"},
])

# ── Apple supply chain article ────────────────────────────────────────────────

_APPLE_ENTITY_EXTRACTION = json.dumps({
    "companies": [
        {"mention": "Apple",              "name_zh": "蘋果",     "ticker": "AAPL", "sentiment": "positive"},
        {"mention": "Largan Precision",   "name_zh": "大立光",   "ticker": "3008", "sentiment": "positive"},
        {"mention": "Zhen Ding Technology","name_zh": "臻鼎科技","ticker": "4958", "sentiment": "positive"},
        {"mention": "MediaTek",           "name_zh": "聯發科",   "ticker": "2454", "sentiment": "positive"},
    ],
    "products": [],
    "technologies": [
        {"name_en": "periscope lens module", "name_zh": "潛望式鏡頭", "domain": "sensor"},
        {"name_en": "flexible PCB",          "name_zh": "軟性電路板", "domain": "other"},
        {"name_en": "Wi-Fi 7",               "name_zh": "Wi-Fi 7",    "domain": "network"},
    ],
    "event_type": "supply_chain_shift",
    "sentiment_overall": 0.65,
    "sentiment_per_company": [
        {"mention": "Largan Precision",    "score": 0.8},
        {"mention": "Zhen Ding Technology","score": 0.7},
        {"mention": "MediaTek",            "score": 0.7},
    ],
    "summary": "Apple increased component orders from Taiwan suppliers for its next iPhone lineup.",
})

_APPLE_TECH_LINKAGE = json.dumps([
    {"name_en": "periscope lens module", "name_zh": "潛望式鏡頭", "domain": "sensor"},
    {"name_en": "flexible PCB",          "name_zh": "軟性電路板", "domain": "other"},
    {"name_en": "Wi-Fi 7 connectivity",  "name_zh": "Wi-Fi 7連線", "domain": "network"},
])

# Each ArticleExtractor makes two ollama.chat calls: extraction then tech linkage.
# side_effect lists alternate: [nvidia_extraction, nvidia_tech, tsmc_extraction, ...]
_OLLAMA_SIDE_EFFECTS_ALL = [
    {"message": {"content": _NVIDIA_ENTITY_EXTRACTION}},
    {"message": {"content": _NVIDIA_TECH_LINKAGE}},
    {"message": {"content": _TSMC_ENTITY_EXTRACTION}},
    {"message": {"content": _TSMC_TECH_LINKAGE}},
    {"message": {"content": _APPLE_ENTITY_EXTRACTION}},
    {"message": {"content": _APPLE_TECH_LINKAGE}},
]


# ═══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════════════════════

def _make_prefect_logger_patch():
    """
    Patch prefect's get_run_logger so tasks can be called outside a flow run.
    Returns a (patcher, mock_logger) tuple — call patcher.start() / .stop().
    """
    return patch(
        "pipeline.daily_flow.get_run_logger",
        return_value=logging.getLogger("test"),
    )


def _make_mock_conn(
    query_returns: list[Any] | None = None,
    write_returns: list[Any] | None = None,
) -> MagicMock:
    """
    Build a Neo4jConnection mock.

    write() returns [{"created": 1, "updated": 0}] by default so that
    _merge_edge_result() sees a new edge on every call.
    query() returns [] by default (no existing data).
    """
    conn = MagicMock()
    conn.query.return_value = query_returns if query_returns is not None else []
    conn.write.return_value = write_returns if write_returns is not None else [
        {"created": 1, "updated": 0}
    ]
    return conn


def _cypher_calls(mock_conn: MagicMock) -> list[str]:
    """Extract all Cypher strings passed to conn.write()."""
    return [str(c.args[0]) for c in mock_conn.write.call_args_list if c.args]


def _params_for_cypher(mock_conn: MagicMock, fragment: str) -> dict | None:
    """
    Return the parameters dict for the first write() call whose Cypher
    contains `fragment`, or None if no such call exists.
    """
    for c in mock_conn.write.call_args_list:
        if c.args and fragment in str(c.args[0]):
            return c.args[1] if len(c.args) > 1 else {}
    return None


# ═══════════════════════════════════════════════════════════════════════════════
# 1. ARTICLE FIXTURE TESTS
# ═══════════════════════════════════════════════════════════════════════════════

class TestArticleFixtures:
    """Sanity-check the test articles used throughout this file."""

    def test_all_articles_valid(self):
        for article in ALL_ARTICLES:
            assert article.title
            assert article.url
            assert article.content_hash  # auto-computed SHA-256

    def test_articles_cover_both_languages(self):
        langs = {a.language for a in ALL_ARTICLES}
        assert "en" in langs
        assert "zh" in langs

    def test_articles_have_unique_urls(self):
        urls = [a.url for a in ALL_ARTICLES]
        assert len(urls) == len(set(urls))

    def test_articles_have_unique_content_hashes(self):
        hashes = [a.content_hash for a in ALL_ARTICLES]
        assert len(hashes) == len(set(hashes))

    def test_nvidia_article_mentions_tsmc(self):
        assert "TSMC" in ARTICLE_EN_NVIDIA.body_text or "Taiwan Semiconductor" in ARTICLE_EN_NVIDIA.body_text

    def test_tsmc_article_is_chinese(self):
        assert ARTICLE_ZH_TSMC.language == "zh"
        assert "台積電" in ARTICLE_ZH_TSMC.body_text


# ═══════════════════════════════════════════════════════════════════════════════
# 2. ENTITY EXTRACTION TESTS (ArticleExtractor + mocked Ollama)
# ═══════════════════════════════════════════════════════════════════════════════

class TestEntityExtraction:
    """ArticleExtractor parses Ollama JSON into ExtractionResult correctly."""

    @patch("pipeline.llm_extraction.ollama.chat")
    def test_extract_nvidia_article_companies(self, mock_chat):
        mock_chat.side_effect = [
            {"message": {"content": _NVIDIA_ENTITY_EXTRACTION}},
            {"message": {"content": _NVIDIA_TECH_LINKAGE}},
        ]
        result = ArticleExtractor().extract(ARTICLE_EN_NVIDIA)

        assert result.article_url == ARTICLE_EN_NVIDIA.url
        company_names = [c.canonical_name_en for c in result.companies]
        assert "NVIDIA" in company_names
        assert "TSMC" in company_names

    @patch("pipeline.llm_extraction.ollama.chat")
    def test_extract_nvidia_article_product(self, mock_chat):
        mock_chat.side_effect = [
            {"message": {"content": _NVIDIA_ENTITY_EXTRACTION}},
            {"message": {"content": _NVIDIA_TECH_LINKAGE}},
        ]
        result = ArticleExtractor().extract(ARTICLE_EN_NVIDIA)

        assert len(result.products) == 1
        assert result.products[0].name == "H200 GPU"
        assert result.products[0].company == "NVIDIA"

    @patch("pipeline.llm_extraction.ollama.chat")
    def test_extract_nvidia_article_event(self, mock_chat):
        mock_chat.side_effect = [
            {"message": {"content": _NVIDIA_ENTITY_EXTRACTION}},
            {"message": {"content": _NVIDIA_TECH_LINKAGE}},
        ]
        result = ArticleExtractor().extract(ARTICLE_EN_NVIDIA)

        assert len(result.events) == 1
        event = result.events[0]
        assert event.event_type == EventType.PRODUCT_LAUNCH
        assert event.sentiment_score == pytest.approx(0.75)
        assert event.source_url == ARTICLE_EN_NVIDIA.url

    @patch("pipeline.llm_extraction.ollama.chat")
    def test_extract_nvidia_article_technologies(self, mock_chat):
        mock_chat.side_effect = [
            {"message": {"content": _NVIDIA_ENTITY_EXTRACTION}},
            {"message": {"content": _NVIDIA_TECH_LINKAGE}},
        ]
        result = ArticleExtractor().extract(ARTICLE_EN_NVIDIA)

        tech_names = {t.name_en for t in result.technologies}
        # From extraction + tech linkage (merged, deduplicated)
        assert "advanced chip fabrication" in tech_names

    @patch("pipeline.llm_extraction.ollama.chat")
    def test_extract_tsmc_zh_article(self, mock_chat):
        """Chinese article produces correct bilingual entities."""
        mock_chat.side_effect = [
            {"message": {"content": _TSMC_ENTITY_EXTRACTION}},
            {"message": {"content": _TSMC_TECH_LINKAGE}},
        ]
        result = ArticleExtractor().extract(ARTICLE_ZH_TSMC)

        company_names_en = [c.canonical_name_en for c in result.companies]
        company_names_zh = [c.canonical_name_zh for c in result.companies]

        assert "台積電" in company_names_en   # provisional — EntityResolver enriches later
        assert "台積電" in company_names_zh

    @patch("pipeline.llm_extraction.ollama.chat")
    def test_extract_tsmc_zh_article_technology(self, mock_chat):
        mock_chat.side_effect = [
            {"message": {"content": _TSMC_ENTITY_EXTRACTION}},
            {"message": {"content": _TSMC_TECH_LINKAGE}},
        ]
        result = ArticleExtractor().extract(ARTICLE_ZH_TSMC)

        tech_names = {t.name_en for t in result.technologies}
        assert "3nm chip fabrication" in tech_names

    @patch("pipeline.llm_extraction.ollama.chat")
    def test_extract_apple_supply_chain_article(self, mock_chat):
        mock_chat.side_effect = [
            {"message": {"content": _APPLE_ENTITY_EXTRACTION}},
            {"message": {"content": _APPLE_TECH_LINKAGE}},
        ]
        result = ArticleExtractor().extract(ARTICLE_EN_APPLE)

        company_names = [c.canonical_name_en for c in result.companies]
        assert "Largan Precision" in company_names
        assert "MediaTek" in company_names

    @patch("pipeline.llm_extraction.ollama.chat")
    def test_extract_returns_triggered_by_relationships(self, mock_chat):
        mock_chat.side_effect = [
            {"message": {"content": _NVIDIA_ENTITY_EXTRACTION}},
            {"message": {"content": _NVIDIA_TECH_LINKAGE}},
        ]
        result = ArticleExtractor().extract(ARTICLE_EN_NVIDIA)

        triggered_by = [r for r in result.relationships if r.rel_type == RelType.TRIGGERED_BY]
        assert len(triggered_by) > 0
        # Each TRIGGERED_BY starts from the event (article URL)
        assert all(r.from_node == ARTICLE_EN_NVIDIA.url for r in triggered_by)

    @patch("pipeline.llm_extraction.ollama.chat")
    def test_extract_deduplicates_companies(self, mock_chat):
        """Duplicate company mentions in Ollama response are collapsed to one."""
        duplicate_response = json.dumps({
            "companies": [
                {"mention": "TSMC", "name_zh": "台積電", "ticker": "2330", "sentiment": "positive"},
                {"mention": "TSMC", "name_zh": "台積電", "ticker": "2330", "sentiment": "positive"},
            ],
            "products": [], "technologies": [],
            "event_type": "earnings", "sentiment_overall": 0.5,
            "sentiment_per_company": [], "summary": "TSMC earnings beat.",
        })
        mock_chat.side_effect = [
            {"message": {"content": duplicate_response}},
            {"message": {"content": "[]"}},  # empty tech linkage
        ]
        result = ArticleExtractor().extract(ARTICLE_EN_NVIDIA)
        tsmc_entries = [c for c in result.companies if c.canonical_name_en == "TSMC"]
        assert len(tsmc_entries) == 1

    @patch("pipeline.llm_extraction.ollama.chat")
    def test_extract_graceful_on_bad_ollama_json(self, mock_chat):
        """Malformed JSON from Ollama returns empty ExtractionResult (no crash)."""
        mock_chat.return_value = {"message": {"content": "this is not json {{ }}"}}
        result = ArticleExtractor().extract(ARTICLE_EN_NVIDIA)
        assert result.article_url == ARTICLE_EN_NVIDIA.url
        assert result.companies == []
        assert result.events == []


# ═══════════════════════════════════════════════════════════════════════════════
# 3. RELATIONSHIP MAPPER TESTS (mapper + mocked Neo4j)
# ═══════════════════════════════════════════════════════════════════════════════

@pytest.fixture()
def mock_conn():
    return _make_mock_conn()


@pytest.fixture()
def resolver_offline(mock_conn):
    """EntityResolver using only tier-1 TWSE dictionary (no LLM, no live Neo4j)."""
    return EntityResolver(mock_conn, llm_enabled=False)


@pytest.fixture()
def nvidia_extraction() -> ExtractionResult:
    """Pre-built ExtractionResult for the NVIDIA article (no Ollama needed)."""
    with patch("pipeline.llm_extraction.ollama.chat") as mock_chat:
        mock_chat.side_effect = [
            {"message": {"content": _NVIDIA_ENTITY_EXTRACTION}},
            {"message": {"content": _NVIDIA_TECH_LINKAGE}},
        ]
        return ArticleExtractor().extract(ARTICLE_EN_NVIDIA)


@pytest.fixture()
def tsmc_extraction() -> ExtractionResult:
    with patch("pipeline.llm_extraction.ollama.chat") as mock_chat:
        mock_chat.side_effect = [
            {"message": {"content": _TSMC_ENTITY_EXTRACTION}},
            {"message": {"content": _TSMC_TECH_LINKAGE}},
        ]
        return ArticleExtractor().extract(ARTICLE_ZH_TSMC)


@pytest.fixture()
def apple_extraction() -> ExtractionResult:
    with patch("pipeline.llm_extraction.ollama.chat") as mock_chat:
        mock_chat.side_effect = [
            {"message": {"content": _APPLE_ENTITY_EXTRACTION}},
            {"message": {"content": _APPLE_TECH_LINKAGE}},
        ]
        return ArticleExtractor().extract(ARTICLE_EN_APPLE)


class TestRelationshipMapper:
    """RelationshipMapper issues correct Neo4j writes for nodes and edges."""

    def test_mapper_writes_company_node_for_nvidia(
        self, mock_conn, resolver_offline, nvidia_extraction
    ):
        mapper = RelationshipMapper(mock_conn, resolver_offline)
        mapper.write(nvidia_extraction)

        cyphers = _cypher_calls(mock_conn)
        # At least one write should be a Company MERGE
        assert any("Company" in c and "MERGE" in c for c in cyphers), (
            "Expected a MERGE (c:Company ...) write call"
        )

    def test_mapper_writes_event_node(
        self, mock_conn, resolver_offline, nvidia_extraction
    ):
        mapper = RelationshipMapper(mock_conn, resolver_offline)
        mapper.write(nvidia_extraction)

        cyphers = _cypher_calls(mock_conn)
        assert any("Event" in c and "MERGE" in c for c in cyphers), (
            "Expected a MERGE (e:Event ...) write call"
        )

    def test_mapper_writes_technology_node(
        self, mock_conn, resolver_offline, nvidia_extraction
    ):
        mapper = RelationshipMapper(mock_conn, resolver_offline)
        mapper.write(nvidia_extraction)

        cyphers = _cypher_calls(mock_conn)
        assert any("Technology" in c and "MERGE" in c for c in cyphers), (
            "Expected a MERGE (t:Technology ...) write call"
        )

    def test_mapper_writes_product_node(
        self, mock_conn, resolver_offline, nvidia_extraction
    ):
        mapper = RelationshipMapper(mock_conn, resolver_offline)
        mapper.write(nvidia_extraction)

        cyphers = _cypher_calls(mock_conn)
        assert any("Product" in c and "MERGE" in c for c in cyphers), (
            "Expected a MERGE (p:Product ...) write call"
        )

    def test_mapper_writes_triggered_by_edge(
        self, mock_conn, resolver_offline, nvidia_extraction
    ):
        mapper = RelationshipMapper(mock_conn, resolver_offline)
        mapper.write(nvidia_extraction)

        cyphers = _cypher_calls(mock_conn)
        assert any("TRIGGERED_BY" in c for c in cyphers), (
            "Expected a TRIGGERED_BY edge MERGE write"
        )

    def test_mapper_writes_manufactures_edge(
        self, mock_conn, resolver_offline, nvidia_extraction
    ):
        """NVIDIA → H200 GPU MANUFACTURES edge should be inferred."""
        mapper = RelationshipMapper(mock_conn, resolver_offline)
        mapper.write(nvidia_extraction)

        cyphers = _cypher_calls(mock_conn)
        assert any("MANUFACTURES" in c for c in cyphers), (
            "Expected a MANUFACTURES edge for NVIDIA → H200 GPU"
        )

    def test_mapper_returns_stats_with_nodes_upserted(
        self, mock_conn, resolver_offline, nvidia_extraction
    ):
        mapper = RelationshipMapper(mock_conn, resolver_offline)
        stats = mapper.write(nvidia_extraction)

        assert stats.nodes_upserted > 0
        assert stats.errors == 0

    def test_mapper_stats_count_edges(
        self, mock_conn, resolver_offline, nvidia_extraction
    ):
        mapper = RelationshipMapper(mock_conn, resolver_offline)
        stats = mapper.write(nvidia_extraction)

        # With mock returning {"created": 1, "updated": 0} every time:
        assert stats.edges_created > 0

    def test_mapper_processes_zh_article(
        self, mock_conn, resolver_offline, tsmc_extraction
    ):
        """Chinese article entities (台積電, 日月光) produce valid write calls."""
        mapper = RelationshipMapper(mock_conn, resolver_offline)
        stats = mapper.write(tsmc_extraction)

        cyphers = _cypher_calls(mock_conn)
        assert any("Company" in c and "MERGE" in c for c in cyphers)
        assert stats.nodes_upserted > 0

    def test_mapper_event_url_matches_article_url(
        self, mock_conn, resolver_offline, nvidia_extraction
    ):
        """Event node is merged on source_url = article URL."""
        mapper = RelationshipMapper(mock_conn, resolver_offline)
        mapper.write(nvidia_extraction)

        params = _params_for_cypher(mock_conn, "Event")
        assert params is not None
        # source_url param should match the article URL
        assert params.get("source_url") == ARTICLE_EN_NVIDIA.url


# ═══════════════════════════════════════════════════════════════════════════════
# 4. DEDUPLICATION TESTS
# ═══════════════════════════════════════════════════════════════════════════════

class TestDeduplication:
    """pipeline.daily_flow.deduplicate filters seen articles."""

    def _run_dedup(self, articles: list[Article], existing_urls: list[str]) -> list[Article]:
        """Helper: run the dedup task with a controlled Neo4j mock."""
        from pipeline.daily_flow import deduplicate

        mock_conn = _make_mock_conn(
            query_returns=[{"url": u} for u in existing_urls],
        )
        with _make_prefect_logger_patch():
            with patch("pipeline.daily_flow.Neo4jConnection") as MockConn:
                MockConn.return_value.__enter__.return_value = mock_conn
                MockConn.return_value.__exit__.return_value = False
                return deduplicate.fn(articles)

    def test_dedup_passes_all_new_articles(self):
        result = self._run_dedup(ALL_ARTICLES, existing_urls=[])
        assert len(result) == 3

    def test_dedup_filters_one_seen_article(self):
        seen_url = ARTICLE_EN_NVIDIA.url
        result = self._run_dedup(ALL_ARTICLES, existing_urls=[seen_url])
        assert len(result) == 2
        assert all(a.url != seen_url for a in result)

    def test_dedup_filters_all_seen_articles(self):
        all_urls = [a.url for a in ALL_ARTICLES]
        result = self._run_dedup(ALL_ARTICLES, existing_urls=all_urls)
        assert len(result) == 0

    def test_dedup_removes_in_batch_hash_duplicates(self):
        # Same article twice in the crawl batch
        duplicate_batch = ALL_ARTICLES + [ARTICLE_EN_NVIDIA]
        result = self._run_dedup(duplicate_batch, existing_urls=[])
        assert len(result) == 3  # duplicate removed

    def test_dedup_returns_only_new_articles_with_correct_urls(self):
        result = self._run_dedup(ALL_ARTICLES, existing_urls=[ARTICLE_ZH_TSMC.url])
        urls = {a.url for a in result}
        assert ARTICLE_EN_NVIDIA.url in urls
        assert ARTICLE_EN_APPLE.url in urls
        assert ARTICLE_ZH_TSMC.url not in urls


# ═══════════════════════════════════════════════════════════════════════════════
# 5. FULL PIPELINE INTEGRATION TEST (3 articles, mocked Ollama + Neo4j)
# ═══════════════════════════════════════════════════════════════════════════════

class TestFullPipeline:
    """
    End-to-end pipeline: crawl (stubbed) → dedup → extract → resolve → map.
    Verifies that all three articles produce Neo4j write calls.
    """

    def _run_pipeline_for_articles(
        self,
        articles: list[Article],
        ollama_side_effects: list[dict],
    ) -> tuple[list[ExtractionResult], MagicMock]:
        """
        Extract entities from all articles (mocked Ollama) and map them
        to a shared mock Neo4j connection. Returns (results, mock_conn).
        """
        mock_conn = _make_mock_conn()
        resolver = EntityResolver(mock_conn, llm_enabled=False)
        mapper = RelationshipMapper(mock_conn, resolver)

        with patch("pipeline.llm_extraction.ollama.chat") as mock_chat:
            mock_chat.side_effect = iter(ollama_side_effects)
            extractor = ArticleExtractor()
            results = [extractor.extract(a) for a in articles]

        for result in results:
            mapper.write(result)

        return results, mock_conn

    def test_three_articles_produce_extraction_results(self):
        results, _ = self._run_pipeline_for_articles(
            ALL_ARTICLES, _OLLAMA_SIDE_EFFECTS_ALL
        )
        assert len(results) == 3
        assert all(isinstance(r, ExtractionResult) for r in results)

    def test_all_three_articles_have_events(self):
        results, _ = self._run_pipeline_for_articles(
            ALL_ARTICLES, _OLLAMA_SIDE_EFFECTS_ALL
        )
        for result in results:
            assert len(result.events) == 1, (
                f"Expected 1 event per article, got {len(result.events)} "
                f"for {result.article_url}"
            )

    def test_three_articles_produce_company_nodes(self):
        _, mock_conn = self._run_pipeline_for_articles(
            ALL_ARTICLES, _OLLAMA_SIDE_EFFECTS_ALL
        )
        company_merges = [
            c for c in _cypher_calls(mock_conn)
            if "Company" in c and "MERGE" in c
        ]
        # 3 articles × at least 1 company each = at least 3 Company MERGE calls
        assert len(company_merges) >= 3

    def test_three_articles_produce_event_nodes(self):
        _, mock_conn = self._run_pipeline_for_articles(
            ALL_ARTICLES, _OLLAMA_SIDE_EFFECTS_ALL
        )
        # Event node upserts: "MERGE (e:Event ...)" without "TRIGGERED_BY"
        event_node_merges = [
            c for c in _cypher_calls(mock_conn)
            if "Event" in c and "MERGE" in c and "TRIGGERED_BY" not in c
        ]
        assert len(event_node_merges) == 3

    def test_three_articles_produce_technology_nodes(self):
        _, mock_conn = self._run_pipeline_for_articles(
            ALL_ARTICLES, _OLLAMA_SIDE_EFFECTS_ALL
        )
        tech_merges = [
            c for c in _cypher_calls(mock_conn)
            if "Technology" in c and "MERGE" in c
        ]
        assert len(tech_merges) >= 3  # at least one tech per article

    def test_three_articles_produce_triggered_by_edges(self):
        _, mock_conn = self._run_pipeline_for_articles(
            ALL_ARTICLES, _OLLAMA_SIDE_EFFECTS_ALL
        )
        triggered_by_edges = [
            c for c in _cypher_calls(mock_conn)
            if "TRIGGERED_BY" in c
        ]
        assert len(triggered_by_edges) >= 3  # at least one per article

    def test_bilingual_company_names_written_for_zh_article(self):
        """TSMC article produces canonical_name_zh write call."""
        results, mock_conn = self._run_pipeline_for_articles(
            [ARTICLE_ZH_TSMC],
            [
                {"message": {"content": _TSMC_ENTITY_EXTRACTION}},
                {"message": {"content": _TSMC_TECH_LINKAGE}},
            ],
        )
        # Inspect Company write params — canonical_name_zh must be non-empty
        company_writes = [
            call_args for call_args in mock_conn.write.call_args_list
            if call_args.args and "Company" in str(call_args.args[0])
               and len(call_args.args) > 1
        ]
        assert len(company_writes) > 0
        # At least one Company write has a non-empty canonical_name_zh
        zh_names = [
            cw.args[1].get("canonical_name_zh", "")
            for cw in company_writes
            if len(cw.args) > 1
        ]
        assert any(zh for zh in zh_names)

    def test_article_urls_are_event_source_urls(self):
        """Every ExtractionResult's article_url appears as an Event source_url write."""
        results, mock_conn = self._run_pipeline_for_articles(
            ALL_ARTICLES, _OLLAMA_SIDE_EFFECTS_ALL
        )
        written_source_urls: set[str] = set()
        for call_args in mock_conn.write.call_args_list:
            if call_args.args and len(call_args.args) > 1:
                params = call_args.args[1]
                if isinstance(params, dict) and "source_url" in params:
                    written_source_urls.add(params["source_url"])

        for result in results:
            assert result.article_url in written_source_urls, (
                f"Event source_url {result.article_url!r} was never written to Neo4j"
            )


# ═══════════════════════════════════════════════════════════════════════════════
# 6. QUERY ENGINE TESTS (mocked Claude + Neo4j)
# ═══════════════════════════════════════════════════════════════════════════════

# ── Mock Claude responses ─────────────────────────────────────────────────────

_INTENT_NVIDIA = json.dumps({
    "question_language": "zh",
    "event_summary": "NVIDIA announced a new GPU generation.",
    "event_type": "product_launch",
    "demand_companies": [
        {"mention": "NVIDIA", "canonical_name_en": "NVIDIA",
         "canonical_name_zh": "輝達", "ticker": "NVDA"},
    ],
    "technologies": [
        {"name_en": "advanced chip fabrication", "name_zh": "先進晶片製程", "domain": "semiconductor"},
        {"name_en": "advanced packaging",        "name_zh": "先進封裝",     "domain": "packaging"},
        {"name_en": "HBM memory",                "name_zh": "高頻寬記憶體", "domain": "semiconductor"},
    ],
    "supply_chain_focus": "taiwan",
    "traversal_hints": "Follow SUPPLIES_TO from NVIDIA to Taiwan foundries and OSAT.",
})

_INTENT_GOOGLE_GLASSES = json.dumps({
    "question_language": "en",
    "event_summary": "Google launched new AI-powered smart glasses.",
    "event_type": "product_launch",
    "demand_companies": [
        {"mention": "Google", "canonical_name_en": "Alphabet",
         "canonical_name_zh": "谷歌", "ticker": "GOOGL"},
    ],
    "technologies": [
        {"name_en": "edge AI inference",    "name_zh": "邊緣AI推論",   "domain": "AI"},
        {"name_en": "miniaturised display", "name_zh": "微型顯示器",   "domain": "display"},
        {"name_en": "optical components",   "name_zh": "光學元件",     "domain": "sensor"},
    ],
    "supply_chain_focus": "taiwan",
    "traversal_hints": "Check SPECIALIZES_IN for display and edge AI; SUPPLIES_TO from Qualcomm.",
})

_RANKING_NVIDIA = json.dumps({
    "answer_language": "zh",
    "event_recap": "NVIDIA發表新一代GPU，帶動台灣半導體供應鏈需求。",
    "no_results_reason": None,
    "ranked_companies": [
        {
            "rank": 1,
            "display_name": "台積電 (TSMC, 2330.TW)",
            "canonical_name_en": "Taiwan Semiconductor Manufacturing",
            "canonical_name_zh": "台積電",
            "ticker": "2330.TW",
            "impact_direction": "positive",
            "impact_magnitude": "high",
            "confidence": 0.90,
            "reasoning": "台積電負責製造NVIDIA GPU的先進晶片，採用4奈米製程。",
            "graph_path_summary": "Technology(advanced chip fabrication) → SPECIALIZES_IN → Company",
        },
        {
            "rank": 2,
            "display_name": "日月光投控 (ASE Technology, 2311.TW)",
            "canonical_name_en": "ASE Technology Holding",
            "canonical_name_zh": "日月光投控",
            "ticker": "2311.TW",
            "impact_direction": "positive",
            "impact_magnitude": "medium",
            "confidence": 0.70,
            "reasoning": "日月光提供GPU先進封裝服務，為NVIDIA重要合作夥伴。",
            "graph_path_summary": "Technology(advanced packaging) → SPECIALIZES_IN → Company",
        },
    ],
})

_RANKING_GOOGLE_GLASSES = json.dumps({
    "answer_language": "en",
    "event_recap": "Google launched AI glasses, activating Taiwan's display and AI chip supply chain.",
    "no_results_reason": None,
    "ranked_companies": [
        {
            "rank": 1,
            "display_name": "Taiwan Semiconductor Manufacturing (台積電, 2330.TW)",
            "canonical_name_en": "Taiwan Semiconductor Manufacturing",
            "canonical_name_zh": "台積電",
            "ticker": "2330.TW",
            "impact_direction": "positive",
            "impact_magnitude": "high",
            "confidence": 0.85,
            "reasoning": "TSMC (台積電) fabricates the edge AI inference chips required by Google's glasses.",
            "graph_path_summary": "Technology(edge AI inference) → SPECIALIZES_IN → Company",
        },
    ],
})

# Graph traversal mock — companies returned by Neo4j queries
_GRAPH_COMPANIES_NVIDIA = [
    {
        "canonical_name_en": "Taiwan Semiconductor Manufacturing",
        "canonical_name_zh": "台積電",
        "ticker": "TSM",
        "ticker_tw": "2330",
        "exchange": "TWSE",
        "role": "direct",
        "confidence": 0.90,
    },
    {
        "canonical_name_en": "ASE Technology Holding",
        "canonical_name_zh": "日月光投控",
        "ticker": None,
        "ticker_tw": "2311",
        "exchange": "TWSE",
        "role": "direct",
        "confidence": 0.70,
    },
]

_GRAPH_COMPANIES_GOOGLE = [
    {
        "canonical_name_en": "Taiwan Semiconductor Manufacturing",
        "canonical_name_zh": "台積電",
        "ticker": "TSM",
        "ticker_tw": "2330",
        "exchange": "TWSE",
        "role": "direct",
        "confidence": 0.85,
    },
]


class TestQueryIntentParsing:
    """parse_intent() calls the query LLM and returns structured dict."""

    @patch("pipeline.query._call_llm")
    def test_parse_intent_nvidia_returns_dict(self, mock_llm):
        mock_llm.return_value = _INTENT_NVIDIA
        from pipeline.query import parse_intent
        result = parse_intent("NVIDIA發表新GPU，哪些台灣公司會受惠？")

        assert result is not None
        assert isinstance(result, dict)

    @patch("pipeline.query._call_llm")
    def test_parse_intent_nvidia_extracts_technologies(self, mock_llm):
        mock_llm.return_value = _INTENT_NVIDIA
        from pipeline.query import parse_intent
        result = parse_intent("NVIDIA發表新GPU，哪些台灣公司會受惠？")

        tech_names = [t["name_en"] for t in result.get("technologies", [])]
        assert "advanced chip fabrication" in tech_names

    @patch("pipeline.query._call_llm")
    def test_parse_intent_nvidia_extracts_demand_company(self, mock_llm):
        mock_llm.return_value = _INTENT_NVIDIA
        from pipeline.query import parse_intent
        result = parse_intent("NVIDIA發表新GPU，哪些台灣公司會受惠？")

        demand = result.get("demand_companies", [])
        assert len(demand) > 0
        assert demand[0]["ticker"] == "NVDA"

    @patch("pipeline.query._call_llm")
    def test_parse_intent_google_glasses_en(self, mock_llm):
        mock_llm.return_value = _INTENT_GOOGLE_GLASSES
        from pipeline.query import parse_intent
        result = parse_intent("Google launched new AI glasses. Which Taiwan companies benefit?")

        assert result["question_language"] == "en"
        assert result["event_type"] == "product_launch"
        tech_names = [t["name_en"] for t in result.get("technologies", [])]
        assert "edge AI inference" in tech_names

    @patch("pipeline.query._call_llm")
    def test_parse_intent_returns_none_on_bad_json(self, mock_llm):
        mock_llm.return_value = "I cannot parse this query."
        from pipeline.query import parse_intent
        result = parse_intent("some question")
        assert result is None


class TestQueryGraphTraversal:
    """traverse_graph() issues the right Neo4j queries and deduplicates results."""

    def _make_traversal_conn(self, query_returns: list[dict]) -> MagicMock:
        """Mock connection whose query() returns query_returns."""
        conn = MagicMock()
        # query() is called multiple times; return the same companies each time
        conn.query.return_value = [
            _dict_to_record_mock(c) for c in query_returns
        ]
        return conn

    @staticmethod
    def _parse_intent_locally(json_str: str) -> dict:
        return json.loads(json_str)

    def test_traversal_with_technologies_queries_neo4j(self):
        from pipeline.query import traverse_graph

        intent = self._parse_intent_locally(_INTENT_NVIDIA)
        conn = self._make_traversal_conn(_GRAPH_COMPANIES_NVIDIA)
        companies = traverse_graph(intent, conn, min_confidence=0.0, max_hops=3)

        # Should have called query() at least once (one per technology)
        assert conn.query.call_count >= 1

    def test_traversal_deduplicates_same_company_from_multiple_paths(self):
        from pipeline.query import traverse_graph

        # Both technologies return the same TSMC company
        intent = self._parse_intent_locally(_INTENT_NVIDIA)
        conn = self._make_traversal_conn(_GRAPH_COMPANIES_NVIDIA)
        companies = traverse_graph(intent, conn)

        # Despite multiple query calls, each unique company appears only once
        names = [c.get("canonical_name_en") for c in companies]
        assert names.count("Taiwan Semiconductor Manufacturing") <= 1

    def test_traversal_returns_list_of_dicts(self):
        from pipeline.query import traverse_graph

        intent = self._parse_intent_locally(_INTENT_NVIDIA)
        conn = self._make_traversal_conn(_GRAPH_COMPANIES_NVIDIA)
        companies = traverse_graph(intent, conn)

        assert isinstance(companies, list)
        for c in companies:
            assert isinstance(c, dict)

    def test_traversal_with_empty_graph_returns_empty_list(self):
        from pipeline.query import traverse_graph

        intent = self._parse_intent_locally(_INTENT_NVIDIA)
        conn = self._make_traversal_conn([])  # empty graph
        companies = traverse_graph(intent, conn)

        assert companies == []


class TestQueryRankingAndOutput:
    """rank_and_explain() + _format_results() produce correct terminal output."""

    @patch("pipeline.query._call_llm")
    def test_rank_and_explain_nvidia_returns_dict(self, mock_llm):
        mock_llm.return_value = _RANKING_NVIDIA
        from pipeline.query import rank_and_explain
        result = rank_and_explain(
            question="NVIDIA發表新GPU，哪些台灣公司會受惠？",
            event_summary="NVIDIA announced a new GPU generation.",
            companies=_GRAPH_COMPANIES_NVIDIA,
        )
        assert result is not None
        assert "ranked_companies" in result

    @patch("pipeline.query._call_llm")
    def test_rank_and_explain_nvidia_companies_ordered(self, mock_llm):
        mock_llm.return_value = _RANKING_NVIDIA
        from pipeline.query import rank_and_explain
        result = rank_and_explain(
            "NVIDIA發表新GPU，哪些台灣公司會受惠？",
            "NVIDIA announced a new GPU generation.",
            _GRAPH_COMPANIES_NVIDIA,
        )
        ranked = result["ranked_companies"]
        assert ranked[0]["rank"] == 1
        assert ranked[0]["canonical_name_zh"] == "台積電"

    def test_format_results_contains_company_names(self):
        from pipeline.query import _format_results
        ranking = json.loads(_RANKING_NVIDIA)
        output = _format_results(ranking, "NVIDIA發表新GPU，哪些台灣公司會受惠？")

        assert "台積電" in output
        assert "TSMC" in output
        assert "2330" in output

    def test_format_results_shows_impact_icon(self):
        from pipeline.query import _format_results
        ranking = json.loads(_RANKING_NVIDIA)
        output = _format_results(ranking, "NVIDIA發表新GPU，哪些台灣公司會受惠？")
        # Positive impact → ▲ icon
        assert "▲" in output

    def test_format_results_includes_reasoning(self):
        from pipeline.query import _format_results
        ranking = json.loads(_RANKING_NVIDIA)
        output = _format_results(ranking, "NVIDIA發表新GPU，哪些台灣公司會受惠？")
        # Reasoning text from the mock response
        assert "4奈米" in output or "NVIDIA" in output

    def test_format_results_no_results_path(self):
        from pipeline.query import _format_results
        ranking = {
            "answer_language": "en",
            "event_recap": "Some event.",
            "no_results_reason": "No SUPPLIES_TO edges from NVIDIA found in the graph.",
            "ranked_companies": [],
        }
        output = _format_results(ranking, "test question")
        assert "No companies found" in output
        assert "NVIDIA" in output

    def test_format_results_google_glasses_en(self):
        from pipeline.query import _format_results
        ranking = json.loads(_RANKING_GOOGLE_GLASSES)
        output = _format_results(ranking, "Google launched AI glasses. Which Taiwan companies benefit?")

        assert "TSMC" in output or "Taiwan Semiconductor" in output
        assert "台積電" in output


class TestFullQueryFlow:
    """Full 3-step query: parse intent → traverse graph → rank + explain."""

    @patch("pipeline.query._call_llm")
    @patch("pipeline.query.Neo4jConnection")
    def test_full_query_nvidia_zh(self, MockConn, mock_llm):
        """Full query for NVIDIA GPU in Chinese."""
        # LLM: intent then ranking
        mock_llm.side_effect = [_INTENT_NVIDIA, _RANKING_NVIDIA]
        # Neo4j: return TSMC + ASE from graph traversal
        mock_conn = _make_mock_conn(
            query_returns=[_dict_to_record_mock(c) for c in _GRAPH_COMPANIES_NVIDIA]
        )
        MockConn.return_value.__enter__.return_value = mock_conn
        MockConn.return_value.__exit__.return_value = False

        from pipeline.query import run_query
        result = run_query(
            "NVIDIA發表新GPU，哪些台灣公司會受惠？",
            use_graph=True,
        )

        assert result["intent"] is not None
        assert result["ranking"] is not None
        assert len(result["companies"]) > 0
        assert "台積電" in result["formatted_output"]
        assert "TSMC" in result["formatted_output"]

    @patch("pipeline.query._call_llm")
    @patch("pipeline.query.Neo4jConnection")
    def test_full_query_google_glasses_en(self, MockConn, mock_llm):
        """Full query for Google AI glasses in English."""
        mock_llm.side_effect = [_INTENT_GOOGLE_GLASSES, _RANKING_GOOGLE_GLASSES]
        mock_conn = _make_mock_conn(
            query_returns=[_dict_to_record_mock(c) for c in _GRAPH_COMPANIES_GOOGLE]
        )
        MockConn.return_value.__enter__.return_value = mock_conn
        MockConn.return_value.__exit__.return_value = False

        from pipeline.query import run_query
        result = run_query(
            "Google launched new AI glasses. Which Taiwan companies benefit?",
            use_graph=True,
        )

        assert result["ranking"] is not None
        # English answer includes TSMC
        assert "TSMC" in result["formatted_output"] or "Taiwan Semiconductor" in result["formatted_output"]

    @patch("pipeline.query._call_llm")
    @patch("pipeline.query.Neo4jConnection")
    def test_full_query_no_graph_mode(self, MockConn, mock_llm):
        """--no-graph flag skips Neo4j and passes empty companies to the LLM."""
        mock_llm.side_effect = [
            _INTENT_NVIDIA,
            # Ranking with no graph data — LLM uses its own knowledge
            json.dumps({
                "answer_language": "zh",
                "event_recap": "NVIDIA GPU launch.",
                "no_results_reason": "No graph data — based on LLM knowledge.",
                "ranked_companies": [],
            }),
        ]

        from pipeline.query import run_query
        result = run_query(
            "NVIDIA發表新GPU，哪些台灣公司會受惠？",
            use_graph=False,
        )

        # Neo4j should never have been opened
        MockConn.assert_not_called()
        assert result["companies"] == []
        assert "No companies found" in result["formatted_output"]

    @patch("pipeline.query._call_llm")
    @patch("pipeline.query.Neo4jConnection")
    def test_full_query_result_keys_present(self, MockConn, mock_llm):
        """run_query() always returns a dict with all expected keys."""
        mock_llm.side_effect = [_INTENT_NVIDIA, _RANKING_NVIDIA]
        mock_conn = _make_mock_conn(query_returns=[])
        MockConn.return_value.__enter__.return_value = mock_conn
        MockConn.return_value.__exit__.return_value = False

        from pipeline.query import run_query
        result = run_query("NVIDIA發表新GPU，哪些台灣公司會受惠？")

        assert set(result.keys()) >= {"question", "intent", "companies", "ranking", "formatted_output"}


# ═══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════════════════════

def _dict_to_record_mock(d: dict) -> MagicMock:
    """
    Convert a plain dict to a MagicMock that behaves like a neo4j Record:
    supports both dict(record) iteration and record["key"] access.
    """
    mock = MagicMock()
    mock.__iter__ = lambda self: iter(d.items())
    mock.__getitem__ = lambda self, k: d[k]
    mock.get = lambda k, default=None: d.get(k, default)
    mock.keys = lambda: d.keys()
    mock.values = lambda: d.values()
    mock.items = lambda: d.items()
    # Support dict(record) via __iter__ over (key, value) pairs
    mock.__class__ = MagicMock  # keep as MagicMock but with dict protocol
    return mock
