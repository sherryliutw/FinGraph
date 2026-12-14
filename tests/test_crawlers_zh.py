"""
Tests for Chinese news crawlers (crawlers/anue.py, moneydj.py,
commercial_times.py, economic_daily.py, yahoo_tw.py).

All network calls are mocked so tests run fully offline.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from models.article import Article


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_article(**kwargs) -> Article:
    defaults = dict(
        title="測試標題",
        source="測試來源",
        url="https://example.com/article/1",
        published_at=datetime(2026, 3, 25, 8, 0, tzinfo=timezone.utc),
        body_text="這是一篇測試文章，包含足夠長度的中文內容用於單元測試。",
        language="zh",
    )
    defaults.update(kwargs)
    return Article(**defaults)


# ── Anue crawler ──────────────────────────────────────────────────────────────

class TestAnueCrawler:

    def _api_payload(self, items: list[dict]) -> dict:
        return {"items": {"data": items}}

    def _item(self, news_id=12345, title="鴻海Q1法說會", summary="鴻海精密工業Q1展望...",
              content="<p>鴻海精密工業Q1展望正面。</p>", publish_at=1711341600):
        return {
            "newsId": news_id,
            "title": title,
            "summary": summary,
            "content": content,
            "publishAt": publish_at,
        }

    @patch("crawlers.anue._HTTP_CLIENT")
    def test_returns_articles(self, mock_client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = self._api_payload([self._item()])
        mock_resp.raise_for_status = MagicMock()
        mock_client.get.return_value = mock_resp

        from crawlers.anue import _fetch_articles
        articles = _fetch_articles(max_articles=1)

        assert len(articles) == 1
        assert articles[0].language == "zh"
        assert articles[0].source == "Anue 鉅亨網"
        assert "12345" in articles[0].url

    @patch("crawlers.anue._HTTP_CLIENT")
    def test_html_decoded_content(self, mock_client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = self._api_payload([
            self._item(content="&lt;p&gt;台積電營收創新高&lt;/p&gt;")
        ])
        mock_resp.raise_for_status = MagicMock()
        mock_client.get.return_value = mock_resp

        from crawlers.anue import _fetch_articles
        articles = _fetch_articles(max_articles=1)

        assert "台積電營收創新高" in articles[0].body_text

    @patch("crawlers.anue._HTTP_CLIENT")
    def test_unix_timestamp_parsed(self, mock_client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = self._api_payload([
            self._item(publish_at=1711341600)  # 2024-03-25 02:00 UTC
        ])
        mock_resp.raise_for_status = MagicMock()
        mock_client.get.return_value = mock_resp

        from crawlers.anue import _fetch_articles
        articles = _fetch_articles(max_articles=1)

        assert articles[0].published_at.year == 2024
        assert articles[0].published_at.tzinfo is not None

    @patch("crawlers.anue._HTTP_CLIENT")
    def test_skips_missing_title(self, mock_client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = self._api_payload([
            {"newsId": 1, "title": "", "summary": "some text", "publishAt": 0}
        ])
        mock_resp.raise_for_status = MagicMock()
        mock_client.get.return_value = mock_resp

        from crawlers.anue import _fetch_articles
        articles = _fetch_articles()
        assert len(articles) == 0

    @patch("crawlers.anue._HTTP_CLIENT")
    def test_api_failure_returns_empty(self, mock_client):
        mock_client.get.side_effect = ConnectionError("network error")

        from crawlers.anue import _fetch_articles
        articles = _fetch_articles()
        assert articles == []

    @patch("crawlers.anue._HTTP_CLIENT")
    def test_max_articles_limit(self, mock_client):
        items = [self._item(news_id=i) for i in range(1, 11)]
        mock_resp = MagicMock()
        mock_resp.json.return_value = self._api_payload(items)
        mock_resp.raise_for_status = MagicMock()
        mock_client.get.return_value = mock_resp

        from crawlers.anue import _fetch_articles
        articles = _fetch_articles(max_articles=3)
        assert len(articles) == 3

    @patch("crawlers.anue._HTTP_CLIENT")
    def test_crawler_class(self, mock_client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = self._api_payload([self._item()])
        mock_resp.raise_for_status = MagicMock()
        mock_client.get.return_value = mock_resp

        from crawlers.anue import AnueCrawler
        crawler = AnueCrawler(max_articles=1)
        articles = crawler.crawl()

        assert len(articles) == 1
        assert crawler.language == "zh"
        assert crawler.source_name == "Anue 鉅亨網"

    @patch("crawlers.anue._HTTP_CLIENT")
    def test_content_hash_is_set(self, mock_client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = self._api_payload([self._item()])
        mock_resp.raise_for_status = MagicMock()
        mock_client.get.return_value = mock_resp

        from crawlers.anue import _fetch_articles
        articles = _fetch_articles(max_articles=1)
        assert len(articles[0].content_hash) == 64  # SHA-256 hex


# ── Yahoo TW crawler ──────────────────────────────────────────────────────────

class TestYahooTWCrawler:

    def _make_entry(self, title="台積電外資買超", link="https://tw.stock.yahoo.com/news/1",
                    summary="台積電今日獲外資大幅買超，股價強勢上漲。"):
        entry = MagicMock()
        entry.get = lambda key, default="": {
            "link": link,
            "title": title,
            "summary": summary,
            "content": [],
        }.get(key, default)
        entry.published_parsed = None
        entry.updated_parsed = None
        return entry

    @patch("crawlers.yahoo_tw.feedparser.parse")
    def test_returns_articles(self, mock_parse):
        mock_feed = MagicMock()
        mock_feed.entries = [self._make_entry()]
        mock_feed.status = 200
        mock_parse.return_value = mock_feed

        from crawlers.yahoo_tw import _crawl
        articles = _crawl(max_articles=1, fetch_bodies=False)

        assert len(articles) == 1
        assert articles[0].language == "zh"
        assert articles[0].source == "Yahoo 財經 TW"

    @patch("crawlers.yahoo_tw.feedparser.parse")
    def test_uses_rss_summary_as_body(self, mock_parse):
        mock_feed = MagicMock()
        mock_feed.entries = [self._make_entry(summary="台積電今日獲外資大幅買超，股價強勢上漲。")]
        mock_feed.status = 200
        mock_parse.return_value = mock_feed

        from crawlers.yahoo_tw import _crawl
        articles = _crawl(max_articles=1, fetch_bodies=False)

        assert "台積電" in articles[0].body_text

    @patch("crawlers.yahoo_tw.feedparser.parse")
    def test_empty_feed_returns_empty(self, mock_parse):
        mock_feed = MagicMock()
        mock_feed.entries = []
        mock_feed.status = 200
        mock_parse.return_value = mock_feed

        from crawlers.yahoo_tw import _crawl
        articles = _crawl()
        assert articles == []

    @patch("crawlers.yahoo_tw.feedparser.parse")
    def test_skips_entry_missing_url(self, mock_parse):
        entry = self._make_entry(link="")
        mock_feed = MagicMock()
        mock_feed.entries = [entry]
        mock_feed.status = 200
        mock_parse.return_value = mock_feed

        from crawlers.yahoo_tw import _crawl
        articles = _crawl(fetch_bodies=False)
        assert articles == []

    @patch("crawlers.yahoo_tw.feedparser.parse")
    def test_max_articles_limit(self, mock_parse):
        mock_feed = MagicMock()
        mock_feed.entries = [
            self._make_entry(link=f"https://example.com/{i}") for i in range(10)
        ]
        mock_feed.status = 200
        mock_parse.return_value = mock_feed

        from crawlers.yahoo_tw import _crawl
        articles = _crawl(max_articles=3, fetch_bodies=False)
        assert len(articles) == 3

    @patch("crawlers.yahoo_tw.feedparser.parse")
    def test_crawler_class(self, mock_parse):
        mock_feed = MagicMock()
        mock_feed.entries = [self._make_entry()]
        mock_feed.status = 200
        mock_parse.return_value = mock_feed

        from crawlers.yahoo_tw import YahooTWCrawler
        crawler = YahooTWCrawler(max_articles=1, fetch_bodies=False)
        articles = crawler.crawl()

        assert len(articles) == 1
        assert crawler.language == "zh"


# ── CommercialTimes crawler ───────────────────────────────────────────────────

class TestCommercialTimesCrawler:

    def _list_html(self, links: list[str]) -> str:
        items = "".join(
            f'<a href="{link}">新聞標題</a>' for link in links
        )
        return f"<html><body>{items}</body></html>"

    def _article_html(self, title="台股大漲三百點", body="台股今日受外資買超帶動，加權指數大漲三百點，電子股全面上揚。"):
        return f"""
        <html><body>
          <h1 class="article-title">{title}</h1>
          <time datetime="2026-03-25T08:00:00+08:00">2026/03/25 08:00</time>
          <div class="article-body">{body}</div>
        </body></html>
        """

    @patch("crawlers.commercial_times._HTTP_CLIENT")
    def test_returns_articles(self, mock_client):
        list_resp = MagicMock()
        list_resp.text = self._list_html([
            "//www.chinatimes.com/realtimenews/20260325000001-260410"
        ])
        list_resp.raise_for_status = MagicMock()

        article_resp = MagicMock()
        article_resp.text = self._article_html()
        article_resp.raise_for_status = MagicMock()

        mock_client.get.side_effect = [list_resp, article_resp]

        from crawlers.commercial_times import _crawl
        articles = _crawl(max_articles=1)

        assert len(articles) == 1
        assert articles[0].language == "zh"
        assert articles[0].source == "工商時報"

    @patch("crawlers.commercial_times._HTTP_CLIENT")
    def test_protocol_relative_url_resolved(self, mock_client):
        """Links starting with // must have https: prepended."""
        list_resp = MagicMock()
        list_resp.text = self._list_html([
            "//www.chinatimes.com/realtimenews/20260325000001-260410"
        ])
        list_resp.raise_for_status = MagicMock()

        article_resp = MagicMock()
        article_resp.text = self._article_html()
        article_resp.raise_for_status = MagicMock()

        mock_client.get.side_effect = [list_resp, article_resp]

        from crawlers.commercial_times import _crawl
        articles = _crawl(max_articles=1)

        assert articles[0].url.startswith("https://")

    @patch("crawlers.commercial_times._HTTP_CLIENT")
    def test_list_page_failure_returns_empty(self, mock_client):
        mock_client.get.side_effect = ConnectionError("network error")

        from crawlers.commercial_times import _crawl
        articles = _crawl()
        assert articles == []

    @patch("crawlers.commercial_times._HTTP_CLIENT")
    def test_body_extracted_from_article_body_div(self, mock_client):
        list_resp = MagicMock()
        list_resp.text = self._list_html([
            "//www.chinatimes.com/realtimenews/20260325000001-260410"
        ])
        list_resp.raise_for_status = MagicMock()

        article_resp = MagicMock()
        article_resp.text = self._article_html(
            body="台股今日受外資買超帶動，加權指數大漲三百點，電子股全面上揚。"
        )
        article_resp.raise_for_status = MagicMock()

        mock_client.get.side_effect = [list_resp, article_resp]

        from crawlers.commercial_times import _crawl
        articles = _crawl(max_articles=1)
        assert "台股" in articles[0].body_text

    @patch("crawlers.commercial_times._HTTP_CLIENT")
    def test_crawler_class(self, mock_client):
        list_resp = MagicMock()
        list_resp.text = self._list_html([
            "//www.chinatimes.com/realtimenews/20260325000001-260410"
        ])
        list_resp.raise_for_status = MagicMock()

        article_resp = MagicMock()
        article_resp.text = self._article_html()
        article_resp.raise_for_status = MagicMock()

        mock_client.get.side_effect = [list_resp, article_resp]

        from crawlers.commercial_times import CommercialTimesCrawler
        crawler = CommercialTimesCrawler(max_articles=1)
        articles = crawler.crawl()

        assert len(articles) == 1
        assert crawler.language == "zh"


# ── EconomicDaily crawler ─────────────────────────────────────────────────────

class TestEconomicDailyCrawler:

    def _list_html(self, links: list[str]) -> str:
        items = "".join(
            f'<a href="{link}">新聞標題</a>' for link in links
        )
        return f"<html><body>{items}</body></html>"

    def _article_html(self, title="聯發科展望樂觀", body_paras: list[str] | None = None):
        if body_paras is None:
            body_paras = ["聯發科技表示今年展望樂觀，手機晶片需求持續回升。"]
        paras = "".join(f"<p>{p}</p>" for p in body_paras)
        return f"""
        <html><body>
          <h1>{title}</h1>
          <time datetime="2026-03-25T08:00:00+08:00"></time>
          <article>{paras}</article>
        </body></html>
        """

    @patch("crawlers.economic_daily._HTTP_CLIENT")
    def test_returns_articles(self, mock_client):
        list_resp = MagicMock()
        list_resp.text = self._list_html(["https://money.udn.com/money/story/5612/8194321"])
        list_resp.raise_for_status = MagicMock()

        article_resp = MagicMock()
        article_resp.text = self._article_html()
        article_resp.raise_for_status = MagicMock()

        mock_client.get.side_effect = [list_resp, article_resp]

        from crawlers.economic_daily import _crawl
        articles = _crawl(max_articles=1)

        assert len(articles) == 1
        assert articles[0].language == "zh"
        assert articles[0].source == "經濟日報"

    @patch("crawlers.economic_daily._HTTP_CLIENT")
    def test_body_from_article_paragraphs(self, mock_client):
        list_resp = MagicMock()
        list_resp.text = self._list_html(["https://money.udn.com/money/story/5612/8194321"])
        list_resp.raise_for_status = MagicMock()

        article_resp = MagicMock()
        article_resp.text = self._article_html(
            body_paras=["聯發科技表示今年展望樂觀。", "手機晶片需求持續回升，帶動業績成長。"]
        )
        article_resp.raise_for_status = MagicMock()

        mock_client.get.side_effect = [list_resp, article_resp]

        from crawlers.economic_daily import _crawl
        articles = _crawl(max_articles=1)
        assert "聯發科" in articles[0].body_text

    @patch("crawlers.economic_daily._HTTP_CLIENT")
    def test_list_page_failure_returns_empty(self, mock_client):
        mock_client.get.side_effect = ConnectionError("network error")

        from crawlers.economic_daily import _crawl
        articles = _crawl()
        assert articles == []

    @patch("crawlers.economic_daily._HTTP_CLIENT")
    def test_max_articles_limit(self, mock_client):
        story_links = [f"https://money.udn.com/money/story/5612/{i}" for i in range(5)]
        list_resp = MagicMock()
        list_resp.text = self._list_html(story_links)
        list_resp.raise_for_status = MagicMock()

        article_resp = MagicMock()
        article_resp.text = self._article_html()
        article_resp.raise_for_status = MagicMock()

        mock_client.get.side_effect = [list_resp] + [article_resp] * 2

        from crawlers.economic_daily import _crawl
        articles = _crawl(max_articles=2)
        assert len(articles) == 2

    @patch("crawlers.economic_daily._HTTP_CLIENT")
    def test_crawler_class(self, mock_client):
        list_resp = MagicMock()
        list_resp.text = self._list_html(["https://money.udn.com/money/story/5612/8194321"])
        list_resp.raise_for_status = MagicMock()

        article_resp = MagicMock()
        article_resp.text = self._article_html()
        article_resp.raise_for_status = MagicMock()

        mock_client.get.side_effect = [list_resp, article_resp]

        from crawlers.economic_daily import EconomicDailyCrawler
        crawler = EconomicDailyCrawler(max_articles=1)
        articles = crawler.crawl()

        assert len(articles) == 1
        assert crawler.language == "zh"


# ── MoneyDJ crawler ───────────────────────────────────────────────────────────

class TestMoneyDJCrawler:

    def _list_html(self, guids: list[str]) -> str:
        links = "".join(
            f'<a href="/KMDJ/News/NewsViewer.aspx?a={g}&skey={g}">標題</a>'
            for g in guids
        )
        return f"<html><body>{links}</body></html>"

    def _article_html(self, title="台積電法說樂觀"):
        body = "台積電今日舉行法說會，對今年展望樂觀，預期全年營收成長兩成。半導體需求依然強勁。"
        return f"""
        <html><body>
          <span id="MainContent_Contents_lbTitle">{title}</span>
          <span id="MainContent_Contents_lbDate">2026/03/25 16:36</span>
          <div id="MainContent_Contents_rdiv">{body}</div>
        </body></html>
        """

    @patch("crawlers.moneydj._HTTP_CLIENT")
    def test_returns_articles(self, mock_client):
        list_resp = MagicMock()
        list_resp.text = self._list_html(["abc-123"])
        list_resp.raise_for_status = MagicMock()

        article_resp = MagicMock()
        article_resp.text = self._article_html()
        article_resp.raise_for_status = MagicMock()

        mock_client.get.side_effect = [list_resp, article_resp]

        from crawlers.moneydj import _crawl
        articles = _crawl(max_articles=1)

        assert len(articles) == 1
        assert articles[0].language == "zh"
        assert articles[0].source == "MoneyDJ 理財網"

    @patch("crawlers.moneydj._HTTP_CLIENT")
    def test_date_parsed_as_tw_time(self, mock_client):
        list_resp = MagicMock()
        list_resp.text = self._list_html(["abc-123"])
        list_resp.raise_for_status = MagicMock()

        article_resp = MagicMock()
        article_resp.text = self._article_html()
        article_resp.raise_for_status = MagicMock()

        mock_client.get.side_effect = [list_resp, article_resp]

        from crawlers.moneydj import _crawl
        articles = _crawl(max_articles=1)

        # 2026/03/25 16:36 TWN = 2026/03/25 08:36 UTC
        assert articles[0].published_at.hour == 8
        assert articles[0].published_at.tzinfo is not None

    @patch("crawlers.moneydj._HTTP_CLIENT")
    def test_list_page_failure_returns_empty(self, mock_client):
        mock_client.get.side_effect = ConnectionError("network error")

        from crawlers.moneydj import _crawl
        articles = _crawl()
        assert articles == []

    @patch("crawlers.moneydj._HTTP_CLIENT")
    def test_crawler_class(self, mock_client):
        list_resp = MagicMock()
        list_resp.text = self._list_html(["abc-123"])
        list_resp.raise_for_status = MagicMock()

        article_resp = MagicMock()
        article_resp.text = self._article_html()
        article_resp.raise_for_status = MagicMock()

        mock_client.get.side_effect = [list_resp, article_resp]

        from crawlers.moneydj import MoneyDJCrawler
        crawler = MoneyDJCrawler(max_articles=1)
        articles = crawler.crawl()

        assert len(articles) == 1
        assert crawler.language == "zh"


# ── Cross-crawler: Article model compliance ───────────────────────────────────

class TestArticleLanguageCompliance:
    """All zh crawlers must produce language='zh' articles."""

    @patch("crawlers.anue._HTTP_CLIENT")
    def test_anue_language_zh(self, mock_client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "items": {"data": [{
                "newsId": 1, "title": "測試", "summary": "測試內容",
                "content": "", "publishAt": 1711341600,
            }]}
        }
        mock_resp.raise_for_status = MagicMock()
        mock_client.get.return_value = mock_resp

        from crawlers.anue import _fetch_articles
        articles = _fetch_articles(max_articles=1)
        assert articles[0].language == "zh"

    @patch("crawlers.yahoo_tw.feedparser.parse")
    def test_yahoo_tw_language_zh(self, mock_parse):
        entry = MagicMock()
        entry.get = lambda k, d="": {
            "link": "https://tw.yahoo.com/1",
            "title": "台股消息",
            "summary": "台股今日強勢上漲，加權指數創新高。",
            "content": [],
        }.get(k, d)
        entry.published_parsed = None
        entry.updated_parsed = None

        mock_feed = MagicMock()
        mock_feed.entries = [entry]
        mock_feed.status = 200
        mock_parse.return_value = mock_feed

        from crawlers.yahoo_tw import _crawl
        articles = _crawl(max_articles=1, fetch_bodies=False)
        assert articles[0].language == "zh"
