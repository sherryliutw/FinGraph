"""Tests for all Pydantic models in models/."""
import hashlib

import pytest
from pydantic import ValidationError

from models import (
    Article,
    Company,
    ConfidenceSource,
    Event,
    EventType,
    Exchange,
    ExtractionResult,
    MarketCapRange,
    Product,
    RelType,
    Relationship,
    Sector,
    Technology,
)


# ─── Article ──────────────────────────────────────────────────────────────────

class TestArticle:
    def _valid(self, **overrides):
        data = {
            "title": "TSMC reports record revenue",
            "source": "Reuters",
            "url": "https://reuters.com/tsmc-revenue",
            "published_at": "2026-03-01T08:00:00Z",
            "body_text": "TSMC reported record quarterly revenue...",
            "language": "en",
        }
        data.update(overrides)
        return data

    def test_instantiation(self):
        a = Article(**self._valid())
        assert a.title == "TSMC reports record revenue"
        assert a.language == "en"

    def test_content_hash_auto_generated(self):
        a = Article(**self._valid())
        assert len(a.content_hash) == 64  # SHA-256 hex digest

    def test_content_hash_is_deterministic(self):
        a1 = Article(**self._valid())
        a2 = Article(**self._valid())
        assert a1.content_hash == a2.content_hash

    def test_content_hash_matches_formula(self):
        data = self._valid()
        a = Article(**data)
        expected = hashlib.sha256(
            f"{data['url']}|{data['title']}|{data['body_text']}".encode("utf-8")
        ).hexdigest()
        assert a.content_hash == expected

    def test_content_hash_changes_with_body(self):
        a1 = Article(**self._valid())
        a2 = Article(**self._valid(body_text="Different content entirely."))
        assert a1.content_hash != a2.content_hash

    def test_explicit_hash_is_preserved(self):
        a = Article(**self._valid(content_hash="abc123"))
        assert a.content_hash == "abc123"

    def test_invalid_language(self):
        with pytest.raises(ValidationError):
            Article(**self._valid(language="fr"))

    def test_zh_language_accepted(self):
        a = Article(**self._valid(language="zh"))
        assert a.language == "zh"

    def test_missing_required_field(self):
        data = self._valid()
        del data["title"]
        with pytest.raises(ValidationError):
            Article(**data)


# ─── Company ──────────────────────────────────────────────────────────────────

class TestCompany:
    def _valid(self, **overrides):
        data = {
            "canonical_name_en": "Taiwan Semiconductor Manufacturing",
            "canonical_name_zh": "台積電",
        }
        data.update(overrides)
        return data

    def test_instantiation_minimal(self):
        c = Company(**self._valid())
        assert c.canonical_name_en == "Taiwan Semiconductor Manufacturing"
        assert c.canonical_name_zh == "台積電"

    def test_defaults(self):
        c = Company(**self._valid())
        assert c.aliases_en == []
        assert c.aliases_zh == []
        assert c.country == "TW"
        assert c.market_cap_range == MarketCapRange.UNKNOWN

    def test_aliases_en_accepts_list(self):
        c = Company(**self._valid(aliases_en=["TSMC", "Taiwan Semi", "TSM"]))
        assert c.aliases_en == ["TSMC", "Taiwan Semi", "TSM"]

    def test_aliases_zh_accepts_list(self):
        c = Company(**self._valid(aliases_zh=["台積", "台灣積體電路製造"]))
        assert c.aliases_zh == ["台積", "台灣積體電路製造"]

    def test_full_company(self):
        c = Company(
            canonical_name_en="Taiwan Semiconductor Manufacturing",
            canonical_name_zh="台積電",
            ticker="TSM",
            ticker_tw="2330",
            exchange=Exchange.TWSE,
            market_cap_range=MarketCapRange.LARGE,
            country="TW",
            aliases_en=["TSMC", "Taiwan Semi"],
            aliases_zh=["台積", "台灣積體電路製造"],
            description_en="World's largest dedicated chip foundry.",
            description_zh="全球最大的晶圓代工廠。",
        )
        assert c.ticker_tw == "2330"
        assert c.exchange == Exchange.TWSE

    def test_invalid_exchange(self):
        with pytest.raises(ValidationError):
            Company(**self._valid(exchange="SGX"))

    def test_missing_canonical_name_en(self):
        with pytest.raises(ValidationError):
            Company(canonical_name_zh="台積電")

    def test_missing_canonical_name_zh(self):
        with pytest.raises(ValidationError):
            Company(canonical_name_en="TSMC")


# ─── Technology ───────────────────────────────────────────────────────────────

class TestTechnology:
    def test_instantiation(self):
        t = Technology(
            name_en="Edge AI Inference",
            name_zh="邊緣AI推論",
            domain="AI",
        )
        assert t.name_en == "Edge AI Inference"
        assert t.name_zh == "邊緣AI推論"
        assert t.description is None

    def test_with_description(self):
        t = Technology(
            name_en="5nm Fabrication",
            name_zh="5奈米製程",
            domain="semiconductor",
            description="Sub-5nm chip fabrication process.",
        )
        assert t.description == "Sub-5nm chip fabrication process."

    def test_missing_name_en(self):
        with pytest.raises(ValidationError):
            Technology(name_zh="邊緣AI推論", domain="AI")

    def test_missing_domain(self):
        with pytest.raises(ValidationError):
            Technology(name_en="Edge AI", name_zh="邊緣AI")


# ─── Product ──────────────────────────────────────────────────────────────────

class TestProduct:
    def test_instantiation(self):
        p = Product(name="Dimensity 9400", company="MediaTek")
        assert p.name == "Dimensity 9400"
        assert p.launch_date is None

    def test_with_launch_date(self):
        from datetime import date
        p = Product(name="Dimensity 9400", company="MediaTek", launch_date=date(2024, 10, 1))
        assert p.launch_date.year == 2024

    def test_missing_name(self):
        with pytest.raises(ValidationError):
            Product(company="MediaTek")

    def test_missing_company(self):
        with pytest.raises(ValidationError):
            Product(name="Dimensity 9400")


# ─── Sector ───────────────────────────────────────────────────────────────────

class TestSector:
    def test_instantiation(self):
        s = Sector(name_en="Semiconductors", name_zh="半導體")
        assert s.name_zh == "半導體"
        assert s.description is None

    def test_missing_name_en(self):
        with pytest.raises(ValidationError):
            Sector(name_zh="半導體")

    def test_missing_name_zh(self):
        with pytest.raises(ValidationError):
            Sector(name_en="Semiconductors")


# ─── Event ────────────────────────────────────────────────────────────────────

class TestEvent:
    def _valid(self, **overrides):
        data = {
            "headline": "Google launches AI glasses",
            "summary": "Google announced its new AR glasses with edge AI.",
            "language": "en",
            "source_url": "https://reuters.com/google-ai-glasses",
            "published_at": "2026-03-01T09:00:00Z",
            "event_type": EventType.PRODUCT_LAUNCH,
            "sentiment_score": 0.8,
        }
        data.update(overrides)
        return data

    def test_instantiation(self):
        e = Event(**self._valid())
        assert e.event_type == EventType.PRODUCT_LAUNCH
        assert e.sentiment_score == 0.8

    def test_default_sentiment(self):
        data = self._valid()
        del data["sentiment_score"]
        e = Event(**data)
        assert e.sentiment_score == 0.0

    def test_sentiment_bounds_upper(self):
        with pytest.raises(ValidationError):
            Event(**self._valid(sentiment_score=1.1))

    def test_sentiment_bounds_lower(self):
        with pytest.raises(ValidationError):
            Event(**self._valid(sentiment_score=-1.1))

    def test_invalid_event_type(self):
        with pytest.raises(ValidationError):
            Event(**self._valid(event_type="rumour"))

    def test_invalid_language(self):
        with pytest.raises(ValidationError):
            Event(**self._valid(language="ja"))

    def test_zh_event(self):
        e = Event(**self._valid(language="zh", headline="Google發布AI眼鏡"))
        assert e.language == "zh"

    def test_all_event_types_valid(self):
        for et in EventType:
            e = Event(**self._valid(event_type=et))
            assert e.event_type == et


# ─── Relationship ─────────────────────────────────────────────────────────────

class TestRelationship:
    def _valid(self, **overrides):
        data = {
            "from_node": "Taiwan Semiconductor Manufacturing",
            "to_node": "NVIDIA",
            "rel_type": RelType.SUPPLIES_TO,
            "confidence": 0.9,
            "source": ConfidenceSource.SUPPLIER_LIST,
        }
        data.update(overrides)
        return data

    def test_instantiation(self):
        r = Relationship(**self._valid())
        assert r.rel_type == RelType.SUPPLIES_TO
        assert r.confidence == 0.9
        assert r.edge_properties == {}

    def test_with_edge_properties(self):
        r = Relationship(**self._valid(edge_properties={
            "component_category": "chip fabrication",
            "component_category_zh": "晶圓代工",
            "revenue_dependency": "H",
        }))
        assert r.edge_properties["revenue_dependency"] == "H"

    def test_confidence_upper_bound(self):
        with pytest.raises(ValidationError):
            Relationship(**self._valid(confidence=1.01))

    def test_confidence_lower_bound(self):
        with pytest.raises(ValidationError):
            Relationship(**self._valid(confidence=-0.01))

    def test_invalid_rel_type(self):
        with pytest.raises(ValidationError):
            Relationship(**self._valid(rel_type="OWNS"))

    def test_invalid_source(self):
        with pytest.raises(ValidationError):
            Relationship(**self._valid(source="reddit"))

    def test_all_rel_types_valid(self):
        for rt in RelType:
            r = Relationship(**self._valid(rel_type=rt))
            assert r.rel_type == rt

    def test_missing_from_node(self):
        data = self._valid()
        del data["from_node"]
        with pytest.raises(ValidationError):
            Relationship(**data)


# ─── ExtractionResult ─────────────────────────────────────────────────────────

class TestExtractionResult:
    def test_empty_result(self):
        er = ExtractionResult(article_url="https://reuters.com/tsmc")
        assert er.companies == []
        assert er.technologies == []
        assert er.products == []
        assert er.sectors == []
        assert er.events == []
        assert er.relationships == []

    def test_populated_result(self):
        company = Company(
            canonical_name_en="Taiwan Semiconductor Manufacturing",
            canonical_name_zh="台積電",
        )
        tech = Technology(name_en="5nm Fabrication", name_zh="5奈米製程", domain="semiconductor")
        rel = Relationship(
            from_node="Taiwan Semiconductor Manufacturing",
            to_node="5nm Fabrication",
            rel_type=RelType.SPECIALIZES_IN,
            confidence=0.85,
            source=ConfidenceSource.NEWS,
        )
        er = ExtractionResult(
            article_url="https://reuters.com/tsmc",
            companies=[company],
            technologies=[tech],
            relationships=[rel],
        )
        assert len(er.companies) == 1
        assert len(er.technologies) == 1
        assert len(er.relationships) == 1
        assert er.relationships[0].rel_type == RelType.SPECIALIZES_IN

    def test_missing_article_url(self):
        with pytest.raises(ValidationError):
            ExtractionResult()
