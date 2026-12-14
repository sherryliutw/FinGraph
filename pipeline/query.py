"""
Query Engine CLI — pipeline/query.py
=====================================
Implements the query flow (REQUIREMENTS.md §5.2):

  1. Intent parsing   — LLM parses the user's question (any language)
                        into graph traversal entry points (technologies, companies)
  2. Graph traversal  — Cypher queries follow edges from entry points to
                        impacted Taiwan supply chain companies
  3. Ranking + explain — LLM ranks discovered companies by impact
                        likelihood and generates bilingual reasoning chains

LLM provider is configurable via LLM_PROVIDER in .env (openai | anthropic).
Default: openai (gpt-4o-mini).

Usage
-----
    # Interactive mode
    python -m pipeline.query

    # Single question (non-interactive)
    python -m pipeline.query "NVIDIA發表新GPU，哪些台灣公司會受惠？"
    python -m pipeline.query "Google launched new AI glasses. Which Taiwan companies benefit?"

    # Options
    python -m pipeline.query --min-confidence 0.3 --max-hops 4 "..."
    python -m pipeline.query --no-graph       # skip graph traversal (LLM-only mode)
    python -m pipeline.query --debug          # verbose logging
"""
from __future__ import annotations

import json
import logging
import re
import sys
from typing import Any

from config.settings import settings
from extraction.prompts_query import (
    INTENT_PARSING_SYSTEM,
    RANKING_EXPLANATION_SYSTEM,
    build_intent_parsing_prompt,
    build_ranking_explanation_prompt,
)
from graph.connection import Neo4jConnection
from graph.queries import (
    find_company_by_alias,
    get_companies_specialising_in,
    get_suppliers_of_company,
    traverse_event_to_companies,
    traverse_event_to_companies_via_technology,
)

logger = logging.getLogger(__name__)


# ── LLM API wrapper (provider-agnostic) ──────────────────────────────────────

def _call_llm(system: str, user: str) -> str:
    """
    Send a request to the configured LLM provider and return the reply text.
    Provider is set by LLM_PROVIDER in .env: "openai" (default) or "anthropic".
    """
    provider = settings.llm_provider.lower()

    if provider == "anthropic":
        import anthropic as _anthropic
        client = _anthropic.Anthropic(api_key=settings.anthropic_api_key)
        message = client.messages.create(
            model=settings.anthropic_model,
            max_tokens=2048,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        return message.content[0].text

    # Default: OpenAI
    import openai as _openai
    client = _openai.OpenAI(api_key=settings.openai_api_key)
    response = client.chat.completions.create(
        model=settings.query_llm_model,
        max_tokens=2048,
        temperature=0.0,
        messages=[
            {"role": "system", "content": system},
            {"role": "user",   "content": user},
        ],
    )
    return response.choices[0].message.content


# ── JSON parsing helpers ──────────────────────────────────────────────────────

def _strip_fences(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\s*```$", "", text, flags=re.MULTILINE)
    return text.strip()


def _parse_json_object(text: str) -> dict[str, Any] | None:
    clean = _strip_fences(text)
    try:
        parsed = json.loads(clean)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError as exc:
        logger.debug("JSON parse failed: %s\nRaw: %r", exc, clean[:400])
        return None


# ── Step 1: Intent parsing ────────────────────────────────────────────────────

def parse_intent(question: str) -> dict[str, Any] | None:
    """
    Call Claude Sonnet to parse the user's question into structured intent.
    Returns the parsed dict, or None on failure.
    """
    user_prompt = build_intent_parsing_prompt(question)
    try:
        raw = _call_llm(INTENT_PARSING_SYSTEM, user_prompt)
    except Exception as exc:
        logger.error("LLM intent parsing call failed: %s", exc)
        return None

    result = _parse_json_object(raw)
    if result is None:
        logger.warning("Could not parse intent response. Raw: %r", raw[:300])
    return result


# ── Step 2: Graph traversal ───────────────────────────────────────────────────

def _deduplicate_companies(companies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicate by canonical_name_en, keeping highest path_confidence."""
    seen: dict[str, dict[str, Any]] = {}
    for c in companies:
        key = c.get("canonical_name_en") or c.get("name_en") or ""
        if not key:
            continue
        existing = seen.get(key)
        new_conf = c.get("path_confidence") or c.get("confidence") or 0.0
        if existing is None:
            seen[key] = c
        else:
            old_conf = existing.get("path_confidence") or existing.get("confidence") or 0.0
            if new_conf > old_conf:
                seen[key] = c
    return list(seen.values())


def traverse_graph(
    intent: dict[str, Any],
    conn: Neo4jConnection,
    min_confidence: float = 0.0,
    max_hops: int = 3,
) -> list[dict[str, Any]]:
    """
    Multi-path graph traversal using parsed intent.

    Traversal strategies (run all, then deduplicate results):

    A. Technology-driven: for each technology in the intent, find companies
       that SPECIALIZES_IN that technology or SUPPLIES_TO companies that do.

    B. Company-driven: for each demand company (e.g. NVIDIA, Google), find
       their existing Event nodes in Neo4j and traverse outward, OR look up
       direct SUPPLIES_TO relationships.

    Returns a flat, deduplicated list of company dicts with path metadata.
    """
    all_companies: list[dict[str, Any]] = []

    # ── Path A: technology-driven ─────────────────────────────────────────────
    technologies = intent.get("technologies") or []
    for tech in technologies:
        tech_name = tech.get("name_en", "").strip()
        if not tech_name:
            continue
        try:
            results = traverse_event_to_companies_via_technology(
                conn, tech_name, min_confidence=min_confidence
            )
            for r in results:
                r["traversal_path"] = f"Technology({tech_name}) → SPECIALIZES_IN/SUPPLIES_TO → Company"
                r["path_confidence"] = r.get("confidence", 0.0)
            all_companies.extend(results)
            logger.debug("Tech '%s': %d companies found", tech_name, len(results))
        except Exception as exc:
            logger.debug("Tech traversal failed for '%s': %s", tech_name, exc)

    # ── Path B: company-driven (SUPPLIES_TO from demand companies) ────────────
    demand_companies = intent.get("demand_companies") or []
    for demand in demand_companies:
        mention = demand.get("canonical_name_en") or demand.get("mention") or ""
        if not mention:
            continue
        try:
            # Look up the company in the graph by alias
            matches = find_company_by_alias(conn, mention)
            if not matches:
                # Try the ticker
                ticker = demand.get("ticker")
                if ticker:
                    matches = find_company_by_alias(conn, ticker)

            for match in matches:
                # Find all events associated with this demand company
                # and traverse outward from those events
                name_en = match.get("canonical_name_en", "")

                # Walk the curated backbone: who supplies this demand company?
                for s in get_suppliers_of_company(conn, name_en, min_confidence):
                    if not s.get("supplier_name_en"):
                        continue
                    all_companies.append({
                        "canonical_name_en": s["supplier_name_en"],
                        "canonical_name_zh": s.get("supplier_name_zh"),
                        "ticker": s.get("ticker"),
                        "ticker_tw": s.get("ticker_tw"),
                        "exchange": s.get("exchange"),
                        "path_confidence": s.get("confidence") or 0.0,
                        "traversal_path": f"Company → SUPPLIES_TO → {name_en}",
                    })

                event_cypher = """
                MATCH (e:Event)-[:TRIGGERED_BY]->(c:Company {canonical_name_en: $name})
                RETURN e.source_url AS source_url
                LIMIT 20
                """
                event_rows = conn.query(event_cypher, {"name": name_en})
                for event_row in event_rows:
                    url = event_row.get("source_url")
                    if not url:
                        continue
                    try:
                        chain = traverse_event_to_companies(
                            conn, url,
                            min_confidence=min_confidence,
                            max_hops=max_hops,
                        )
                        for r in chain:
                            r["traversal_path"] = (
                                f"Event(via {name_en}) → TRIGGERED_BY → … → Company"
                            )
                            r["path_confidence"] = r.get("path_confidence", 0.0)
                        all_companies.extend(chain)
                    except Exception as exc:
                        logger.debug("Event traversal failed for %s: %s", url, exc)
        except Exception as exc:
            logger.debug("Company lookup failed for '%s': %s", mention, exc)

    # ── Path C: direct alias lookup for supply chain companies in intent ───────
    # Sometimes the user's question names a Taiwan company directly
    # (e.g. "TSMC的新製程"). Surface those as high-confidence hits.
    for demand in demand_companies:
        ticker = demand.get("ticker")
        if ticker and ticker.isdigit():  # TWSE code → Taiwan company
            try:
                matches = find_company_by_alias(conn, ticker)
                for m in matches:
                    m["path_confidence"] = 0.9
                    m["traversal_path"] = "Direct mention in question"
                all_companies.extend(matches)
            except Exception as exc:
                logger.debug("Direct alias lookup failed for '%s': %s", ticker, exc)

    deduplicated = _deduplicate_companies(all_companies)
    logger.info(
        "Graph traversal: %d raw candidates → %d unique companies",
        len(all_companies), len(deduplicated),
    )
    return deduplicated


# ── Step 3: Ranking and explanation ──────────────────────────────────────────

def rank_and_explain(
    question: str,
    event_summary: str,
    companies: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """
    Call Claude Sonnet to rank discovered companies and generate reasoning.
    Returns the parsed ranking dict, or None on failure.
    """
    user_prompt = build_ranking_explanation_prompt(
        question=question,
        event_summary=event_summary,
        companies=companies,
    )
    try:
        raw = _call_llm(RANKING_EXPLANATION_SYSTEM, user_prompt)
    except Exception as exc:
        logger.error("LLM ranking call failed: %s", exc)
        return None

    result = _parse_json_object(raw)
    if result is None:
        logger.warning("Could not parse ranking response. Raw: %r", raw[:300])
    return result


# ── Output formatting ─────────────────────────────────────────────────────────

_IMPACT_ICONS = {
    "positive": "▲",
    "negative": "▼",
    "neutral":  "─",
}

_MAGNITUDE_LABELS = {
    "high":   "★★★",
    "medium": "★★ ",
    "low":    "★  ",
}


def _format_results(ranking: dict[str, Any], question: str) -> str:
    """Format the Claude ranking response as readable terminal output."""
    lines: list[str] = []
    sep = "─" * 70

    lines.append(sep)
    lines.append(f"  Query  : {question}")
    recap = ranking.get("event_recap", "")
    if recap:
        lines.append(f"  Event  : {recap}")
    lines.append(sep)

    no_results = ranking.get("no_results_reason")
    if no_results:
        lines.append(f"\n  No companies found: {no_results}\n")
        return "\n".join(lines)

    ranked = ranking.get("ranked_companies") or []
    if not ranked:
        lines.append("\n  No companies returned by the ranking model.\n")
        return "\n".join(lines)

    for entry in ranked:
        rank          = entry.get("rank", "?")
        display_name  = entry.get("display_name", "(unknown)")
        direction     = entry.get("impact_direction", "neutral")
        magnitude     = entry.get("impact_magnitude", "low")
        confidence    = entry.get("confidence", 0.0)
        reasoning     = entry.get("reasoning", "")
        path_summary  = entry.get("graph_path_summary", "")

        icon  = _IMPACT_ICONS.get(direction, "─")
        stars = _MAGNITUDE_LABELS.get(magnitude, "★  ")

        lines.append(f"\n  #{rank}  {icon} {display_name}  {stars}  (conf: {confidence:.2f})")
        if reasoning:
            # Wrap reasoning at ~65 chars
            words = reasoning.split()
            line_buf: list[str] = []
            char_count = 0
            for word in words:
                if char_count + len(word) + 1 > 65:
                    lines.append("      " + " ".join(line_buf))
                    line_buf = [word]
                    char_count = len(word)
                else:
                    line_buf.append(word)
                    char_count += len(word) + 1
            if line_buf:
                lines.append("      " + " ".join(line_buf))
        if path_summary:
            lines.append(f"      Path: {path_summary}")

    lines.append(f"\n{sep}")
    lines.append(f"  {len(ranked)} companies ranked  |  confidence threshold: graph data")
    lines.append(sep)
    return "\n".join(lines)


# ── Main query function ───────────────────────────────────────────────────────

def run_query(
    question: str,
    min_confidence: float = 0.0,
    max_hops: int = 3,
    use_graph: bool = True,
    verbose: bool = False,
) -> dict[str, Any]:
    """
    Execute the full query flow for one question.

    Returns a dict with keys:
      intent, companies, ranking, formatted_output
    """
    if verbose:
        logging.basicConfig(level=logging.DEBUG, format="%(levelname)s %(name)s: %(message)s")
    else:
        logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    result: dict[str, Any] = {
        "question": question,
        "intent": None,
        "companies": [],
        "ranking": None,
        "formatted_output": "",
    }

    # ── Step 1: parse intent ─────────────────────────────────────────────────
    provider_label = f"{settings.llm_provider.upper()} ({settings.query_llm_model if settings.llm_provider == 'openai' else settings.anthropic_model})"
    print(f"  [1/3] Parsing intent with {provider_label}…", flush=True)
    intent = parse_intent(question)
    if intent is None:
        print("  ERROR: Intent parsing failed — cannot proceed.")
        return result
    result["intent"] = intent

    event_summary = intent.get("event_summary", question)
    techs = [t.get("name_en") for t in (intent.get("technologies") or []) if t.get("name_en")]
    demands = [c.get("canonical_name_en") or c.get("mention")
               for c in (intent.get("demand_companies") or [])]

    print(f"  Event  : {event_summary}")
    print(f"  Techs  : {', '.join(techs) or '(none identified)'}")
    print(f"  Demand : {', '.join(filter(None, demands)) or '(none identified)'}")
    print()

    # ── Step 2: graph traversal ──────────────────────────────────────────────
    companies: list[dict[str, Any]] = []
    if use_graph:
        print("  [2/3] Traversing knowledge graph…", flush=True)
        try:
            with Neo4jConnection() as conn:
                companies = traverse_graph(
                    intent, conn,
                    min_confidence=min_confidence,
                    max_hops=max_hops,
                )
        except Exception as exc:
            print(f"  WARNING: Graph traversal failed ({exc}) — proceeding with LLM-only ranking.")
            logger.error("Graph traversal error: %s", exc)
    else:
        print("  [2/3] Graph traversal skipped (--no-graph).")

    result["companies"] = companies
    print(f"  Found  : {len(companies)} candidate companies in graph")
    print()

    # ── Step 3: rank and explain ─────────────────────────────────────────────
    print(f"  [3/3] Ranking and explaining with {provider_label}…", flush=True)
    ranking = rank_and_explain(question, event_summary, companies)
    if ranking is None:
        print("  ERROR: Ranking failed.")
        return result

    result["ranking"] = ranking
    formatted = _format_results(ranking, question)
    result["formatted_output"] = formatted
    return result


# ── CLI entry point ───────────────────────────────────────────────────────────

def _interactive_loop(args) -> None:
    """Run an interactive query REPL."""
    print("FinGraph Query Engine  (type 'quit' or Ctrl-C to exit)")
    print("Ask in Chinese, English, or mixed.\n")
    while True:
        try:
            question = input("Query> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye.")
            break
        if not question:
            continue
        if question.lower() in {"quit", "exit", "q"}:
            break
        result = run_query(
            question,
            min_confidence=args.min_confidence,
            max_hops=args.max_hops,
            use_graph=not args.no_graph,
            verbose=args.debug,
        )
        print(result["formatted_output"])
        print()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="FinGraph query engine — find Taiwan supply chain companies impacted by an event",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python -m pipeline.query "NVIDIA發表新GPU，哪些台灣公司會受惠？"
  python -m pipeline.query "Google launched new AI glasses. Which Taiwan companies benefit?"
  python -m pipeline.query --min-confidence 0.4 --max-hops 4 "蘋果新iPhone供應商？"
  python -m pipeline.query   # interactive mode
""",
    )
    parser.add_argument(
        "question",
        nargs="?",
        default=None,
        help="Question to answer (omit for interactive mode)",
    )
    parser.add_argument(
        "--min-confidence",
        type=float,
        default=0.0,
        metavar="F",
        help="Minimum edge confidence for graph traversal (default: 0.0)",
    )
    parser.add_argument(
        "--max-hops",
        type=int,
        default=3,
        metavar="N",
        help="Maximum graph traversal hops (default: 3)",
    )
    parser.add_argument(
        "--no-graph",
        action="store_true",
        help="Skip graph traversal — rely on Claude's knowledge only",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable verbose debug logging",
    )
    args = parser.parse_args()

    if args.question:
        result = run_query(
            args.question,
            min_confidence=args.min_confidence,
            max_hops=args.max_hops,
            use_graph=not args.no_graph,
            verbose=args.debug,
        )
        print(result["formatted_output"])
        sys.exit(0 if result["ranking"] is not None else 1)
    else:
        _interactive_loop(args)
