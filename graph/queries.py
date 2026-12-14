"""
Cypher query templates for FinGraph.

Each function takes a Neo4jConnection and typed parameters; returns plain dicts
(converted from neo4j Record objects) so callers stay decoupled from the driver.

Query priorities from the spec:
- Find company by alias / ticker (Section 3.4 — three-tier resolution tier 2)
- Multi-hop Event → Technology → Company traversal (Section 5.2 query flow)
- Get all suppliers of a company (SUPPLIES_TO)
- Get all companies specialising in a technology (SPECIALIZES_IN)
- Update edge confidence (Section 3.3 — confidence model)
"""
from __future__ import annotations

import logging
from typing import Any

from neo4j import Record

from graph.connection import Neo4jConnection

logger = logging.getLogger(__name__)


def _to_dict(records: list[Record]) -> list[dict[str, Any]]:
    return [dict(r) for r in records]


# ── Company lookup ─────────────────────────────────────────────────────────────

def find_company_by_alias(conn: Neo4jConnection, alias: str) -> list[dict[str, Any]]:
    """
    Find a Company node by any of:
      - canonical_name_en
      - canonical_name_zh
      - ticker (e.g. TSM, NVDA)
      - ticker_tw (e.g. 2330)
      - any entry in aliases_en[]
      - any entry in aliases_zh[]

    Used by tier-2 of bilingual entity resolution (Section 3.4).
    Returns a list so callers can handle 0, 1, or (rare) multiple matches.
    """
    cypher = """
    MATCH (c:Company)
    WHERE
        c.canonical_name_en = $alias
        OR c.canonical_name_zh = $alias
        OR c.ticker = $alias
        OR c.ticker_tw = $alias
        OR $alias IN c.aliases_en
        OR $alias IN c.aliases_zh
    RETURN
        c.canonical_name_en  AS canonical_name_en,
        c.canonical_name_zh  AS canonical_name_zh,
        c.ticker             AS ticker,
        c.ticker_tw          AS ticker_tw,
        c.exchange           AS exchange,
        c.country            AS country,
        c.aliases_en         AS aliases_en,
        c.aliases_zh         AS aliases_zh
    ORDER BY c.canonical_name_en
    """
    return _to_dict(conn.query(cypher, {"alias": alias}))


def get_company_ticker_info(
    conn: Neo4jConnection,
    canonical_name_en: str,
) -> dict[str, Any] | None:
    """
    Return ticker, ticker_tw, and exchange for a known canonical_name_en.
    Used by the market data validator to build yfinance ticker strings.
    """
    cypher = """
    MATCH (c:Company {canonical_name_en: $name})
    RETURN
        c.canonical_name_en AS canonical_name_en,
        c.ticker            AS ticker,
        c.ticker_tw         AS ticker_tw,
        c.exchange          AS exchange
    LIMIT 1
    """
    rows = _to_dict(conn.query(cypher, {"name": canonical_name_en}))
    return rows[0] if rows else None


def find_company_by_ticker_tw(conn: Neo4jConnection, ticker_tw: str) -> dict[str, Any] | None:
    """Fast single-key lookup for TWSE seed loader (Section 3.4 tier 1)."""
    cypher = """
    MATCH (c:Company {ticker_tw: $ticker_tw})
    RETURN
        c.canonical_name_en AS canonical_name_en,
        c.canonical_name_zh AS canonical_name_zh,
        c.ticker_tw         AS ticker_tw,
        c.exchange          AS exchange
    LIMIT 1
    """
    rows = _to_dict(conn.query(cypher, {"ticker_tw": ticker_tw}))
    return rows[0] if rows else None


# ── Multi-hop traversal ───────────────────────────────────────────────────────

def traverse_event_to_companies(
    conn: Neo4jConnection,
    event_source_url: str,
    min_confidence: float = 0.0,
    max_hops: int = 3,
) -> list[dict[str, Any]]:
    """
    Core query flow traversal (Section 5.2):
      Event -[TRIGGERED_BY]-> Product/Technology
            -[REQUIRES|SPECIALIZES_IN]-> Technology
            -[SPECIALIZES_IN|SUPPLIES_TO]-> Company

    Returns each reached Company with the traversal path length and the
    minimum confidence along the path (weakest-link confidence).

    min_confidence filters out low-quality paths (Section 3.3).
    max_hops caps traversal depth (prevents runaway queries on dense graphs).
    """
    cypher = """
    MATCH path = (e:Event {source_url: $source_url})
                 -[r1:TRIGGERED_BY]->
                 (mid)
                 -[r2:REQUIRES|SPECIALIZES_IN|SUPPLIES_TO*1..$max_hops]->
                 (c:Company)
    WHERE
        all(r IN relationships(path) WHERE
            coalesce(r.confidence, 1.0) >= $min_confidence)
    WITH
        c,
        path,
        length(path)                                               AS hops,
        reduce(
            minConf = 1.0,
            r IN relationships(path) |
            CASE WHEN r.confidence IS NOT NULL AND r.confidence < minConf
                 THEN r.confidence
                 ELSE minConf END
        )                                                          AS path_confidence
    RETURN DISTINCT
        c.canonical_name_en  AS canonical_name_en,
        c.canonical_name_zh  AS canonical_name_zh,
        c.ticker             AS ticker,
        c.ticker_tw          AS ticker_tw,
        c.exchange           AS exchange,
        hops,
        path_confidence
    ORDER BY path_confidence DESC, hops ASC
    """
    return _to_dict(conn.query(cypher, {
        "source_url": event_source_url,
        "min_confidence": min_confidence,
        "max_hops": max_hops,
    }))


def traverse_event_to_companies_via_technology(
    conn: Neo4jConnection,
    tech_name_en: str,
    min_confidence: float = 0.0,
) -> list[dict[str, Any]]:
    """
    Query-time shortcut: given a technology name (parsed from user query),
    find all companies that SPECIALIZES_IN or SUPPLIES_TO companies that do.

    Covers the intent-parsing → graph traversal step in Section 5.2.
    """
    cypher = """
    MATCH (t:Technology {name_en: $tech_name_en})
    MATCH path = (t)<-[r1:SPECIALIZES_IN|REQUIRES]-(c:Company)
    WHERE coalesce(r1.confidence, 1.0) >= $min_confidence
    OPTIONAL MATCH (supplier:Company)-[r2:SUPPLIES_TO]->(c)
    WHERE coalesce(r2.confidence, 1.0) >= $min_confidence
    WITH
        collect(DISTINCT {
            canonical_name_en : c.canonical_name_en,
            canonical_name_zh : c.canonical_name_zh,
            ticker            : c.ticker,
            ticker_tw         : c.ticker_tw,
            exchange          : c.exchange,
            role              : 'direct',
            confidence        : coalesce(r1.confidence, 1.0)
        }) +
        collect(DISTINCT {
            canonical_name_en : supplier.canonical_name_en,
            canonical_name_zh : supplier.canonical_name_zh,
            ticker            : supplier.ticker,
            ticker_tw         : supplier.ticker_tw,
            exchange          : supplier.exchange,
            role              : 'supplier',
            confidence        : coalesce(r2.confidence, 1.0)
        }) AS all_companies
    UNWIND all_companies AS co
    WITH co WHERE co.canonical_name_en IS NOT NULL
    RETURN DISTINCT
        co.canonical_name_en AS canonical_name_en,
        co.canonical_name_zh AS canonical_name_zh,
        co.ticker            AS ticker,
        co.ticker_tw         AS ticker_tw,
        co.exchange          AS exchange,
        co.role              AS role,
        co.confidence        AS confidence
    ORDER BY co.confidence DESC
    """
    return _to_dict(conn.query(cypher, {
        "tech_name_en": tech_name_en,
        "min_confidence": min_confidence,
    }))


# ── Supply chain queries ──────────────────────────────────────────────────────

def get_suppliers_of_company(
    conn: Neo4jConnection,
    company_name_en: str,
    min_confidence: float = 0.0,
) -> list[dict[str, Any]]:
    """
    Return all companies that supply to the given company (direct SUPPLIES_TO).
    Includes edge properties: component_category, revenue_dependency, confidence.
    """
    cypher = """
    MATCH (supplier:Company)-[r:SUPPLIES_TO]->(customer:Company {canonical_name_en: $company})
    WHERE coalesce(r.confidence, 1.0) >= $min_confidence
    RETURN
        supplier.canonical_name_en  AS supplier_name_en,
        supplier.canonical_name_zh  AS supplier_name_zh,
        supplier.ticker             AS ticker,
        supplier.ticker_tw          AS ticker_tw,
        supplier.exchange           AS exchange,
        r.component_category        AS component_category,
        r.component_category_zh     AS component_category_zh,
        r.revenue_dependency        AS revenue_dependency,
        r.confidence                AS confidence,
        r.source                    AS source
    ORDER BY r.confidence DESC
    """
    return _to_dict(conn.query(cypher, {
        "company": company_name_en,
        "min_confidence": min_confidence,
    }))


def get_customers_of_company(
    conn: Neo4jConnection,
    company_name_en: str,
    min_confidence: float = 0.0,
) -> list[dict[str, Any]]:
    """Return all companies that the given company supplies to (outbound SUPPLIES_TO)."""
    cypher = """
    MATCH (supplier:Company {canonical_name_en: $company})-[r:SUPPLIES_TO]->(customer:Company)
    WHERE coalesce(r.confidence, 1.0) >= $min_confidence
    RETURN
        customer.canonical_name_en AS customer_name_en,
        customer.canonical_name_zh AS customer_name_zh,
        customer.ticker            AS ticker,
        customer.ticker_tw         AS ticker_tw,
        customer.exchange          AS exchange,
        r.component_category       AS component_category,
        r.component_category_zh    AS component_category_zh,
        r.revenue_dependency       AS revenue_dependency,
        r.confidence               AS confidence,
        r.source                   AS source
    ORDER BY r.confidence DESC
    """
    return _to_dict(conn.query(cypher, {
        "company": company_name_en,
        "min_confidence": min_confidence,
    }))


# ── AI 景氣燈號 ────────────────────────────────────────────────────────────────

# ponytail: hand-picked thresholds, modelled on the five official 景氣燈號 colours;
# calibrate against real data once a few months of policy news has accumulated.
_SIGNAL_LEVELS = [(0.4, "red"), (0.15, "yellow-red"), (-0.15, "green"), (-0.4, "yellow-blue")]
_SIGNAL_MIN_EVENTS = 5


def signal_light(score: float | None, events: int) -> str:
    """Red = overheating, green = stable, blue = downturn. Too few events → insufficient_data."""
    if score is None or events < _SIGNAL_MIN_EVENTS:
        return "insufficient_data"
    return next((light for floor, light in _SIGNAL_LEVELS if score >= floor), "blue")


def get_ai_signal(conn: Neo4jConnection, days: int = 30) -> dict[str, Any]:
    """Average outlook of company- and national-policy news over the last `days` days."""
    cypher = """
    MATCH (e:Event)
    WHERE e.category IN ['company_policy', 'national_policy']
      AND datetime(e.published_at) >= datetime() - duration({days: $days})
    RETURN avg(e.sentiment_score) AS score, count(e) AS events
    """
    row = _to_dict(conn.query(cypher, {"days": days}))[0]
    return {"light": signal_light(row["score"], row["events"]), "days": days, **row}


# ── Technology queries ────────────────────────────────────────────────────────

def get_companies_specialising_in(
    conn: Neo4jConnection,
    tech_name_en: str,
    min_confidence: float = 0.0,
) -> list[dict[str, Any]]:
    """
    Return all companies with a SPECIALIZES_IN edge to the given technology.
    Includes expertise_level and market_share_estimate from edge properties.
    """
    cypher = """
    MATCH (c:Company)-[r:SPECIALIZES_IN]->(t:Technology {name_en: $tech_name_en})
    WHERE coalesce(r.confidence, 1.0) >= $min_confidence
    RETURN
        c.canonical_name_en  AS canonical_name_en,
        c.canonical_name_zh  AS canonical_name_zh,
        c.ticker             AS ticker,
        c.ticker_tw          AS ticker_tw,
        c.exchange           AS exchange,
        c.country            AS country,
        r.expertise_level    AS expertise_level,
        r.market_share_estimate AS market_share_estimate,
        r.confidence         AS confidence,
        r.source             AS source
    ORDER BY r.confidence DESC
    """
    return _to_dict(conn.query(cypher, {
        "tech_name_en": tech_name_en,
        "min_confidence": min_confidence,
    }))


def get_technologies_of_company(
    conn: Neo4jConnection,
    company_name_en: str,
) -> list[dict[str, Any]]:
    """Return all technologies a company specialises in."""
    cypher = """
    MATCH (c:Company {canonical_name_en: $company})-[r:SPECIALIZES_IN]->(t:Technology)
    RETURN
        t.name_en    AS name_en,
        t.name_zh    AS name_zh,
        t.domain     AS domain,
        r.confidence AS confidence
    ORDER BY r.confidence DESC
    """
    return _to_dict(conn.query(cypher, {"company": company_name_en}))


# ── Confidence updates ────────────────────────────────────────────────────────

def update_edge_confidence(
    conn: Neo4jConnection,
    from_name_en: str,
    to_name_en: str,
    rel_type: str,
    new_confidence: float,
    new_source: str,
) -> int:
    """
    Update confidence and source on an existing edge (Section 3.3).

    Used when:
    - A user confirms or corrects a relationship (→ source = 'user_confirmed')
    - A second independent source corroborates an edge (→ confidence increases)

    Returns the number of relationships updated (0 = edge not found).
    """
    if not 0.0 <= new_confidence <= 1.0:
        raise ValueError(f"confidence must be in [0, 1], got {new_confidence}")

    cypher = f"""
    MATCH (a {{canonical_name_en: $from_name}})-[r:{rel_type}]->(b {{canonical_name_en: $to_name}})
    SET
        r.confidence = $confidence,
        r.source     = $source
    RETURN count(r) AS updated
    """
    rows = _to_dict(conn.write(cypher, {
        "from_name": from_name_en,
        "to_name": to_name_en,
        "confidence": new_confidence,
        "source": new_source,
    }))
    return rows[0]["updated"] if rows else 0


def find_company_from_display_name(
    conn: Neo4jConnection,
    display_name: str,
) -> str | None:
    """
    Given a display_name like "台積電 (TSMC, 2330.TW)" or "NVIDIA",
    find the matching Company's canonical_name_en by checking whether the
    display_name string contains the company's own identifiers.

    Returns canonical_name_en on match, or None.
    """
    cypher = """
    MATCH (c:Company)
    WHERE
        (size(coalesce(c.canonical_name_en, '')) > 0 AND $dn CONTAINS c.canonical_name_en)
        OR (size(coalesce(c.canonical_name_zh, '')) > 0 AND $dn CONTAINS c.canonical_name_zh)
        OR (size(coalesce(c.ticker_tw, '')) > 0 AND $dn CONTAINS c.ticker_tw)
        OR (size(coalesce(c.ticker, '')) > 0 AND $dn CONTAINS c.ticker)
    RETURN c.canonical_name_en AS canonical_name_en
    ORDER BY size(coalesce(c.canonical_name_en, '')) DESC
    LIMIT 1
    """
    rows = _to_dict(conn.query(cypher, {"dn": display_name}))
    return rows[0]["canonical_name_en"] if rows else None


def adjust_company_edges_for_feedback(
    conn: Neo4jConnection,
    canonical_name_en: str,
    boost: float,
) -> int:
    """
    Adjust confidence on the outgoing supply-chain edges of a company by
    `boost` (positive = thumbs up, negative = thumbs down), clamped to [0, 1].
    Thumbs-down votes also set flagged_for_review = true on the edge.

    Returns the number of edges updated.
    """
    cypher = """
    MATCH (c:Company {canonical_name_en: $name})-[r:SPECIALIZES_IN|SUPPLIES_TO|MANUFACTURES]->()
    SET r.confidence = CASE
          WHEN coalesce(r.confidence, 0.5) + $boost >= 1.0 THEN 1.0
          WHEN coalesce(r.confidence, 0.5) + $boost <= 0.0 THEN 0.0
          ELSE coalesce(r.confidence, 0.5) + $boost
        END,
        r.flagged_for_review = CASE
          WHEN $boost < 0 THEN true
          ELSE coalesce(r.flagged_for_review, false)
        END
    RETURN count(r) AS updated
    """
    rows = _to_dict(conn.write(cypher, {"name": canonical_name_en, "boost": boost}))
    return rows[0]["updated"] if rows else 0


def log_feedback(
    conn: Neo4jConnection,
    company_name: str,
    vote: str,
    question: str,
    timestamp: str,
) -> None:
    """Store a user feedback record as a FeedbackLog node in Neo4j."""
    cypher = """
    CREATE (:FeedbackLog {
        company_name: $company_name,
        vote:         $vote,
        question:     $question,
        timestamp:    $timestamp
    })
    """
    conn.write(cypher, {
        "company_name": company_name,
        "vote": vote,
        "question": question,
        "timestamp": timestamp,
    })


def boost_edge_confidence(
    conn: Neo4jConnection,
    from_name_en: str,
    to_name_en: str,
    rel_type: str,
    boost: float = 0.1,
    ceiling: float = 1.0,
) -> int:
    """
    Increase confidence on an edge by `boost` points, capped at `ceiling`.
    Used when a second source corroborates an existing edge (Section 3.3).
    Returns the number of relationships updated.
    """
    cypher = f"""
    MATCH (a {{canonical_name_en: $from_name}})-[r:{rel_type}]->(b {{canonical_name_en: $to_name}})
    SET r.confidence = min(coalesce(r.confidence, 0.0) + $boost, $ceiling)
    RETURN count(r) AS updated
    """
    rows = _to_dict(conn.write(cypher, {
        "from_name": from_name_en,
        "to_name": to_name_en,
        "boost": boost,
        "ceiling": ceiling,
    }))
    return rows[0]["updated"] if rows else 0
