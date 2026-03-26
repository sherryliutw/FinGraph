"""
Commercial Times (工商時報) Crawler  (crawlers/commercial_times.py)
===================================================================
Scrapes financial news from 工商時報 (chinatimes.com/money).

Source page
-----------
    https://www.chinatimes.com/money/?chdtv

Article links on the homepage use protocol-relative URLs:
    //www.chinatimes.com/realtimenews/YYYYMMDDNNNNNN-NNNNNN
    (must prefix "https:" before following)

Article structure
-----------------
    Title:    h1.article-title  (or first <h1>)
    Date:     <time> element with datetime attribute (ISO 8601)
              or text content formatted as "YYYY/MM/DD HH:MM"
    Body:     div.article-body  → joined paragraph text

Rate limiting
-------------
    1.5 s between requests.

CLI test
--------
    python -m crawlers.commercial_times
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

_LIST_URL = "https://www.chinatimes.com/money/?chdtv"
_BASE_SCHEME = "https:"
_RATE_LIMIT_SECS = 1.5

# Pattern for real-time news article URLs
_ARTICLE_PATH_RE = re.compile(r"/realtimenews/\d{14,}-\d+")


def _parse_date(soup: BeautifulSoup) -> datetime:
    """Extract published date from article page."""
    # Try <time datetime="..."> attribute (ISO 8601)
    time_el = soup.find("time")
    if time_el:
        dt_attr = time_el.get("datetime", "")
        if dt_attr:
            try:
                return datetime.fromisoformat(dt_attr.replace("Z", "+00:00"))
            except Exception:
                pass
        # Fall back to text content: "YYYY/MM/DD HH:MM"
        text = time_el.get_text(strip=True)
        try:
            dt_local = datetime.strptime(text, "%Y/%m/%d %H:%M")
            return dt_local.replace(tzinfo=timezone(timedelta(hours=8))).astimezone(timezone.utc)
        except Exception:
            pass

    return datetime.now(tz=timezone.utc)


def _fetch_article_links() -> list[str]:
    """Scrape the money section homepage and return unique article URLs."""
    try:
        time.sleep(_RATE_LIMIT_SECS)
        resp = _HTTP_CLIENT.get(_LIST_URL)
        resp.raise_for_status()
    except Exception as exc:
        logger.error("CommTimes list page fetch failed: %s", exc)
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    seen: set[str] = set()
    links: list[str] = []

    for a_tag in soup.find_all("a", href=True):
        href = a_tag["href"]
        # Handle protocol-relative URLs
        if href.startswith("//"):
            href = _BASE_SCHEME + href
        if _ARTICLE_PATH_RE.search(href) and href not in seen:
            seen.add(href)
            links.append(href)

    logger.info("CommTimes: found %d article links", len(links))
    return links


def _fetch_article(url: str) -> Article | None:
    """Fetch a single 工商時報 article page and return an Article."""
    try:
        time.sleep(_RATE_LIMIT_SECS)
        resp = _HTTP_CLIENT.get(url)
        resp.raise_for_status()
    except Exception as exc:
        logger.debug("CommTimes article fetch failed %s: %s", url, exc)
        return None

    soup = BeautifulSoup(resp.text, "html.parser")

    # Title: prefer dedicated class, fall back to first <h1>
    title_el = soup.select_one("h1.article-title") or soup.find("h1")
    title = _clean_text(title_el.get_text(" ", strip=True)) if title_el else ""
    if not title:
        logger.debug("CommTimes: no title at %s", url)
        return None

    published_at = _parse_date(soup)

    # Body
    body_el = soup.select_one("div.article-body")
    if body_el:
        body_text = _clean_text(body_el.get_text(" ", strip=True))
    else:
        # Fallback: collect <p> tags with Chinese text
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
            source="工商時報",
            url=url,
            published_at=published_at,
            body_text=body_text,
            language="zh",
        )
    except Exception as exc:
        logger.warning("CommTimes: failed to build Article for %s: %s", url, exc)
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

    logger.info("CommTimes: %d articles crawled", len(articles))
    return articles


# ── Public crawler class ──────────────────────────────────────────────────────

class CommercialTimesCrawler(BaseCrawler):
    """
    Crawls 工商時報 (chinatimes.com/money) for Taiwanese financial news.

    Parameters
    ----------
    max_articles :
        Cap on articles fetched.  None = all found on the list page.
    """

    source_name = "工商時報"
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
    print("FinGraph — 工商時報 crawler smoke-test")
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
