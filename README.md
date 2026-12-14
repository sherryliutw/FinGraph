# FinGraph

**When NVIDIA launches a new GPU, which Taiwan companies benefit?**

FinGraph answers questions like this. It maps how global tech companies connect to their suppliers in Taiwan, then explains which companies a piece of news could affect and why. You can ask in Chinese, English, or a mix of both.

![Map of global tech companies and their Taiwan suppliers](UI_Screenshots/graph-explorer.png)

## Why I built it

One product launch at Apple or NVIDIA can affect many companies in Taiwan, from chip makers to the factories that assemble the servers. Working out who is connected to whom usually takes industry knowledge or hours of reading. FinGraph keeps those connections in one place, so you can ask instead.

## What you can do

### Ask a question

Type a question such as *"NVIDIA發表新GPU，哪些台灣公司會受惠？"* and get a ranked list of companies, each with a short reason and the connection behind it.

![A question about NVIDIA's new GPU, with TSMC ranked first](UI_Screenshots/query.png)

### Explore the supply chain

Browse about 2,350 companies and see who supplies whom, and where each company sits across eight tech industries, from chip design to final assembly.

### Follow the news that matters

FinGraph reads Chinese and English financial news and filters out most of what is unrelated to tech supply chains. An "AI signal light" (AI 景氣燈號) sums up whether recent policy news looks warm or cool for the industry.

![News feed with the AI signal light at the top](UI_Screenshots/news-feed.png)

## How it works

1. **Collect:** it gathers company data from Taiwan's stock exchanges and news from Chinese and English sources.
2. **Connect:** AI picks out the companies, products and technologies in the news and adds them to a map of the supply chain.
3. **Answer:** when you ask a question, it follows the connections on that map, then AI ranks the companies and explains the result.

## Good to know

- This is a portfolio project. There is no online demo; the screenshots come from local runs on real data.
- Supplier links cover the largest customers, such as NVIDIA and Apple, so answers about smaller companies are thinner.
- News filtering and rankings use AI and can be wrong. Nothing here is investment advice.

## Want the technical details?

See the [Technical Guide](TECHNICAL.md) for the architecture, tech stack, setup steps and tests.

## License

[MIT](LICENSE)
