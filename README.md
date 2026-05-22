# FinGraph — Taiwan Semiconductor Supply Chain Knowledge Graph

> Ask a question in Chinese, English, or mixed — get a ranked list of impacted companies with bilingual reasoning chains backed by a live knowledge graph.

```
"NVIDIA released new Blackwell GPUs — which Taiwan supply chain companies will benefit?"
"台積電的先進封裝技術對哪些公司有影響？"
```

![FinGraph dashboard home — Neo4j, Ollama and the query LLM all connected](UI_Screenshots/Screenshot%202026-05-22%20at%209.31.36%20PM.png)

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
           │  Deduplication  │  SHA-256 content hash + cross-language
           └───────┬────────┘
                   ▼
           ┌────────────────┐
           │ LLM Extraction  │  Qwen/Mistral 7B via Ollama (local)
           │  (Qwen local)   │  Entity extraction, sentiment, event type
           └───────┬────────┘
                   ▼
           ┌────────────────────────────────┐
           │  Bilingual Entity Resolution   │
           │  Tier 1: TWSE seed dict        │  ~1,926 TW companies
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
  │  Demand co. → Events → TRIGGERED_BY → Supply chain  │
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
| Seed data | **TWSE/TPEx scraper** | Bootstraps ~1,926 Taiwan companies on day one |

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
git clone https://github.com/Zenlyst/FinGraph.git
cd FinGraph
cp .env.example .env
# Edit .env with your Neo4j URI, password, and API keys
```

### 2. Seed the graph

```bash
# Bootstrap ~1,926 Taiwan companies from TWSE/TPEx
python -m graph.seed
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

## Demo Queries

The system accepts questions in Chinese, English, or mixed. Here are example queries that demonstrate different traversal patterns:

**Technology-driven (Path A)**
```
NVIDIA released new Blackwell GPUs — which Taiwan supply chain companies will benefit?
NVIDIA發表新GPU，哪些台灣公司會受惠？
```
*Traversal: GPU → HBM memory / CoWoS packaging → TSMC, ASE, SK Hynix*

**Company-driven with cross-language (Path B + C)**
```
Apple is switching iPhone chips from TSMC 3nm to 2nm — what's the supply chain impact?
蘋果要把iPhone從台積電3奈米換成2奈米，供應鏈會有什麼影響？
```
*Traversal: Apple event → TSMC direct mention (Path C) + advanced packaging tech (Path A)*

**Market event**
```
US imposes new semiconductor export controls on China — which Taiwan companies are at risk?
美國對中國實施新的半導體出口管制，哪些台灣公司面臨風險？
```
*Traversal: regulation event → affected technologies → companies with China revenue exposure*

**Earnings-driven**
```
台達電法說會表示AI伺服器電源需求強勁，誰是上游供應商？
Delta Electronics says AI server power demand is strong — who are the upstream suppliers?
```

**Example output:**

```
──────────────────────────────────────────────────────────────────────
  Query  : NVIDIA released new Blackwell GPUs — which Taiwan companies benefit?
  Event  : NVIDIA announced next-generation Blackwell GPU architecture
──────────────────────────────────────────────────────────────────────

  #1  ▲ 台積電 (TSMC, 2330.TW)  ★★★  (conf: 0.92)
      Manufactures Blackwell GPUs at 4nm/3nm on CoWoS-L substrate.
      Direct SUPPLIES_TO relationship confirmed from NVIDIA 10-K.
      Path: Technology(CoWoS packaging) → SPECIALIZES_IN → TSMC

  #2  ▲ 日月光投控 (ASE Group, 3711.TW)  ★★  (conf: 0.78)
      Advanced packaging (SiP) for Blackwell memory integration.
      Path: Technology(advanced packaging) → SPECIALIZES_IN → ASE

  #3  ▲ 聯詠科技 (Novatek, 3034.TW)  ★  (conf: 0.61)
      Display driver ICs for AI workstation monitors driven by GPU upgrade cycle.
      Path: Event → display tech → SUPPLIES_TO → Novatek
```

---

## Dashboard Pages

| Page | Description |
|------|-------------|
| **Query** | Natural language search → ranked companies with reasoning, confidence scores, and an interactive traversal graph. Thumbs up/down feedback to boost or flag edges. |
| **Graph Explorer** | Browse all nodes and edges. Filter by type (Company, Technology, Event…) and confidence. Click a company to highlight its neighbourhood. |
| **News Feed** | Recent crawled events from EN and ZH sources with extracted entity tags and impact graphs. |
| **Relationship Manager** | Upload CSV/PDF supplier lists. Browse, confirm, or correct edges. Manually add relationships. |
| **Pipeline Status** | Trigger the ingestion pipeline, view run metrics (articles crawled, entities extracted, edges created), and inspect error logs. |

After a query, a **Post-Event Price Tracking** section fetches stock prices for ranked companies at +1/+3/+7 days after a specified event date via yfinance, compared to the market baseline (^TWII for Taiwan stocks, ^GSPC for US).

### Screenshots

**Graph Explorer** — browse the seeded ~1,941 nodes; filter by node type, country, and edge confidence.
![Graph Explorer](UI_Screenshots/Screenshot%202026-05-22%20at%209.32.56%20PM.png)

**Query** — ask in Chinese, English, or mixed; the parsed event is shown above the ranked results.
![Query page](UI_Screenshots/Screenshot%202026-05-22%20at%209.32.30%20PM.png)

**News Feed** — recent crawled events across EN and ZH sources after a pipeline run, with extracted entity tags.
![News Feed](UI_Screenshots/Screenshot%202026-05-22%20at%2010.32.13%20PM.png)

**Relationship Manager** — upload CSV/PDF supplier lists; the system resolves entities and writes `SUPPLIES_TO` edges at confidence 0.85.
![Relationship Manager](UI_Screenshots/Screenshot%202026-05-22%20at%209.33.43%20PM.png)

**Pipeline Status** — trigger the daily ingestion pipeline and watch run state, article counts, and errors.
![Pipeline Status](UI_Screenshots/Screenshot%202026-05-22%20at%209.33.51%20PM.png)

---

## API

Interactive docs at `http://localhost:8000/docs` once the stack is running.

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/query` | POST | NL query → ranked companies + reasoning |
| `/market/prices` | POST | Post-event price movements via yfinance |
| `/feedback` | POST | Thumbs up/down on a ranked company — adjusts edge confidence |
| `/upload/supplier-list` | POST | Upload CSV or PDF supplier list |
| `/pipeline/trigger` | POST | Trigger daily ingestion (background) |
| `/pipeline/status` | GET | Last pipeline run status and stats |
| `/graph/nodes` | GET | Browse nodes with EN/ZH search and pagination |
| `/graph/edges` | GET | Browse edges filtered by type and confidence |
| `/graph/node/{id}/confirm` | POST | Confirm or correct an edge confidence |
| `/export/sheets` | POST | Trigger Google Sheets backup |
| `/health` | GET | Neo4j, Ollama, and query LLM connectivity |

---

## Running Without Docker

```bash
# Install dependencies
pip install -r requirements.txt

# Start the API (hot reload)
uvicorn api.main:app --reload

# Start the dashboard (in a separate terminal)
streamlit run dashboard/app.py

# Run the ingestion pipeline (use this, not daily_flow.py — see below)
python -m pipeline.run
python -m pipeline.run --max 3   # cap articles per source

# Re-seed TWSE companies
python -m graph.seed
python -m graph.seed --force     # force re-download
```

> **Note on Prefect:** `pipeline/daily_flow.py` uses Prefect 3 orchestration but conflicts with Anaconda Python's `_sqlite3` on macOS. Use `pipeline/run.py` for local runs — it is the plain-Python equivalent and what the FastAPI trigger uses.

---

## Project Structure

```
FinGraph/
├── api/                      FastAPI application (9 endpoints)
│   ├── main.py
│   └── models.py
├── crawlers/                 One module per news source
│   ├── base.py               BaseCrawler ABC + Article model
│   ├── rss_en.py             5 English RSS feeds
│   ├── anue.py               鉅亨網 JSON API
│   ├── moneydj.py            MoneyDJ scraper
│   ├── commercial_times.py   工商時報 scraper
│   ├── economic_daily.py     經濟日報 scraper
│   ├── yahoo_tw.py           Yahoo 財經 TW RSS
│   └── market_data.py        yfinance post-event price tracker
├── dashboard/                Streamlit dashboard
│   ├── app.py                Landing page + health status
│   ├── utils.py              API client, pyvis builders
│   └── pages/                5 dashboard pages
├── extraction/               LLM prompt templates
│   ├── prompts_qwen.py       Extraction prompts (entity, linkage, resolution)
│   └── prompts_query.py      Query reasoning prompts (provider-agnostic)
├── graph/                    Neo4j layer
│   ├── connection.py         Singleton connection + query/write helpers
│   ├── schema.py             DDL constraints, indexes, upsert helpers
│   ├── queries.py            Cypher query functions
│   ├── seed.py               TWSE/TPEx company seed loader
│   └── export.py             Google Sheets incremental export
├── models/                   Pydantic models
│   ├── nodes.py              Company, Technology, Product, Sector, Event
│   ├── relationships.py      Relationship, RelType, ConfidenceSource
│   └── extraction.py         ExtractionResult
├── pipeline/                 Pipeline modules
│   ├── entity_resolution.py  Three-tier bilingual resolver
│   ├── llm_extraction.py     ArticleExtractor (2 Ollama calls/article)
│   ├── relationship_mapper.py Node upserts + typed edge writes
│   ├── query.py              3-step query flow + CLI
│   ├── run.py                Plain-Python pipeline runner
│   └── daily_flow.py         Prefect 3 orchestration flow
├── config/settings.py        pydantic-settings — reads .env
├── docker/                   Dockerfile + Compose files
├── scripts/                  daily_cron.sh, smoke_test.sh
├── requirements.txt
├── .env.example
└── REQUIREMENTS.md           Full business requirements
```

---

## Design Notes

**Bilingual entity resolution** is the hardest problem in this domain. The same company appears as 台積電, TSMC, Taiwan Semiconductor, 台灣積體電路製造, 2330, 2330.TW, and TSM across different sources. The three-tier resolver (TWSE seed dict → Neo4j alias lookup → LLM fallback) handles this at >90% accuracy for Taiwan-listed companies, growing better as the alias table fills in.

**Confidence propagation** uses a weakest-link model for multi-hop paths — the path confidence is the minimum edge confidence along the chain. This penalises long speculative chains and surfaces direct, verified relationships first.

**Edge confidence adjustments** use a Cypher `CASE WHEN` pattern instead of `min()` because `min()` is an aggregation function in Cypher and cannot be used in `SET` clauses:
```cypher
SET r.confidence = CASE
  WHEN coalesce(r.confidence, 0) + $boost >= $ceiling THEN $ceiling
  ELSE coalesce(r.confidence, 0) + $boost
END
```

**pyvis on Anaconda macOS** requires a pre-registered mock `IPython.display` module in `sys.modules` before import — pyvis chains through IPython → history.py → sqlite3, triggering an Anaconda symbol conflict. Similarly, yfinance's TZ and cookie caches need to be replaced with their built-in `_TzCacheDummy` / `_CookieCacheDummy` stubs.

---

## Contributing

This is a portfolio project but contributions and suggestions are welcome.

1. Fork the repo and create a feature branch from `main`
2. Install dependencies: `pip install -r requirements.txt`
3. Open a pull request with a short description of what and why

**Good first contributions:**
- Add a new crawler (e.g. SEC EDGAR for 10-K/10-Q supply chain data)
- Improve entity resolution coverage for a specific industry sector
- Add a new dashboard visualisation

---

## Disclaimer

FinGraph is a portfolio and research project. It does not provide financial advice. All graph data is derived from public news sources and filings. Supply chain relationships inferred by LLM are probabilistic and may be incorrect — always verify before acting on them.

---

## License

MIT — see [LICENSE](LICENSE) for details.

---

*Built to demonstrate: knowledge graph engineering · bilingual NLP · hybrid LLM architecture · data pipeline design · FastAPI · Streamlit · Docker · Python 3.12*
