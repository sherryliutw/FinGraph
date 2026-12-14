"""
Plain Python pipeline runner — pipeline/run.py
===============================================
Runs the full ingestion pipeline without Prefect orchestration.
Same logic as daily_flow.py but callable directly when Prefect's
local SQLite server can't start (e.g. Anaconda sqlite3 conflict).

Usage
-----
    python -m pipeline.run               # all sources, unlimited articles
    python -m pipeline.run --max 2       # 2 articles per source (~12 total)
    python -m pipeline.run --max 2 --skip-export
"""
from __future__ import annotations

import argparse
import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

from crawlers.anue import AnueCrawler
from crawlers.commercial_times import CommercialTimesCrawler
from crawlers.economic_daily import EconomicDailyCrawler
from crawlers.moneydj import MoneyDJCrawler
from crawlers.rss_en import RssEnCrawler
from crawlers.yahoo_tw import YahooTWCrawler
from graph.connection import Neo4jConnection
from graph.schema import setup_schema
from models.article import Article
from pipeline.daily_flow import (
    PipelineStats,
    _cross_language_dedup,
    _dedup_within_batch,
    _enrich_result,
    _fetch_existing_urls,
)
from pipeline.entity_resolution import EntityResolver
from pipeline.llm_extraction import ArticleExtractor
from pipeline.relationship_mapper import RelationshipMapper

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%H:%M:%S",
    force=True,   # override any handlers set by imported libraries (neo4j, etc.)
)
# Suppress neo4j notification spam at INFO level
logging.getLogger("neo4j.notifications").setLevel(logging.WARNING)
logging.getLogger("neo4j").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("pipeline.run")


def run(max_articles_per_source: int | None = None, skip_export: bool = False) -> PipelineStats:
    stats = PipelineStats()

    # ── 1. Crawl ──────────────────────────────────────────────────────────────
    logger.info("=== Step 1: Crawl ===")
    crawlers = [
        RssEnCrawler(max_articles_per_feed=max_articles_per_source),
        AnueCrawler(max_articles=max_articles_per_source),
        MoneyDJCrawler(max_articles=max_articles_per_source),
        CommercialTimesCrawler(max_articles=max_articles_per_source),
        EconomicDailyCrawler(max_articles=max_articles_per_source),
        YahooTWCrawler(max_articles=max_articles_per_source),
    ]
    all_articles: list[Article] = []
    with ThreadPoolExecutor(max_workers=len(crawlers), thread_name_prefix="crawler") as pool:
        futures = {pool.submit(c.crawl): type(c).__name__ for c in crawlers}
        for future in as_completed(futures):
            name = futures[future]
            try:
                articles = future.result()
                logger.info("  %-30s → %d articles", name, len(articles))
                all_articles.extend(articles)
            except Exception as exc:
                logger.warning("  %-30s → FAILED: %s", name, exc)

    stats.articles_crawled = len(all_articles)
    logger.info("Crawled %d articles total", stats.articles_crawled)

    # ── 2. Deduplicate ────────────────────────────────────────────────────────
    logger.info("=== Step 2: Deduplicate ===")
    unique = _dedup_within_batch(all_articles)
    in_batch_dupes = len(all_articles) - len(unique)

    try:
        with Neo4jConnection() as conn:
            existing_urls = _fetch_existing_urls(conn)
    except Exception as exc:
        logger.warning("Could not fetch existing URLs from Neo4j: %s", exc)
        existing_urls = set()

    new_articles = [a for a in unique if a.url not in existing_urls]
    stats.articles_new = len(new_articles)
    stats.articles_deduplicated = stats.articles_crawled - stats.articles_new
    logger.info(
        "  in-batch dupes=%d  neo4j-dupes=%d  new=%d",
        in_batch_dupes, len(unique) - len(new_articles), stats.articles_new,
    )

    if not new_articles:
        logger.info("No new articles — pipeline done.")
        return stats

    # ── 3. Extract entities ───────────────────────────────────────────────────
    logger.info("=== Step 3: Extract entities (Mistral 7B) ===")
    extractor = ArticleExtractor()
    raw_results = []
    for i, article in enumerate(new_articles, 1):
        lang_tag = f"[{article.language.upper()}]"
        logger.info("  %2d/%d %s %s", i, len(new_articles), lang_tag, article.title[:70])
        try:
            result = extractor.process(article)
            raw_results.append(result)
            n_co = len(result.companies)
            n_ev = len(result.events)
            n_te = len(result.technologies)
            if result.companies or result.events:
                stats.extractions_ok += 1
                logger.info("       → companies=%d  events=%d  techs=%d", n_co, n_ev, n_te)
            else:
                stats.extractions_empty += 1
                logger.info("       → (filtered out or empty)")
        except Exception as exc:
            logger.warning("       → extraction failed: %s", exc)

    logger.info("Extraction done: ok=%d  empty=%d", stats.extractions_ok, stats.extractions_empty)

    # ── 4. Resolve entities ───────────────────────────────────────────────────
    logger.info("=== Step 4: Resolve entities (batch) ===")
    all_mentions: list[str] = []
    seen_mentions: set[str] = set()
    for r in raw_results:
        for c in r.companies:
            if c.canonical_name_en not in seen_mentions:
                seen_mentions.add(c.canonical_name_en)
                all_mentions.append(c.canonical_name_en)

    resolution_cache = {}
    try:
        with Neo4jConnection() as conn:
            resolver = EntityResolver(conn)
            resolved = resolver.resolve_batch(
                all_mentions, context="FinGraph daily pipeline"
            )
        for r in resolved:
            resolution_cache[r.mention] = r
        hits = sum(1 for r in resolution_cache.values() if r.resolved)
        logger.info("  resolved %d/%d mentions", hits, len(all_mentions))
    except Exception as exc:
        logger.warning("Entity resolution failed: %s", exc)

    enriched_results = [_enrich_result(r, resolution_cache) for r in raw_results]

    # ── 5. Map relationships → Neo4j ──────────────────────────────────────────
    logger.info("=== Step 5: Write to Neo4j ===")
    try:
        with Neo4jConnection() as conn:
            setup_schema(conn)
            resolver = EntityResolver(conn)
            mapper = RelationshipMapper(conn, resolver)
            for i, result in enumerate(enriched_results, 1):
                try:
                    mapping_stats = mapper.write(result)
                    stats.nodes_upserted += mapping_stats.nodes_upserted
                    stats.edges_created  += mapping_stats.edges_created
                    stats.edges_updated  += mapping_stats.edges_updated
                    stats.mapper_errors  += mapping_stats.errors
                    logger.info(
                        "  %2d/%d written → nodes=%d  edges_new=%d  edges_upd=%d",
                        i, len(enriched_results),
                        mapping_stats.nodes_upserted,
                        mapping_stats.edges_created,
                        mapping_stats.edges_updated,
                    )
                except Exception as exc:
                    logger.warning("  %2d/%d FAILED: %s", i, len(enriched_results), exc)
    except Exception as exc:
        logger.error("Neo4j mapping failed: %s", exc)

    # ── 6. Export to Google Sheets ────────────────────────────────────────────
    if not skip_export:
        logger.info("=== Step 6: Export to Google Sheets ===")
        try:
            from graph.export import export_to_sheets
            with Neo4jConnection() as conn:
                export_stats = export_to_sheets(conn)
            stats.export_ok = export_stats.ok
            logger.info("  %s", export_stats.summary())
            for err in export_stats.errors:
                logger.warning("  export error: %s", err)
        except Exception as exc:
            logger.warning("Google Sheets export failed: %s", exc)
            stats.export_ok = False
    else:
        logger.info("=== Step 6: Export skipped ===")

    # ── Summary ───────────────────────────────────────────────────────────────
    logger.info("=== Pipeline complete ===")
    logger.info(stats.summary())
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="FinGraph plain Python pipeline runner")
    parser.add_argument("--max", type=int, default=None, metavar="N",
                        help="Max articles per source")
    parser.add_argument("--skip-export", action="store_true")
    args = parser.parse_args()
    run(max_articles_per_source=args.max, skip_export=args.skip_export)
