"""
Foreign companies + demand layer  (graph/foreign_companies.py)
===============================================================
Step 2 of the value-chain build-out. Three things the TPEx taxonomy alone
can't give us:

  1. Supply-side foreign companies — the global IP / equipment / materials /
     OSAT players TPEx lists as 知名外國企業 (ARM, ASML, Synopsys, Applied
     Materials, Shin-Etsu, Amkor …). They link off-site on the TPEx page, so
     the value-chain loader skips them until a node exists. We create those
     nodes here with ``canonical_name_zh`` set to the *exact* TPEx label, then
     re-run the D000 loader so they attach to their ChainSegments by name.

  2. A demand layer — the end customers the Taiwan supply chain serves
     (NVIDIA, Apple, Meta, Alphabet/Google, Microsoft, Amazon, AMD, Qualcomm,
     Intel, Tesla). These are not in any 上游/中游/下游 position, so we model a
     single ``(:ChainSegment {layer:"需求端"})`` and hang them off it. They are
     already seeded as nodes by graph/seed.py (_GLOBAL_COMPANIES); here we just
     position them.

  3. A handful of well-known SUPPLIES_TO edges (台積電→NVIDIA, 鴻海→Apple …) so
     the chain actually connects to demand and a top-down query
     ("NVIDIA launches a new GPU → which TW companies benefit?") can traverse
     supplier←customer. These are public, high-confidence relationships seeded
     as source=manual; the news pipeline grows the rest over time.

Run
---
    python -m graph.foreign_companies
"""
from __future__ import annotations

import logging
import sys
from datetime import datetime, timezone

from crawlers.tpex_value_chain import DEFAULT_IC, fetch_value_chain
from graph.connection import Neo4jConnection
from graph.schema import upsert_company
from graph.value_chain import _MERGE_SEGMENT, ensure_schema, load_industry_chain
from models.nodes import Company, Exchange, MarketCapRange
from models.relationships import ConfidenceSource

logger = logging.getLogger(__name__)

# ── 1. Supply-side foreign companies ──────────────────────────────────────────
# canonical_name_zh MUST equal the exact TPEx 知名外國企業 label so the
# value-chain loader's _LINK_FOREIGN (MATCH on canonical_name_zh) connects them.
# Companies TPEx lists that graph/seed.py already seeds (博通/三星電子/德州儀器)
# are intentionally omitted — they already match and link.
# (zh, en, ticker, exchange, country)
_SUPPLY_FOREIGN: list[tuple[str, str, str | None, Exchange, str]] = [
    # — Upstream: IP / EDA —
    ("安謀", "ARM Holdings", "ARM", Exchange.NASDAQ, "GB"),
    ("益華", "Cadence Design Systems", "CDNS", Exchange.NASDAQ, "US"),
    ("新思科技", "Synopsys", "SNPS", Exchange.NASDAQ, "US"),
    ("Imagination", "Imagination Technologies", None, Exchange.OTHER, "GB"),
    ("安華高科技", "Avago Technologies", None, Exchange.OTHER, "US"),
    ("美信", "Analog Devices", "ADI", Exchange.NASDAQ, "US"),
    # — Midstream: foundry —
    ("格羅方德", "GlobalFoundries", "GFS", Exchange.NASDAQ, "US"),
    ("中芯國際", "SMIC", "0981.HK", Exchange.OTHER, "CN"),
    # — Midstream: equipment & inspection —
    ("應用材料", "Applied Materials", "AMAT", Exchange.NASDAQ, "US"),
    ("艾司摩爾", "ASML Holding", "ASML", Exchange.NASDAQ, "NL"),
    ("科磊", "KLA Corporation", "KLAC", Exchange.NASDAQ, "US"),
    ("科林研發", "Lam Research", "LRCX", Exchange.NASDAQ, "US"),
    ("安捷倫科技", "Agilent Technologies", "A", Exchange.NYSE, "US"),
    ("尼康株式會社", "Nikon", "7731.T", Exchange.OTHER, "JP"),
    ("Canon", "Canon", "7751.T", Exchange.OTHER, "JP"),
    ("奧寶科技", "Orbotech", None, Exchange.OTHER, "IL"),
    ("優貝克集團", "ULVAC", "6728.T", Exchange.OTHER, "JP"),
    ("東京電力", "Tokyo Electric Power", "9501.T", Exchange.OTHER, "JP"),
    # — Photomask —
    ("大日本印刷", "Dai Nippon Printing", "7912.T", Exchange.OTHER, "JP"),
    ("凸版印刷", "Toppan", "7911.T", Exchange.OTHER, "JP"),
    ("豐創", "Photronics", "PLAB", Exchange.NASDAQ, "US"),
    # — Chemicals / materials / gases —
    ("信越化學", "Shin-Etsu Chemical", "4063.T", Exchange.OTHER, "JP"),
    ("JSR株式會社", "JSR Corporation", "4185.T", Exchange.OTHER, "JP"),
    ("東京応化工業株式会社", "Tokyo Ohka Kogyo", "4186.T", Exchange.OTHER, "JP"),
    ("Resonac", "Resonac Holdings", "4004.T", Exchange.OTHER, "JP"),
    ("昭和電工材料", "Showa Denko Materials", None, Exchange.OTHER, "JP"),
    ("林德集团", "Linde", "LIN", Exchange.NASDAQ, "US"),
    ("普萊克斯", "Praxair", None, Exchange.OTHER, "US"),
    ("液化空氣集團", "Air Liquide", "AI.PA", Exchange.OTHER, "FR"),
    ("荷商嘉柏微電子材料", "CMC Materials", None, Exchange.OTHER, "US"),
    ("住友金屬礦山", "Sumitomo Metal Mining", "5713.T", Exchange.OTHER, "JP"),
    # — Substrate / leadframe / packaging —
    ("IBIDEN", "Ibiden", "4062.T", Exchange.OTHER, "JP"),
    ("京瓷", "Kyocera", "6971.T", Exchange.OTHER, "JP"),
    ("新光電氣", "Shinko Electric Industries", "6967.T", Exchange.OTHER, "JP"),
    ("日本特殊陶業株式會社", "Niterra (NGK Spark Plug)", "5334.T", Exchange.OTHER, "JP"),
    ("三井高科技", "Mitsui High-tec", "6966.T", Exchange.OTHER, "JP"),
    ("益能達株式會社", "Enomoto", "6928.T", Exchange.OTHER, "JP"),
    ("品質集團", "QPL International", None, Exchange.OTHER, "HK"),
    # — OSAT —
    ("艾克爾", "Amkor Technology", "AMKR", Exchange.NASDAQ, "US"),
    ("長電科技", "JCET Group", "600584.SS", Exchange.OTHER, "CN"),
    ("天水華天", "Tianshui Huatian", "002185.SZ", Exchange.OTHER, "CN"),
    # — IC modules / distribution —
    ("金士頓", "Kingston Technology", None, Exchange.OTHER, "US"),
    ("記憶", "Ramaxel", None, Exchange.OTHER, "CN"),
    ("Smart Modular Technologies", "SMART Modular Technologies", None, Exchange.OTHER, "US"),
    ("艾睿電子", "Arrow Electronics", "ARW", Exchange.NYSE, "US"),
    ("安富利", "Avnet", "AVT", Exchange.NASDAQ, "US"),
]

# ── 2. Demand layer ───────────────────────────────────────────────────────────

_DEMAND_SEGMENT = {
    "key": "DEMAND:END",
    "industry": "終端需求",
    "industry_code": "DEMAND",
    "layer": "需求端",
    "sub_category": "終端品牌客戶",
    "sub_code": "END",
}

# Already seeded in graph/seed.py (_GLOBAL_COMPANIES); referenced by canonical_name_en.
_DEMAND_COMPANIES: list[str] = [
    "NVIDIA", "Apple", "Meta", "Alphabet", "Microsoft", "Amazon",
    "Advanced Micro Devices", "Qualcomm", "Intel", "Tesla",
]

# ── 3. Known SUPPLIES_TO edges (supplier ticker_tw → customer canonical_name_en) ─
# Public, high-confidence supply relationships. (supplier_tw, customer_en, note)
_KNOWN_SUPPLIES: list[tuple[str, str, str]] = [
    ("2330", "NVIDIA", "TSMC fabricates NVIDIA GPUs"),
    ("2330", "Apple", "TSMC fabricates Apple A/M-series SoCs"),
    ("2330", "Advanced Micro Devices", "TSMC fabricates AMD CPUs/GPUs"),
    ("2330", "Qualcomm", "TSMC fabricates Qualcomm Snapdragon SoCs"),
    ("2330", "Intel", "TSMC fabricates select Intel tiles"),
    ("2330", "Tesla", "TSMC fabricates Tesla FSD chips"),
    ("2317", "Apple", "Foxconn assembles iPhone"),
    ("2317", "NVIDIA", "Foxconn builds NVIDIA AI servers"),
    ("4938", "Apple", "Pegatron assembles Apple products"),
    ("2382", "NVIDIA", "Quanta builds NVIDIA AI/GPU servers"),
    ("2382", "Microsoft", "Quanta is a major Azure server ODM"),
    ("2382", "Alphabet", "Quanta builds Google data-center servers"),
    ("2382", "Meta", "Quanta builds Meta data-center servers"),
    ("2382", "Amazon", "Quanta builds AWS data-center servers"),
    ("3008", "Apple", "Largan supplies iPhone camera lenses"),
    ("3711", "NVIDIA", "ASE provides advanced packaging/test for NVIDIA"),
    ("2308", "Tesla", "Delta supplies EV power components to Tesla"),
]


# ── Loaders ───────────────────────────────────────────────────────────────────

def seed_foreign_supply(conn: Neo4jConnection) -> int:
    """Create Company nodes for the TPEx foreign supply-side companies."""
    for zh, en, ticker, exchange, country in _SUPPLY_FOREIGN:
        company = Company(
            canonical_name_en=en,
            canonical_name_zh=zh,
            ticker=ticker,
            exchange=exchange,
            country=country,
            market_cap_range=MarketCapRange.UNKNOWN,
            aliases_en=[en],
            aliases_zh=[zh],
        )
        upsert_company(conn, company)
    logger.info("Foreign supply companies: %d upserted", len(_SUPPLY_FOREIGN))
    return len(_SUPPLY_FOREIGN)


def build_demand_layer(conn: Neo4jConnection) -> tuple[int, list[str]]:
    """Create the 需求端 segment and link demand-side companies to it."""
    conn.write(_MERGE_SEGMENT, _DEMAND_SEGMENT)
    rows = conn.write(
        """
        UNWIND $names AS nm
        MATCH (s:ChainSegment {key: $key})
        MATCH (c:Company {canonical_name_en: nm})
        MERGE (c)-[r:IN_SEGMENT]->(s)
        SET r.listing = '終端品牌客戶'
        RETURN collect(DISTINCT c.canonical_name_en) AS matched
        """,
        {"key": _DEMAND_SEGMENT["key"], "names": _DEMAND_COMPANIES},
    )
    matched = set(rows[0]["matched"]) if rows else set()
    missing = [n for n in _DEMAND_COMPANIES if n not in matched]
    logger.info("Demand layer: %d/%d companies linked", len(matched), len(_DEMAND_COMPANIES))
    if missing:
        logger.warning("Demand companies not found (need seeding): %s", ", ".join(missing))
    return len(matched), missing


def seed_known_supplies(conn: Neo4jConnection) -> int:
    """MERGE curated, high-confidence SUPPLIES_TO edges (source=manual)."""
    now = datetime.now(tz=timezone.utc).isoformat()
    rows = [{"tw": tw, "cust": cust, "note": note} for tw, cust, note in _KNOWN_SUPPLIES]
    res = conn.write(
        """
        UNWIND $rows AS row
        MATCH (s:Company {ticker_tw: row.tw})
        MATCH (c:Company {canonical_name_en: row.cust})
        MERGE (s)-[r:SUPPLIES_TO]->(c)
        ON CREATE SET r.confidence = $conf,
                      r.source = $src,
                      r.source_list = ['manual:known-supply-chain'],
                      r.date_verified = $now
        SET r.note = row.note
        RETURN count(r) AS n
        """,
        {
            "rows": rows,
            "conf": 0.9,
            "src": ConfidenceSource.MANUAL.value,
            "now": now,
        },
    )
    n = res[0]["n"] if res else 0
    logger.info("Known SUPPLIES_TO edges: %d/%d merged", n, len(_KNOWN_SUPPLIES))
    return n


# ── Entry point ───────────────────────────────────────────────────────────────

def run() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    with Neo4jConnection() as conn:
        logger.info("=== FinGraph Foreign Companies + Demand Layer ===")
        ensure_schema(conn)

        logger.info("Step 1/4  Seeding supply-side foreign companies...")
        seed_foreign_supply(conn)

        logger.info("Step 2/4  Re-linking D000 value chain (attaches new foreign nodes)...")
        chain = fetch_value_chain(DEFAULT_IC)
        if chain:
            stats = load_industry_chain(conn, chain)
            logger.info(
                "  D000: linked TW=%d foreign=%d | unmatched=%d",
                stats.tw_linked, stats.foreign_linked, len(set(stats.unmatched)),
            )

        logger.info("Step 3/4  Building demand layer...")
        build_demand_layer(conn)

        logger.info("Step 4/4  Seeding known SUPPLIES_TO edges...")
        seed_known_supplies(conn)

        logger.info("=== Foreign / demand load complete ===")


if __name__ == "__main__":
    run()
    sys.exit(0)
