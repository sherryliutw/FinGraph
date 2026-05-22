"""
Relationship Mapper — pipeline/relationship_mapper.py
======================================================
Takes an ExtractionResult, resolves entity mentions to canonical graph nodes,
upserts all nodes into Neo4j, then creates or updates typed edges.

Edge confidence merge rules (Section 3.3):
- **New edge (ON CREATE):** confidence set to the extraction source value
  (news article = 0.5 default); source_list = [article_url]; date_verified = now.
- **Existing edge (ON MATCH):** confidence boosted by CONFIDENCE_BOOST (0.1),
  capped at 1.0; article_url appended to source_list if not already present;
  date_verified updated to now.

Edge types written:
  TRIGGERED_BY  — Event → Company / Technology / Product
  MANUFACTURES  — Company → Product   (inferred from Product.company field)
  REQUIRES      — Product → Technology (inferred: all techs are linked to all products)
  SPECIALIZES_IN — Company → Technology (from explicit Relationship entries)
  SUPPLIES_TO   — Company → Company  (from explicit Relationship entries)

Usage
-----
    from graph.connection import Neo4jConnection
    from pipeline.entity_resolution import EntityResolver
    from pipeline.relationship_mapper import RelationshipMapper

    with Neo4jConnection() as conn:
        resolver  = EntityResolver(conn)
        mapper    = RelationshipMapper(conn, resolver)
        stats     = mapper.write(extraction_result)
        print(stats)
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from graph.connection import Neo4jConnection
from graph.schema import (
    upsert_company,
    upsert_event,
    upsert_product,
    upsert_sector,
    upsert_technology,
)
from models.extraction import ExtractionResult
from models.nodes import Company, Product, Technology
from models.relationships import ConfidenceSource, RelType, Relationship
from pipeline.entity_resolution import EntityResolver, ResolutionResult

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────

# Default confidence for edges derived from a news article
NEWS_CONFIDENCE: float = 0.5

# Amount to boost an existing edge's confidence on each new corroboration
CONFIDENCE_BOOST: float = 0.1

# Upper bound for confidence accumulation
CONFIDENCE_CEILING: float = 1.0


# ── Stats ─────────────────────────────────────────────────────────────────────

@dataclass
class MappingStats:
    """Counts of nodes and edges written during one mapping run."""

    nodes_upserted: int = 0
    edges_created: int = 0
    edges_updated: int = 0
    entity_resolution_misses: int = 0
    errors: int = 0
    skipped: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return (
            f"MappingStats("
            f"nodes={self.nodes_upserted}, "
            f"edges_created={self.edges_created}, "
            f"edges_updated={self.edges_updated}, "
            f"resolution_misses={self.entity_resolution_misses}, "
            f"errors={self.errors}"
            f")"
        )


# ── Cypher helpers ────────────────────────────────────────────────────────────
#
# Each helper merges an edge and applies ON CREATE / ON MATCH logic so:
#   - new edges get initial confidence + source tracking
#   - existing edges get a confidence boost + updated source list
#
# Returns {"created": bool} so the caller can increment the right counter.

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _merge_edge_result(rows: list[dict[str, Any]]) -> tuple[bool, bool]:
    """
    Extract (was_created, was_matched) from an ON CREATE / ON MATCH query result.
    Returns (True, False) for new edges, (False, True) for updated ones.
    """
    if not rows:
        return False, False
    row = rows[0]
    return bool(row.get("created", 0)), bool(row.get("updated", 0))


def _upsert_edge_event_to_company(
    conn: Neo4jConnection,
    event_url: str,
    company_name_en: str,
    confidence: float,
    source: str,
    article_url: str,
    extra_props: dict[str, Any] | None = None,
) -> tuple[bool, bool]:
    """TRIGGERED_BY edge: Event → Company."""
    ep = extra_props or {}
    ep_set = "".join(f"\n        r.{k} = $ep_{k}," for k in ep)
    cypher = f"""
    MATCH (e:Event {{source_url: $event_url}})
    MATCH (c:Company {{canonical_name_en: $company}})
    MERGE (e)-[r:TRIGGERED_BY]->(c)
    ON CREATE SET
        r.confidence    = $conf,
        r.source        = $source,
        r.source_list   = [$article_url],
        r.date_verified = $now,{ep_set}
        r._created      = 1
    ON MATCH SET
        r.confidence    = CASE WHEN coalesce(r.confidence, 0.0) + $boost >= $ceiling THEN $ceiling ELSE coalesce(r.confidence, 0.0) + $boost END,
        r.source_list   = CASE
            WHEN NOT $article_url IN coalesce(r.source_list, [])
            THEN coalesce(r.source_list, []) + [$article_url]
            ELSE r.source_list END,
        r.date_verified = $now,
        r._created      = 0
    RETURN r._created AS created, 1 - r._created AS updated
    """
    rows = conn.write(cypher, {
        "event_url": event_url, "company": company_name_en,
        "conf": confidence, "source": source, "article_url": article_url,
        "boost": CONFIDENCE_BOOST, "ceiling": CONFIDENCE_CEILING, "now": _now_iso(),
        **{f"ep_{k}": v for k, v in ep.items()},
    })
    return _merge_edge_result(rows)


def _upsert_edge_event_to_technology(
    conn: Neo4jConnection,
    event_url: str,
    tech_name_en: str,
    confidence: float,
    source: str,
    article_url: str,
) -> tuple[bool, bool]:
    """TRIGGERED_BY edge: Event → Technology."""
    cypher = """
    MATCH (e:Event {source_url: $event_url})
    MATCH (t:Technology {name_en: $tech})
    MERGE (e)-[r:TRIGGERED_BY]->(t)
    ON CREATE SET
        r.confidence    = $conf,
        r.source        = $source,
        r.source_list   = [$article_url],
        r.date_verified = $now,
        r._created      = 1
    ON MATCH SET
        r.confidence    = CASE WHEN coalesce(r.confidence, 0.0) + $boost >= $ceiling THEN $ceiling ELSE coalesce(r.confidence, 0.0) + $boost END,
        r.source_list   = CASE
            WHEN NOT $article_url IN coalesce(r.source_list, [])
            THEN coalesce(r.source_list, []) + [$article_url]
            ELSE r.source_list END,
        r.date_verified = $now,
        r._created      = 0
    RETURN r._created AS created, 1 - r._created AS updated
    """
    rows = conn.write(cypher, {
        "event_url": event_url, "tech": tech_name_en,
        "conf": confidence, "source": source, "article_url": article_url,
        "boost": CONFIDENCE_BOOST, "ceiling": CONFIDENCE_CEILING, "now": _now_iso(),
    })
    return _merge_edge_result(rows)


def _upsert_edge_event_to_product(
    conn: Neo4jConnection,
    event_url: str,
    product_name: str,
    product_company: str,
    confidence: float,
    source: str,
    article_url: str,
) -> tuple[bool, bool]:
    """TRIGGERED_BY edge: Event → Product (matched on name + company composite)."""
    cypher = """
    MATCH (e:Event {source_url: $event_url})
    MATCH (p:Product {name: $name, company: $company})
    MERGE (e)-[r:TRIGGERED_BY]->(p)
    ON CREATE SET
        r.confidence    = $conf,
        r.source        = $source,
        r.source_list   = [$article_url],
        r.date_verified = $now,
        r._created      = 1
    ON MATCH SET
        r.confidence    = CASE WHEN coalesce(r.confidence, 0.0) + $boost >= $ceiling THEN $ceiling ELSE coalesce(r.confidence, 0.0) + $boost END,
        r.source_list   = CASE
            WHEN NOT $article_url IN coalesce(r.source_list, [])
            THEN coalesce(r.source_list, []) + [$article_url]
            ELSE r.source_list END,
        r.date_verified = $now,
        r._created      = 0
    RETURN r._created AS created, 1 - r._created AS updated
    """
    rows = conn.write(cypher, {
        "event_url": event_url, "name": product_name, "company": product_company,
        "conf": confidence, "source": source, "article_url": article_url,
        "boost": CONFIDENCE_BOOST, "ceiling": CONFIDENCE_CEILING, "now": _now_iso(),
    })
    return _merge_edge_result(rows)


def _upsert_edge_manufactures(
    conn: Neo4jConnection,
    company_name_en: str,
    product_name: str,
    product_company: str,
    confidence: float,
    source: str,
    article_url: str,
) -> tuple[bool, bool]:
    """MANUFACTURES edge: Company → Product."""
    cypher = """
    MATCH (c:Company {canonical_name_en: $company})
    MATCH (p:Product {name: $name, company: $product_company})
    MERGE (c)-[r:MANUFACTURES]->(p)
    ON CREATE SET
        r.confidence    = $conf,
        r.source        = $source,
        r.source_list   = [$article_url],
        r.date_verified = $now,
        r._created      = 1
    ON MATCH SET
        r.confidence    = CASE WHEN coalesce(r.confidence, 0.0) + $boost >= $ceiling THEN $ceiling ELSE coalesce(r.confidence, 0.0) + $boost END,
        r.source_list   = CASE
            WHEN NOT $article_url IN coalesce(r.source_list, [])
            THEN coalesce(r.source_list, []) + [$article_url]
            ELSE r.source_list END,
        r.date_verified = $now,
        r._created      = 0
    RETURN r._created AS created, 1 - r._created AS updated
    """
    rows = conn.write(cypher, {
        "company": company_name_en, "name": product_name, "product_company": product_company,
        "conf": confidence, "source": source, "article_url": article_url,
        "boost": CONFIDENCE_BOOST, "ceiling": CONFIDENCE_CEILING, "now": _now_iso(),
    })
    return _merge_edge_result(rows)


def _upsert_edge_requires(
    conn: Neo4jConnection,
    product_name: str,
    product_company: str,
    tech_name_en: str,
    confidence: float,
    source: str,
    article_url: str,
) -> tuple[bool, bool]:
    """REQUIRES edge: Product → Technology."""
    cypher = """
    MATCH (p:Product {name: $name, company: $company})
    MATCH (t:Technology {name_en: $tech})
    MERGE (p)-[r:REQUIRES]->(t)
    ON CREATE SET
        r.confidence    = $conf,
        r.source        = $source,
        r.source_list   = [$article_url],
        r.date_verified = $now,
        r._created      = 1
    ON MATCH SET
        r.confidence    = CASE WHEN coalesce(r.confidence, 0.0) + $boost >= $ceiling THEN $ceiling ELSE coalesce(r.confidence, 0.0) + $boost END,
        r.source_list   = CASE
            WHEN NOT $article_url IN coalesce(r.source_list, [])
            THEN coalesce(r.source_list, []) + [$article_url]
            ELSE r.source_list END,
        r.date_verified = $now,
        r._created      = 0
    RETURN r._created AS created, 1 - r._created AS updated
    """
    rows = conn.write(cypher, {
        "name": product_name, "company": product_company, "tech": tech_name_en,
        "conf": confidence, "source": source, "article_url": article_url,
        "boost": CONFIDENCE_BOOST, "ceiling": CONFIDENCE_CEILING, "now": _now_iso(),
    })
    return _merge_edge_result(rows)


def _upsert_edge_specializes_in(
    conn: Neo4jConnection,
    company_name_en: str,
    tech_name_en: str,
    confidence: float,
    source: str,
    article_url: str,
    extra_props: dict[str, Any] | None = None,
) -> tuple[bool, bool]:
    """SPECIALIZES_IN edge: Company → Technology."""
    ep = extra_props or {}
    ep_set = "".join(f"\n        r.{k} = $ep_{k}," for k in ep)
    cypher = f"""
    MATCH (c:Company {{canonical_name_en: $company}})
    MATCH (t:Technology {{name_en: $tech}})
    MERGE (c)-[r:SPECIALIZES_IN]->(t)
    ON CREATE SET
        r.confidence    = $conf,
        r.source        = $source,
        r.source_list   = [$article_url],
        r.date_verified = $now,{ep_set}
        r._created      = 1
    ON MATCH SET
        r.confidence    = CASE WHEN coalesce(r.confidence, 0.0) + $boost >= $ceiling THEN $ceiling ELSE coalesce(r.confidence, 0.0) + $boost END,
        r.source_list   = CASE
            WHEN NOT $article_url IN coalesce(r.source_list, [])
            THEN coalesce(r.source_list, []) + [$article_url]
            ELSE r.source_list END,
        r.date_verified = $now,
        r._created      = 0
    RETURN r._created AS created, 1 - r._created AS updated
    """
    rows = conn.write(cypher, {
        "company": company_name_en, "tech": tech_name_en,
        "conf": confidence, "source": source, "article_url": article_url,
        "boost": CONFIDENCE_BOOST, "ceiling": CONFIDENCE_CEILING, "now": _now_iso(),
        **{f"ep_{k}": v for k, v in ep.items()},
    })
    return _merge_edge_result(rows)


def _upsert_edge_supplies_to(
    conn: Neo4jConnection,
    supplier_name_en: str,
    customer_name_en: str,
    confidence: float,
    source: str,
    article_url: str,
    extra_props: dict[str, Any] | None = None,
) -> tuple[bool, bool]:
    """SUPPLIES_TO edge: Company → Company."""
    ep = extra_props or {}
    ep_set = "".join(f"\n        r.{k} = $ep_{k}," for k in ep)
    cypher = f"""
    MATCH (supplier:Company {{canonical_name_en: $supplier}})
    MATCH (customer:Company {{canonical_name_en: $customer}})
    MERGE (supplier)-[r:SUPPLIES_TO]->(customer)
    ON CREATE SET
        r.confidence    = $conf,
        r.source        = $source,
        r.source_list   = [$article_url],
        r.date_verified = $now,{ep_set}
        r._created      = 1
    ON MATCH SET
        r.confidence    = CASE WHEN coalesce(r.confidence, 0.0) + $boost >= $ceiling THEN $ceiling ELSE coalesce(r.confidence, 0.0) + $boost END,
        r.source_list   = CASE
            WHEN NOT $article_url IN coalesce(r.source_list, [])
            THEN coalesce(r.source_list, []) + [$article_url]
            ELSE r.source_list END,
        r.date_verified = $now,
        r._created      = 0
    RETURN r._created AS created, 1 - r._created AS updated
    """
    rows = conn.write(cypher, {
        "supplier": supplier_name_en, "customer": customer_name_en,
        "conf": confidence, "source": source, "article_url": article_url,
        "boost": CONFIDENCE_BOOST, "ceiling": CONFIDENCE_CEILING, "now": _now_iso(),
        **{f"ep_{k}": v for k, v in ep.items()},
    })
    return _merge_edge_result(rows)


# ── Main mapper class ─────────────────────────────────────────────────────────

class RelationshipMapper:
    """
    Writes one ExtractionResult into Neo4j:
      1. Resolves provisional Company names → canonical nodes (via EntityResolver)
      2. Upserts all nodes (Company, Technology, Product, Sector, Event)
      3. Creates or updates edges with ON CREATE / ON MATCH confidence logic

    Parameters
    ----------
    conn :
        Active Neo4jConnection.
    resolver :
        Initialised EntityResolver (three-tier bilingual resolution).
    news_confidence :
        Default confidence for edges derived from a news article (default 0.5).
    """

    def __init__(
        self,
        conn: Neo4jConnection,
        resolver: EntityResolver,
        news_confidence: float = NEWS_CONFIDENCE,
    ) -> None:
        self._conn = conn
        self._resolver = resolver
        self._news_confidence = news_confidence

    def write(self, result: ExtractionResult) -> MappingStats:
        """
        Write an ExtractionResult to Neo4j.

        Runs entity resolution, upserts all nodes, then writes all edges.
        Never raises — errors are logged and counted in stats.
        """
        stats = MappingStats()
        article_url = result.article_url

        # ── Step 1: resolve company mentions to canonical names ───────────────
        resolved: dict[str, ResolutionResult] = self._resolve_companies(
            result.companies, article_url, stats
        )

        # Build canonical Company objects (provisional → enriched)
        canonical_companies = self._build_canonical_companies(result.companies, resolved)

        # ── Step 2: upsert all nodes ──────────────────────────────────────────
        for company in canonical_companies:
            self._safe(lambda c=company: (upsert_company(self._conn, c), None)[1],
                       f"upsert Company {company.canonical_name_en}", stats)
            stats.nodes_upserted += 1

        for tech in result.technologies:
            self._safe(lambda t=tech: (upsert_technology(self._conn, t), None)[1],
                       f"upsert Technology {tech.name_en}", stats)
            stats.nodes_upserted += 1

        for product in result.products:
            self._safe(lambda p=product: (upsert_product(self._conn, p), None)[1],
                       f"upsert Product {product.name}", stats)
            stats.nodes_upserted += 1

        for sector in result.sectors:
            self._safe(lambda s=sector: (upsert_sector(self._conn, s), None)[1],
                       f"upsert Sector {sector.name_en}", stats)
            stats.nodes_upserted += 1

        for event in result.events:
            self._safe(lambda e=event: (upsert_event(self._conn, e), None)[1],
                       f"upsert Event {event.source_url}", stats)
            stats.nodes_upserted += 1

        # ── Step 3: write edges ───────────────────────────────────────────────

        # 3a. Explicit relationships from ExtractionResult
        #     (TRIGGERED_BY from llm_extraction; any others explicitly set)
        for rel in result.relationships:
            self._write_explicit_relationship(
                rel, resolved, canonical_companies, result, article_url, stats
            )

        # 3b. Infer MANUFACTURES: Company → Product (from Product.company field)
        for product in result.products:
            self._infer_manufactures(product, canonical_companies, article_url, stats)

        # 3c. Infer REQUIRES: Product → Technology
        #     Link every product to every technology in the extraction.
        #     Lower confidence (0.4) — this is a loose association.
        if result.products and result.technologies:
            for product in result.products:
                for tech in result.technologies:
                    self._infer_requires(product, tech, article_url, stats)

        logger.info(
            "RelationshipMapper.write() %s → %s",
            article_url,
            stats,
        )
        return stats

    # ── Entity resolution ─────────────────────────────────────────────────────

    def _resolve_companies(
        self,
        companies: list[Company],
        context: str,
        stats: MappingStats,
    ) -> dict[str, ResolutionResult]:
        """
        Resolve all company mentions in one batch.
        Returns a dict keyed by the provisional canonical_name_en (the mention).
        """
        if not companies:
            return {}

        mentions = [c.canonical_name_en for c in companies]
        try:
            results = self._resolver.resolve_batch(mentions, context=context)
        except Exception as exc:
            logger.error("EntityResolver.resolve_batch failed: %s", exc)
            stats.errors += 1
            return {}

        resolved: dict[str, ResolutionResult] = {}
        for r in results:
            resolved[r.mention] = r
            if not r.resolved:
                stats.entity_resolution_misses += 1
                logger.debug("Entity resolution miss: %r", r.mention)

        return resolved

    @staticmethod
    def _build_canonical_companies(
        companies: list[Company],
        resolved: dict[str, ResolutionResult],
    ) -> list[Company]:
        """
        Enrich provisional Company objects with canonical names from resolution.
        Falls back to the provisional name if resolution failed.
        """
        canonical: list[Company] = []
        seen: set[str] = set()

        for company in companies:
            mention = company.canonical_name_en
            hit = resolved.get(mention)

            if hit and hit.resolved:
                name_en = hit.canonical_name_en or mention
                name_zh = hit.canonical_name_zh or company.canonical_name_zh
                ticker_tw = hit.ticker_tw or company.ticker_tw
                ticker = hit.ticker or company.ticker
            else:
                name_en = mention
                name_zh = company.canonical_name_zh
                ticker_tw = company.ticker_tw
                ticker = company.ticker

            if name_en in seen:
                continue
            seen.add(name_en)

            canonical.append(Company(
                canonical_name_en=name_en,
                canonical_name_zh=name_zh or name_en,
                ticker=ticker,
                ticker_tw=ticker_tw,
                exchange=company.exchange,
                country=company.country,
                aliases_en=[mention] if mention != name_en else [],
            ))

        return canonical

    # ── Edge writers ──────────────────────────────────────────────────────────

    def _write_explicit_relationship(
        self,
        rel: Relationship,
        resolved: dict[str, ResolutionResult],
        canonical_companies: list[Company],
        result: ExtractionResult,
        article_url: str,
        stats: MappingStats,
    ) -> None:
        """Dispatch an explicit Relationship from ExtractionResult to the right writer."""
        # Resolve from_node and to_node to their canonical forms
        from_node = self._resolve_node_id(rel.from_node, resolved)
        to_node = self._resolve_node_id(rel.to_node, resolved)

        confidence = rel.confidence
        source = rel.source.value
        ep = rel.edge_properties

        if rel.rel_type == RelType.TRIGGERED_BY:
            # from_node is an Event (source_url); to_node is Company/Tech/Product
            self._write_triggered_by(
                from_node, to_node, result, confidence, source, article_url, ep, stats
            )

        elif rel.rel_type == RelType.SUPPLIES_TO:
            self._safe(
                lambda: self._count(
                    _upsert_edge_supplies_to(
                        self._conn, from_node, to_node,
                        confidence, source, article_url, ep
                    ), stats
                ),
                f"SUPPLIES_TO {from_node} → {to_node}", stats,
            )

        elif rel.rel_type == RelType.SPECIALIZES_IN:
            self._safe(
                lambda: self._count(
                    _upsert_edge_specializes_in(
                        self._conn, from_node, to_node,
                        confidence, source, article_url, ep
                    ), stats
                ),
                f"SPECIALIZES_IN {from_node} → {to_node}", stats,
            )

        else:
            logger.debug("Skipping unhandled rel type %s in explicit mapper", rel.rel_type)
            stats.skipped.append(f"{rel.rel_type}:{from_node}→{to_node}")

    def _write_triggered_by(
        self,
        event_url: str,
        target_id: str,
        result: ExtractionResult,
        confidence: float,
        source: str,
        article_url: str,
        ep: dict[str, Any],
        stats: MappingStats,
    ) -> None:
        """
        Write a TRIGGERED_BY edge from an Event to the correct target node type.
        Determines node type by checking canonical_companies, technologies, products.
        """
        # Check if target is a Company
        company_names = {c.canonical_name_en for c in result.companies}
        tech_names = {t.name_en for t in result.technologies}
        product_names = {p.name for p in result.products}

        if target_id in company_names:
            self._safe(
                lambda: self._count(
                    _upsert_edge_event_to_company(
                        self._conn, event_url, target_id,
                        confidence, source, article_url, ep
                    ), stats
                ),
                f"TRIGGERED_BY (company) {event_url} → {target_id}", stats,
            )
        elif target_id in tech_names:
            self._safe(
                lambda: self._count(
                    _upsert_edge_event_to_technology(
                        self._conn, event_url, target_id,
                        confidence, source, article_url
                    ), stats
                ),
                f"TRIGGERED_BY (tech) {event_url} → {target_id}", stats,
            )
        elif target_id in product_names:
            # Find the product to get its company field
            product = next((p for p in result.products if p.name == target_id), None)
            if product:
                self._safe(
                    lambda p=product: self._count(
                        _upsert_edge_event_to_product(
                            self._conn, event_url, p.name, p.company,
                            confidence, source, article_url
                        ), stats
                    ),
                    f"TRIGGERED_BY (product) {event_url} → {target_id}", stats,
                )
        else:
            logger.debug(
                "TRIGGERED_BY target %r not found in companies/techs/products — skipping", target_id
            )
            stats.skipped.append(f"TRIGGERED_BY:{event_url}→{target_id}(unknown)")

    def _infer_manufactures(
        self,
        product: Product,
        canonical_companies: list[Company],
        article_url: str,
        stats: MappingStats,
    ) -> None:
        """
        Infer Company -[MANUFACTURES]-> Product from Product.company field.
        Looks for the manufacturer in the canonical_companies list first;
        if not found, skips (the company node may not be in the graph).
        """
        # Match by canonical_name_en
        manufacturer = next(
            (c for c in canonical_companies
             if c.canonical_name_en.lower() == product.company.lower()),
            None,
        )
        if manufacturer is None:
            logger.debug(
                "MANUFACTURES: manufacturer %r for product %r not in this extraction — skipping",
                product.company, product.name,
            )
            stats.skipped.append(f"MANUFACTURES:{product.company}→{product.name}(no manufacturer node)")
            return

        self._safe(
            lambda: self._count(
                _upsert_edge_manufactures(
                    self._conn,
                    manufacturer.canonical_name_en,
                    product.name,
                    product.company,
                    self._news_confidence,
                    ConfidenceSource.NEWS.value,
                    article_url,
                ), stats
            ),
            f"MANUFACTURES {manufacturer.canonical_name_en} → {product.name}", stats,
        )

    def _infer_requires(
        self,
        product: Product,
        tech: Technology,
        article_url: str,
        stats: MappingStats,
    ) -> None:
        """Infer Product -[REQUIRES]-> Technology with reduced confidence (0.4)."""
        self._safe(
            lambda: self._count(
                _upsert_edge_requires(
                    self._conn,
                    product.name,
                    product.company,
                    tech.name_en,
                    confidence=0.4,
                    source=ConfidenceSource.LLM_INFERENCE.value,
                    article_url=article_url,
                ), stats
            ),
            f"REQUIRES {product.name} → {tech.name_en}", stats,
        )

    # ── Utilities ─────────────────────────────────────────────────────────────

    @staticmethod
    def _resolve_node_id(node_id: str, resolved: dict[str, ResolutionResult]) -> str:
        """
        Translate a provisional node identifier to its canonical form.
        For Event nodes (source URLs), returns the id unchanged.
        For Company mentions, returns the canonical_name_en if resolved.
        """
        hit = resolved.get(node_id)
        if hit and hit.resolved and hit.canonical_name_en:
            return hit.canonical_name_en
        return node_id

    def _count(self, result: tuple[bool, bool], stats: MappingStats) -> None:
        created, updated = result
        if created:
            stats.edges_created += 1
        elif updated:
            stats.edges_updated += 1

    def _safe(self, fn, description: str, stats: MappingStats) -> None:
        """Execute fn(), log and count any exception without re-raising."""
        try:
            fn()
        except Exception as exc:
            logger.warning("RelationshipMapper error [%s]: %s", description, exc)
            stats.errors += 1
