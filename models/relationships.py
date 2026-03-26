"""Pydantic models for Neo4j relationship types (Sections 3.2 – 3.3)."""
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


class RelType(str, Enum):
    SUPPLIES_TO = "SUPPLIES_TO"
    MANUFACTURES = "MANUFACTURES"
    REQUIRES = "REQUIRES"
    SPECIALIZES_IN = "SPECIALIZES_IN"
    COMPETES_WITH = "COMPETES_WITH"
    PARTNERS_WITH = "PARTNERS_WITH"
    BELONGS_TO = "BELONGS_TO"
    TRIGGERED_BY = "TRIGGERED_BY"
    IMPACTS = "IMPACTS"


class ConfidenceSource(str, Enum):
    SUPPLIER_LIST = "supplier_list"
    SEC_FILING = "sec_filing"
    TWSE_FILING = "twse_filing"
    LLM_INFERENCE = "llm_inference"
    USER_CONFIRMED = "user_confirmed"
    NEWS = "news"
    MANUAL = "manual"


class Relationship(BaseModel):
    """
    A typed edge in the knowledge graph.

    `from_node` and `to_node` are canonical identifiers — either
    canonical_name_en for companies/technologies/products, or
    headline+source_url for events.

    `edge_properties` carries relationship-specific fields from Section 3.2
    (e.g. component_category, revenue_dependency, criticality, etc.).
    """

    from_node: str
    to_node: str
    rel_type: RelType
    confidence: float = Field(ge=0.0, le=1.0)
    source: ConfidenceSource
    edge_properties: dict[str, Any] = Field(default_factory=dict)
