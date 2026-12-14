"""
Pydantic request and response models for the FinGraph FastAPI application.
"""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


# ── /query ─────────────────────────────────────────────────────────────────────

class QueryRequest(BaseModel):
    question: str = Field(..., description="Natural language question (any language)")
    min_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    max_hops: int = Field(default=3, ge=1, le=6)
    use_graph: bool = Field(default=True, description="Set False to skip graph traversal (LLM-only)")


class RankedCompany(BaseModel):
    rank: int
    display_name: str
    impact_direction: Literal["positive", "negative", "neutral"]
    impact_magnitude: Literal["high", "medium", "low"]
    confidence: float
    reasoning: str
    graph_path_summary: str | None = None


class QueryResponse(BaseModel):
    question: str
    event_recap: str | None = None
    ranked_companies: list[RankedCompany] = []
    no_results_reason: str | None = None
    graph_candidates_found: int = 0


# ── /upload/supplier-list ──────────────────────────────────────────────────────

class ExtractedEdge(BaseModel):
    supplier_name: str
    customer_name: str
    component_category: str | None = None
    component_category_zh: str | None = None
    confidence: float
    source: str = "uploaded_supplier_list"


class SupplierListResponse(BaseModel):
    filename: str
    edges_extracted: int
    edges_written: int
    edges: list[ExtractedEdge] = []
    warnings: list[str] = []


# ── /pipeline ─────────────────────────────────────────────────────────────────

class PipelineTriggerRequest(BaseModel):
    max_articles_per_source: int | None = Field(
        default=None, ge=1, description="Cap articles per crawler. None = unlimited."
    )
    skip_export: bool = Field(default=True, description="Skip Google Sheets export step")


class PipelineStatsOut(BaseModel):
    articles_crawled: int = 0
    articles_new: int = 0
    articles_deduplicated: int = 0
    extractions_ok: int = 0
    extractions_empty: int = 0
    nodes_upserted: int = 0
    edges_created: int = 0
    edges_updated: int = 0
    mapper_errors: int = 0
    export_ok: bool = False
    errors: list[str] = []


class PipelineTriggerResponse(BaseModel):
    status: Literal["started", "already_running"]
    message: str


class PipelineStatusResponse(BaseModel):
    status: Literal["idle", "running", "completed", "failed"]
    last_run_at: str | None = None
    last_stats: PipelineStatsOut | None = None


# ── /graph/nodes ───────────────────────────────────────────────────────────────

class NodeOut(BaseModel):
    element_id: str | None = None
    labels: list[str] = []
    properties: dict[str, Any] = {}


class NodeBrowseResponse(BaseModel):
    total: int
    page: int
    limit: int
    nodes: list[NodeOut] = []


# ── /graph/edges ───────────────────────────────────────────────────────────────

class EdgeOut(BaseModel):
    element_id: str | None = None
    type: str
    from_node: dict[str, Any] = {}
    to_node: dict[str, Any] = {}
    properties: dict[str, Any] = {}


class EdgeBrowseResponse(BaseModel):
    total: int
    page: int
    limit: int
    edges: list[EdgeOut] = []


# ── /graph/node/{id}/confirm ──────────────────────────────────────────────────

class ConfirmEdgeRequest(BaseModel):
    to_node_id: str = Field(..., description="canonical_name_en of the target node")
    rel_type: str = Field(..., description="Relationship type, e.g. SUPPLIES_TO")
    new_confidence: float = Field(..., ge=0.0, le=1.0)
    action: Literal["confirm", "correct"] = "confirm"


class ConfirmEdgeResponse(BaseModel):
    updated: int
    message: str


# ── /market/prices ─────────────────────────────────────────────────────────────

class PricePoint(BaseModel):
    days: int
    date: str | None = None
    price: float | None = None
    change_pct: float | None = None
    baseline_change_pct: float | None = None
    vs_market_pct: float | None = None


class CompanyPriceMovement(BaseModel):
    canonical_name_en: str
    yf_ticker: str | None = None
    exchange: str | None = None
    baseline_ticker: str | None = None
    base_price: float | None = None
    base_date: str | None = None
    data_points: list[PricePoint] = []
    error: str | None = None


class MarketPricesRequest(BaseModel):
    display_names: list[str] = Field(..., description="Company display_names from query results")
    start_date: str = Field(..., description="Event date to measure from, ISO format YYYY-MM-DD")


class MarketPricesResponse(BaseModel):
    start_date: str
    companies: list[CompanyPriceMovement] = []


# ── /feedback ──────────────────────────────────────────────────────────────────

class FeedbackRequest(BaseModel):
    display_name: str = Field(..., description="Company display_name from query results, e.g. '台積電 (TSMC, 2330.TW)'")
    vote: Literal["up", "down"]
    question: str = Field(default="", description="Original query question (for logging)")


class FeedbackResponse(BaseModel):
    company_found: str | None = None
    edges_adjusted: int
    message: str


# ── /export/sheets ─────────────────────────────────────────────────────────────

class ExportSheetsResponse(BaseModel):
    success: bool
    message: str


# ── /health ────────────────────────────────────────────────────────────────────

class ServiceHealth(BaseModel):
    ok: bool
    detail: str | None = None


class AiSignalResponse(BaseModel):
    light: Literal["red", "yellow-red", "green", "yellow-blue", "blue", "insufficient_data"]
    score: float | None = None
    events: int
    days: int


class HealthResponse(BaseModel):
    status: Literal["healthy", "degraded", "unhealthy"]
    neo4j: ServiceHealth
    ollama: ServiceHealth
    query_llm: ServiceHealth
