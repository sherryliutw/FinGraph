"""
English RSS Feed Crawler  (crawlers/rss_en.py)
===============================================
Crawls five English-language financial news RSS feeds and returns
standardised Article objects (language="en").

Feeds
-----
- Yahoo Finance        https://finance.yahoo.com/news/rssindex
- CNBC Business        CNBC combinedcms feed (id=10001147)
- CNBC Technology      CNBC combinedcms feed (id=19854910)
- Bloomberg Markets    https://feeds.bloomberg.com/markets/news.rss
- Seeking Alpha        https://seekingalpha.com/feed.xml

Note on Reuters: reuters.com now blocks all third-party RSS consumers
(returns 401 / empty). CNBC + Bloomberg provide equivalent global
business and tech coverage.

Body text strategy
------------------
CNBC and Bloomberg include article summaries directly in the RSS feed —
no additional HTTP request needed.

Yahoo Finance and Seeking Alpha omit body text from their feeds.
These are fetched on-demand per article (rate-limited to 1.5 s between
requests).  Set FETCH_BODY_TIMEOUT_SECS = 0 and pass max_articles=N
to skip body fetching in quick-test / CI contexts.

CLI test
--------
    python -m crawlers.rss_en
Prints the last 5 articles from each feed.
"""
from __future__ import annotations

import logging
import sys
import time
from typing import Literal

import feedparser

from crawlers.base import (
    Article,
    BaseCrawler,
    FeedConfig,
    extract_body_text,
    parse_published_at,
)

logger = logging.getLogger(__name__)


# ── Feed definitions ──────────────────────────────────────────────────────────

FEEDS: list[FeedConfig] = [
    FeedConfig(
        name="Yahoo Finance",
        url="https://finance.yahoo.com/news/rssindex",
        language="en",
        fetch_body=True,
        body_selectors=[
            "article",
            ".caas-body",
            "[data-testid='article-body']",
            "div[class*='body']",
        ],
        rate_limit_secs=2.0,
    ),
    FeedConfig(
        name="CNBC Business",
        url=(
            "https://search.cnbc.com/rs/search/combinedcms/view.xml"
            "?partnerId=wrss01&id=10001147"
        ),
        language="en",
        fetch_body=False,   # summary included in feed
    ),
    FeedConfig(
        name="CNBC Technology",
        url=(
            "https://search.cnbc.com/rs/search/combinedcms/view.xml"
            "?partnerId=wrss01&id=19854910"
        ),
        language="en",
        fetch_body=False,
    ),
    FeedConfig(
        name="Bloomberg Markets",
        url="https://feeds.bloomberg.com/markets/news.rss",
        language="en",
        fetch_body=False,   # summary included in feed
    ),
    FeedConfig(
        name="Seeking Alpha",
        url="https://seekingalpha.com/feed.xml",
        language="en",
        fetch_body=True,
        body_selectors=[
            "div[data-test-id='article-body']",
            ".sa-art-article-body",
            "article",
            "main",
        ],
        rate_limit_secs=2.5,   # Seeking Alpha rate-limits aggressively
    ),
]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_body_from_rss(entry) -> str:
    """Extract body text embedded in the RSS entry itself."""
    # Some feeds put body in 'content' (Atom), others in 'summary'
    content_list = entry.get("content", [])
    if content_list:
        return content_list[0].get("value", "")

    summary = entry.get("summary", "") or ""
    return summary


def _parse_entry(entry, config: FeedConfig) -> Article | None:
    """
    Convert a single feedparser entry to an Article.
    Returns None if the entry is missing critical fields.
    """
    url = entry.get("link", "").strip()
    title = entry.get("title", "").strip()

    if not url or not title:
        logger.debug("Skipping entry with missing url/title from %s", config.name)
        return None

    # Body text: use RSS summary, or fetch from page if configured
    if config.fetch_body:
        body_text = extract_body_text(
            url=url,
            selectors=config.body_selectors,
            min_chars=config.min_body_chars,
            rate_limit_secs=config.rate_limit_secs,
        )
        # Fall back to RSS summary if scraping failed or returned too little
        if not body_text:
            body_text = _get_body_from_rss(entry)
    else:
        body_text = _get_body_from_rss(entry)

    # Final fallback: use title so body_text is never empty
    if not body_text:
        body_text = title

    published_at = parse_published_at(entry)

    try:
        return Article(
            title=title,
            source=config.name,
            url=url,
            published_at=published_at,
            body_text=body_text,
            language=config.language,
        )
    except Exception as exc:
        logger.warning("Failed to build Article from %s entry %r: %s", config.name, url, exc)
        return None


def _crawl_feed(config: FeedConfig, max_articles: int | None = None) -> list[Article]:
    """
    Parse one RSS feed and return Articles.
    Errors are caught and logged; an empty list is returned on failure.
    """
    logger.info("Fetching feed: %s (%s)", config.name, config.url)
    try:
        parsed = feedparser.parse(config.url)
    except Exception as exc:
        logger.error("feedparser failed for %s: %s", config.name, exc)
        return []

    if not parsed.entries:
        status = getattr(parsed, "status", "N/A")
        logger.warning(
            "No entries from %s (status=%s, bozo=%s)",
            config.name,
            status,
            parsed.get("bozo_exception", ""),
        )
        return []

    entries = parsed.entries
    if max_articles is not None:
        entries = entries[:max_articles]

    articles: list[Article] = []
    for entry in entries:
        article = _parse_entry(entry, config)
        if article:
            articles.append(article)
        # Brief pause between entries even for feeds without body fetching
        # to avoid hammering the feed server if we're processing many entries
        if not config.fetch_body:
            time.sleep(0.1)

    logger.info(
        "  %s: %d/%d entries → %d articles",
        config.name,
        len(entries),
        len(parsed.entries),
        len(articles),
    )
    return articles


# ── Public crawler class ──────────────────────────────────────────────────────

class RssEnCrawler(BaseCrawler):
    """
    Crawls all configured English RSS feeds and returns de-duplicated Articles.

    Parameters
    ----------
    feeds :
        Override the default FEEDS list (useful for testing / adding sources).
    max_articles_per_feed :
        Cap on articles fetched per feed.  None = fetch all.
        Set to a small number (e.g. 5) for quick smoke-tests.
    fetch_bodies :
        Global override for fetch_body.  False disables all page fetching
        (useful in CI / offline tests).
    """

    source_name = "rss_en"
    language: Literal["en", "zh"] = "en"

    def __init__(
        self,
        feeds: list[FeedConfig] | None = None,
        max_articles_per_feed: int | None = None,
        fetch_bodies: bool = True,
    ) -> None:
        self._feeds = feeds or FEEDS
        self._max = max_articles_per_feed
        self._fetch_bodies = fetch_bodies

    def crawl(self) -> list[Article]:
        """
        Crawl all feeds and return articles.
        Duplicate URLs are removed (keeping first occurrence).
        """
        all_articles: list[Article] = []
        seen_urls: set[str] = set()

        for config in self._feeds:
            # Override fetch_body if global flag is set to False
            effective_config = config
            if not self._fetch_bodies and config.fetch_body:
                from dataclasses import replace
                effective_config = replace(config, fetch_body=False)

            articles = _crawl_feed(effective_config, max_articles=self._max)

            for article in articles:
                if article.url not in seen_urls:
                    seen_urls.add(article.url)
                    all_articles.append(article)

        logger.info("RssEnCrawler total: %d unique articles", len(all_articles))
        return all_articles


# ── CLI smoke-test ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    print("FinGraph — English RSS crawler smoke-test")
    print("Fetching last 5 articles per feed (body fetching enabled)...\n")

    # Crawl each feed independently so we see 5 from each source
    grand_total = 0
    for feed_cfg in FEEDS:
        print(f"{'─' * 60}")
        print(f"Feed: {feed_cfg.name}")
        print(f"URL:  {feed_cfg.url}")

        articles = _crawl_feed(feed_cfg, max_articles=5)
        grand_total += len(articles)

        if not articles:
            print("  [no articles returned]\n")
            continue

        for i, a in enumerate(articles, 1):
            body_preview = a.body_text[:120].replace("\n", " ")
            print(f"\n  [{i}] {a.title[:70]}")
            print(f"      url:       {a.url[:80]}")
            print(f"      published: {a.published_at.strftime('%Y-%m-%d %H:%M UTC')}")
            print(f"      body_len:  {len(a.body_text)} chars")
            print(f"      hash:      {a.content_hash[:16]}...")
            print(f"      body:      {body_preview!r}")
        print()

    print(f"{'═' * 60}")
    print(f"Total articles fetched: {grand_total}")
