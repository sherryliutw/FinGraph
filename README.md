# FinGraph - AI Supply Chain Knowledge Graph

> Ask a question in Chinese, English, or mixed — get a ranked list of impacted companies with bilingual reasoning chains backed by a knowledge graph.

*This is a portfolio project. There is no hosted demo; the screenshots below come from a local run on real data in December 2026.*

```
"NVIDIA released new Blackwell GPUs — which Taiwan supply chain companies will benefit?"
"台積電的先進封裝技術對哪些公司有影響？"
```

![Graph Explorer](UI_Screenshots/graph-explorer.png)

---

## Why This Exists

A single product launch at Apple, NVIDIA, or Google can trigger a cascade of impacts across hundreds of companies in Taiwan's semiconductor and electronics supply chain. Tracing those multi-hop connections — from event to technology to supplier to sub-supplier — requires either deep domain expertise or hours of manual research.

FinGraph automates that trace. It ingests financial news from 10 sources in both Chinese and English, extracts entities and relationships with a local LLM, builds a bilingual knowledge graph in Neo4j, and lets you query it with natural language from a Streamlit dashboard or API.

Taiwan's supply chain matters because it sits at the centre of the global semiconductor industry. TSMC (台積電) fabricates chips for Apple, NVIDIA, Qualcomm, and AMD. ASE Technology (日月光) packages them. MediaTek (聯發科) designs chips that go into a billion devices. When global demand shifts, Taiwan companies move first — and FinGraph helps you see why.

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

## Quick Start

### Prerequisites

- Docker + Docker Compose
- Ollama with `mistral:7b` pulled: `ollama pull mistral:7b`
- Neo4j Aura Free instance — [console.neo4j.io](https://console.neo4j.io)
- OpenAI API key (or Anthropic — set `LLM_PROVIDER=anthropic`)

### 1. Clone and configure

```bash
git clone https://github.com/sherryliutw/FinGraph.git
cd FinGraph
cp .env.example .env
# Edit .env with your Neo4j URI, password, and API keys
```

### 2. Seed the graph

```bash
# Bootstrap ~2,289 Taiwan companies from TWSE/TPEx
python -m graph.seed

# Place them in the value chains of 8 tech industries
python -m graph.value_chain D000 J000 K000 L000 F000 I000 G000 H000

# Add foreign suppliers, demand-side companies and known supply links
python -m graph.foreign_companies
```

### 3. Start the stack

```bash
# Production
docker compose -f docker/docker-compose.yml up -d --build

# Dev (live reload + volume mounts)
docker compose -f docker/docker-compose.yml \
               -f docker/docker-compose.override.yml up
```

| Service | URL |
|---------|-----|
| Dashboard | http://localhost:8501 |
| API docs | http://localhost:8000/docs |

### 4. Run your first query

```bash
# Interactive REPL
python -m pipeline.query

# Single question
python -m pipeline.query "NVIDIA released Blackwell GPUs — which Taiwan companies benefit?"
python -m pipeline.query "台積電宣布CoWoS產能擴增，哪些封裝材料公司受惠？"

# LLM-only mode (when graph is sparse)
python -m pipeline.query --no-graph "Apple新一代iPhone使用國產晶片，影響哪些供應商？"
```

### 5. Validate the deployment

```bash
./scripts/smoke_test.sh
```

### Run the tests

```bash
pip install -r requirements.txt pytest
python -m pytest
```

Neo4j, the LLMs and network calls are mocked, so no accounts or keys are needed. CI runs the same suite on every pull request.

---

## Environment Variables

```bash
# Neo4j Aura
NEO4J_URI=neo4j+s://<instance-id>.databases.neo4j.io
NEO4J_USERNAME=<instance-id>
NEO4J_PASSWORD=<password>
NEO4J_DATABASE=<instance-id>

# Query LLM — pick one
LLM_PROVIDER=openai               # or: anthropic
OPENAI_API_KEY=sk-...
QUERY_LLM_MODEL=gpt-4o-mini       # optional default

ANTHROPIC_API_KEY=sk-ant-...      # if using Anthropic
ANTHROPIC_MODEL=claude-sonnet-4-6

# Local LLM (pipeline extraction)
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=mistral:7b

# Dashboard
FINGRAPH_API_URL=http://localhost:8000

# Google Sheets backup (optional)
GOOGLE_SERVICE_ACCOUNT_JSON=dont_commit_me/service_account.json
GOOGLE_SHEETS_SPREADSHEET_ID=<sheet-id>
```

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

### Screenshots

**Query** — ask in Chinese, English, or mixed; the parsed event is shown above the ranked results.
![Query page](UI_Screenshots/query.png)

**News Feed** — recent crawled events across EN and ZH sources after a pipeline run, with the AI signal light at the top.
![News Feed](UI_Screenshots/news-feed.png)

**Relationship Manager** — upload CSV/PDF supplier lists; the system resolves entities and writes `SUPPLIES_TO` edges at confidence 0.85.
![Relationship Manager](UI_Screenshots/Screenshot%202026-05-22%20at%209.33.43%20PM.png)

**Pipeline Status** — trigger the daily ingestion pipeline and watch run state, article counts, and errors.
![Pipeline Status](UI_Screenshots/Screenshot%202026-05-22%20at%209.33.51%20PM.png)

---

## License

MIT — see [LICENSE](LICENSE) for details.

---

*Built to demonstrate: knowledge graph engineering · bilingual NLP · hybrid LLM architecture · data pipeline design · FastAPI · Streamlit · Docker · Python 3.12*
