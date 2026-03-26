"""
Economic Daily (經濟日報) Crawler  (crawlers/economic_daily.py)
===============================================================
Scrapes Taiwanese financial news from 經濟日報 (money.udn.com).

List page
---------
    https://money.udn.com/money/cate/5591   (stock market / 台股 section)

Article links match the pattern:
    /money/story/NNNN/NNNNNNN

Article structure
-----------------
    Title:    h1  (first heading in the article)
    Date:     <time> element with datetime attribute (ISO 8601)
              or <span> with class containing "time"
    Body:     <p> tags inside <article> element
              (div.article-content__editor also works as an alternative)

Rate limiting
-------------
    2.0 s between article page requests (UDN rate-limits aggressively).

CLI test
--------
    python -m crawlers.economic_daily
Prints the last 3 articles.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone, timedelta

from bs4 import BeautifulSoup

from crawlers.base import Article, BaseCrawler, _clean_text
from crawlers.base import _HTTP_CLIENT  # noqa: E402

logger = logging.getLogger(__name__)

_LIST_URL = "https://money.udn.com/money/cate/5591"
_BASE_URL = "https://money.udn.com"
_RATE_LIMIT_SECS = 2.0

# Pattern for article page URLs
_ARTICLE_PATH_RE = re.compile(r"/money/story/\d+/\d+")


def _parse_date(soup: BeautifulSoup) -> datetime:
    """Extract published date from article page."""
    # Try <time datetime="...">
    time_el = soup.find("time")
    if time_el:
        dt_attr = time_el.get("datetime", "")
        if dt_attr:
            try:
                return datetime.fromisoformat(dt_attr.replace("Z", "+00:00"))
            except Exception:
                pass

    # Try spans with "time" in class (e.g. class="article-content__time")
    for span in soup.find_all(["span", "div"]):
        cls = " ".join(span.get("class", []))
        if "time" in cls.lower():
            text = span.get_text(strip=True)
            # Formats: "2026-03-25 16:36" or "2026/03/25 16:36"
            for fmt in ("%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M"):
                try:
                    dt_local = datetime.strptime(text[:16], fmt)
                    return dt_local.replace(
                        tzinfo=timezone(timedelta(hours=8))
                    ).astimezone(timezone.utc)
                except Exception:
                    continue

    return datetime.now(tz=timezone.utc)


def _fetch_article_links() -> list[str]:
    """Scrape the list page and return unique article URLs."""
    try:
        time.sleep(_RATE_LIMIT_SECS)
        resp = _HTTP_CLIENT.get(_LIST_URL)
        resp.raise_for_status()
    except Exception as exc:
        logger.error("EconDaily list page fetch failed: %s", exc)
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    seen: set[str] = set()
    links: list[str] = []

    for a_tag in soup.find_all("a", href=True):
        href = a_tag["href"]
        if not href.startswith("http"):
            href = _BASE_URL + href
        if _ARTICLE_PATH_RE.search(href) and href not in seen:
            seen.add(href)
            links.append(href)

    logger.info("EconDaily: found %d article links", len(links))
    return links


def _fetch_article(url: str) -> Article | None:
    """Fetch a single 經濟日報 article page and return an Article."""
    try:
        time.sleep(_RATE_LIMIT_SECS)
        resp = _HTTP_CLIENT.get(url)
        resp.raise_for_status()
    except Exception as exc:
        logger.debug("EconDaily article fetch failed %s: %s", url, exc)
        return None

    soup = BeautifulSoup(resp.text, "html.parser")

    # Title: first <h1>
    h1 = soup.find("h1")
    title = _clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    if not title:
        logger.debug("EconDaily: no title at %s", url)
        return None

    published_at = _parse_date(soup)

    # Body: <p> tags inside <article> element (confirmed ~710 chars, 8 paragraphs)
    body_text = ""
    article_el = soup.find("article")
    if article_el:
        paragraphs = []
        for p in article_el.find_all("p"):
            text = _clean_text(p.get_text(" ", strip=True))
            if len(text) >= 10:
                paragraphs.append(text)
        body_text = " ".join(paragraphs)

    # Fallback: div with 'editor' in class name
    if not body_text:
        editor_el = soup.select_one("div[class*='editor']")
        if editor_el:
            body_text = _clean_text(editor_el.get_text(" ", strip=True))

    if not body_text:
        body_text = title

    try:
        return Article(
            title=title,
            source="經濟日報",
            url=url,
            published_at=published_at,
            body_text=body_text,
            language="zh",
        )
    except Exception as exc:
        logger.warning("EconDaily: failed to build Article for %s: %s", url, exc)
        return None


def _crawl(max_articles: int | None = None) -> list[Article]:
    """Fetch article list then scrape each article."""
    links = _fetch_article_links()
    if max_articles is not None:
        links = links[:max_articles]

    articles: list[Article] = []
    for url in links:
        article = _fetch_article(url)
        if article:
            articles.append(article)

    logger.info("EconDaily: %d articles crawled", len(articles))
    return articles


# ── Public crawler class ──────────────────────────────────────────────────────

class EconomicDailyCrawler(BaseCrawler):
    """
    Crawls 經濟日報 (money.udn.com) for Taiwanese financial news.

    Parameters
    ----------
    max_articles :
        Cap on articles fetched.  None = all found on the list page.
    """

    source_name = "經濟日報"
    language = "zh"

    def __init__(self, max_articles: int | None = None) -> None:
        self._max = max_articles

    def crawl(self) -> list[Article]:
        return _crawl(max_articles=self._max)


# ── CLI smoke-test ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    print("FinGraph — 經濟日報 crawler smoke-test")
    print("Fetching last 3 articles...\n")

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
