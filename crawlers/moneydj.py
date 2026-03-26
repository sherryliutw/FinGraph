"""
MoneyDJ (理財網) Crawler  (crawlers/moneydj.py)
================================================
Scrapes Taiwanese stock news from MoneyDJ (moneydj.com).
No RSS feed is available; the crawler fetches the news list page and then
visits each article page to extract the full body text.

List page
---------
    GET https://www.moneydj.com/KMDJ/News/NewsViewer.aspx?a=1

    Links matching ``/KMDJ/News/NewsViewer.aspx?a=`` contain a GUID-style
    query parameter (``skey``) that uniquely identifies each article.

Article page
------------
    Title:    #MainContent_Contents_lbTitle
    Date:     #MainContent_Contents_lbDate   → "2026/03/25 16:36" (TWN local)
    Body:     inline CJK text in ``div#MainContent_Contents_rdiv`` — the div
              itself is empty at parse time (JS-rendered), but the source HTML
              contains the full text in inline script/data blocks.
              Fallback: collect all ``<p>`` tags inside the article div.

Rate limiting
-------------
    1.5 s between article page requests.

CLI test
--------
    python -m crawlers.moneydj
Prints the last 3 articles.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from crawlers.base import Article, BaseCrawler, _clean_text, extract_body_text
from crawlers.base import _HTTP_CLIENT  # noqa: E402

logger = logging.getLogger(__name__)

_LIST_URL = "https://www.moneydj.com/KMDJ/News/NewsViewer.aspx?a=1"
_BASE_URL = "https://www.moneydj.com"
_RATE_LIMIT_SECS = 1.5

# Selectors tried in order for article body
_BODY_SELECTORS = [
    "#MainContent_Contents_rdiv",
    ".news-content",
    "article",
    "main",
]


def _parse_date(date_str: str) -> datetime:
    """Parse MoneyDJ date string 'YYYY/MM/DD HH:MM' (local TW time, UTC+8)."""
    date_str = date_str.strip()
    try:
        # MoneyDJ uses Taiwan Standard Time (UTC+8); convert to UTC
        from datetime import timedelta
        dt_local = datetime.strptime(date_str, "%Y/%m/%d %H:%M")
        return dt_local.replace(tzinfo=timezone(timedelta(hours=8))).astimezone(timezone.utc)
    except Exception:
        return datetime.now(tz=timezone.utc)


def _fetch_article_links() -> list[str]:
    """Fetch the news list page and return unique article URLs."""
    try:
        time.sleep(_RATE_LIMIT_SECS)
        resp = _HTTP_CLIENT.get(_LIST_URL)
        resp.raise_for_status()
    except Exception as exc:
        logger.error("MoneyDJ list page fetch failed: %s", exc)
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    seen: set[str] = set()
    links: list[str] = []

    for a_tag in soup.find_all("a", href=True):
        href = a_tag["href"]
        # Article links look like: /KMDJ/News/NewsViewer.aspx?a=<GUID>
        if "/KMDJ/News/NewsViewer.aspx?a=" in href and "skey=" not in href:
            # Skip — these are category/section links
            continue
        if "/KMDJ/News/NewsViewer.aspx?a=" in href and href not in seen:
            seen.add(href)
            full_url = _BASE_URL + href if href.startswith("/") else href
            links.append(full_url)

    logger.info("MoneyDJ: found %d article links", len(links))
    return links


def _fetch_article(url: str) -> Article | None:
    """Fetch a single MoneyDJ article page and return an Article."""
    try:
        time.sleep(_RATE_LIMIT_SECS)
        resp = _HTTP_CLIENT.get(url)
        resp.raise_for_status()
    except Exception as exc:
        logger.debug("MoneyDJ article fetch failed %s: %s", url, exc)
        return None

    soup = BeautifulSoup(resp.text, "html.parser")

    # Title
    title_el = soup.select_one("#MainContent_Contents_lbTitle")
    title = _clean_text(title_el.get_text(" ", strip=True)) if title_el else ""
    if not title:
        logger.debug("MoneyDJ: no title found at %s", url)
        return None

    # Date
    date_el = soup.select_one("#MainContent_Contents_lbDate")
    date_str = date_el.get_text(strip=True) if date_el else ""
    published_at = _parse_date(date_str) if date_str else datetime.now(tz=timezone.utc)

    # Body: try selectors first, then fall back to extracting CJK text blocks
    body_text = ""
    for selector in _BODY_SELECTORS:
        el = soup.select_one(selector)
        if el:
            candidate = _clean_text(el.get_text(" ", strip=True))
            if len(candidate) >= 80:
                body_text = candidate
                break

    # Secondary fallback: collect <p> tags with CJK content from the page
    if not body_text:
        paragraphs = []
        for p in soup.find_all("p"):
            text = _clean_text(p.get_text(" ", strip=True))
            if len(text) >= 20 and re.search(r"[\u4e00-\u9fff]", text):
                paragraphs.append(text)
        body_text = " ".join(paragraphs)

    if not body_text:
        body_text = title

    try:
        return Article(
            title=title,
            source="MoneyDJ 理財網",
            url=url,
            published_at=published_at,
            body_text=body_text,
            language="zh",
        )
    except Exception as exc:
        logger.warning("MoneyDJ: failed to build Article for %s: %s", url, exc)
        return None


def _crawl(max_articles: int | None = None) -> list[Article]:
    """Fetch article list then scrape each article page."""
    links = _fetch_article_links()
    if max_articles is not None:
        links = links[:max_articles]

    articles: list[Article] = []
    for url in links:
        article = _fetch_article(url)
        if article:
            articles.append(article)

    logger.info("MoneyDJ: %d articles crawled", len(articles))
    return articles


# ── Public crawler class ──────────────────────────────────────────────────────

class MoneyDJCrawler(BaseCrawler):
    """
    Crawls MoneyDJ (理財網) for Taiwanese financial news.

    Parameters
    ----------
    max_articles :
        Cap on articles fetched.  None = all found on the list page.
    """

    source_name = "MoneyDJ 理財網"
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
    print("FinGraph — MoneyDJ (理財網) crawler smoke-test")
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
