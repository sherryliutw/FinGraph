"""
Anue (鉅亨網) Crawler  (crawlers/anue.py)
==========================================
Fetches Taiwanese stock financial news from 鉅亨網 (cnyes.com) using their
JSON API endpoint.  No RSS feed is available; the API returns up to 30 items
per request with HTML-encoded body text.

API endpoint
------------
    GET https://news.cnyes.com/api/v3/news/category/tw_stock?limit=30

Response shape
--------------
    {
      "items": {
        "data": [
          {
            "newsId": 5987316,
            "title": "...",
            "summary": "...",
            "content": "<p>...</p>",   # HTML-encoded body
            "publishAt": 1711341600,   # Unix timestamp (UTC)
          },
          ...
        ]
      }
    }

Article URL
-----------
    https://news.cnyes.com/news/id/{newsId}

CLI test
--------
    python -m crawlers.anue
Prints the last 3 articles.
"""
from __future__ import annotations

import html
import logging
import time
from datetime import datetime, timezone

from crawlers.base import Article, BaseCrawler, _clean_text

logger = logging.getLogger(__name__)

_API_URL = "https://news.cnyes.com/api/v3/news/category/tw_stock?limit=30"
_ARTICLE_URL_TEMPLATE = "https://news.cnyes.com/news/id/{news_id}"
_RATE_LIMIT_SECS = 1.0

# Shared HTTP client from base (private but stable)
from crawlers.base import _HTTP_CLIENT  # noqa: E402


def _fetch_articles(max_articles: int | None = None) -> list[Article]:
    """Call the Anue JSON API and return parsed Article objects."""
    try:
        time.sleep(_RATE_LIMIT_SECS)
        resp = _HTTP_CLIENT.get(_API_URL)
        resp.raise_for_status()
    except Exception as exc:
        logger.error("Anue API request failed: %s", exc)
        return []

    try:
        payload = resp.json()
        items = payload["items"]["data"]
    except Exception as exc:
        logger.error("Anue API response parse error: %s", exc)
        return []

    if max_articles is not None:
        items = items[:max_articles]

    articles: list[Article] = []
    for item in items:
        article = _parse_item(item)
        if article:
            articles.append(article)

    logger.info("Anue: %d articles fetched", len(articles))
    return articles


def _parse_item(item: dict) -> Article | None:
    """Convert one API response item to an Article."""
    news_id = item.get("newsId")
    title = (item.get("title") or "").strip()
    if not news_id or not title:
        logger.debug("Anue: skipping item missing newsId/title")
        return None

    url = _ARTICLE_URL_TEMPLATE.format(news_id=news_id)

    # Body: prefer `content` (full HTML), fall back to `summary`
    raw_content = item.get("content") or item.get("summary") or ""
    # HTML-decode entities, then strip tags and normalise whitespace
    decoded = html.unescape(raw_content)
    body_text = _clean_text(decoded) or title

    # publishAt is a Unix timestamp (seconds, UTC)
    publish_ts = item.get("publishAt")
    if publish_ts:
        try:
            published_at = datetime.fromtimestamp(int(publish_ts), tz=timezone.utc)
        except Exception:
            published_at = datetime.now(tz=timezone.utc)
    else:
        published_at = datetime.now(tz=timezone.utc)

    try:
        return Article(
            title=title,
            source="Anue 鉅亨網",
            url=url,
            published_at=published_at,
            body_text=body_text,
            language="zh",
        )
    except Exception as exc:
        logger.warning("Anue: failed to build Article for newsId=%s: %s", news_id, exc)
        return None


# ── Public crawler class ──────────────────────────────────────────────────────

class AnueCrawler(BaseCrawler):
    """
    Crawls 鉅亨網 (Anue / cnyes.com) for Taiwanese stock news.

    Parameters
    ----------
    max_articles :
        Maximum number of articles to return.  None = fetch all (up to 30).
    """

    source_name = "Anue 鉅亨網"
    language = "zh"

    def __init__(self, max_articles: int | None = None) -> None:
        self._max = max_articles

    def crawl(self) -> list[Article]:
        return _fetch_articles(max_articles=self._max)


# ── CLI smoke-test ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    print("FinGraph — Anue (鉅亨網) crawler smoke-test")
    print("Fetching last 3 articles...\n")

    articles = _fetch_articles(max_articles=3)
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
