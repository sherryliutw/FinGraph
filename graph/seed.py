"""
TWSE/TPEx Company Seed Loader  (graph/seed.py)
================================================
Bootstraps Neo4j with ~1,700+ Taiwan-listed companies (Section 3.4 tier 1)
and ~15 key global demand-side companies.

Run once at setup:
    python -m graph.seed

Subsequent calls are idempotent — all writes use MERGE.

Data sources
------------
- TWSE listed stocks: https://isin.twse.com.tw/isin/C_public.jsp?strMode=2
- TPEx listed stocks:  https://isin.twse.com.tw/isin/C_public.jsp?strMode=4
- CSV cache at data/twse_companies.csv (written on first run, re-used after)
"""
from __future__ import annotations

import csv
import logging
import sys
import time
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from graph.connection import Neo4jConnection
from graph.schema import setup_schema, upsert_company, upsert_sector
from models.nodes import Company, Exchange, MarketCapRange, Sector

logger = logging.getLogger(__name__)

# ── Paths ─────────────────────────────────────────────────────────────────────

CSV_PATH = Path("data/twse_companies.csv")

# ── ISIN endpoint URLs ────────────────────────────────────────────────────────

_TWSE_ISIN_URL = "https://isin.twse.com.tw/isin/C_public.jsp?strMode=2"
_TPEX_ISIN_URL = "https://isin.twse.com.tw/isin/C_public.jsp?strMode=4"
# 興櫃 (emerging board): no "股票" section header — every row is a stock.
_EMERGING_ISIN_URL = "https://isin.twse.com.tw/isin/C_public.jsp?strMode=5"

# ── Sector translation table (TWSE industry category → English) ───────────────
# Based on TWSE official industry categories (產業別).

_SECTOR_ZH_TO_EN: dict[str, str] = {
    "水泥工業": "Cement",
    "食品工業": "Food",
    "塑膠工業": "Plastics",
    "紡織纖維": "Textile & Fiber",
    "電機機械": "Electrical Machinery",
    "電器電纜": "Electrical Cable",
    "化學工業": "Chemicals",
    "生技醫療業": "Biotechnology & Medical",
    "玻璃陶瓷": "Glass & Ceramics",
    "造紙工業": "Paper",
    "鋼鐵工業": "Steel",
    "橡膠工業": "Rubber",
    "汽車工業": "Automobiles",
    "半導體業": "Semiconductors",
    "電腦及週邊設備業": "Computers & Peripherals",
    "光電業": "Optoelectronics",
    "通信網路業": "Communications & Networking",
    "電子零組件業": "Electronic Components",
    "電子通路業": "Electronic Distribution",
    "資訊服務業": "Information Services",
    "其他電子業": "Other Electronics",
    "建材營造業": "Construction",
    "航運業": "Shipping",
    "觀光餐旅": "Tourism & Hospitality",
    "金融保險業": "Financial & Insurance",
    "貿易百貨業": "Trade & Retail",
    "綜合": "Conglomerate",
    "油電燃氣業": "Oil, Gas & Electricity",
    "其他": "Other",
    "文化創意業": "Cultural & Creative",
    "農業科技業": "Agricultural Technology",
    "電子商務": "E-Commerce",
    "數位雲端": "Digital & Cloud",
    "運動休閒": "Sports & Recreation",
    "居家生活": "Home & Living",
    "其他業": "Other",
    "綠能環保": "Green Energy & Environmental",
    "存託憑證": "Depositary Receipts",
    "管理股票": "Managed Stocks",
    "創新板股票": "Innovation Board",
    "IC設計": "IC Design",
    "封測": "OSAT",
}

# ── Key English name overrides for major TW supply chain companies ─────────────
# Format: ticker_tw → (canonical_name_en, aliases_en, aliases_zh)

_TW_EN_OVERRIDES: dict[str, tuple[str, list[str], list[str]]] = {
    # ── Foundry ──────────────────────────────────────────────────────────────
    "2330": (
        "Taiwan Semiconductor Manufacturing",
        ["TSMC", "TSM", "Taiwan Semi"],
        ["台積電", "台灣積體電路製造", "台積"],
    ),
    "2303": (
        "United Microelectronics",
        ["UMC"],
        ["聯電", "聯華電子"],
    ),
    "5347": (
        "Vanguard International Semiconductor",
        ["VIS"],
        ["世界先進"],
    ),
    "6770": (
        "Globalwafers",
        [],
        ["環球晶"],
    ),
    # ── IC Design ─────────────────────────────────────────────────────────────
    "2454": (
        "MediaTek",
        ["聯發科"],
        ["聯發科技"],
    ),
    "2379": (
        "Realtek Semiconductor",
        ["Realtek"],
        ["瑞昱"],
    ),
    "3034": (
        "Novatek Microelectronics",
        ["Novatek"],
        ["聯詠"],
    ),
    "3711": (
        "ASE Technology Holding",   # 日月光投控 — current listed ASE holding co (not ASMedia)
        ["ASE", "ASE Holding"],
        ["日月光投控", "日月光"],
    ),
    "5269": (
        "ASMedia Technology",       # 祥碩 — the real ASMedia ticker
        ["ASMedia"],
        ["祥碩"],
    ),
    "2408": (
        "Nanya Technology",
        [],
        ["南亞科技", "南亞科"],
    ),
    "2337": (
        "Macronix International",
        ["MXIC"],
        ["旺宏電子", "旺宏"],
    ),
    "3533": (
        "Parade Technologies",
        [],
        ["立積電子"],
    ),
    "2388": (
        "Mediatek (VIA Technologies)",
        ["VIA"],
        ["威盛電子"],
    ),
    "2385": (
        "Sitronix Technology",
        [],
        ["矽統科技"],
    ),
    "2344": (
        "Winbond Electronics",
        [],
        ["華邦電子", "華邦"],
    ),
    "2449": (
        "King Yuan Electronics",
        ["KYEC"],
        ["京元電子"],
    ),
    # ── OSAT (Assembly & Test) ────────────────────────────────────────────────
    "2311": (
        "ASE Technology Holding",
        ["ASE"],
        ["日月光投控", "日月光"],
    ),
    "2325": (
        "Siliconware Precision Industries",
        ["SPIL"],
        ["矽品精密"],
    ),
    # ── EMS / ODM ─────────────────────────────────────────────────────────────
    "2317": (
        "Hon Hai Precision Industry",
        ["Foxconn", "Hon Hai"],
        ["鴻海精密工業", "鴻海"],
    ),
    "2382": (
        "Quanta Computer",
        [],
        ["廣達電腦", "廣達"],
    ),
    "2356": (
        "Inventec",
        [],
        ["英業達"],
    ),
    "2354": (
        "Foxconn Industrial Internet",
        ["FII"],
        ["鴻準精密工業", "鴻準"],
    ),
    "4938": (
        "Pegatron",
        [],
        ["和碩聯合科技", "和碩"],
    ),
    "2353": (
        "Acer",
        [],
        ["宏碁"],
    ),
    "2357": (
        "ASUSTeK Computer",
        ["ASUS"],
        ["華碩電腦", "華碩"],
    ),
    "2376": (
        "Gigabyte Technology",
        ["Gigabyte"],
        ["技嘉科技", "技嘉"],
    ),
    # ── Power / Passive Components ────────────────────────────────────────────
    "2308": (
        "Delta Electronics",
        [],
        ["台達電子", "台達電"],
    ),
    "2395": (
        "Advantech",
        [],
        ["研華科技", "研華"],
    ),
    "2360": (
        "Chroma ATE",
        ["Chroma"],
        ["致茂電子"],
    ),
    "2327": (
        "Yageo",
        [],
        ["國巨"],
    ),
    "2474": (
        "Coretronic",
        [],
        ["中強光電"],
    ),
    # ── Display ───────────────────────────────────────────────────────────────
    "2409": (
        "AU Optronics",
        ["AUO"],
        ["友達光電", "友達"],
    ),
    "3481": (
        "Innolux",
        [],
        ["群創光電", "群創"],
    ),
    # ── Optics / Cameras ──────────────────────────────────────────────────────
    "3008": (
        "Largan Precision",
        [],
        ["大立光電", "大立光"],
    ),
    "2498": (
        "HTC",
        [],
        ["宏達電"],
    ),
    # ── Telecom ───────────────────────────────────────────────────────────────
    "2412": (
        "Chunghwa Telecom",
        ["CHT"],
        ["中華電信"],
    ),
    "4904": (
        "Far EasTone Telecommunications",
        ["FET"],
        ["遠傳電信"],
    ),
    # ── Networking / Storage ──────────────────────────────────────────────────
    "2352": (
        "Qisda",
        [],
        ["明基電通"],
    ),
    "3045": (
        "Taiwan Mobile",
        [],
        ["台灣大哥大"],
    ),
}

# ── Global demand-side companies (manually seeded) ────────────────────────────

_GLOBAL_COMPANIES: list[dict] = [
    {
        "canonical_name_en": "Apple",
        "canonical_name_zh": "蘋果",
        "ticker": "AAPL",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Apple Inc."],
        "aliases_zh": ["蘋果公司", "Apple"],
    },
    {
        "canonical_name_en": "NVIDIA",
        "canonical_name_zh": "輝達",
        "ticker": "NVDA",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Nvidia"],
        "aliases_zh": ["英偉達"],
    },
    {
        "canonical_name_en": "Alphabet",
        "canonical_name_zh": "Alphabet（谷歌母公司）",
        "ticker": "GOOGL",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Google", "Alphabet Inc.", "Google LLC"],
        "aliases_zh": ["谷歌", "Google"],
    },
    {
        "canonical_name_en": "Microsoft",
        "canonical_name_zh": "微軟",
        "ticker": "MSFT",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Microsoft Corporation"],
        "aliases_zh": ["微軟公司"],
    },
    {
        "canonical_name_en": "Amazon",
        "canonical_name_zh": "亞馬遜",
        "ticker": "AMZN",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Amazon.com", "AWS"],
        "aliases_zh": ["亞馬遜公司"],
    },
    {
        "canonical_name_en": "Meta",
        "canonical_name_zh": "Meta（臉書）",
        "ticker": "META",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Facebook", "Meta Platforms"],
        "aliases_zh": ["臉書", "Facebook"],
    },
    {
        "canonical_name_en": "Qualcomm",
        "canonical_name_zh": "高通",
        "ticker": "QCOM",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Qualcomm Inc."],
        "aliases_zh": ["高通公司"],
    },
    {
        "canonical_name_en": "Advanced Micro Devices",
        "canonical_name_zh": "超微",
        "ticker": "AMD",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["AMD"],
        "aliases_zh": ["超微半導體", "AMD"],
    },
    {
        "canonical_name_en": "Intel",
        "canonical_name_zh": "英特爾",
        "ticker": "INTC",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Intel Corporation"],
        "aliases_zh": ["英特爾公司"],
    },
    {
        "canonical_name_en": "Tesla",
        "canonical_name_zh": "特斯拉",
        "ticker": "TSLA",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Tesla Inc."],
        "aliases_zh": ["特斯拉公司"],
    },
    {
        "canonical_name_en": "Samsung Electronics",
        "canonical_name_zh": "三星電子",
        "ticker": "005930",
        "exchange": Exchange.OTHER,
        "country": "KR",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Samsung"],
        "aliases_zh": ["三星"],
    },
    {
        "canonical_name_en": "SK Hynix",
        "canonical_name_zh": "SK海力士",
        "ticker": "000660",
        "exchange": Exchange.OTHER,
        "country": "KR",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["SK hynix", "Hynix"],
        "aliases_zh": ["海力士"],
    },
    {
        "canonical_name_en": "Broadcom",
        "canonical_name_zh": "博通",
        "ticker": "AVGO",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Broadcom Inc."],
        "aliases_zh": ["博通公司"],
    },
    {
        "canonical_name_en": "Texas Instruments",
        "canonical_name_zh": "德州儀器",
        "ticker": "TXN",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["TI"],
        "aliases_zh": ["德儀"],
    },
    {
        "canonical_name_en": "Micron Technology",
        "canonical_name_zh": "美光科技",
        "ticker": "MU",
        "exchange": Exchange.NASDAQ,
        "country": "US",
        "market_cap_range": MarketCapRange.LARGE,
        "aliases_en": ["Micron"],
        "aliases_zh": ["美光"],
    },
]

# ── CSV schema ────────────────────────────────────────────────────────────────

_CSV_FIELDS = ["ticker_tw", "canonical_name_zh", "sector_zh", "exchange"]


# ── Fetching & parsing ────────────────────────────────────────────────────────

def _fetch_isin_html(url: str, retries: int = 3) -> str:
    """Fetch ISIN HTML with retry logic. Returns decoded text (ms950)."""
    for attempt in range(1, retries + 1):
        try:
            resp = httpx.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 FinGraph-Seed/1.0"},
                timeout=30,
                follow_redirects=True,
            )
            resp.raise_for_status()
            resp.encoding = "ms950"
            return resp.text
        except Exception as exc:
            logger.warning("Attempt %d/%d failed for %s: %s", attempt, retries, url, exc)
            if attempt < retries:
                time.sleep(2 * attempt)
    raise RuntimeError(f"Failed to fetch {url} after {retries} attempts")


def _parse_isin_html(html: str, exchange: Exchange, section_filter: bool = True) -> list[dict]:
    """
    Parse the ISIN HTML table.
    Returns a list of {ticker_tw, canonical_name_zh, sector_zh, exchange} dicts.

    When ``section_filter`` is True (上市/上櫃 pages), only rows in the '股票'
    section are included (no warrants, ETFs, etc.). The 興櫃 page has no section
    headers — every row is a stock — so callers pass ``section_filter=False``.
    The 4-digit numeric code filter below still excludes any non-stock rows.
    """
    soup = BeautifulSoup(html, "html.parser")
    rows = soup.find_all("tr")

    results: list[dict] = []
    in_stocks = not section_filter

    for row in rows:
        tds = row.find_all("td")
        if not tds:
            continue

        # Section header rows have colspan=7
        if tds[0].get("colspan") == "7":
            section = tds[0].get_text(strip=True)
            in_stocks = (section == "股票")
            continue

        if not in_stocks:
            continue

        # Data rows: td[0] = "CODE\u3000NAME", td[4] = industry
        if len(tds) < 5:
            continue

        raw = tds[0].get_text(strip=True)
        if "\u3000" not in raw:
            continue  # skip malformed rows

        code, name_zh = raw.split("\u3000", 1)
        code = code.strip()
        name_zh = name_zh.strip()
        sector_zh = tds[4].get_text(strip=True)

        # Filter: 4-digit numeric stock codes only (skip warrants that slipped through)
        if not (code.isdigit() and len(code) == 4):
            continue

        results.append({
            "ticker_tw": code,
            "canonical_name_zh": name_zh,
            "sector_zh": sector_zh,
            "exchange": exchange.value,
        })

    return results


# ── CSV cache ─────────────────────────────────────────────────────────────────

def _save_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=_CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    logger.info("Saved %d rows to %s", len(rows), path)


def _load_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ── Company model builder ─────────────────────────────────────────────────────

def _build_company(row: dict) -> Company:
    """Build a Company Pydantic model from a CSV row, applying EN name overrides."""
    ticker_tw = row["ticker_tw"]
    name_zh = row["canonical_name_zh"]
    exchange = Exchange(row["exchange"])

    # Apply English name override if we have one; otherwise fall back to zh name
    override = _TW_EN_OVERRIDES.get(ticker_tw)
    if override:
        canonical_name_en, aliases_en, aliases_zh = override
    else:
        canonical_name_en = name_zh   # placeholder — will be improved by crawler
        aliases_en = []
        aliases_zh = []

    # Always add ticker_tw and the stock code string as aliases
    if ticker_tw not in aliases_en:
        aliases_en = [ticker_tw, f"{ticker_tw}.TW"] + aliases_en
    if name_zh not in aliases_zh:
        aliases_zh = [name_zh] + aliases_zh

    return Company(
        canonical_name_en=canonical_name_en,
        canonical_name_zh=name_zh,
        ticker_tw=ticker_tw,
        ticker=f"{ticker_tw}.TW",          # Yahoo Finance format
        exchange=exchange,
        country="TW",
        market_cap_range=MarketCapRange.UNKNOWN,
        aliases_en=aliases_en,
        aliases_zh=aliases_zh,
    )


def _build_sector(sector_zh: str) -> Sector:
    name_en = _SECTOR_ZH_TO_EN.get(sector_zh, sector_zh)
    return Sector(name_en=name_en, name_zh=sector_zh)


# ── BELONGS_TO relationship ───────────────────────────────────────────────────

def _upsert_belongs_to(conn: Neo4jConnection, ticker_tw: str, sector_en: str) -> None:
    """Create a BELONGS_TO edge from Company to Sector."""
    conn.write(
        """
        MATCH (c:Company {ticker_tw: $ticker_tw})
        MATCH (s:Sector {name_en: $sector_en})
        MERGE (c)-[:BELONGS_TO]->(s)
        """,
        {"ticker_tw": ticker_tw, "sector_en": sector_en},
    )


# ── Main seed functions ───────────────────────────────────────────────────────

def download_tw_companies(force: bool = False) -> list[dict]:
    """
    Download TWSE + TPEx stock lists and cache to CSV.
    If CSV already exists and force=False, loads from cache instead.
    """
    if CSV_PATH.exists() and CSV_PATH.stat().st_size > 100 and not force:
        logger.info("Loading TW companies from cache: %s", CSV_PATH)
        return _load_csv(CSV_PATH)

    logger.info("Fetching TWSE listed stocks from ISIN...")
    twse_html = _fetch_isin_html(_TWSE_ISIN_URL)
    twse_rows = _parse_isin_html(twse_html, Exchange.TWSE)
    logger.info("  TWSE: %d stocks", len(twse_rows))

    logger.info("Fetching TPEx listed stocks from ISIN...")
    tpex_html = _fetch_isin_html(_TPEX_ISIN_URL)
    tpex_rows = _parse_isin_html(tpex_html, Exchange.TPEx)
    logger.info("  TPEx: %d stocks", len(tpex_rows))

    logger.info("Fetching 興櫃 (emerging) stocks from ISIN...")
    emerging_html = _fetch_isin_html(_EMERGING_ISIN_URL)
    emerging_rows = _parse_isin_html(emerging_html, Exchange.EMERGING, section_filter=False)
    logger.info("  興櫃: %d stocks", len(emerging_rows))

    # De-dupe by ticker_tw, keeping the first (listed boards take precedence
    # over 興櫃 for any code that later graduated to TWSE/TPEx).
    all_rows: list[dict] = []
    seen: set[str] = set()
    for row in twse_rows + tpex_rows + emerging_rows:
        if row["ticker_tw"] in seen:
            continue
        seen.add(row["ticker_tw"])
        all_rows.append(row)

    _save_csv(all_rows, CSV_PATH)
    return all_rows


def seed_tw_companies(conn: Neo4jConnection, rows: list[dict]) -> None:
    """Upsert all TW companies, sectors, and BELONGS_TO edges into Neo4j."""
    seen_sectors: set[str] = set()
    ok = skipped = 0

    for row in rows:
        try:
            company = _build_company(row)
            upsert_company(conn, company)

            sector_zh = row.get("sector_zh", "")
            if sector_zh and sector_zh not in seen_sectors:
                sector = _build_sector(sector_zh)
                upsert_sector(conn, sector)
                seen_sectors.add(sector_zh)

            if sector_zh:
                sector_name_en = _SECTOR_ZH_TO_EN.get(sector_zh, sector_zh)
                _upsert_belongs_to(conn, row["ticker_tw"], sector_name_en)

            ok += 1
        except Exception as exc:
            logger.warning("Skipped %s: %s", row.get("ticker_tw"), exc)
            skipped += 1

    logger.info("TW companies: %d upserted, %d skipped", ok, skipped)


def seed_global_companies(conn: Neo4jConnection) -> None:
    """Upsert the hardcoded global demand-side companies."""
    for data in _GLOBAL_COMPANIES:
        company = Company(**data)
        upsert_company(conn, company)
    logger.info("Global companies: %d upserted", len(_GLOBAL_COMPANIES))


# ── Entry point ───────────────────────────────────────────────────────────────

def run(force_download: bool = False) -> None:
    """Full seed run: schema → TW companies → global companies."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    with Neo4jConnection() as conn:
        logger.info("=== FinGraph Seed Loader ===")

        logger.info("Step 1/4  Setting up schema constraints and indexes...")
        setup_schema(conn)

        logger.info("Step 2/4  Downloading / loading TW company list...")
        rows = download_tw_companies(force=force_download)
        logger.info("  Total: %d companies", len(rows))

        logger.info("Step 3/4  Seeding TW companies into Neo4j...")
        seed_tw_companies(conn, rows)

        logger.info("Step 4/4  Seeding global demand-side companies...")
        seed_global_companies(conn)

        logger.info("=== Seed complete ===")


if __name__ == "__main__":
    force = "--force" in sys.argv
    run(force_download=force)
