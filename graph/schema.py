"""
Neo4j schema definition: constraints, indexes, and node/relationship creation.

Call setup_schema() once at startup (or via CLI) to initialise a fresh database.
All MERGE-based upsert functions are idempotent — safe to call repeatedly.
"""
from __future__ import annotations

import logging
from typing import Any

from graph.connection import Neo4jConnection
from models.nodes import Company, Event, Product, Sector, Technology
from models.relationships import Relationship

logger = logging.getLogger(__name__)


# ── Constraints & Indexes ─────────────────────────────────────────────────────

# Uniqueness constraints — one canonical node per identity key.
# Neo4j automatically creates a backing index for each constraint.
_CONSTRAINTS: list[str] = [
    # TW-listed companies keyed by TWSE/TPEx stock code
    """
    CREATE CONSTRAINT company_ticker_tw_unique IF NOT EXISTS
    FOR (c:Company) REQUIRE c.ticker_tw IS UNIQUE
    """,
    # Global companies keyed by primary exchange ticker (e.g. NVDA, AAPL)
    """
    CREATE CONSTRAINT company_ticker_unique IF NOT EXISTS
    FOR (c:Company) REQUIRE c.ticker IS UNIQUE
    """,
    # Technology nodes keyed by English name (canonical)
    """
    CREATE CONSTRAINT technology_name_en_unique IF NOT EXISTS
    FOR (t:Technology) REQUIRE t.name_en IS UNIQUE
    """,
    # Product nodes keyed by name + company (composite)
    """
    CREATE CONSTRAINT product_name_company_unique IF NOT EXISTS
    FOR (p:Product) REQUIRE (p.name, p.company) IS UNIQUE
    """,
    # Sector nodes keyed by English name
    """
    CREATE CONSTRAINT sector_name_en_unique IF NOT EXISTS
    FOR (s:Sector) REQUIRE s.name_en IS UNIQUE
    """,
    # Events keyed by source URL (one node per article)
    """
    CREATE CONSTRAINT event_source_url_unique IF NOT EXISTS
    FOR (e:Event) REQUIRE e.source_url IS UNIQUE
    """,
]

# Additional indexes for alias-based lookup (Section 3.4).
# aliases_en and aliases_zh are arrays; we index them for fast membership checks.
_INDEXES: list[str] = [
    # Fast bilingual alias lookups (array property index)
    """
    CREATE INDEX company_aliases_en IF NOT EXISTS
    FOR (c:Company) ON (c.aliases_en)
    """,
    """
    CREATE INDEX company_aliases_zh IF NOT EXISTS
    FOR (c:Company) ON (c.aliases_zh)
    """,
    # ticker_tw index (duplicates constraint backing index but explicit for clarity)
    """
    CREATE INDEX company_ticker_tw IF NOT EXISTS
    FOR (c:Company) ON (c.ticker_tw)
    """,
    # canonical name lookups in both languages
    """
    CREATE INDEX company_name_en IF NOT EXISTS
    FOR (c:Company) ON (c.canonical_name_en)
    """,
    """
    CREATE INDEX company_name_zh IF NOT EXISTS
    FOR (c:Company) ON (c.canonical_name_zh)
    """,
    """
    CREATE INDEX technology_name_zh IF NOT EXISTS
    FOR (t:Technology) ON (t.name_zh)
    """,
    # Event lookups by publication date and type
    """
    CREATE INDEX event_published_at IF NOT EXISTS
    FOR (e:Event) ON (e.published_at)
    """,
    """
    CREATE INDEX event_event_type IF NOT EXISTS
    FOR (e:Event) ON (e.event_type)
    """,
]


def setup_schema(conn: Neo4jConnection) -> None:
    """Create all constraints and indexes. Safe to call on an existing database."""
    logger.info("Setting up Neo4j schema constraints and indexes...")
    for ddl in _CONSTRAINTS:
        try:
            conn.write(ddl.strip())
            logger.debug("Applied constraint: %s", ddl.split("\n")[1].strip())
        except Exception as exc:
            logger.warning("Constraint skipped or failed: %s", exc)

    for ddl in _INDEXES:
        try:
            conn.write(ddl.strip())
            logger.debug("Applied index: %s", ddl.split("\n")[1].strip())
        except Exception as exc:
            logger.warning("Index skipped or failed: %s", exc)

    logger.info("Schema setup complete.")


# ── Node creation (MERGE-based upserts) ───────────────────────────────────────

def upsert_company(conn: Neo4jConnection, company: Company) -> None:
    """
    MERGE on the most specific identity key available:
      - ticker_tw if present (TW-listed company)
      - ticker if present (global company)
      - canonical_name_en as last resort
    Then SET all bilingual fields.
    """
    if company.ticker_tw:
        merge_key = "ticker_tw"
        merge_val = company.ticker_tw
    elif company.ticker:
        merge_key = "ticker"
        merge_val = company.ticker
    else:
        merge_key = "canonical_name_en"
        merge_val = company.canonical_name_en

    cypher = f"""
    MERGE (c:Company {{{merge_key}: $merge_val}})
    SET
        c.canonical_name_en  = $canonical_name_en,
        c.canonical_name_zh  = $canonical_name_zh,
        c.ticker             = $ticker,
        c.ticker_tw          = $ticker_tw,
        c.exchange           = $exchange,
        c.market_cap_range   = $market_cap_range,
        c.country            = $country,
        c.aliases_en         = $aliases_en,
        c.aliases_zh         = $aliases_zh,
        c.description_en     = $description_en,
        c.description_zh     = $description_zh
    """
    conn.write(cypher, {
        "merge_val": merge_val,
        "canonical_name_en": company.canonical_name_en,
        "canonical_name_zh": company.canonical_name_zh,
        "ticker": company.ticker,
        "ticker_tw": company.ticker_tw,
        "exchange": company.exchange.value if company.exchange else None,
        "market_cap_range": company.market_cap_range.value,
        "country": company.country,
        "aliases_en": company.aliases_en,
        "aliases_zh": company.aliases_zh,
        "description_en": company.description_en,
        "description_zh": company.description_zh,
    })


def upsert_technology(conn: Neo4jConnection, tech: Technology) -> None:
    """MERGE on name_en (unique). SET all bilingual fields."""
    cypher = """
    MERGE (t:Technology {name_en: $name_en})
    SET
        t.name_zh    = $name_zh,
        t.domain     = $domain,
        t.description = $description
    """
    conn.write(cypher, {
        "name_en": tech.name_en,
        "name_zh": tech.name_zh,
        "domain": tech.domain,
        "description": tech.description,
    })


def upsert_product(conn: Neo4jConnection, product: Product) -> None:
    """MERGE on (name, company) composite key."""
    cypher = """
    MERGE (p:Product {name: $name, company: $company})
    SET
        p.launch_date = $launch_date,
        p.description = $description
    """
    conn.write(cypher, {
        "name": product.name,
        "company": product.company,
        "launch_date": product.launch_date.isoformat() if product.launch_date else None,
        "description": product.description,
    })


def upsert_sector(conn: Neo4jConnection, sector: Sector) -> None:
    """MERGE on name_en."""
    cypher = """
    MERGE (s:Sector {name_en: $name_en})
    SET
        s.name_zh    = $name_zh,
        s.description = $description
    """
    conn.write(cypher, {
        "name_en": sector.name_en,
        "name_zh": sector.name_zh,
        "description": sector.description,
    })


def upsert_event(conn: Neo4jConnection, event: Event) -> None:
    """MERGE on source_url (one Event node per article URL)."""
    cypher = """
    MERGE (e:Event {source_url: $source_url})
    SET
        e.headline       = $headline,
        e.summary        = $summary,
        e.language       = $language,
        e.published_at   = $published_at,
        e.event_type     = $event_type,
        e.sentiment_score = $sentiment_score,
        e.category       = $category
    """
    conn.write(cypher, {
        "source_url": event.source_url,
        "headline": event.headline,
        "summary": event.summary,
        "language": event.language,
        "published_at": event.published_at,
        "event_type": event.event_type.value,
        "sentiment_score": event.sentiment_score,
        "category": event.category.value if event.category else None,
    })


# ── Relationship creation ─────────────────────────────────────────────────────
#
# All edge-upsert functions accept the Relationship model plus the additional
# type-specific edge_properties dict (as stored in Relationship.edge_properties).
# Edges are merged on (from_node, to_node) identity; confidence and source are
# always set, and edge_properties keys are spread onto the relationship node.

def _build_rel_props_setter(edge_props: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """
    Build a SET clause fragment and params dict for arbitrary edge_properties.
    Returns (cypher_fragment, params_dict).
    """
    if not edge_props:
        return "", {}
    lines = [f"    r.{k} = $ep_{k}" for k in edge_props]
    params = {f"ep_{k}": v for k, v in edge_props.items()}
    return "\n" + "\n".join(lines), params


def upsert_relationship(conn: Neo4jConnection, rel: Relationship) -> None:
    """
    Generic relationship upsert. Looks up from/to nodes by canonical_name_en
    (works for Company, Technology, Product, Sector) or source_url (Event).

    For callers that need to target a specific node type pair, use the
    type-specific helpers below — they are more precise and slightly faster.
    """
    ep_setter, ep_params = _build_rel_props_setter(rel.edge_properties)
    cypher = f"""
    MATCH (a {{canonical_name_en: $from_node}})
    MATCH (b {{canonical_name_en: $to_node}})
    MERGE (a)-[r:{rel.rel_type.value}]->(b)
    SET
        r.confidence = $confidence,
        r.source     = $source{ep_setter}
    """
    conn.write(cypher, {
        "from_node": rel.from_node,
        "to_node": rel.to_node,
        "confidence": rel.confidence,
        "source": rel.source.value,
        **ep_params,
    })


def upsert_supplies_to(
    conn: Neo4jConnection,
    supplier_name_en: str,
    customer_name_en: str,
    rel: Relationship,
) -> None:
    ep_setter, ep_params = _build_rel_props_setter(rel.edge_properties)
    cypher = f"""
    MATCH (supplier:Company {{canonical_name_en: $supplier}})
    MATCH (customer:Company {{canonical_name_en: $customer}})
    MERGE (supplier)-[r:SUPPLIES_TO]->(customer)
    SET
        r.confidence = $confidence,
        r.source     = $source{ep_setter}
    """
    conn.write(cypher, {
        "supplier": supplier_name_en,
        "customer": customer_name_en,
        "confidence": rel.confidence,
        "source": rel.source.value,
        **ep_params,
    })


def upsert_specializes_in(
    conn: Neo4jConnection,
    company_name_en: str,
    tech_name_en: str,
    rel: Relationship,
) -> None:
    ep_setter, ep_params = _build_rel_props_setter(rel.edge_properties)
    cypher = f"""
    MATCH (c:Company {{canonical_name_en: $company}})
    MATCH (t:Technology {{name_en: $tech}})
    MERGE (c)-[r:SPECIALIZES_IN]->(t)
    SET
        r.confidence = $confidence,
        r.source     = $source{ep_setter}
    """
    conn.write(cypher, {
        "company": company_name_en,
        "tech": tech_name_en,
        "confidence": rel.confidence,
        "source": rel.source.value,
        **ep_params,
    })


def upsert_triggered_by(
    conn: Neo4jConnection,
    event_source_url: str,
    target_name: str,        # canonical_name_en for Company/Technology, name for Product
    rel: Relationship,
) -> None:
    ep_setter, ep_params = _build_rel_props_setter(rel.edge_properties)
    cypher = f"""
    MATCH (e:Event {{source_url: $source_url}})
    MATCH (target {{canonical_name_en: $target_name}})
    MERGE (e)-[r:TRIGGERED_BY]->(target)
    SET
        r.confidence = $confidence,
        r.source     = $source{ep_setter}
    """
    conn.write(cypher, {
        "source_url": event_source_url,
        "target_name": target_name,
        "confidence": rel.confidence,
        "source": rel.source.value,
        **ep_params,
    })


def upsert_impacts(
    conn: Neo4jConnection,
    event_source_url: str,
    company_name_en: str,
    rel: Relationship,
) -> None:
    ep_setter, ep_params = _build_rel_props_setter(rel.edge_properties)
    cypher = f"""
    MATCH (e:Event {{source_url: $source_url}})
    MATCH (c:Company {{canonical_name_en: $company}})
    MERGE (e)-[r:IMPACTS]->(c)
    SET
        r.confidence = $confidence,
        r.source     = $source{ep_setter}
    """
    conn.write(cypher, {
        "source_url": event_source_url,
        "company": company_name_en,
        "confidence": rel.confidence,
        "source": rel.source.value,
        **ep_params,
    })
