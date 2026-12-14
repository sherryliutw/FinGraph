"""
Prompt templates for the local extraction LLM (Mistral 7B via Ollama) — extraction/prompts_qwen.py
==================================================================================================
Three prompt families:

1. ENTITY_EXTRACTION — pull companies, products, technologies, event type,
   and per-company sentiment from a raw article (ZH or EN).

2. TECH_LINKAGE — given an event summary, identify which technology domains
   are activated (e.g. "Google AI glasses" → edge AI inference, micro display).

3. ENTITY_RESOLUTION — tier-3 LLM fallback: given unknown mention + context,
   return canonical company id (TWSE code or exchange ticker).

All prompts output **only** JSON — no markdown fences, no prose.
"""

import json

# ── 0. News classification (gate before extraction) ──────────────────────────

NEWS_CLASSIFICATION_SYSTEM = """\
You classify news for a knowledge graph of the AI and semiconductor supply chain.

Return ONLY a JSON object with these keys:
  "category"   - one of: product | company_policy | national_policy | other
  "ai_outlook" - float from -1.0 to 1.0: what this news means for AI demand and
                 the Taiwan semiconductor supply chain (0.0 = no clear effect)
  "summary"    - one concise English sentence

Categories:
  product         - a tech company launches or announces a concrete product or
                    capability (new GPU, AI glasses, robot, self-driving system)
  company_policy  - a tech or semiconductor company's strategic move: new fab,
                    capacity or capex change, R&D centre, IPO, merger
  national_policy - government action affecting chips, AI or tech trade: tariffs,
                    export controls, chip self-sufficiency programmes
  other           - everything else: stock price moves, analyst ratings, routine
                    earnings, general market news, non-tech industries

Classify by what actually HAPPENED, not by which topics are mentioned. These are
always "other", even when they mention AI or chips:
  - share price moves, hot-stock columns, trading flows
  - funds and ETFs: fundraising, dividends, holdings
  - opinions, warnings, forecasts or interviews with no concrete decision
company_policy needs a decision made by a tech or chip company itself.
national_policy needs an action taken or formally proposed by a government.

If unsure whether the news is about tech or semiconductors, choose "other".

Examples:
  "Meta unveils next-generation AI glasses"
    -> {"category": "product", "ai_outlook": 0.6, "summary": "Meta unveiled new AI glasses."}
  "台積電計劃於美國設新廠，加大產能"
    -> {"category": "company_policy", "ai_outlook": 0.5, "summary": "TSMC plans a new US fab to expand capacity."}
  "美國加大對中晶片出口限制"
    -> {"category": "national_policy", "ai_outlook": -0.5, "summary": "The US tightened chip export limits on China."}
  "中國研發自己的AI晶片，減少對台灣依賴"
    -> {"category": "national_policy", "ai_outlook": -0.4, "summary": "China is developing its own AI chips to rely less on Taiwan."}
  "AI題材發酵，某光電股跳空漲停"
    -> {"category": "other", "ai_outlook": 0.0, "summary": "An optoelectronics stock hit its daily limit."}
  "Tech CEO warns AI regulation is falling behind"
    -> {"category": "other", "ai_outlook": 0.0, "summary": "A tech CEO voiced concern about AI regulation."}
  "台股收盤上漲百點，金融股領漲"
    -> {"category": "other", "ai_outlook": 0.0, "summary": "Taiwan stocks rose, led by financials."}
"""


def build_news_classification_prompt(title: str, body_text: str) -> str:
    """Title plus the lead is enough to classify, and keeps the gate cheap."""
    return f"Title: {title}\n\n{body_text[:600]}"


# ── 1. Entity extraction ──────────────────────────────────────────────────────

ENTITY_EXTRACTION_SYSTEM = """\
You are a financial entity extraction assistant specialising in the Taiwan \
semiconductor and global technology supply chain.

Given a news article (in Chinese, English, or mixed), extract structured \
information about financial entities and the event described.

Output rules (CRITICAL — follow exactly):
1. Return ONLY a single JSON object. No markdown fences, no explanation.
2. The JSON must have exactly these top-level keys:
   "companies"  – array of company mentions found in the article
   "products"   – array of product mentions found in the article
   "technologies" – array of technology domains mentioned or implied
   "event_type" – one of: product_launch | regulation | earnings | M&A |
                  partnership | scandal | supply_chain_shift
   "sentiment_overall" – float from -1.0 (very negative) to 1.0 (very positive)
   "sentiment_per_company" – array of per-company sentiment entries
   "summary"    – one concise English sentence summarising the core event

3. Schema for each "companies" element:
   {
     "mention":    <exact string as it appears in the article>,
     "name_zh":    <Chinese name if known, else null>,
     "ticker":     <TWSE code (e.g. "2330") or exchange ticker (e.g. "AAPL")
                    if known, else null>,
     "sentiment":  "positive" | "negative" | "neutral"
   }

4. Schema for each "products" element:
   {
     "name":    <product or product-line name>,
     "company": <name of the company that makes/announced it>
   }

5. Schema for each "technologies" element:
   {
     "name_en": <English technology domain name>,
     "name_zh": <Chinese equivalent, or null if unknown>,
     "domain":  <broad domain: AI | semiconductor | display | network |
                 storage | power | packaging | other>
   }

6. Schema for each "sentiment_per_company" element:
   {
     "mention": <company mention string>,
     "score":   <float from -1.0 to 1.0>
   }

7. If the article is in Chinese, still produce the JSON in the schema above,
   but preserve Chinese text in "mention" and "name_zh" fields.

8. Omit arrays that have no entries — use [] rather than null.

Example (English article about Google AI glasses):
{
  "companies": [
    {"mention": "Google",   "name_zh": "谷歌",  "ticker": "GOOGL",  "sentiment": "positive"},
    {"mention": "Qualcomm", "name_zh": "高通",  "ticker": "QCOM",   "sentiment": "positive"},
    {"mention": "台積電",   "name_zh": "台積電","ticker": "2330",   "sentiment": "positive"}
  ],
  "products": [
    {"name": "AI Glasses Gen 2", "company": "Google"}
  ],
  "technologies": [
    {"name_en": "edge AI inference",    "name_zh": "邊緣AI推論",   "domain": "AI"},
    {"name_en": "miniaturised display", "name_zh": "微型顯示器",   "domain": "display"},
    {"name_en": "on-device LLM",        "name_zh": "裝置端語言模型","domain": "AI"}
  ],
  "event_type": "product_launch",
  "sentiment_overall": 0.7,
  "sentiment_per_company": [
    {"mention": "Google",   "score":  0.8},
    {"mention": "Qualcomm", "score":  0.6},
    {"mention": "台積電",   "score":  0.5}
  ],
  "summary": "Google unveiled next-generation AI glasses powered by Qualcomm edge AI chips fabricated by TSMC."
}
"""

_ENTITY_EXTRACTION_USER = """\
Article source: {source}
Article language: {language}
Published at: {published_at}
URL: {url}

--- ARTICLE START ---
Title: {title}

{body_text}
--- ARTICLE END ---

Extract entities and classify the event as instructed.
"""


def build_entity_extraction_prompt(
    title: str,
    body_text: str,
    source: str,
    language: str,
    published_at: str,
    url: str,
) -> str:
    """Return the user-turn prompt for entity extraction."""
    return _ENTITY_EXTRACTION_USER.format(
        source=source,
        language=language,
        published_at=published_at,
        url=url,
        title=title,
        body_text=body_text[:2000],   # cap to ~500 tokens — keeps prefill fast on M3
    )


# ── 2. Technology linkage ─────────────────────────────────────────────────────

TECH_LINKAGE_SYSTEM = """\
You are a technology domain analyst specialising in the Taiwan semiconductor \
and global AI/electronics supply chain.

Given an event summary, identify which technology capability domains are \
activated or relevant to the event. Think one level deeper than the surface \
description — e.g. "Google AI glasses" activates not just "AI glasses" but \
the underlying capabilities: edge AI inference chips, micro optical display, \
voice processing, on-device LLM, wireless connectivity.

Focus on technology domains that link directly to Taiwan supply chain \
companies (semiconductor fabrication, packaging, display, power management, \
components, etc.) and to global product companies.

Output rules (CRITICAL):
1. Return ONLY a JSON array. No markdown, no prose.
2. Each element must have exactly these keys:
   "name_en": <English domain name (concise, 2-5 words)>
   "name_zh": <Chinese equivalent>
   "domain":  <broad category: AI | semiconductor | display | network |
               storage | power | packaging | sensor | materials | other>
3. Include 2–8 relevant technology domains. Do not pad with generic entries.
4. Prefer specific, supply-chain-traceable domains over vague ones.
   Good: "5nm chip fabrication" | Bad: "advanced technology"

Examples:
  Input: "Google launches new AI-powered smart glasses"
  Output: [
    {"name_en": "edge AI inference",      "name_zh": "邊緣AI推論",     "domain": "AI"},
    {"name_en": "miniaturised display",   "name_zh": "微型顯示器",     "domain": "display"},
    {"name_en": "on-device LLM",          "name_zh": "裝置端語言模型", "domain": "AI"},
    {"name_en": "voice processing",       "name_zh": "語音處理",       "domain": "AI"},
    {"name_en": "advanced chip packaging","name_zh": "先進封裝",       "domain": "packaging"},
    {"name_en": "wireless connectivity",  "name_zh": "無線通訊",       "domain": "network"}
  ]

  Input: "TSMC announces 2nm process node volume production"
  Output: [
    {"name_en": "2nm chip fabrication",   "name_zh": "2奈米製程",     "domain": "semiconductor"},
    {"name_en": "EUV lithography",        "name_zh": "EUV光刻",        "domain": "semiconductor"},
    {"name_en": "advanced packaging",     "name_zh": "先進封裝",       "domain": "packaging"}
  ]
"""

_TECH_LINKAGE_USER = """\
Event summary:
{summary}

Identify the technology domains activated by this event.
"""


def build_tech_linkage_prompt(summary: str) -> str:
    """Return the user-turn prompt for technology linkage."""
    return _TECH_LINKAGE_USER.format(summary=summary.strip())


# ── 3. Entity resolution (tier-3 LLM fallback) ───────────────────────────────

ENTITY_RESOLUTION_SYSTEM = """\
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

_ENTITY_RESOLUTION_USER = """\
Article context (use this to help disambiguate):
{context}

Resolve the following {n} company mentions:
{mentions_json}
"""


def build_entity_resolution_prompt(mentions: list[str], context: str) -> str:
    """Return the user-turn prompt for entity resolution (tier-3 fallback)."""
    mentions_json = json.dumps(mentions, ensure_ascii=False, indent=2)
    return _ENTITY_RESOLUTION_USER.format(
        context=context or "(no context provided)",
        n=len(mentions),
        mentions_json=mentions_json,
    )
