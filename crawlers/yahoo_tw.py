"""
Yahoo Finance Taiwan (Yahoo 財經 TW) Crawler  (crawlers/yahoo_tw.py)
====================================================================
Crawls Taiwanese stock news from Yahoo 財經 (tw.stock.yahoo.com) via its
public RSS feed.

Feed
----
    https://tw.stock.yahoo.com/rss

    Returns up to 50 entries.  Each entry includes:
      - title
      - link  (full article URL)
      - summary  (article lead / body excerpt)
      - published / updated

Body text strategy
------------------
Yahoo TW includes article summaries directly in the RSS feed, so no
additional HTTP request is needed for most articles.  If the summary
is too short (< 80 chars), the article page is fetched and parsed
using the ``article`` CSS selector.

Rate limiting
-------------
    2.0 s between any article page fetches (applied only when
    fetch_body=True and the RSS summary is insufficient).

CLI test
--------
    python -m crawlers.yahoo_tw
Prints the last 3 articles.
"""
from __future__ import annotations

import logging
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

_FEED_CONFIG = FeedConfig(
    name="Yahoo 財經 TW",
    url="https://tw.stock.yahoo.com/rss",
    language="zh",
    fetch_body=True,           # fall back to page fetch if summary too short
    body_selectors=[
        "article",
        ".caas-body",
        "[data-testid='article-body']",
        "main",
    ],
    min_body_chars=80,
    rate_limit_secs=2.0,
)


def _get_body_from_rss(entry) -> str:
    """Extract body text embedded in the RSS entry."""
    content_list = entry.get("content", [])
    if content_list:
        return content_list[0].get("value", "")
    return entry.get("summary", "") or ""


def _parse_entry(entry, config: FeedConfig) -> Article | None:
    """Convert a single feedparser entry to an Article."""
    url = entry.get("link", "").strip()
    title = entry.get("title", "").strip()
    if not url or not title:
        logger.debug("Yahoo TW: skipping entry with missing url/title")
        return None

    body_text = _get_body_from_rss(entry)

    # Fetch article page if RSS body is too short
    if config.fetch_body and len(body_text) < config.min_body_chars:
        fetched = extract_body_text(
            url=url,
            selectors=config.body_selectors,
            min_chars=config.min_body_chars,
            rate_limit_secs=config.rate_limit_secs,
        )
        if fetched:
            body_text = fetched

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
        logger.warning("Yahoo TW: failed to build Article for %s: %s", url, exc)
        return None


def _crawl(max_articles: int | None = None, fetch_bodies: bool = True) -> list[Article]:
    """Fetch the Yahoo TW RSS feed and return Article objects."""
    config = _FEED_CONFIG
    if not fetch_bodies:
        from dataclasses import replace
        config = replace(config, fetch_body=False)

    logger.info("Yahoo TW: fetching feed %s", config.url)
    try:
        parsed = feedparser.parse(config.url)
    except Exception as exc:
        logger.error("Yahoo TW feedparser failed: %s", exc)
        return []

    if not parsed.entries:
        status = getattr(parsed, "status", "N/A")
        logger.warning(
            "Yahoo TW: no entries (status=%s, bozo=%s)",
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

    logger.info(
        "Yahoo TW: %d/%d entries → %d articles",
        len(entries),
        len(parsed.entries),
        len(articles),
    )
    return articles


# ── Public crawler class ──────────────────────────────────────────────────────

class YahooTWCrawler(BaseCrawler):
    """
    Crawls Yahoo 財經 TW RSS feed for Taiwanese stock news.

    Parameters
    ----------
    max_articles :
        Cap on articles fetched.  None = all (up to 50 from the RSS feed).
    fetch_bodies :
        If False, skip page fetching entirely (useful for CI / offline tests).
    """

    source_name = "Yahoo 財經 TW"
    language: Literal["en", "zh"] = "zh"

    def __init__(
        self,
        max_articles: int | None = None,
        fetch_bodies: bool = True,
    ) -> None:
        self._max = max_articles
        self._fetch_bodies = fetch_bodies

    def crawl(self) -> list[Article]:
        return _crawl(max_articles=self._max, fetch_bodies=self._fetch_bodies)


# ── CLI smoke-test ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    print("FinGraph — Yahoo 財經 TW crawler smoke-test")
    print("Fetching last 3 articles (body fetch enabled)...\n")

    articles = _crawl(max_articles=3)
    if not articles:
        print("[no articles returned]")
        sys.exit(1)

    for i, a in enumerate(articles, 1):
        body_preview = a.body_text[:120].replace("\n", " ")
        print(f"[{i}] {a.title[:70]}")
        print(f"    url:       {a.url}")
        print(f"    published: {a.published_at.strftime('%Y-%m-%d %H:%M UTC')}")
        print(f"    body_len:  {len(a.body_text)} chars")
        print(f"    body:      {body_preview!r}")
        print()
