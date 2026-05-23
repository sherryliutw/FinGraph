"""
Three-tier Bilingual Entity Resolution  (pipeline/entity_resolution.py)
========================================================================
Resolves raw entity mentions (Chinese, English, or mixed) to canonical
Company nodes in Neo4j. Implements Section 3.4 of REQUIREMENTS.md.

Tier 1 — TWSE dictionary (in-memory, loaded from CSV + EN overrides)
    Confidence 0.95 · exact + normalised match · ~1,900 TW + 15 global
Tier 2 — Neo4j alias table
    Confidence 0.90 · queries aliases_en[], aliases_zh[], ticker, ticker_tw
Tier 3 — Mistral 7B via Ollama (LLM fallback, batch)
    Confidence 0.70 · batch call to minimise LLM round-trips
    · newly discovered aliases are written back to Neo4j and the in-memory
      index so subsequent lookups hit tier 1/2.

Usage
-----
    from graph.connection import Neo4jConnection
    from pipeline.entity_resolution import EntityResolver

    with Neo4jConnection() as conn:
        resolver = EntityResolver(conn)
        results = resolver.resolve_batch(
            ["台積電", "the iPhone maker", "NVDA", "東芝"],
            context="NVIDIA buys AI chips from Taiwan foundries",
        )
        for r in results:
            print(r)
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import ollama

from config.settings import settings
from graph.connection import Neo4jConnection
from graph.queries import find_company_by_alias
from graph.seed import (
    CSV_PATH,
    _GLOBAL_COMPANIES,
    _TW_EN_OVERRIDES,
    _load_csv,
)

logger = logging.getLogger(__name__)

# ── Confidence constants ───────────────────────────────────────────────────────

CONFIDENCE_TIER1 = 0.95   # TWSE dictionary (authoritative)
CONFIDENCE_TIER2 = 0.90   # Neo4j alias table (accumulated)
CONFIDENCE_TIER3 = 0.70   # LLM inference (uncertain)


# ── Result types ──────────────────────────────────────────────────────────────

class ResolutionTier(str, Enum):
    TWSE_DICT    = "twse_dict"      # tier 1
    NEO4J_ALIAS  = "neo4j_alias"    # tier 2
    LLM_FALLBACK = "llm_fallback"   # tier 3
    UNRESOLVED   = "unresolved"


@dataclass
class ResolutionResult:
    mention: str
    resolved: bool

    canonical_name_en: str | None = None
    canonical_name_zh: str | None = None
    ticker_tw: str | None = None    # TWSE/TPEx code, e.g. "2330"
    ticker: str | None = None       # exchange ticker, e.g. "TSM"

    tier: ResolutionTier = ResolutionTier.UNRESOLVED
    confidence: float = 0.0

    def __str__(self) -> str:
        if not self.resolved:
            return f"[UNRESOLVED] {self.mention!r}"
        label = self.canonical_name_en or self.canonical_name_zh or "?"
        id_ = self.ticker_tw or self.ticker or "?"
        return (
            f"[{self.tier.value.upper()}:{self.confidence:.2f}] "
            f"{self.mention!r} → {label} ({id_})"
        )


# ── Tier 1: in-memory TWSE dictionary ────────────────────────────────────────

def _normalise(text: str) -> str:
    """Lowercase + strip for case-insensitive EN matching."""
    return text.strip().lower()


class TWSEDictionary:
    """
    In-memory lookup index built from:
      • data/twse_companies.csv (downloaded by graph/seed.py)
      • _TW_EN_OVERRIDES (hand-curated EN names / aliases)
      • _GLOBAL_COMPANIES (hardcoded global demand-side companies)

    Index maps every known alias / name / code → canonical row dict:
        {
            canonical_name_en, canonical_name_zh,
            ticker_tw, ticker, exchange
        }
    """

    def __init__(self) -> None:
        # key (normalised str) → canonical dict
        self._index: dict[str, dict[str, Any]] = {}
        self._load()

    def _add(self, key: str, row: dict[str, Any]) -> None:
        nk = _normalise(key)
        if nk and nk not in self._index:
            self._index[nk] = row

    def _load(self) -> None:
        # ── TW companies from CSV ─────────────────────────────────────────────
        if CSV_PATH.exists() and CSV_PATH.stat().st_size > 100:
            csv_rows = _load_csv(CSV_PATH)
        else:
            csv_rows = []
            logger.warning(
                "twse_companies.csv not found or empty — "
                "run `python -m graph.seed` to bootstrap tier-1 dictionary"
            )

        for csv_row in csv_rows:
            ticker_tw = csv_row["ticker_tw"]
            name_zh = csv_row["canonical_name_zh"]
            override = _TW_EN_OVERRIDES.get(ticker_tw)

            if override:
                name_en, aliases_en, aliases_zh = override
            else:
                name_en = name_zh   # placeholder until crawler enriches it
                aliases_en = []
                aliases_zh = []

            canonical: dict[str, Any] = {
                "canonical_name_en": name_en,
                "canonical_name_zh": name_zh,
                "ticker_tw": ticker_tw,
                "ticker": f"{ticker_tw}.TW",
                "exchange": csv_row["exchange"],
            }

            # Index on every known form
            self._add(ticker_tw, canonical)
            self._add(f"{ticker_tw}.tw", canonical)
            self._add(name_zh, canonical)
            self._add(name_en, canonical)
            for a in aliases_en:
                self._add(a, canonical)
            for a in aliases_zh:
                self._add(a, canonical)

        # ── Global companies ──────────────────────────────────────────────────
        for g in _GLOBAL_COMPANIES:
            canonical = {
                "canonical_name_en": g["canonical_name_en"],
                "canonical_name_zh": g["canonical_name_zh"],
                "ticker_tw": None,
                "ticker": g["ticker"],
                "exchange": g["exchange"].value if hasattr(g["exchange"], "value") else str(g["exchange"]),
            }
            self._add(g["canonical_name_en"], canonical)
            self._add(g["canonical_name_zh"], canonical)
            self._add(g["ticker"], canonical)
            for a in g.get("aliases_en", []):
                self._add(a, canonical)
            for a in g.get("aliases_zh", []):
                self._add(a, canonical)

        logger.debug(
            "TWSEDictionary loaded: %d index keys (%d TW companies + globals)",
            len(self._index),
            len(csv_rows),
        )

    def lookup(self, mention: str) -> dict[str, Any] | None:
        return self._index.get(_normalise(mention))

    def add_alias(self, alias: str, canonical: dict[str, Any]) -> None:
        """Register a newly discovered alias (from tier-3 resolution)."""
        self._add(alias, canonical)


# ── Tier 3: Qwen LLM prompt ──────────────────────────────────────────────────

_LLM_SYSTEM = """\
You are a financial entity resolution assistant specialising in Taiwan \
semiconductor and global technology companies.

Your job: given raw text mentions extracted from financial news articles, \
identify which company each mention refers to.

Output rules (CRITICAL — follow exactly):
1. Return ONLY a JSON array. No markdown, no explanation, no extra text.
2. Each element must have exactly these keys:
   "mention"           – the original mention string (copy verbatim)
   "resolved_id"       – TWSE stock code (e.g. "2330") for Taiwan companies,
                          or exchange ticker (e.g. "AAPL") for global companies,
                          or null if you cannot identify with confidence
   "is_taiwan"         – true if this is a TWSE/TPEx listed company
   "canonical_name_en" – best English name, or null
   "canonical_name_zh" – best Chinese name, or null
3. If a mention clearly does NOT refer to a company (e.g. a person, place, \
   product name), set resolved_id to null.

Resolution examples (learn from these):
  "台積"        → {"resolved_id":"2330","is_taiwan":true,"canonical_name_en":"Taiwan Semiconductor Manufacturing","canonical_name_zh":"台積電"}
  "台積電"      → {"resolved_id":"2330","is_taiwan":true,"canonical_name_en":"Taiwan Semiconductor Manufacturing","canonical_name_zh":"台積電"}
  "台灣積體電路" → {"resolved_id":"2330","is_taiwan":true,"canonical_name_en":"Taiwan Semiconductor Manufacturing","canonical_name_zh":"台積電"}
  "the iPhone maker" → {"resolved_id":"AAPL","is_taiwan":false,"canonical_name_en":"Apple","canonical_name_zh":"蘋果"}
  "鴻海旗下"    → {"resolved_id":"2317","is_taiwan":true,"canonical_name_en":"Hon Hai Precision Industry","canonical_name_zh":"鴻海精密工業"}
  "聯發科"      → {"resolved_id":"2454","is_taiwan":true,"canonical_name_en":"MediaTek","canonical_name_zh":"聯發科技"}
  "輝達"        → {"resolved_id":"NVDA","is_taiwan":false,"canonical_name_en":"NVIDIA","canonical_name_zh":"輝達"}
  "高通"        → {"resolved_id":"QCOM","is_taiwan":false,"canonical_name_en":"Qualcomm","canonical_name_zh":"高通"}
  "日月光"      → {"resolved_id":"2311","is_taiwan":true,"canonical_name_en":"ASE Technology Holding","canonical_name_zh":"日月光投控"}
"""

_LLM_USER_TEMPLATE = """\
Article context (use this to help disambiguate):
{context}

Resolve the following {n} company mentions:
{mentions_json}
"""


def _build_llm_prompt(mentions: list[str], context: str) -> str:
    mentions_json = json.dumps(mentions, ensure_ascii=False, indent=2)
    return _LLM_USER_TEMPLATE.format(
        context=context or "(no context provided)",
        n=len(mentions),
        mentions_json=mentions_json,
    )


def _parse_llm_response(response_text: str, mentions: list[str]) -> list[dict[str, Any]]:
    """
    Robustly parse the LLM JSON array response.
    Falls back to unresolved entries if JSON is malformed.
    """
    # Strip any accidental markdown fences
    text = response_text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"\s*```$", "", text, flags=re.MULTILINE)

    try:
        parsed = json.loads(text)
        if not isinstance(parsed, list):
            raise ValueError("Expected JSON array")
        return parsed
    except (json.JSONDecodeError, ValueError) as exc:
        logger.warning("LLM response parse failed (%s); returning empty resolutions", exc)
        # Return unresolved stubs for all mentions so callers don't crash
        return [{"mention": m, "resolved_id": None} for m in mentions]


# ── Alias write-back to Neo4j ─────────────────────────────────────────────────

def _append_alias_to_neo4j(
    conn: Neo4jConnection,
    ticker_tw: str | None,
    ticker: str | None,
    new_alias: str,
    is_zh: bool,
) -> None:
    """Append a newly discovered alias to the matching Company node."""
    alias_field = "aliases_zh" if is_zh else "aliases_en"

    if ticker_tw:
        cypher = f"""
        MATCH (c:Company {{ticker_tw: $id}})
        WHERE NOT $alias IN c.{alias_field}
        SET c.{alias_field} = c.{alias_field} + [$alias]
        """
        conn.write(cypher, {"id": ticker_tw, "alias": new_alias})
    elif ticker:
        cypher = f"""
        MATCH (c:Company {{ticker: $id}})
        WHERE NOT $alias IN c.{alias_field}
        SET c.{alias_field} = c.{alias_field} + [$alias]
        """
        conn.write(cypher, {"id": ticker, "alias": new_alias})


def _is_likely_zh(text: str) -> bool:
    """Return True if the text contains CJK characters."""
    return bool(re.search(r"[\u4e00-\u9fff\u3400-\u4dbf]", text))


# ── Main resolver class ───────────────────────────────────────────────────────

class EntityResolver:
    """
    Three-tier bilingual entity resolver.

    Parameters
    ----------
    conn :
        Active Neo4j connection (used for tier-2 queries and alias write-back).
    llm_enabled :
        Set False to skip tier-3 LLM calls (useful in tests / offline mode).
    """

    def __init__(
        self,
        conn: Neo4jConnection,
        llm_enabled: bool = True,
    ) -> None:
        self._conn = conn
        self._llm_enabled = llm_enabled
        self._dict = TWSEDictionary()

    # ── Public API ────────────────────────────────────────────────────────────

    def resolve_mention(self, mention: str, context: str = "") -> ResolutionResult:
        """Resolve a single mention. Prefer resolve_batch() for multiple."""
        return self.resolve_batch([mention], context=context)[0]

    def resolve_batch(
        self,
        mentions: list[str],
        context: str = "",
    ) -> list[ResolutionResult]:
        """
        Resolve a list of mentions in order.

        Steps:
          1. Try tier 1 for all mentions → collect unresolved
          2. Try tier 2 (Neo4j) for unresolved → collect still-unresolved
          3. If any remain and LLM enabled, batch them to tier 3 in one call
          4. Write new aliases back to Neo4j + in-memory dict
        """
        results: dict[str, ResolutionResult] = {}

        # Deduplicate while preserving order
        seen: list[str] = []
        for m in mentions:
            if m not in results:
                seen.append(m)
                results[m] = ResolutionResult(mention=m, resolved=False)

        # ── Tier 1 ────────────────────────────────────────────────────────────
        unresolved_after_t1: list[str] = []
        for mention in seen:
            hit = self._dict.lookup(mention)
            if hit:
                results[mention] = self._make_result(
                    mention, hit, ResolutionTier.TWSE_DICT, CONFIDENCE_TIER1
                )
            else:
                unresolved_after_t1.append(mention)

        if not unresolved_after_t1:
            return [results[m] for m in mentions]

        logger.debug(
            "Tier 1 resolved %d/%d; forwarding %d to tier 2",
            len(seen) - len(unresolved_after_t1),
            len(seen),
            len(unresolved_after_t1),
        )

        # ── Tier 2 ────────────────────────────────────────────────────────────
        unresolved_after_t2: list[str] = []
        for mention in unresolved_after_t1:
            hit = self._lookup_neo4j(mention)
            if hit:
                results[mention] = self._make_result(
                    mention, hit, ResolutionTier.NEO4J_ALIAS, CONFIDENCE_TIER2
                )
            else:
                unresolved_after_t2.append(mention)

        if not unresolved_after_t2:
            return [results[m] for m in mentions]

        logger.debug(
            "Tier 2 resolved %d more; forwarding %d to LLM",
            len(unresolved_after_t1) - len(unresolved_after_t2),
            len(unresolved_after_t2),
        )

        # ── Tier 3 (LLM batch) ────────────────────────────────────────────────
        if self._llm_enabled:
            llm_results = self._llm_resolve_batch(unresolved_after_t2, context)
            for mention, llm_hit in zip(unresolved_after_t2, llm_results):
                if llm_hit:
                    results[mention] = self._make_result(
                        mention, llm_hit, ResolutionTier.LLM_FALLBACK, CONFIDENCE_TIER3
                    )
                    # Write new alias back so future calls hit tier 1/2
                    self._register_new_alias(mention, llm_hit)

        return [results[m] for m in seen]

    # ── Internal helpers ──────────────────────────────────────────────────────

    @staticmethod
    def _make_result(
        mention: str,
        hit: dict[str, Any],
        tier: ResolutionTier,
        confidence: float,
    ) -> ResolutionResult:
        return ResolutionResult(
            mention=mention,
            resolved=True,
            canonical_name_en=hit.get("canonical_name_en"),
            canonical_name_zh=hit.get("canonical_name_zh"),
            ticker_tw=hit.get("ticker_tw"),
            ticker=hit.get("ticker"),
            tier=tier,
            confidence=confidence,
        )

    def _lookup_neo4j(self, mention: str) -> dict[str, Any] | None:
        try:
            rows = find_company_by_alias(self._conn, mention)
            return rows[0] if rows else None
        except Exception as exc:
            logger.warning("Neo4j alias lookup failed for %r: %s", mention, exc)
            return None

    def _llm_resolve_batch(
        self,
        mentions: list[str],
        context: str,
    ) -> list[dict[str, Any] | None]:
        """
        Send all unresolved mentions to the local LLM in a single call.
        Returns a list aligned with `mentions`; None = could not resolve.
        """
        prompt = _build_llm_prompt(mentions, context)
        try:
            response = ollama.chat(
                model=settings.ollama_model,
                messages=[
                    {"role": "system", "content": _LLM_SYSTEM},
                    {"role": "user", "content": prompt},
                ],
                options={"temperature": 0.0},   # deterministic
            )
            raw_text = response["message"]["content"]
        except Exception as exc:
            logger.error("Ollama call failed: %s", exc)
            return [None] * len(mentions)

        parsed = _parse_llm_response(raw_text, mentions)

        # Align parsed results back to `mentions` by the "mention" key
        parsed_by_mention: dict[str, dict] = {}
        for item in parsed:
            if isinstance(item, dict) and "mention" in item:
                parsed_by_mention[item["mention"]] = item

        results: list[dict[str, Any] | None] = []
        for mention in mentions:
            item = parsed_by_mention.get(mention)
            if item is None or not item.get("resolved_id"):
                results.append(None)
                logger.debug("LLM could not resolve %r", mention)
                continue

            # Attempt to verify against Neo4j using the resolved_id
            resolved_id = str(item["resolved_id"])
            hit = self._lookup_neo4j(resolved_id)
            if hit:
                results.append(hit)
            else:
                # LLM gave us a new canonical that isn't in the graph yet;
                # build a minimal canonical from the LLM answer
                results.append({
                    "canonical_name_en": item.get("canonical_name_en"),
                    "canonical_name_zh": item.get("canonical_name_zh"),
                    "ticker_tw": resolved_id if item.get("is_taiwan") else None,
                    "ticker": None if item.get("is_taiwan") else resolved_id,
                    "exchange": None,
                })

        return results

    def _register_new_alias(
        self,
        mention: str,
        canonical: dict[str, Any],
    ) -> None:
        """
        Add `mention` as a new alias in:
          a) the in-memory TWSEDictionary index
          b) the Neo4j Company node (if it exists)
        """
        self._dict.add_alias(mention, canonical)

        try:
            _append_alias_to_neo4j(
                conn=self._conn,
                ticker_tw=canonical.get("ticker_tw"),
                ticker=canonical.get("ticker"),
                new_alias=mention,
                is_zh=_is_likely_zh(mention),
            )
            logger.debug(
                "Alias %r registered → %s",
                mention,
                canonical.get("canonical_name_en") or canonical.get("canonical_name_zh"),
            )
        except Exception as exc:
            logger.warning("Failed to write alias %r to Neo4j: %s", mention, exc)
