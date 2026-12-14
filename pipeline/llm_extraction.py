"""
LLM Extraction Pipeline — pipeline/llm_extraction.py
======================================================
Sends crawled Article objects to Mistral 7B (via Ollama) to extract:
  • Company mentions (provisional — entity resolution enriches them later)
  • Product mentions
  • Technology domains activated by the event
  • Event type classification
  • Sentiment (overall + per company)

Returns an ExtractionResult ready for entity resolution (Step 4) and
graph writing (Step 9).

Usage
-----
    from models.article import Article
    from pipeline.llm_extraction import ArticleExtractor

    extractor = ArticleExtractor()
    result = extractor.extract(article)
    print(result.companies, result.events, result.technologies)
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import ollama

from config.settings import settings
from extraction.prompts_qwen import (
    ENTITY_EXTRACTION_SYSTEM,
    NEWS_CLASSIFICATION_SYSTEM,
    TECH_LINKAGE_SYSTEM,
    build_entity_extraction_prompt,
    build_news_classification_prompt,
    build_tech_linkage_prompt,
)
from models.article import Article
from models.extraction import ExtractionResult
from models.nodes import (
    Company,
    Event,
    EventType,
    Exchange,
    NewsCategory,
    Product,
    Technology,
)
from models.relationships import ConfidenceSource, RelType, Relationship

logger = logging.getLogger(__name__)

# Confidence assigned to LLM-inferred relationships
_LLM_CONFIDENCE = 0.5

# Sentinel for EventType when the LLM returns an unrecognised value
_DEFAULT_EVENT_TYPE = EventType.PRODUCT_LAUNCH

# Valid event type strings → enum
_EVENT_TYPE_MAP: dict[str, EventType] = {
    "product_launch": EventType.PRODUCT_LAUNCH,
    "regulation": EventType.REGULATION,
    "earnings": EventType.EARNINGS,
    "m&a": EventType.MA,
    "partnership": EventType.PARTNERSHIP,
    "scandal": EventType.SCANDAL,
    "supply_chain_shift": EventType.SUPPLY_CHAIN_SHIFT,
}


# ── JSON parsing helpers ──────────────────────────────────────────────────────

def _strip_fences(text: str) -> str:
    """Remove accidental markdown code fences that LLMs sometimes add."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\s*```$", "", text, flags=re.MULTILINE)
    return text.strip()


def _parse_json_object(text: str) -> dict[str, Any] | None:
    """Parse a JSON object from LLM output; return None on failure."""
    clean = _strip_fences(text)
    try:
        parsed = json.loads(clean)
        if isinstance(parsed, dict):
            return parsed
        logger.warning("LLM returned JSON but not an object; got %s", type(parsed).__name__)
        return None
    except json.JSONDecodeError as exc:
        logger.warning("JSON parse failed (%s). Raw text (first 300 chars): %r", exc, clean[:300])
        return None


def _parse_json_array(text: str) -> list[Any]:
    """Parse a JSON array from LLM output; return [] on failure."""
    clean = _strip_fences(text)
    try:
        parsed = json.loads(clean)
        if isinstance(parsed, list):
            return parsed
        logger.warning("LLM returned JSON but not an array; got %s", type(parsed).__name__)
        return []
    except json.JSONDecodeError as exc:
        logger.warning("JSON parse failed (%s). Raw text (first 300 chars): %r", exc, clean[:300])
        return []


# ── LLM call wrappers ─────────────────────────────────────────────────────────

def _call_ollama(system: str, user: str, model: str) -> str:
    """
    Send a chat request to Ollama and return the assistant's reply text.
    Raises OllamaError (or any network error) on failure — caller handles.
    """
    response = ollama.chat(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ],
        options={"temperature": 0.0},
    )
    return response["message"]["content"]


def _call_openai(system: str, user: str, model: str) -> str:
    """
    Send a chat request to OpenAI and return the assistant's reply text.
    Used when EXTRACTION_PROVIDER=openai (e.g. GitHub Actions CI where Ollama
    is unavailable).
    """
    from openai import OpenAI

    client = OpenAI(api_key=settings.openai_api_key)
    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ],
        temperature=0.0,
    )
    return response.choices[0].message.content or ""


def _call_llm(system: str, user: str, model: str) -> str:
    """Dispatch to the configured extraction provider."""
    provider = settings.extraction_provider.lower()
    if provider == "openai":
        return _call_openai(system, user, model)
    return _call_ollama(system, user, model)


# ── Model builders ────────────────────────────────────────────────────────────

def _build_company(raw: dict[str, Any]) -> Company | None:
    """
    Convert one LLM-extracted company dict to a provisional Company node.

    canonical_name_en/zh are filled with whatever the LLM knows; the
    entity resolution step (EntityResolver) will enrich them later.
    """
    mention: str = raw.get("mention", "").strip()
    if not mention:
        return None

    name_zh: str = raw.get("name_zh") or mention
    name_en: str = mention   # provisional; EntityResolver will correct this

    ticker_raw: str | None = raw.get("ticker")
    ticker_tw: str | None = None
    ticker: str | None = None

    if ticker_raw:
        # Numeric-only → TWSE code
        if re.fullmatch(r"\d{4}", ticker_raw):
            ticker_tw = ticker_raw
        else:
            ticker = ticker_raw

    return Company(
        canonical_name_en=name_en,
        canonical_name_zh=name_zh,
        ticker=ticker,
        ticker_tw=ticker_tw,
        exchange=None,
        country="TW" if ticker_tw else "US",
    )


def _build_product(raw: dict[str, Any]) -> Product | None:
    name: str = raw.get("name", "").strip()
    company: str = raw.get("company", "").strip()
    if not name or not company:
        return None
    return Product(name=name, company=company)


def _build_technology(raw: dict[str, Any]) -> Technology | None:
    name_en: str = raw.get("name_en", "").strip()
    if not name_en:
        return None
    return Technology(
        name_en=name_en,
        name_zh=raw.get("name_zh") or name_en,
        domain=raw.get("domain") or "other",
    )


def _build_event(
    article: Article,
    extraction: dict[str, Any],
) -> Event | None:
    event_type_raw = str(extraction.get("event_type", "")).lower()
    event_type = _EVENT_TYPE_MAP.get(event_type_raw, _DEFAULT_EVENT_TYPE)

    sentiment_raw = extraction.get("sentiment_overall", 0.0)
    try:
        sentiment = float(sentiment_raw)
        sentiment = max(-1.0, min(1.0, sentiment))   # clamp
    except (TypeError, ValueError):
        sentiment = 0.0

    summary: str = extraction.get("summary", "").strip() or article.title

    return Event(
        headline=article.title,
        summary=summary,
        language=article.language,
        source_url=article.url,
        published_at=article.published_at.isoformat(),
        event_type=event_type,
        sentiment_score=sentiment,
    )


def _build_triggered_by_relationships(
    event: Event,
    companies: list[Company],
    products: list[Product],
    technologies: list[Technology],
    sentiment_map: dict[str, float],
) -> list[Relationship]:
    """
    Create TRIGGERED_BY edges from the Event to every extracted entity.
    Sentiment per company is stored in edge_properties.
    """
    rels: list[Relationship] = []
    event_id = event.source_url   # stable identifier for the event node

    for company in companies:
        mention_key = company.canonical_name_en
        score = sentiment_map.get(mention_key, event.sentiment_score)
        direction = (
            "positive" if score > 0.1
            else "negative" if score < -0.1
            else "neutral"
        )
        rels.append(Relationship(
            from_node=event_id,
            to_node=company.canonical_name_en,
            rel_type=RelType.TRIGGERED_BY,
            confidence=_LLM_CONFIDENCE,
            source=ConfidenceSource.LLM_INFERENCE,
            edge_properties={"sentiment": direction, "relevance_score": abs(score)},
        ))

    for product in products:
        rels.append(Relationship(
            from_node=event_id,
            to_node=product.name,
            rel_type=RelType.TRIGGERED_BY,
            confidence=_LLM_CONFIDENCE,
            source=ConfidenceSource.LLM_INFERENCE,
            edge_properties={},
        ))

    for tech in technologies:
        rels.append(Relationship(
            from_node=event_id,
            to_node=tech.name_en,
            rel_type=RelType.TRIGGERED_BY,
            confidence=_LLM_CONFIDENCE,
            source=ConfidenceSource.LLM_INFERENCE,
            edge_properties={},
        ))

    return rels


# ── Main extractor class ──────────────────────────────────────────────────────

class ArticleExtractor:
    """
    Extracts entities and event metadata from a single Article using Mistral 7B.

    Two Ollama calls per article:
      1. Entity extraction + event classification + sentiment
      2. Technology linkage (based on the LLM-generated summary)

    Parameters
    ----------
    model :
        Ollama model name. Defaults to settings.ollama_model (qwen3.5:9b).
    run_tech_linkage :
        If True (default), run a second call to expand technology domains.
        Set False to save latency when only entity extraction is needed.
    """

    def __init__(
        self,
        model: str | None = None,
        run_tech_linkage: bool = True,
    ) -> None:
        if model is not None:
            self._model = model
        elif settings.extraction_provider.lower() == "openai":
            self._model = settings.extraction_openai_model
        else:
            self._model = settings.ollama_model
        self._run_tech_linkage = run_tech_linkage

    def process(self, article: Article) -> ExtractionResult:
        """
        Classify first, then do only the work that category needs:
          product        → full extraction (entities + supply-chain edges)
          *_policy       → a bare Event for the AI 景氣燈號, no entities or edges
          other / failed → empty result, nothing is written
        """
        # ponytail: "other" URLs aren't stored, so they are re-classified while
        # they stay in the feeds; persist seen URLs if that gets slow or costly.
        raw = self._classify(article)
        if raw is None:
            return ExtractionResult(article_url=article.url)
        try:
            category = NewsCategory(str(raw.get("category", "")).strip().lower())
        except ValueError:
            logger.warning("Unknown news category %r for %s", raw.get("category"), article.url)
            return ExtractionResult(article_url=article.url)

        logger.info("Classified as %s: %s", category.value, article.title[:70])
        if category is NewsCategory.OTHER:
            return ExtractionResult(article_url=article.url)

        if category is NewsCategory.PRODUCT:
            result = self.extract(article)
            for event in result.events:
                event.category = category
            return result

        event = _build_event(article, {
            "event_type": (
                "regulation" if category is NewsCategory.NATIONAL_POLICY
                else "supply_chain_shift"
            ),
            "sentiment_overall": raw.get("ai_outlook"),
            "summary": str(raw.get("summary") or ""),
        })
        event.category = category
        return ExtractionResult(article_url=article.url, events=[event])

    def _classify(self, article: Article) -> dict[str, Any] | None:
        prompt = build_news_classification_prompt(article.title, article.body_text)
        try:
            return _parse_json_object(_call_llm(NEWS_CLASSIFICATION_SYSTEM, prompt, self._model))
        except Exception as exc:
            logger.error("News classification failed (%s): %s", settings.extraction_provider, exc)
            return None

    def extract(self, article: Article) -> ExtractionResult:
        """
        Run the full extraction pipeline on one Article.

        Returns a fully populated ExtractionResult. On any Ollama error,
        returns a minimal result with an empty-body event so the pipeline
        can continue rather than crash.
        """
        logger.debug(
            "Extracting entities from article: %r (%s)",
            article.title[:80],
            article.language,
        )

        # ── Step 1: entity extraction ─────────────────────────────────────────
        extraction = self._run_entity_extraction(article)
        if extraction is None:
            logger.warning("Entity extraction failed for %s — returning empty result", article.url)
            return ExtractionResult(article_url=article.url)

        # ── Parse companies ───────────────────────────────────────────────────
        raw_companies: list[dict] = extraction.get("companies") or []
        companies: list[Company] = []
        for raw in raw_companies:
            c = _build_company(raw)
            if c:
                companies.append(c)

        # Deduplicate by canonical_name_en (provisional)
        seen_names: set[str] = set()
        unique_companies: list[Company] = []
        for c in companies:
            if c.canonical_name_en not in seen_names:
                seen_names.add(c.canonical_name_en)
                unique_companies.append(c)
        companies = unique_companies

        # ── Parse products ────────────────────────────────────────────────────
        raw_products: list[dict] = extraction.get("products") or []
        products: list[Product] = [p for raw in raw_products if (p := _build_product(raw))]

        # ── Parse technologies (from entity extraction) ───────────────────────
        raw_techs: list[dict] = extraction.get("technologies") or []
        technologies: list[Technology] = [t for raw in raw_techs if (t := _build_technology(raw))]

        # ── Parse event ───────────────────────────────────────────────────────
        event = _build_event(article, extraction)
        events: list[Event] = [event] if event else []

        # ── Step 2: technology linkage (optional second call) ─────────────────
        if self._run_tech_linkage and event:
            extra_techs = self._run_tech_linkage_call(event.summary)
            # Merge, deduplicating by name_en
            existing_tech_names = {t.name_en for t in technologies}
            for t in extra_techs:
                if t.name_en not in existing_tech_names:
                    technologies.append(t)
                    existing_tech_names.add(t.name_en)

        # ── Build relationships ───────────────────────────────────────────────
        sentiment_map = self._build_sentiment_map(
            extraction.get("sentiment_per_company") or [],
            raw_companies,
        )
        relationships: list[Relationship] = []
        if event:
            relationships = _build_triggered_by_relationships(
                event, companies, products, technologies, sentiment_map
            )

        return ExtractionResult(
            article_url=article.url,
            companies=companies,
            technologies=technologies,
            products=products,
            sectors=[],
            events=events,
            relationships=relationships,
        )

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _run_entity_extraction(self, article: Article) -> dict[str, Any] | None:
        user_prompt = build_entity_extraction_prompt(
            title=article.title,
            body_text=article.body_text,
            source=article.source,
            language=article.language,
            published_at=article.published_at.isoformat(),
            url=article.url,
        )
        try:
            raw = _call_llm(ENTITY_EXTRACTION_SYSTEM, user_prompt, self._model)
        except Exception as exc:
            logger.error("Entity extraction call failed (%s): %s", settings.extraction_provider, exc)
            return None

        result = _parse_json_object(raw)
        if result is None:
            logger.warning("Could not parse entity extraction response for %s", article.url)
        return result

    def _run_tech_linkage_call(self, summary: str) -> list[Technology]:
        user_prompt = build_tech_linkage_prompt(summary)
        try:
            raw = _call_llm(TECH_LINKAGE_SYSTEM, user_prompt, self._model)
        except Exception as exc:
            logger.error("Tech linkage call failed (%s): %s", settings.extraction_provider, exc)
            return []

        raw_list = _parse_json_array(raw)
        techs: list[Technology] = []
        for item in raw_list:
            if isinstance(item, dict):
                t = _build_technology(item)
                if t:
                    techs.append(t)
        return techs

    @staticmethod
    def _build_sentiment_map(
        per_company_list: list[dict],
        raw_companies: list[dict],
    ) -> dict[str, float]:
        """
        Build mention → sentiment_score map.

        Keys are the "mention" strings (used as provisional canonical_name_en).
        """
        score_map: dict[str, float] = {}
        for entry in per_company_list:
            mention = entry.get("mention", "").strip()
            try:
                score = float(entry.get("score", 0.0))
                score = max(-1.0, min(1.0, score))
            except (TypeError, ValueError):
                score = 0.0
            if mention:
                score_map[mention] = score

        # Back-fill from companies list using "sentiment" string field
        _str_to_float = {"positive": 0.5, "negative": -0.5, "neutral": 0.0}
        for raw in raw_companies:
            mention = raw.get("mention", "").strip()
            if mention and mention not in score_map:
                sent_str = str(raw.get("sentiment", "neutral")).lower()
                score_map[mention] = _str_to_float.get(sent_str, 0.0)

        return score_map
