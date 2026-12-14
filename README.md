# FinGraph

**When NVIDIA launches a new GPU, which Taiwan companies benefit?**

FinGraph answers questions like this. It maps how global tech companies connect to their suppliers in Taiwan, then explains which companies a piece of news could affect and why. You can ask in Chinese, English, or a mix of both.

![Demo: asking which Taiwan companies benefit from a new NVIDIA GPU, then seeing the ranked companies and a graph](UI_Screenshots/demo.gif)

*Loading time is cut from this recording.*

## Why it exists

One product launch at Apple or NVIDIA can affect many companies in Taiwan, from chip makers to the factories that assemble the servers. Working out who is connected to whom usually takes industry knowledge or hours of reading. FinGraph keeps those connections in one place, so you can ask instead.

## What you can do

### Ask a question

Type a question such as *"NVIDIA發表新GPU，哪些台灣公司會受惠？"* and get a ranked list of companies, each with a short reason and the connection behind it.

![A question about NVIDIA's new GPU, with TSMC ranked first](UI_Screenshots/query.png)

### Explore the supply chain

Browse about 2,350 companies and see who supplies whom, and where each company sits across eight tech industries, from chip design to final assembly.

![Map of global tech companies and their Taiwan suppliers](UI_Screenshots/graph-explorer.png)

### Follow the news that matters

FinGraph reads Chinese and English financial news and filters out most of what is unrelated to tech supply chains. An "AI signal light" (AI 景氣燈號) sums up whether recent policy news looks warm or cool for the industry.

![News feed with the AI signal light at the top](UI_Screenshots/news-feed.png)

## How it works

1. **Collect:** it gathers company data from Taiwan's stock exchanges and news from Chinese and English sources.
2. **Connect:** AI picks out the companies, products and technologies in the news and adds them to a map of the supply chain.
3. **Answer:** when you ask a question, it follows the connections on that map, then AI ranks the companies and explains the result.

## Quick start

### What you need

- macOS or Linux with Python 3.12
- A free [Neo4j Aura](https://console.neo4j.io) database, which stores the supply chain map
- An [OpenAI API key](https://platform.openai.com/api-keys) (paid, but light use costs little)

### 1. Install

```bash
git clone https://github.com/sherryliutw/FinGraph.git
cd FinGraph
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Add your settings

```bash
cp .env.example .env
```

Open `.env` and fill in these five values. The Neo4j ones are in the credentials file offered when you create the database. Save that file, because the password is shown only once.

| Setting | Value |
|---|---|
| `NEO4J_URI` | `neo4j+s://<instance-id>.databases.neo4j.io` |
| `NEO4J_USERNAME` | From the credentials file |
| `NEO4J_PASSWORD` | From the credentials file |
| `NEO4J_DATABASE` | From the credentials file |
| `OPENAI_API_KEY` | Your OpenAI key |

### 3. Load the companies and supply chains

This takes about 40 minutes and only needs to be done once.

```bash
python -m graph.seed
python -m graph.value_chain D000 J000 K000 L000 F000 I000 G000 H000
python -m graph.foreign_companies
```

### 4. Start the app

```bash
./scripts/dev_up.sh
```

Open http://localhost:8501 and ask a question. To stop the app, run `./scripts/dev_down.sh`.

### 5. Add recent news (optional)

```bash
python -m pipeline.run --max 3 --skip-export
```

This reads up to three articles per news feed. Run it again whenever you want newer stories.

## Good to know

- This is a portfolio project. There is no online demo; the screenshots come from local runs on real data.
- Supplier links cover the largest customers, such as NVIDIA and Apple, so answers about smaller companies are thinner.
- News filtering and rankings use AI and can be wrong. Nothing here is investment advice.

## Want the technical details?

See the [Technical Guide](TECHNICAL.md) for the architecture, tech stack, Docker setup and tests.

## License

[MIT](LICENSE)
