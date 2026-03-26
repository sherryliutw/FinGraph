"""
Base crawler infrastructure  (crawlers/base.py)
================================================
Defines the contract every source-specific crawler must satisfy and
provides shared utilities: body-text extraction, rate limiting, and
published-date parsing.

The Article model lives in models/article.py and is re-exported here
so crawler modules only need to import from crawlers.base.
"""
from __future__ import annotations

import logging
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

import httpx
from bs4 import BeautifulSoup

from models.article import Article

__all__ = [
    "Article",
    "BaseCrawler",
    "FeedConfig",
    "extract_body_text",
    "parse_published_at",
]

logger = logging.getLogger(__name__)

# ── HTTP client shared across all crawlers ────────────────────────────────────

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

_HTTP_CLIENT = httpx.Client(
    headers=_HEADERS,
    timeout=15,
    follow_redirects=True,
)


# ── Feed configuration ────────────────────────────────────────────────────────

@dataclass
class FeedConfig:
    """Configuration for a single RSS feed."""

    name: str               # Human-readable source name (stored on Article)
    url: str                # RSS/Atom feed URL
    language: Literal["en", "zh"] = "en"
    # If True, fetch and parse the full article page for body text.
    # If False, use the RSS <summary> or <description> field directly.
    fetch_body: bool = False
    # CSS selectors tried in order when fetch_body=True.
    # First selector that matches and returns non-empty text is used.
    body_selectors: list[str] = field(default_factory=lambda: [
        "article",
        ".article-body",
        ".caas-body",
        "[data-test-id='article-body']",
        "main",
    ])
    # Minimum body text length to accept (shorter = treat as extraction failure)
    min_body_chars: int = 80
    # Seconds to sleep between article fetches for this feed
    rate_limit_secs: float = 1.5


# ── Shared utilities ──────────────────────────────────────────────────────────

def parse_published_at(entry: object) -> datetime:
    """
    Extract published datetime from a feedparser entry.
    Returns UTC now if no date can be found.
    """
    # feedparser sets published_parsed as time.struct_time (UTC)
    pp = getattr(entry, "published_parsed", None)
    if pp:
        try:
            return datetime(*pp[:6], tzinfo=timezone.utc)
        except Exception:
            pass

    # Some feeds use 'updated_parsed' as fallback
    up = getattr(entry, "updated_parsed", None)
    if up:
        try:
            return datetime(*up[:6], tzinfo=timezone.utc)
        except Exception:
            pass

    return datetime.now(tz=timezone.utc)


def _clean_text(raw: str) -> str:
    """Strip HTML tags and normalise whitespace from scraped text."""
    # Remove leftover HTML if BeautifulSoup missed anything
    text = re.sub(r"<[^>]+>", " ", raw)
    # Collapse runs of whitespace
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def extract_body_text(
    url: str,
    selectors: list[str],
    min_chars: int = 80,
    rate_limit_secs: float = 1.5,
) -> str:
    """
    Fetch a web page and extract article body text using CSS selectors.
    Returns empty string on any failure so the caller can fall back gracefully.
    """
    try:
        time.sleep(rate_limit_secs)
        resp = _HTTP_CLIENT.get(url)
        resp.raise_for_status()
    except Exception as exc:
        logger.debug("Body fetch failed for %s: %s", url, exc)
        return ""

    soup = BeautifulSoup(resp.text, "html.parser")

    for selector in selectors:
        el = soup.select_one(selector)
        if el:
            text = _clean_text(el.get_text(" ", strip=True))
            if len(text) >= min_chars:
                return text

    logger.debug("No body selector matched for %s (tried %s)", url, selectors)
    return ""


# ── Abstract base crawler ─────────────────────────────────────────────────────

class BaseCrawler(ABC):
    """
    Every source-specific crawler must subclass this and implement crawl().

    The crawl() method returns a list of Article objects.  It should:
      - Handle all network / parsing errors internally (log and continue)
      - Never raise — an empty list is a valid return for a failed source
      - Respect robots.txt and rate limits
    """

    #: Display name stored on every Article produced by this crawler
    source_name: str
    #: Language tag applied to all articles from this crawler
    language: Literal["en", "zh"]

    @abstractmethod
    def crawl(self) -> list[Article]:
        """Fetch articles from the source and return as Article objects."""
        ...

    def __repr__(self) -> str:
        return f"{type(self).__name__}(source={getattr(self, 'source_name', '?')!r})"
