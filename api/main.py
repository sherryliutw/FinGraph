"""
FinGraph FastAPI Application — api/main.py
==========================================
Endpoints (REQUIREMENTS.md §6):

  POST /query                      — NL query → ranked companies + reasoning
  POST /upload/supplier-list       — CSV/PDF supplier list → SUPPLIES_TO edges
  POST /pipeline/trigger           — trigger daily ingestion (background)
  GET  /pipeline/status            — last pipeline run status
  GET  /graph/nodes                — paginated node browser (EN/ZH search)
  GET  /graph/edges                — paginated edge browser (type + confidence filter)
  POST /graph/node/{id}/confirm    — update relationship confidence
  POST /export/sheets              — trigger Google Sheets export
  GET  /health                     — Neo4j, Ollama, query-LLM connectivity

Entry point:
    uvicorn api.main:app --reload
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware

from api.models import (
    AiSignalResponse,
    CompanyPriceMovement,
    ConfirmEdgeRequest,
    ConfirmEdgeResponse,
    EdgeBrowseResponse,
    EdgeOut,
    ExportSheetsResponse,
    ExtractedEdge,
    FeedbackRequest,
    FeedbackResponse,
    HealthResponse,
    MarketPricesRequest,
    MarketPricesResponse,
    NodeBrowseResponse,
    NodeOut,
    PipelineStatsOut,
    PipelineStatusResponse,
    PipelineTriggerRequest,
    PipelineTriggerResponse,
    PricePoint,
    QueryRequest,
    QueryResponse,
    RankedCompany,
    ServiceHealth,
    SupplierListResponse,
)
from config.settings import settings
from graph.connection import Neo4jConnection
from graph.queries import (
    get_ai_signal,
    adjust_company_edges_for_feedback,
    find_company_from_display_name,
    get_company_ticker_info,
    log_feedback,
    update_edge_confidence,
)
from pipeline.query import run_query

logger = logging.getLogger(__name__)

# ── Pipeline state — in-memory + persisted to disk so it survives restarts ───

_pipeline_lock = threading.Lock()
_pipeline_state: dict[str, Any] = {
    "status": "idle",          # idle | running | completed | failed
    "last_run_at": None,       # ISO-8601 UTC string
    "last_stats": None,        # PipelineStatsOut dict
}


def _state_file() -> Path:
    return Path(settings.pipeline_state_path)


def _load_pipeline_state() -> None:
    """Read persisted state on startup. A 'running' status from a previous
    process is stale — coerce to 'failed' so the next visitor sees the truth."""
    path = _state_file()
    if not path.exists():
        return
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Could not read pipeline state from %s: %s", path, exc)
        return
    if loaded.get("status") == "running":
        loaded["status"] = "failed"
        last_stats = loaded.get("last_stats") or {}
        errors = list(last_stats.get("errors") or [])
        errors.append("Process restarted while pipeline was running.")
        last_stats["errors"] = errors
        loaded["last_stats"] = last_stats
    _pipeline_state.update(loaded)


def _save_pipeline_state() -> None:
    """Write current state to disk. Caller must hold _pipeline_lock."""
    path = _state_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(_pipeline_state, default=str), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        logger.warning("Could not persist pipeline state to %s: %s", path, exc)


# ── Admin auth dependency ─────────────────────────────────────────────────────

def require_admin(x_admin_token: str | None = Header(default=None)) -> None:
    """Reject the request unless X-Admin-Token matches settings.admin_token.

    When admin_token is empty (dev/local), no check is enforced — useful for
    `uvicorn --reload` and the test suite. In production, set ADMIN_TOKEN in .env.
    """
    expected = settings.admin_token
    if not expected:
        return
    if not x_admin_token or x_admin_token != expected:
        raise HTTPException(status_code=401, detail="Admin token required.")


# ── Application lifespan ──────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    logger.info("FinGraph API starting up")
    _load_pipeline_state()
    yield
    logger.info("FinGraph API shutting down")


app = FastAPI(
    title="FinGraph API",
    description=(
        "Financial knowledge graph for the Taiwan semiconductor supply chain. "
        "Query in Chinese, English, or mixed."
    ),
    version="0.1.0",
    lifespan=lifespan,
)

# CORS — defaults to "*" for local dev. In production set CORS_ORIGINS in .env
# to the dashboard's public origin (e.g. https://fingraph.example.com).
_cors_origins: list[str] = (
    [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    if settings.cors_origins
    else ["*"]
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Helper: strip markdown fences from LLM JSON ───────────────────────────────

def _strip_fences(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\s*```$", "", text, flags=re.MULTILINE)
    return text.strip()


# ── POST /query ───────────────────────────────────────────────────────────────

@app.post("/query", response_model=QueryResponse, tags=["Query"])
def query_endpoint(req: QueryRequest) -> QueryResponse:
    """
    Natural language query (any language). Returns companies impacted by the
    described event, ranked with bilingual names and reasoning chains.
    """
    try:
        result = run_query(
            question=req.question,
            min_confidence=req.min_confidence,
            max_hops=req.max_hops,
            use_graph=req.use_graph,
        )
    except Exception as exc:
        logger.error("Query failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"Query engine error: {exc}")

    ranking = result.get("ranking") or {}
    ranked_raw = ranking.get("ranked_companies") or []

    ranked_companies: list[RankedCompany] = []
    for entry in ranked_raw:
        try:
            ranked_companies.append(RankedCompany(
                rank=entry.get("rank", 0),
                display_name=entry.get("display_name", ""),
                impact_direction=entry.get("impact_direction", "neutral"),
                impact_magnitude=entry.get("impact_magnitude", "low"),
                confidence=float(entry.get("confidence", 0.0)),
                reasoning=entry.get("reasoning", ""),
                graph_path_summary=entry.get("graph_path_summary"),
            ))
        except Exception:
            continue

    return QueryResponse(
        question=req.question,
        event_recap=ranking.get("event_recap"),
        ranked_companies=ranked_companies,
        no_results_reason=ranking.get("no_results_reason"),
        graph_candidates_found=len(result.get("companies") or []),
    )


# ── POST /upload/supplier-list ────────────────────────────────────────────────

def _extract_text_from_csv(content: bytes) -> list[dict[str, str]]:
    """Parse CSV bytes. Returns list of row dicts."""
    text = content.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    return [row for row in reader]


def _extract_text_from_pdf(content: bytes) -> str:
    """Extract all text from a PDF using pypdf."""
    try:
        from pypdf import PdfReader
    except ImportError:
        raise HTTPException(
            status_code=501,
            detail="pypdf not installed. Run: pip install pypdf",
        )
    reader = PdfReader(io.BytesIO(content))
    parts = []
    for page in reader.pages:
        text = page.extract_text()
        if text:
            parts.append(text)
    return "\n".join(parts)


def _llm_extract_supplier_edges(text: str) -> list[dict[str, Any]]:
    """
    Call Ollama (Qwen/Mistral) to extract supplier-customer pairs from
    free-form text. Returns a list of edge dicts.
    """
    import ollama as _ollama

    system = (
        "You are a supply chain relationship extractor specialising in the "
        "Taiwan semiconductor supply chain. Given text from a supplier list "
        "(CSV dump, PDF extract, or table), identify supplier-customer "
        "relationships.\n\n"
        "Output ONLY a JSON array. Each element must have:\n"
        '  "supplier": <supplier company name>,\n'
        '  "customer": <customer company name>,\n'
        '  "component": <component or product category, or null>,\n'
        '  "component_zh": <Chinese translation if available, or null>\n\n'
        "If no clear relationships are found, return an empty array [].\n"
        "No markdown fences, no explanation — only the JSON array."
    )
    user = f"Extract supplier-customer relationships from this text:\n\n{text[:4000]}"

    try:
        response = _ollama.chat(
            model=settings.ollama_model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            options={"temperature": 0.0},
        )
        raw = response["message"]["content"]
        parsed = json.loads(_strip_fences(raw))
        return parsed if isinstance(parsed, list) else []
    except Exception as exc:
        logger.warning("LLM supplier extraction failed: %s", exc)
        return []


def _write_supply_edges(edges_data: list[dict[str, Any]], source_filename: str) -> tuple[int, list[str]]:
    """
    Resolve entities and write SUPPLIES_TO edges to Neo4j.
    Returns (written_count, warnings).
    """
    from graph.schema import upsert_company
    from pipeline.entity_resolution import EntityResolver

    written = 0
    warnings: list[str] = []

    try:
        with Neo4jConnection() as conn:
            resolver = EntityResolver(conn)
            for edge in edges_data:
                supplier_mention = edge.get("supplier", "").strip()
                customer_mention = edge.get("customer", "").strip()
                if not supplier_mention or not customer_mention:
                    continue

                # Resolve supplier
                sup_results = resolver.resolve_batch([supplier_mention], context="supplier list upload")
                sup_res = sup_results[0] if sup_results else None

                # Resolve customer
                cust_results = resolver.resolve_batch([customer_mention], context="supplier list upload")
                cust_res = cust_results[0] if cust_results else None

                sup_name = (sup_res.canonical_name_en if sup_res and sup_res.resolved else supplier_mention)
                cust_name = (cust_res.canonical_name_en if cust_res and cust_res.resolved else customer_mention)

                if not sup_res or not sup_res.resolved:
                    warnings.append(f"Could not resolve supplier: {supplier_mention!r}")
                if not cust_res or not cust_res.resolved:
                    warnings.append(f"Could not resolve customer: {customer_mention!r}")

                cypher = """
                MERGE (sup:Company {canonical_name_en: $sup_name})
                  ON CREATE SET sup.canonical_name_en = $sup_name
                MERGE (cust:Company {canonical_name_en: $cust_name})
                  ON CREATE SET cust.canonical_name_en = $cust_name
                MERGE (sup)-[r:SUPPLIES_TO]->(cust)
                  ON CREATE SET
                    r.confidence         = $confidence,
                    r.source             = $source,
                    r.component_category = $component,
                    r.component_category_zh = $component_zh,
                    r.date_verified      = $now,
                    r.source_list        = [$source_filename]
                  ON MATCH SET
                    r.confidence = CASE
                      WHEN coalesce(r.confidence, 0) + 0.1 >= 1.0 THEN 1.0
                      ELSE coalesce(r.confidence, 0) + 0.1
                    END,
                    r.date_verified = $now,
                    r.source_list   = CASE
                      WHEN $source_filename IN coalesce(r.source_list, [])
                        THEN r.source_list
                      ELSE coalesce(r.source_list, []) + [$source_filename]
                    END
                RETURN r
                """
                conn.write(cypher, {
                    "sup_name": sup_name,
                    "cust_name": cust_name,
                    "confidence": 0.85,
                    "source": "uploaded_supplier_list",
                    "component": edge.get("component"),
                    "component_zh": edge.get("component_zh"),
                    "now": datetime.now(timezone.utc).isoformat(),
                    "source_filename": source_filename,
                })
                written += 1
    except Exception as exc:
        logger.error("write_supply_edges failed: %s", exc)
        warnings.append(f"Database write error: {exc}")

    return written, warnings


@app.post(
    "/upload/supplier-list",
    response_model=SupplierListResponse,
    tags=["Upload"],
    dependencies=[Depends(require_admin)],
)
async def upload_supplier_list(file: UploadFile = File(...)) -> SupplierListResponse:
    """
    Upload a CSV or PDF supplier list.

    CSV: must have columns (case-insensitive): supplier, customer,
         and optionally component / component_category.

    PDF: text is extracted and passed to LLM for relationship parsing.

    Extracted relationships are entity-resolved and written as SUPPLIES_TO
    edges (confidence 0.85) in Neo4j.
    """
    filename = file.filename or "upload"
    content = await file.read()

    ext = filename.rsplit(".", 1)[-1].lower()
    edges_data: list[dict[str, Any]] = []
    warnings: list[str] = []

    if ext == "csv":
        rows = _extract_text_from_csv(content)
        # Normalise column names to lowercase
        for row in rows:
            norm = {k.lower().strip(): v.strip() for k, v in row.items()}
            supplier = norm.get("supplier") or norm.get("supplier_name") or norm.get("supplier name", "")
            customer = (
                norm.get("customer") or norm.get("customer_name")
                or norm.get("customer name") or norm.get("buyer", "")
            )
            component = (
                norm.get("component") or norm.get("component_category")
                or norm.get("product") or norm.get("part", "")
            ) or None
            if supplier and customer:
                edges_data.append({
                    "supplier": supplier,
                    "customer": customer,
                    "component": component,
                    "component_zh": norm.get("component_zh") or norm.get("component_category_zh") or None,
                })
        if not edges_data:
            # CSV format not recognized — fall back to LLM
            text = content.decode("utf-8-sig", errors="replace")
            edges_data = _llm_extract_supplier_edges(text)
            warnings.append("CSV columns not recognized; used LLM extraction fallback.")

    elif ext == "pdf":
        text = _extract_text_from_pdf(content)
        if not text.strip():
            raise HTTPException(status_code=422, detail="Could not extract text from PDF.")
        edges_data = _llm_extract_supplier_edges(text)

    else:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type '.{ext}'. Upload a .csv or .pdf file.",
        )

    # Write to Neo4j
    written, write_warnings = _write_supply_edges(edges_data, filename)
    warnings.extend(write_warnings)

    extracted_edges = [
        ExtractedEdge(
            supplier_name=e.get("supplier", ""),
            customer_name=e.get("customer", ""),
            component_category=e.get("component"),
            component_category_zh=e.get("component_zh"),
            confidence=0.85,
        )
        for e in edges_data
        if e.get("supplier") and e.get("customer")
    ]

    return SupplierListResponse(
        filename=filename,
        edges_extracted=len(extracted_edges),
        edges_written=written,
        edges=extracted_edges,
        warnings=warnings,
    )


# ── POST /pipeline/trigger ────────────────────────────────────────────────────

def _run_pipeline_background(max_articles: int | None, skip_export: bool) -> None:
    """Runs the plain-Python pipeline in a background thread."""
    from pipeline.run import run as pipeline_run

    with _pipeline_lock:
        _pipeline_state["status"] = "running"
        _pipeline_state["last_run_at"] = datetime.now(timezone.utc).isoformat()
        _save_pipeline_state()

    try:
        stats = pipeline_run(
            max_articles_per_source=max_articles,
            skip_export=skip_export,
        )
        with _pipeline_lock:
            _pipeline_state["status"] = "completed"
            _pipeline_state["last_stats"] = PipelineStatsOut(
                articles_crawled=stats.articles_crawled,
                articles_new=stats.articles_new,
                articles_deduplicated=stats.articles_deduplicated,
                extractions_ok=stats.extractions_ok,
                extractions_empty=stats.extractions_empty,
                nodes_upserted=stats.nodes_upserted,
                edges_created=stats.edges_created,
                edges_updated=stats.edges_updated,
                mapper_errors=stats.mapper_errors,
                export_ok=stats.export_ok,
                errors=stats.errors,
            ).model_dump()
            _save_pipeline_state()
    except Exception as exc:
        logger.error("Background pipeline failed: %s", exc)
        with _pipeline_lock:
            _pipeline_state["status"] = "failed"
            _pipeline_state["last_stats"] = PipelineStatsOut(
                errors=[str(exc)]
            ).model_dump()
            _save_pipeline_state()


@app.post(
    "/pipeline/trigger",
    response_model=PipelineTriggerResponse,
    tags=["Pipeline"],
    dependencies=[Depends(require_admin)],
)
def trigger_pipeline(
    req: PipelineTriggerRequest,
    background_tasks: BackgroundTasks,
) -> PipelineTriggerResponse:
    """
    Trigger the daily ingestion pipeline asynchronously.
    Returns immediately; check /pipeline/status for progress.
    Only one run can be active at a time.
    """
    with _pipeline_lock:
        if _pipeline_state["status"] == "running":
            return PipelineTriggerResponse(
                status="already_running",
                message="Pipeline is already running. Check /pipeline/status.",
            )
        _pipeline_state["status"] = "running"
        _save_pipeline_state()

    background_tasks.add_task(
        _run_pipeline_background,
        req.max_articles_per_source,
        req.skip_export,
    )
    return PipelineTriggerResponse(
        status="started",
        message="Pipeline started in background. Poll /pipeline/status for updates.",
    )


# ── GET /pipeline/status ──────────────────────────────────────────────────────

@app.get("/pipeline/status", response_model=PipelineStatusResponse, tags=["Pipeline"])
def pipeline_status() -> PipelineStatusResponse:
    """Return the status of the last (or current) pipeline run."""
    with _pipeline_lock:
        state = dict(_pipeline_state)

    last_stats = state.get("last_stats")
    return PipelineStatusResponse(
        status=state["status"],
        last_run_at=state.get("last_run_at"),
        last_stats=PipelineStatsOut(**last_stats) if last_stats else None,
    )


# ── GET /graph/nodes ──────────────────────────────────────────────────────────

_VALID_NODE_TYPES = {"Company", "Technology", "Product", "Sector", "Event"}


@app.get("/graph/nodes", response_model=NodeBrowseResponse, tags=["Graph"])
def browse_nodes(
    type: str | None = Query(default=None, description="Node label, e.g. Company"),
    search: str | None = Query(default=None, description="Search EN or ZH name"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
) -> NodeBrowseResponse:
    """
    Paginated node browser. Optionally filter by type and search by EN or ZH name.
    """
    if type and type not in _VALID_NODE_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown node type '{type}'. Valid: {sorted(_VALID_NODE_TYPES)}",
        )

    label_clause = f":{type}" if type else ""
    search_clause = ""
    params: dict[str, Any] = {"skip": (page - 1) * limit, "limit": limit}

    if search:
        search_clause = """
        WHERE
            toLower(n.canonical_name_en) CONTAINS toLower($search)
            OR toLower(n.canonical_name_zh) CONTAINS toLower($search)
            OR toLower(n.name_en) CONTAINS toLower($search)
            OR toLower(n.name_zh) CONTAINS toLower($search)
            OR toLower(n.ticker) CONTAINS toLower($search)
            OR toLower(n.ticker_tw) CONTAINS toLower($search)
            OR toLower(n.headline) CONTAINS toLower($search)
        """
        params["search"] = search

    count_cypher = f"MATCH (n{label_clause}) {search_clause} RETURN count(n) AS total"
    data_cypher = f"""
    MATCH (n{label_clause}) {search_clause}
    RETURN
        elementId(n) AS element_id,
        labels(n)    AS labels,
        properties(n) AS props
    ORDER BY
        coalesce(n.canonical_name_en, n.name_en, n.headline, '') ASC
    SKIP $skip LIMIT $limit
    """

    try:
        with Neo4jConnection() as conn:
            count_rows = conn.query(count_cypher, params)
            total = count_rows[0]["total"] if count_rows else 0
            data_rows = conn.query(data_cypher, params)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Neo4j query error: {exc}")

    nodes = [
        NodeOut(
            element_id=str(row["element_id"]),
            labels=list(row["labels"]),
            properties=dict(row["props"]),
        )
        for row in data_rows
    ]
    return NodeBrowseResponse(total=total, page=page, limit=limit, nodes=nodes)


# ── GET /graph/edges ──────────────────────────────────────────────────────────

_VALID_EDGE_TYPES = {
    "SUPPLIES_TO", "MANUFACTURES", "REQUIRES", "SPECIALIZES_IN",
    "COMPETES_WITH", "PARTNERS_WITH", "BELONGS_TO", "TRIGGERED_BY", "IMPACTS",
}


@app.get("/graph/edges", response_model=EdgeBrowseResponse, tags=["Graph"])
def browse_edges(
    type: str | None = Query(default=None, description="Edge type, e.g. SUPPLIES_TO"),
    min_confidence: float = Query(default=0.0, ge=0.0, le=1.0),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
) -> EdgeBrowseResponse:
    """
    Paginated edge browser. Filter by relationship type and minimum confidence.
    """
    if type and type not in _VALID_EDGE_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown edge type '{type}'. Valid: {sorted(_VALID_EDGE_TYPES)}",
        )

    rel_clause = f"[r:{type}]" if type else "[r]"
    params: dict[str, Any] = {
        "min_conf": min_confidence,
        "skip": (page - 1) * limit,
        "limit": limit,
    }

    count_cypher = f"""
    MATCH (a)-{rel_clause}->(b)
    WHERE coalesce(r.confidence, 1.0) >= $min_conf
    RETURN count(r) AS total
    """
    data_cypher = f"""
    MATCH (a)-{rel_clause}->(b)
    WHERE coalesce(r.confidence, 1.0) >= $min_conf
    RETURN
        elementId(r)  AS element_id,
        type(r)       AS rel_type,
        properties(a) AS from_props,
        properties(b) AS to_props,
        properties(r) AS edge_props
    ORDER BY coalesce(r.confidence, 1.0) DESC
    SKIP $skip LIMIT $limit
    """

    try:
        with Neo4jConnection() as conn:
            count_rows = conn.query(count_cypher, params)
            total = count_rows[0]["total"] if count_rows else 0
            data_rows = conn.query(data_cypher, params)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Neo4j query error: {exc}")

    edges = [
        EdgeOut(
            element_id=str(row["element_id"]),
            type=row["rel_type"],
            from_node=dict(row["from_props"]),
            to_node=dict(row["to_props"]),
            properties=dict(row["edge_props"]),
        )
        for row in data_rows
    ]
    return EdgeBrowseResponse(total=total, page=page, limit=limit, edges=edges)


# ── POST /graph/node/{id}/confirm ─────────────────────────────────────────────

@app.post(
    "/graph/node/{node_id}/confirm",
    response_model=ConfirmEdgeResponse,
    tags=["Graph"],
    dependencies=[Depends(require_admin)],
)
def confirm_edge(node_id: str, req: ConfirmEdgeRequest) -> ConfirmEdgeResponse:
    """
    Confirm or correct an edge originating from the node identified by
    `node_id` (its canonical_name_en, URL-encoded).

    Sets the edge confidence to `new_confidence` and marks source as
    'user_confirmed' or 'user_corrected' depending on `action`.
    """
    source_label = "user_confirmed" if req.action == "confirm" else "user_corrected"
    try:
        with Neo4jConnection() as conn:
            updated = update_edge_confidence(
                conn,
                from_name_en=node_id,
                to_name_en=req.to_node_id,
                rel_type=req.rel_type,
                new_confidence=req.new_confidence,
                new_source=source_label,
            )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Neo4j error: {exc}")

    if updated == 0:
        raise HTTPException(
            status_code=404,
            detail=(
                f"No {req.rel_type} edge found from '{node_id}' to '{req.to_node_id}'. "
                "Check canonical_name_en values."
            ),
        )

    return ConfirmEdgeResponse(
        updated=updated,
        message=f"Edge {node_id} -[{req.rel_type}]-> {req.to_node_id} confidence set to {req.new_confidence} ({source_label}).",
    )


# ── POST /market/prices ───────────────────────────────────────────────────────

@app.post("/market/prices", response_model=MarketPricesResponse, tags=["Market"])
def market_prices(req: MarketPricesRequest) -> MarketPricesResponse:
    """
    Fetch post-event stock price movements for a list of companies.

    For each display_name, looks up the company in Neo4j to get its ticker
    and exchange, then fetches closing prices at +1/+3/+7 calendar days after
    start_date via yfinance. Returns % change vs price on start_date and vs
    the relevant market baseline (^TWII for TW stocks, ^GSPC for US stocks).
    """
    from crawlers.market_data import fetch_price_movements

    # Resolve display_names → Neo4j company records
    company_records: list[dict[str, Any]] = []
    try:
        with Neo4jConnection() as conn:
            for dn in req.display_names:
                name = find_company_from_display_name(conn, dn)
                if not name:
                    company_records.append({"canonical_name_en": dn, "error": "not found in graph"})
                    continue
                info = get_company_ticker_info(conn, name)
                if info:
                    company_records.append(info)
                else:
                    company_records.append({"canonical_name_en": name, "error": "no ticker info"})
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Neo4j lookup error: {exc}")

    # Fetch price movements via yfinance
    raw_results = fetch_price_movements(company_records, req.start_date)

    companies: list[CompanyPriceMovement] = []
    for r in raw_results:
        data_points = [
            PricePoint(
                days=dp["days"],
                date=dp.get("date"),
                price=dp.get("price"),
                change_pct=dp.get("change_pct"),
                baseline_change_pct=dp.get("baseline_change_pct"),
                vs_market_pct=dp.get("vs_market_pct"),
            )
            for dp in r.get("data_points", [])
        ]
        companies.append(CompanyPriceMovement(
            canonical_name_en=r.get("canonical_name_en", "?"),
            yf_ticker=r.get("ticker") or r.get("yf_ticker"),
            exchange=r.get("exchange"),
            baseline_ticker=r.get("baseline_ticker"),
            base_price=r.get("base_price"),
            base_date=r.get("base_date"),
            data_points=data_points,
            error=r.get("error"),
        ))

    return MarketPricesResponse(start_date=req.start_date, companies=companies)


# ── POST /feedback ────────────────────────────────────────────────────────────

@app.post("/feedback", response_model=FeedbackResponse, tags=["Query"])
def submit_feedback(req: FeedbackRequest) -> FeedbackResponse:
    """
    Submit thumbs-up or thumbs-down feedback on a ranked company result.

    - thumbs up  (+0.1): boosts confidence on the company's outgoing supply-chain edges
    - thumbs down (-0.1): penalises confidence and flags edges for review

    Feedback is also logged as a FeedbackLog node in Neo4j for history analysis.
    """
    boost = 0.1 if req.vote == "up" else -0.1
    try:
        with Neo4jConnection() as conn:
            company_name = find_company_from_display_name(conn, req.display_name)
            if not company_name:
                return FeedbackResponse(
                    company_found=None,
                    edges_adjusted=0,
                    message=f"Company not found in graph for display_name: {req.display_name!r}",
                )
            edges_adjusted = adjust_company_edges_for_feedback(conn, company_name, boost)
            log_feedback(
                conn,
                company_name=company_name,
                vote=req.vote,
                question=req.question,
                timestamp=datetime.now(timezone.utc).isoformat(),
            )
    except Exception as exc:
        logger.error("Feedback submission failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"Feedback error: {exc}")

    direction = "boosted" if req.vote == "up" else "penalised"
    return FeedbackResponse(
        company_found=company_name,
        edges_adjusted=edges_adjusted,
        message=f"{company_name}: {edges_adjusted} edge(s) {direction} by {abs(boost):.1f}.",
    )


# ── POST /export/sheets ───────────────────────────────────────────────────────

@app.post(
    "/export/sheets",
    response_model=ExportSheetsResponse,
    tags=["Export"],
    dependencies=[Depends(require_admin)],
)
def export_sheets() -> ExportSheetsResponse:
    """
    Trigger a manual Google Sheets backup export.
    Requires GOOGLE_SERVICE_ACCOUNT_JSON and GOOGLE_SHEETS_SPREADSHEET_ID in .env.
    """
    if not settings.google_service_account_json or not settings.google_sheets_spreadsheet_id:
        raise HTTPException(
            status_code=501,
            detail=(
                "Google Sheets export not configured. "
                "Set GOOGLE_SERVICE_ACCOUNT_JSON and GOOGLE_SHEETS_SPREADSHEET_ID in .env."
            ),
        )
    try:
        from graph.export import export_to_sheets
        with Neo4jConnection() as conn:
            export_to_sheets(conn)
        return ExportSheetsResponse(success=True, message="Google Sheets export completed.")
    except ImportError:
        raise HTTPException(status_code=501, detail="graph.export not yet implemented.")
    except Exception as exc:
        logger.error("Sheets export failed: %s", exc)
        raise HTTPException(status_code=500, detail=f"Export failed: {exc}")


# ── GET /signal ───────────────────────────────────────────────────────────────

@app.get("/signal", response_model=AiSignalResponse, tags=["Graph"])
def ai_signal(days: int = Query(default=30, ge=1, le=365)) -> AiSignalResponse:
    """AI 景氣燈號: average outlook of recent company- and national-policy news."""
    try:
        with Neo4jConnection() as conn:
            return AiSignalResponse(**get_ai_signal(conn, days))
    except Exception as exc:
        logger.error("AI signal query failed: %s", exc)
        raise HTTPException(status_code=503, detail="Could not read the AI signal.")


# ── GET /health ────────────────────────────────────────────────────────────────

@app.get("/health", response_model=HealthResponse, tags=["System"])
def health_check() -> HealthResponse:
    """
    Check connectivity to Neo4j, Ollama, and the configured query LLM.
    Returns 200 even if some services are degraded (check the response body).
    """
    # Neo4j
    neo4j_health: ServiceHealth
    try:
        with Neo4jConnection() as conn:
            ok = conn.is_healthy()
        neo4j_health = ServiceHealth(ok=ok, detail=None if ok else "verify_connectivity failed")
    except Exception as exc:
        neo4j_health = ServiceHealth(ok=False, detail=str(exc))

    # Ollama
    ollama_health: ServiceHealth
    try:
        resp = httpx.get(f"{settings.ollama_base_url}/api/tags", timeout=5.0)
        ollama_health = ServiceHealth(
            ok=resp.status_code == 200,
            detail=None if resp.status_code == 200 else f"HTTP {resp.status_code}",
        )
    except Exception as exc:
        ollama_health = ServiceHealth(ok=False, detail=str(exc))

    # Query LLM (key presence only — avoid wasting tokens on a real API call)
    provider = settings.llm_provider.lower()
    if provider == "anthropic":
        key_present = bool(settings.anthropic_api_key)
        llm_detail = (
            f"Anthropic ({settings.anthropic_model})"
            if key_present
            else "ANTHROPIC_API_KEY not set"
        )
    else:
        key_present = bool(settings.openai_api_key)
        llm_detail = (
            f"OpenAI ({settings.query_llm_model})"
            if key_present
            else "OPENAI_API_KEY not set"
        )
    query_llm_health = ServiceHealth(ok=key_present, detail=llm_detail)

    all_ok = neo4j_health.ok and ollama_health.ok and query_llm_health.ok
    some_ok = neo4j_health.ok or ollama_health.ok or query_llm_health.ok
    status: Literal["healthy", "degraded", "unhealthy"] = (
        "healthy" if all_ok else ("degraded" if some_ok else "unhealthy")
    )

    return HealthResponse(
        status=status,
        neo4j=neo4j_health,
        ollama=ollama_health,
        query_llm=query_llm_health,
    )
