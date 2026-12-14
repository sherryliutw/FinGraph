# FinGraph: Technical Guide

How FinGraph is built. For what it does and how to run it, see the [README](README.md).

**Contents:** [Architecture](#architecture) · [Tech Stack](#tech-stack) · [Running and Development](#running-and-development) · [Dashboard Pages](#dashboard-pages) · [Admin pages](#admin-pages) · [Known limits](#known-limits)

---

## Architecture

### Two Core Flows

```
╔══════════════════════════════════════════════════════════════════════╗
║                        INGESTION FLOW                                ║
╚══════════════════════════════════════════════════════════════════════╝

  Chinese sources          English sources
  ┌─────────────┐          ┌─────────────┐
  │ 鉅亨網 Anue │          │ Yahoo Finance│
  │ MoneyDJ     │          │ CNBC        │
  │ 工商時報    │          │ Bloomberg   │
  │ 經濟日報    │          │ Seeking Alpha│
  │ Yahoo 財經  │          └──────┬──────┘
  └──────┬──────┘                 │
         └──────────┬─────────────┘
                    ▼
           ┌────────────────┐
           │  Deduplication  │  Same source + headline, or URL already stored
           └───────┬────────┘
                   ▼
           ┌────────────────┐  Product news → full extraction
           │   News Gate     │  Policy news  → AI signal light only
           │  (LLM classify) │  Everything else is dropped
           └───────┬────────┘
                   ▼
           ┌────────────────┐
           │ LLM Extraction  │  Mistral 7B via Ollama, or gpt-4o-mini
           │                 │  Entity extraction, sentiment, event type
           └───────┬────────┘
                   ▼
           ┌────────────────────────────────┐
           │  Bilingual Entity Resolution   │
           │  Tier 1: TWSE seed dict        │  ~2,289 TW companies
           │  Tier 2: Neo4j alias lookup    │  Grows with graph
           │  Tier 3: LLM fallback          │  Mistral 7B
           └───────────────┬────────────────┘
                           ▼
                   ┌───────────────┐
                   │  Neo4j Graph  │  Nodes + typed edges
                   │  (Aura Free)  │  with confidence scores
                   └───────────────┘


╔══════════════════════════════════════════════════════════════════════╗
║                          QUERY FLOW                                  ║
╚══════════════════════════════════════════════════════════════════════╝

  User question (any language)
         │
         ▼
  ┌─────────────────┐
  │  Intent Parsing  │  gpt-4o-mini / Claude Sonnet
  │                  │  → event, technologies, demand companies
  └────────┬─────────┘
           ▼
  ┌─────────────────────────────────────────────────────┐
  │  Multi-Path Graph Traversal                          │
  │                                                      │
  │  Path A: Technology-driven                           │
  │  Technology → SPECIALIZES_IN → Company               │
  │           → SUPPLIES_TO    → Company                 │
  │                                                      │
  │  Path B: Company-driven                              │
  │  Demand co. ← SUPPLIES_TO ← Taiwan suppliers         │
  │                                                      │
  │  Path C: Direct Taiwan company mention               │
  │  (TWSE ticker in question → high-confidence hit)     │
  └────────────────────┬────────────────────────────────┘
                       ▼
              ┌────────────────┐
              │ Rank + Explain  │  gpt-4o-mini / Claude Sonnet
              │                 │  → bilingual reasoning chains
              └────────┬───────┘
                       ▼
              ┌────────────────────────────────────────┐
              │  Results                                │
              │  #1 台積電 (TSMC, 2330.TW)  🟢 High    │
              │     Fabricates Qualcomm's edge AI chips │
              │  #2 日月光 (ASE, 3711.TW)   🟢 Medium  │
              │     Advanced packaging for above        │
              └────────────────────────────────────────┘
```

### Graph Schema

```
(Event)-[:TRIGGERED_BY]->(Technology|Company|Product)
(Company)-[:SUPPLIES_TO]->(Company)          confidence: 0.0–1.0
(Company)-[:MANUFACTURES]->(Product)
(Company)-[:SPECIALIZES_IN]->(Technology)
(Product)-[:REQUIRES]->(Technology)
(Company)-[:COMPETES_WITH|PARTNERS_WITH]->(Company)
(Company)-[:BELONGS_TO]->(Sector)
(Company)-[:IN_SEGMENT]->(ChainSegment)      upstream / midstream / downstream
```

Edge confidence model: `0.8–1.0` for verified filings and supplier lists → `0.4–0.7` for LLM-inferred from news. Every confirmation boosts by +0.1, capped at 1.0.

---

## Tech Stack

| Component | Technology | Why |
|-----------|-----------|-----|
| Graph DB | **Neo4j Aura** | Native graph traversal; free tier fits dev scale |
| Extraction LLM | **Mistral 7B via Ollama** | Runs free on Apple Silicon; strong bilingual CJK support |
| Query LLM | **gpt-4o-mini** (default) or Claude Sonnet | High-quality multi-hop reasoning at low cost |
| Pipeline | **Prefect 3** | Python-native orchestration; easy local → server migration |
| API | **FastAPI** | Auto-generated OpenAPI docs; async; Pydantic validation |
| Dashboard | **Streamlit + pyvis** | Fast interactive UI; pyvis for graph visualisation |
| Containers | **Docker + Compose** | One-command local start; same image to Hetzner |
| Backup | **Google Sheets via gspread** | Human-readable export; incremental with timestamp tracking |
| Market data | **yfinance** | Post-event stock price validation; TW tickers (`2330.TW`) |
| Seed data | **TWSE/TPEx scraper** | Bootstraps ~2,289 Taiwan companies on day one |

**Hybrid LLM strategy:** High-volume extraction (all crawled articles) runs locally on Mistral 7B at zero cost. Low-volume query-time reasoning uses the cloud LLM for quality. This keeps API costs near zero for pipeline runs while preserving response quality for users.

---

## Running and Development

Setup steps are in the [README](README.md#quick-start). This section covers the alternatives.

### Docker

Fill in `.env` and load the data as described in the README, then:

```bash
# API + dashboard
docker compose -f docker/docker-compose.yml up -d --build

# Dev (live reload + volume mounts)
docker compose -f docker/docker-compose.yml \
               -f docker/docker-compose.override.yml up

# Check that everything responds
./scripts/smoke_test.sh
```

API docs are at http://localhost:8000/docs.

### Ask questions from the terminal

```bash
# Interactive
python -m pipeline.query

# Single question
python -m pipeline.query "台積電宣布CoWoS產能擴增，哪些封裝材料公司受惠？"

# LLM only, without the graph
python -m pipeline.query --no-graph "Apple新一代iPhone使用國產晶片，影響哪些供應商？"
```

### Process news with a local model

Set `EXTRACTION_PROVIDER=ollama` in `.env`, install [Ollama](https://ollama.com), and run `ollama pull mistral:7b`. With either provider, Ollama is also the last resort for matching unfamiliar company names; without it, those names stay unmatched.

### Run the tests

```bash
pip install pytest
python -m pytest
```

Neo4j, the LLMs and network calls are mocked, so no accounts or keys are needed. CI runs the same suite on every pull request.

### Other settings

Optional settings (Claude instead of OpenAI, Google Sheets backup, admin token, public deployment) are explained in [.env.example](.env.example).

---

## Dashboard Pages

| Page | Description |
|------|-------------|
| **Query** | Natural language search → ranked companies with reasoning, confidence scores, and an interactive traversal graph. Thumbs up/down feedback to boost or flag edges. |
| **Graph Explorer** | Browse all nodes and edges. Filter by type (Company, Technology, Event…) and confidence. Click a company to highlight its neighbourhood. |
| **News Feed** | Recent crawled events from EN and ZH sources with extracted entity tags and impact graphs. Shows an AI signal light (景氣燈號) averaged from recent policy news; its thresholds are illustrative, not investment advice. |
| **Relationship Manager** | Upload CSV/PDF supplier lists. Browse, confirm, or correct edges. Manually add relationships. |
| **Pipeline Status** | Trigger the ingestion pipeline, view run metrics (articles crawled, entities extracted, edges created), and inspect error logs. |

After a query, a **Post-Event Price Tracking** section fetches stock prices for ranked companies at +1/+3/+7 days after a specified event date via yfinance, compared to the market baseline (^TWII for Taiwan stocks, ^GSPC for US).

### Admin pages

**Relationship Manager**: upload CSV/PDF supplier lists; the system resolves entities and writes `SUPPLIES_TO` edges at confidence 0.85.
![Relationship Manager](UI_Screenshots/Screenshot%202026-05-22%20at%209.33.43%20PM.png)

**Pipeline Status**: trigger the ingestion pipeline and watch run state, article counts, and errors.
![Pipeline Status](UI_Screenshots/Screenshot%202026-05-22%20at%209.33.51%20PM.png)

---

## Known limits

- **News gate accuracy:** on 72 live headlines it kept 23, of which about 7 were off-topic (judged by reading the headlines, using `gpt-4o-mini`). It has not been tested with Mistral 7B.
- **Supplier coverage:** direct supplier results come from 17 hand-curated links between major customers and Taiwan suppliers.
- **AI signal light:** the thresholds are hand-picked and not calibrated.
