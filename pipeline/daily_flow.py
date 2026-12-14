"""
Daily Ingestion Pipeline — pipeline/daily_flow.py
==================================================
Prefect 3 flow orchestrating the full FinGraph ingestion pipeline
(REQUIREMENTS.md Section 5.1):

  1. crawl_all_sources   — EN + ZH crawlers run in parallel threads
  2. deduplicate         — filter already-seen articles (Neo4j + in-batch hash dedup)
  3. extract_entities    — Mistral 7B extraction per article (submitted in parallel)
  4. resolve_entities    — batch bilingual entity resolution across all results
  5. map_relationships   — write nodes + edges to Neo4j per ExtractionResult
  6. export_backup       — Google Sheets export (skippable)

Entry points
------------
    # Full daily pipeline
    python -m pipeline.daily_flow

    # 5-article smoke-test (validates full chain end-to-end)
    python -m pipeline.daily_flow --test

    # Skip Google Sheets export
    python -m pipeline.daily_flow --skip-export
"""
from __future__ import annotations

import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any

from prefect import flow, task
from prefect.logging import get_run_logger

from crawlers.anue import AnueCrawler
from crawlers.commercial_times import CommercialTimesCrawler
from crawlers.economic_daily import EconomicDailyCrawler
from crawlers.moneydj import MoneyDJCrawler
from crawlers.rss_en import RssEnCrawler
from crawlers.yahoo_tw import YahooTWCrawler
from graph.connection import Neo4jConnection
from models.article import Article
from models.extraction import ExtractionResult
from models.nodes import Company
from pipeline.entity_resolution import EntityResolver, ResolutionResult
from pipeline.llm_extraction import ArticleExtractor
from pipeline.relationship_mapper import MappingStats, RelationshipMapper

logger = logging.getLogger(__name__)


# ── Pipeline run summary ───────────────────────────────────────────────────────

@dataclass
class PipelineStats:
    articles_crawled: int = 0
    articles_new: int = 0
    articles_deduplicated: int = 0
    extractions_ok: int = 0
    extractions_empty: int = 0
    resolution_total: int = 0
    resolution_hits: int = 0
    resolution_misses: int = 0
    nodes_upserted: int = 0
    edges_created: int = 0
    edges_updated: int = 0
    mapper_errors: int = 0
    export_ok: bool = False
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"PipelineStats("
            f"crawled={self.articles_crawled}, "
            f"new={self.articles_new}, "
            f"deduped={self.articles_deduplicated}, "
            f"extractions={self.extractions_ok}, "
            f"resolution_hits={self.resolution_hits}/{self.resolution_total}, "
            f"nodes={self.nodes_upserted}, "
            f"edges_created={self.edges_created}, "
            f"edges_updated={self.edges_updated}, "
            f"errors={len(self.errors)}"
            f")"
        )


# ── Task 1: Crawl all sources ─────────────────────────────────────────────────

@task(name="crawl_all_sources", retries=1, retry_delay_seconds=30)
def crawl_all_sources(max_articles_per_source: int | None = None) -> list[Article]:
    """
    Run all EN and ZH crawlers in parallel threads.
    Returns a flat list of Article objects (may contain duplicates — dedup follows).
    """
    task_logger = get_run_logger()

    crawlers = [
        # English sources
        RssEnCrawler(max_articles_per_feed=max_articles_per_source),
        # Chinese sources
        AnueCrawler(max_articles=max_articles_per_source),
        MoneyDJCrawler(max_articles=max_articles_per_source),
        CommercialTimesCrawler(max_articles=max_articles_per_source),
        EconomicDailyCrawler(max_articles=max_articles_per_source),
        YahooTWCrawler(max_articles=max_articles_per_source),
    ]

    all_articles: list[Article] = []
    source_counts: dict[str, int] = {}

    with ThreadPoolExecutor(max_workers=len(crawlers), thread_name_prefix="crawler") as pool:
        future_to_name = {pool.submit(c.crawl): type(c).__name__ for c in crawlers}
        for future in as_completed(future_to_name):
            name = future_to_name[future]
            try:
                articles = future.result()
                source_counts[name] = len(articles)
                all_articles.extend(articles)
                task_logger.info("%s → %d articles", name, len(articles))
            except Exception as exc:
                task_logger.warning("Crawler %s failed: %s", name, exc)
                source_counts[name] = 0

    task_logger.info(
        "crawl_all_sources: total=%d from %d sources: %s",
        len(all_articles), len(crawlers), source_counts,
    )
    return all_articles


# ── Task 2: Deduplicate ───────────────────────────────────────────────────────

def _fetch_existing_urls(conn: Neo4jConnection) -> set[str]:
    """Query Neo4j for all Event source_urls seen so far."""
    cypher = "MATCH (e:Event) RETURN e.source_url AS url"
    rows = conn.query(cypher, {})
    return {r["url"] for r in rows if r.get("url")}


def _dedup_within_batch(articles: list[Article]) -> list[Article]:
    """Keep one copy per source and headline: feeds list the same story under several URLs."""
    seen: set[tuple[str, str]] = set()
    unique: list[Article] = []
    for a in articles:
        key = (a.source, a.title)
        if key not in seen:
            seen.add(key)
            unique.append(a)
    return unique


def _cross_language_dedup(articles: list[Article]) -> list[Article]:
    """
    Best-effort cross-language duplicate detection within the current batch.

    Strategy: group articles published within the same 6-hour window.
    Within each window, if two articles share the same URL hostname domain and
    have content_hash collision (already handled above), skip. Otherwise keep.

    For true cross-language dedup (same event reported in EN + ZH), the full
    solution requires resolved entity overlap — deferred to a later enhancement.
    This pass only removes within-batch hash and URL collisions.
    """
    # Already handled by _dedup_within_batch; placeholder for future expansion.
    return articles


@task(name="deduplicate")
def deduplicate(articles: list[Article]) -> list[Article]:
    """
    Filter articles already in Neo4j and remove in-batch duplicates.

    Two-pass deduplication:
      1. In-batch: remove duplicate content_hash entries
      2. Neo4j: remove articles whose URL is already stored as an Event.source_url
    """
    task_logger = get_run_logger()

    # Pass 1: in-batch dedup
    unique = _dedup_within_batch(articles)
    in_batch_dupes = len(articles) - len(unique)

    # Pass 2: check against Neo4j
    try:
        with Neo4jConnection() as conn:
            existing_urls = _fetch_existing_urls(conn)
    except Exception as exc:
        task_logger.warning(
            "Could not query Neo4j for existing URLs (%s) — proceeding without DB dedup", exc
        )
        existing_urls = set()

    new_articles = [a for a in unique if a.url not in existing_urls]
    neo4j_dupes = len(unique) - len(new_articles)

    task_logger.info(
        "deduplicate: in=%d, in-batch-dupes=%d, neo4j-dupes=%d, new=%d",
        len(articles), in_batch_dupes, neo4j_dupes, len(new_articles),
    )
    return new_articles


# ── Task 3: Extract entities (one article) ────────────────────────────────────

@task(name="extract_entities", retries=1, retry_delay_seconds=10)
def extract_entities(article: Article) -> ExtractionResult:
    """
    Call Mistral 7B via Ollama to extract entities from a single article.
    Returns an ExtractionResult (empty body on Ollama failure — never crashes).
    """
    extractor = ArticleExtractor()
    result = extractor.process(article)
    return result


# ── Task 4: Resolve entities (batch) ─────────────────────────────────────────

def _collect_mentions(results: list[ExtractionResult]) -> list[str]:
    """Gather all unique provisional company name_en values across all results."""
    seen: set[str] = set()
    mentions: list[str] = []
    for r in results:
        for c in r.companies:
            mention = c.canonical_name_en
            if mention and mention not in seen:
                seen.add(mention)
                mentions.append(mention)
    return mentions


def _enrich_result(
    result: ExtractionResult,
    cache: dict[str, ResolutionResult],
) -> ExtractionResult:
    """
    Return a new ExtractionResult with company canonical names updated from
    the pre-resolved cache. Preserves the original if no resolution found.
    """
    enriched_companies: list[Company] = []
    for company in result.companies:
        hit = cache.get(company.canonical_name_en)
        if hit and hit.resolved:
            enriched = company.model_copy(update={
                "canonical_name_en": hit.canonical_name_en or company.canonical_name_en,
                "canonical_name_zh": hit.canonical_name_zh or company.canonical_name_zh,
                "ticker_tw": hit.ticker_tw or company.ticker_tw,
                "ticker": hit.ticker or company.ticker,
            })
            enriched_companies.append(enriched)
        else:
            enriched_companies.append(company)

    return result.model_copy(update={"companies": enriched_companies})


@task(name="resolve_entities")
def resolve_entities(results: list[ExtractionResult]) -> list[ExtractionResult]:
    """
    Batch-resolve all company mentions across all ExtractionResults via
    the three-tier EntityResolver (TWSE dict → Neo4j aliases → Qwen LLM).

    Returns a new list of ExtractionResults with canonical company names
    enriched from the resolution cache. The RelationshipMapper will still
    run its own resolution per-article, but pre-enriching here means
    tier-3 LLM calls are batched in one shot rather than article-by-article.
    """
    task_logger = get_run_logger()

    mentions = _collect_mentions(results)
    task_logger.info("resolve_entities: %d unique company mentions to resolve", len(mentions))

    if not mentions:
        return results

    resolution_cache: dict[str, ResolutionResult] = {}
    try:
        with Neo4jConnection() as conn:
            resolver = EntityResolver(conn)
            resolved = resolver.resolve_batch(
                mentions,
                context="FinGraph daily pipeline batch resolution",
            )
        for r in resolved:
            resolution_cache[r.mention] = r
    except Exception as exc:
        task_logger.warning("EntityResolver batch failed (%s) — mapper will re-resolve", exc)
        return results

    hits = sum(1 for r in resolution_cache.values() if r.resolved)
    misses = len(mentions) - hits
    task_logger.info(
        "resolve_entities: hits=%d, misses=%d (of %d)", hits, misses, len(mentions)
    )

    return [_enrich_result(r, resolution_cache) for r in results]


# ── Task 5: Map relationships (one ExtractionResult) ─────────────────────────

@task(name="map_relationships")
def map_relationships(result: ExtractionResult) -> MappingStats:
    """
    Write one ExtractionResult to Neo4j: upsert nodes + create/update edges.
    Uses RelationshipMapper which runs its own entity resolution internally.
    """
    task_logger = get_run_logger()

    try:
        with Neo4jConnection() as conn:
            resolver = EntityResolver(conn)
            mapper = RelationshipMapper(conn, resolver)
            stats = mapper.write(result)
    except Exception as exc:
        task_logger.error("map_relationships failed for %s: %s", result.article_url, exc)
        return MappingStats(errors=1)

    task_logger.debug("map_relationships %s → %s", result.article_url, stats)
    return stats


# ── Task 6: Export backup (optional) ─────────────────────────────────────────

@task(name="export_backup")
def export_backup() -> bool:
    """
    Export updated nodes and edges to Google Sheets via gspread.
    Returns True on success, False if not configured or on error.
    """
    task_logger = get_run_logger()
    try:
        from graph.export import export_to_sheets
        with Neo4jConnection() as conn:
            export_stats = export_to_sheets(conn)
        task_logger.info("export_backup: %s", export_stats.summary())
        for err in export_stats.errors:
            task_logger.warning("export_backup error: %s", err)
        return export_stats.ok
    except Exception as exc:
        task_logger.warning("export_backup failed: %s", exc)
        return False


# ── Main flow ─────────────────────────────────────────────────────────────────

@flow(name="daily_ingestion", log_prints=True)
def daily_ingestion(
    max_articles_per_source: int | None = None,
    skip_export: bool = False,
) -> PipelineStats:
    """
    Full daily ingestion pipeline (REQUIREMENTS.md Section 5.1).

    Parameters
    ----------
    max_articles_per_source :
        Cap articles per crawler. None = unlimited (daily default).
        Pass a small number (e.g. 5) for quick smoke-tests.
    skip_export :
        Skip the Google Sheets backup step.
    """
    flow_logger = get_run_logger()
    stats = PipelineStats()

    # ── Step 1: Crawl ────────────────────────────────────────────────────────
    articles = crawl_all_sources(max_articles_per_source)
    stats.articles_crawled = len(articles)

    # ── Step 2: Deduplicate ──────────────────────────────────────────────────
    new_articles = deduplicate(articles)
    stats.articles_new = len(new_articles)
    stats.articles_deduplicated = stats.articles_crawled - stats.articles_new

    if not new_articles:
        flow_logger.info("No new articles found — pipeline complete (nothing to process)")
        return stats

    flow_logger.info("Processing %d new articles", len(new_articles))

    # ── Step 3: Extract entities (parallel per article) ──────────────────────
    extract_futures = [extract_entities.submit(article) for article in new_articles]
    raw_results: list[ExtractionResult] = []
    for future in extract_futures:
        try:
            result = future.result()
            raw_results.append(result)
            if result.companies or result.events or result.technologies:
                stats.extractions_ok += 1
            else:
                stats.extractions_empty += 1
        except Exception as exc:
            flow_logger.warning("extract_entities future failed: %s", exc)
            stats.errors.append(str(exc))

    flow_logger.info(
        "Extraction complete: ok=%d, empty=%d", stats.extractions_ok, stats.extractions_empty
    )

    if not raw_results:
        flow_logger.warning("All extractions failed — skipping resolution and mapping")
        return stats

    # ── Step 4: Resolve entities (batch) ────────────────────────────────────
    resolved_results = resolve_entities(raw_results)

    # ── Step 5: Map relationships (parallel per result) ──────────────────────
    map_futures = [map_relationships.submit(r) for r in resolved_results]
    for future in map_futures:
        try:
            mapping_stats = future.result()
            stats.nodes_upserted += mapping_stats.nodes_upserted
            stats.edges_created += mapping_stats.edges_created
            stats.edges_updated += mapping_stats.edges_updated
            stats.mapper_errors += mapping_stats.errors
        except Exception as exc:
            flow_logger.warning("map_relationships future failed: %s", exc)
            stats.errors.append(str(exc))

    # ── Step 6: Export backup ────────────────────────────────────────────────
    if not skip_export:
        stats.export_ok = export_backup()

    flow_logger.info("Pipeline complete: %s", stats.summary())
    return stats


# ── Test flow (5 articles, validates full chain) ──────────────────────────────

@flow(name="test_ingestion", log_prints=True)
def test_ingestion() -> PipelineStats:
    """
    Smoke-test flow: crawl 5 articles total across all sources, run the full
    pipeline, and validate the end-to-end chain without touching production volume.

    Usage:
        python -m pipeline.daily_flow --test
    """
    get_run_logger().info("Starting smoke-test flow (5 articles max)")
    return daily_ingestion(max_articles_per_source=1, skip_export=True)


# ── CLI entry point ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="FinGraph daily ingestion pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m pipeline.daily_flow               # full pipeline
  python -m pipeline.daily_flow --test        # 5-article smoke-test
  python -m pipeline.daily_flow --skip-export # skip Google Sheets backup
  python -m pipeline.daily_flow --max 10      # cap 10 articles per source
""",
    )
    parser.add_argument(
        "--test",
        action="store_true",
        help="Run the smoke-test flow (5 articles, skip export)",
    )
    parser.add_argument(
        "--skip-export",
        action="store_true",
        help="Skip the Google Sheets backup step",
    )
    parser.add_argument(
        "--max",
        type=int,
        default=None,
        metavar="N",
        help="Max articles per source (default: unlimited)",
    )
    args = parser.parse_args()

    if args.test:
        result = test_ingestion()
    else:
        result = daily_ingestion(
            max_articles_per_source=args.max,
            skip_export=args.skip_export,
        )

    print("\n" + result.summary())
    sys.exit(0 if not result.errors else 1)
