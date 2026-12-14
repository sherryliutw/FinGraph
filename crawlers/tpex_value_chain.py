"""
TPEx Value-Chain Crawler  (crawlers/tpex_value_chain.py)
========================================================
Fetches the supply-chain taxonomy from the Taipei Exchange (櫃買中心)
"產業價值鏈資訊平台" (Industry Value Chain Information Platform).

Unlike the news crawlers, this is *not* an Article source — it returns the
structural backbone of an industry: which companies sit at the upstream /
midstream / downstream (上游 / 中游 / 下游) position of a given industry, broken
down by sub-category (e.g. IC設計, 晶圓製造, 封測). This is the "library" that
teaches the graph the supply-chain shape before any news is mapped onto it.

Page structure
--------------
    GET https://ic.tpex.org.tw/introduce.php?ic=<INDUSTRY_CODE>

The page embeds two things we parse:

  1. A supply-chain diagram. Each layer (上游/中游/下游) is a
     ``<div class="chain">`` whose ``.chain-title-panel`` holds the layer name
     and whose ``ic_link_<SUBCODE>`` nodes name the sub-categories in it.

  2. Hidden ``<div id="companyList_<SUBCODE>" title="<sub-category>">`` blocks,
     one per sub-category, each a table grouped by listing type
     (本國上市公司 / 本國上櫃公司 / 興櫃 / 知名外國企業 …) listing companies.
     TW-listed companies link to ``company_basic.php?stk_code=<CODE>``;
     well-known foreign companies link to their corporate website instead.

Note: the platform serves each ``companyList`` block twice (responsive
desktop + mobile markup), so we de-duplicate by sub-category code.

Industry index
--------------
    fetch_industry_index() -> {ic_code: industry_name}
scrapes the platform home page so callers can iterate every industry
(半導體, 面板, PCB, 被動元件 …), not just semiconductors.

CLI test
--------
    python -m crawlers.tpex_value_chain          # semiconductor (D000)
    python -m crawlers.tpex_value_chain C200      # another industry by ic code
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field

from bs4 import BeautifulSoup

from crawlers.base import _HTTP_CLIENT

logger = logging.getLogger(__name__)

_BASE_URL = "https://ic.tpex.org.tw/introduce.php"
_HOME_URL = "https://ic.tpex.org.tw/"

# Default industry: semiconductors. Other codes come from fetch_industry_index().
DEFAULT_IC = "D000"

_GROUP_COUNT_RE = re.compile(r"^(.*?)\((\d+)家\)$")
_STK_CODE_RE = re.compile(r"stk_code=([0-9A-Za-z]+)")
_LAYER_ORDER = ["上游", "中游", "下游"]


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class ChainCompany:
    """One company at a supply-chain position."""

    name: str
    stk_code: str | None        # TWSE/TPEx 4-digit code, or None for foreign cos.
    listing: str                # e.g. 本國上市公司 / 知名外國企業
    external_url: str | None = None   # set when the company links off-site


@dataclass
class ChainSegment:
    """A sub-category within a layer (e.g. 中游 / 晶圓製造)."""

    sub_code: str               # e.g. D300
    sub_category: str           # e.g. IC/晶圓製造
    layer: str                  # 上游 / 中游 / 下游
    companies: list[ChainCompany] = field(default_factory=list)


@dataclass
class IndustryChain:
    """The full value chain for one industry."""

    industry: str               # e.g. 半導體產業
    industry_code: str          # e.g. D000
    source_url: str
    segments: list[ChainSegment] = field(default_factory=list)

    @property
    def companies(self) -> list[ChainCompany]:
        """Flattened company list across all segments (may contain duplicates)."""
        return [c for seg in self.segments for c in seg.companies]


# ── Fetching ──────────────────────────────────────────────────────────────────

def _fetch_html(url: str, params: dict | None = None, retries: int = 3) -> str | None:
    """Fetch a page, retrying on transient failures (the platform 520s under load)."""
    for attempt in range(1, retries + 1):
        try:
            resp = _HTTP_CLIENT.get(url, params=params)
            resp.raise_for_status()
            resp.encoding = "utf-8"
            return resp.text
        except Exception as exc:
            logger.warning(
                "TPEx fetch attempt %d/%d failed for %s %s: %s",
                attempt, retries, url, params, exc,
            )
            if attempt < retries:
                time.sleep(2 * attempt)
    logger.error("TPEx fetch giving up for %s %s after %d attempts", url, params, retries)
    return None


# ── Parsing ───────────────────────────────────────────────────────────────────

def _parse_layer_map(soup: BeautifulSoup) -> dict[str, str]:
    """Map each sub-category code -> its layer (上游/中游/下游) from the diagram."""
    layer_of: dict[str, str] = {}
    for chain in soup.select("div.chain"):
        title_el = chain.select_one(".chain-title-panel")
        if not title_el:
            continue
        layer = title_el.get_text(strip=True)
        for node in chain.select('[id^="ic_link_"]'):
            sub_code = node["id"].replace("ic_link_", "")
            layer_of[sub_code] = layer
    return layer_of


def _parse_industry_name(soup: BeautifulSoup, ic: str) -> str:
    """Derive the industry name from the page <title> (… > 半導體產業鏈簡介)."""
    title = soup.title.get_text(strip=True) if soup.title else ""
    tail = title.split(">")[-1].strip()           # "半導體產業鏈簡介"
    name = tail.removesuffix("鏈簡介").strip()
    return name or ic


def _parse_company_lists(soup: BeautifulSoup, layer_of: dict[str, str]) -> list[ChainSegment]:
    """Parse every companyList block into ChainSegments (de-duplicated)."""
    segments: list[ChainSegment] = []
    seen: set[str] = set()

    for div in soup.select('div[id^="companyList_"]'):
        sub_code = div["id"].replace("companyList_", "")
        if sub_code in seen:                       # page duplicates each block (RWD)
            continue
        seen.add(sub_code)

        table = div.select_one("table")
        if not table:
            continue

        segment = ChainSegment(
            sub_code=sub_code,
            sub_category=div.get("title", "").strip(),
            layer=layer_of.get(sub_code, "未分類"),
        )

        current_listing = ""
        for td in table.select("td.company"):
            bold = td.find("b")
            if bold:                               # group header, e.g. 本國上市公司(6家)
                raw = bold.get_text(strip=True)
                m = _GROUP_COUNT_RE.match(raw)
                current_listing = m.group(1) if m else raw
                continue

            link = td.find("a", href=True)
            if not link:
                continue
            href = link["href"]
            name = (link.get("title") or link.get_text(strip=True)).strip()
            if not name:
                continue
            code_m = _STK_CODE_RE.search(href)
            segment.companies.append(
                ChainCompany(
                    name=name,
                    stk_code=code_m.group(1) if code_m else None,
                    listing=current_listing,
                    external_url=None if code_m else href,
                )
            )

        segments.append(segment)

    # Order segments by layer (上游→中游→下游) then by first appearance.
    order = {ly: i for i, ly in enumerate(_LAYER_ORDER)}
    segments.sort(key=lambda s: order.get(s.layer, len(order)))
    return segments


def parse_value_chain(html: str, ic: str, source_url: str) -> IndustryChain:
    """Parse a fetched introduce.php page into an IndustryChain."""
    soup = BeautifulSoup(html, "html.parser")
    layer_of = _parse_layer_map(soup)
    segments = _parse_company_lists(soup, layer_of)
    return IndustryChain(
        industry=_parse_industry_name(soup, ic),
        industry_code=ic,
        source_url=source_url,
        segments=segments,
    )


# ── Public API ────────────────────────────────────────────────────────────────

def fetch_value_chain(ic: str = DEFAULT_IC) -> IndustryChain | None:
    """Fetch and parse the value chain for one industry code (e.g. 'D000')."""
    params = {"ic": ic}
    html = _fetch_html(_BASE_URL, params=params)
    if html is None:
        return None
    source_url = f"{_BASE_URL}?ic={ic}"
    chain = parse_value_chain(html, ic, source_url)
    logger.info(
        "TPEx %s (%s): %d segments, %d company entries",
        ic, chain.industry, len(chain.segments), len(chain.companies),
    )
    return chain


def fetch_industry_index() -> dict[str, str]:
    """Scrape the platform home page for {ic_code: industry_name}."""
    html = _fetch_html(_HOME_URL)
    if html is None:
        return {}
    soup = BeautifulSoup(html, "html.parser")
    index: dict[str, str] = {}
    for a in soup.find_all("a", href=True):
        m = re.search(r"[?&]ic=([A-Z0-9]{4})", a["href"])
        if not m:
            continue
        name = (a.get("title") or a.get_text(strip=True)).strip()
        if name:
            index.setdefault(m.group(1), name)
    return index


# ── CLI smoke-test ────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    ic = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_IC

    print(f"FinGraph — TPEx value-chain crawler smoke-test (ic={ic})\n")
    chain = fetch_value_chain(ic)
    if chain is None:
        print("[fetch failed]")
        sys.exit(1)

    print(f"產業: {chain.industry} ({chain.industry_code})")
    print("=" * 60)
    for seg in chain.segments:
        print(f"■ {seg.layer:<4} {seg.sub_category} [{seg.sub_code}] — {len(seg.companies)} 家")
        sample = ", ".join(
            f"{c.name}({c.stk_code or c.listing})" for c in seg.companies[:4]
        )
        print(f"    {sample} …")

    codes = [c.stk_code for c in chain.companies if c.stk_code]
    foreign = [c.name for c in chain.companies if not c.stk_code]
    print("=" * 60)
    print(f"公司條目 {len(chain.companies)} | 不重複代號 {len(set(codes))} | 無代號(外企) {len(set(foreign))}")
