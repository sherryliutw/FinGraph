"""
Value-Chain Graph Loader  (graph/value_chain.py)
=================================================
Loads the TPEx industry value-chain taxonomy (see crawlers/tpex_value_chain.py)
into Neo4j as a traversable backbone:

    (:Company)-[:IN_SEGMENT {listing}]->(:ChainSegment {key, industry, layer, …})

A ``ChainSegment`` is one sub-category at one layer of one industry, e.g.
"半導體產業 / 中游 / IC/晶圓製造". Companies are linked to it by matching the
TPEx stock code against the seeded ``Company.ticker_tw``; well-known foreign
companies (ARM, ASML, Samsung …) are linked by ``canonical_name_zh`` when a
matching node already exists (e.g. the seeded global demand-side companies).

Why a node, not a property
--------------------------
A company can sit in several segments at once (52 of ~259 semiconductor
companies do — e.g. equipment makers appear in both 中游 and 下游), and a
layer name like "上游" is only meaningful *within* an industry. Modelling
each segment as a node keeps both facts lossless and makes the chain
traversable ("who is downstream of 晶圓製造?").

Run
---
    python -m graph.value_chain                # semiconductor (D000)
    python -m graph.value_chain C200 D000      # specific industry codes
    python -m graph.value_chain --all          # every industry on the platform
"""
from __future__ import annotations

import logging
import sys
import time
from dataclasses import dataclass, field

from crawlers.tpex_value_chain import (
    DEFAULT_IC,
    IndustryChain,
    fetch_industry_index,
    fetch_value_chain,
)
from graph.connection import Neo4jConnection

logger = logging.getLogger(__name__)

# ── Schema ────────────────────────────────────────────────────────────────────

_CONSTRAINT = """
CREATE CONSTRAINT chain_segment_key_unique IF NOT EXISTS
FOR (s:ChainSegment) REQUIRE s.key IS UNIQUE
"""


def ensure_schema(conn: Neo4jConnection) -> None:
    try:
        conn.write(_CONSTRAINT.strip())
    except Exception as exc:
        logger.warning("ChainSegment constraint skipped or failed: %s", exc)


# ── Stats ─────────────────────────────────────────────────────────────────────

@dataclass
class LoadStats:
    industry: str
    industry_code: str
    segments: int = 0
    tw_linked: int = 0                      # distinct companies linked by ticker_tw
    foreign_linked: int = 0                 # distinct foreign cos linked by zh name
    unmatched: list[str] = field(default_factory=list)  # "name(code)" not in graph


# ── Cypher ────────────────────────────────────────────────────────────────────

_MERGE_SEGMENT = """
MERGE (s:ChainSegment {key: $key})
SET s.industry      = $industry,
    s.industry_code = $industry_code,
    s.layer         = $layer,
    s.sub_category  = $sub_category,
    s.sub_code      = $sub_code
"""

# Link TW-listed companies by ticker_tw; return the codes actually matched so
# the caller can report which TPEx entries had no seeded company node.
_LINK_TW = """
UNWIND $rows AS row
MATCH (s:ChainSegment {key: $key})
MATCH (c:Company {ticker_tw: row.stk_code})
MERGE (c)-[r:IN_SEGMENT]->(s)
SET r.listing = row.listing
RETURN collect(DISTINCT c.ticker_tw) AS matched
"""

# Link foreign companies by Chinese name when a node already exists.
_LINK_FOREIGN = """
UNWIND $rows AS row
MATCH (s:ChainSegment {key: $key})
MATCH (c:Company {canonical_name_zh: row.name})
MERGE (c)-[r:IN_SEGMENT]->(s)
SET r.listing = row.listing
RETURN collect(DISTINCT c.canonical_name_zh) AS matched
"""


def load_industry_chain(conn: Neo4jConnection, chain: IndustryChain) -> LoadStats:
    """Upsert one industry's segments and company links. Idempotent (MERGE)."""
    stats = LoadStats(industry=chain.industry, industry_code=chain.industry_code)
    linked_tw: set[str] = set()
    linked_foreign: set[str] = set()

    for seg in chain.segments:
        key = f"{chain.industry_code}:{seg.sub_code}"
        conn.write(_MERGE_SEGMENT, {
            "key": key,
            "industry": chain.industry,
            "industry_code": chain.industry_code,
            "layer": seg.layer,
            "sub_category": seg.sub_category,
            "sub_code": seg.sub_code,
        })
        stats.segments += 1

        tw_rows = [
            {"stk_code": c.stk_code, "listing": c.listing}
            for c in seg.companies if c.stk_code
        ]
        foreign_rows = [
            {"name": c.name, "listing": c.listing}
            for c in seg.companies if not c.stk_code
        ]

        if tw_rows:
            matched = set(conn.write(_LINK_TW, {"key": key, "rows": tw_rows})[0]["matched"])
            linked_tw |= matched
            for c in seg.companies:
                if c.stk_code and c.stk_code not in matched:
                    stats.unmatched.append(f"{c.name}({c.stk_code})")

        if foreign_rows:
            matched = set(conn.write(_LINK_FOREIGN, {"key": key, "rows": foreign_rows})[0]["matched"])
            linked_foreign |= matched
            for c in seg.companies:
                if not c.stk_code and c.name not in matched:
                    stats.unmatched.append(f"{c.name}(外)")

    stats.tw_linked = len(linked_tw)
    stats.foreign_linked = len(linked_foreign)
    return stats


# ── Entry point ───────────────────────────────────────────────────────────────

def run(ic_codes: list[str], *, all_industries: bool = False) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    with Neo4jConnection() as conn:
        logger.info("=== FinGraph Value-Chain Loader ===")
        ensure_schema(conn)

        if all_industries:
            index = fetch_industry_index()
            ic_codes = list(index.keys())
            logger.info("Loading ALL %d industries from the platform index", len(ic_codes))

        for ic in ic_codes:
            chain = fetch_value_chain(ic)
            if chain is None or not chain.segments:
                logger.warning("Skipping %s — no data", ic)
                continue

            stats = load_industry_chain(conn, chain)
            logger.info(
                "%s (%s): %d segments | linked TW=%d foreign=%d | unmatched=%d",
                stats.industry_code, stats.industry, stats.segments,
                stats.tw_linked, stats.foreign_linked, len(set(stats.unmatched)),
            )
            if stats.unmatched:
                sample = ", ".join(sorted(set(stats.unmatched))[:12])
                logger.info("  unmatched sample: %s", sample)
            time.sleep(1.0)  # be polite to the platform between industries

        logger.info("=== Value-chain load complete ===")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    all_flag = "--all" in sys.argv
    codes = args or [DEFAULT_IC]
    run(codes, all_industries=all_flag)
