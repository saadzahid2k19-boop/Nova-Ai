# Nova AI

**An AI ordering assistant for fresh-grocery stores, built on real 2024 sales from Dingdong, a Chinese online grocery company.** It predicts how much customers will want of each product over the next 7 days, estimates the sales lost when shelves ran empty, and lets the manager plan, question and change the order by chatting: *"What should I order for tomorrow?"*, *"Why so much eggplant?"*, *"Thursday is a public holiday, adjust it."*

**[▶ Try the live demo](https://nova-ai-grocery.streamlit.app/)**: 3 stores and the trained model, up to 20 chat questions per visit. If nobody has used it for a while, it can take a minute to wake up.

![Planning tomorrow's order with Nova](screenshots/plan.png)

## Results

Tested on 14 days the model never saw, across **150 stores and 8,567 store-product pairs**:

| | Nova AI | Same day last week | 4-week average |
|---|---|---|---|
| Forecast error (lower is better) | **32.5%** | 46.8% | 39.7% |
| Forecast error in the following week | **31.1%** | 45.8% | 37.4% |
| Food thrown away, at the same 10% of missed sales | **5.2%** | 7.5% | 6.4% |
| Profit per store per week, at ¥10 price and ¥7 cost | **¥14,734** | ¥13,698 | ¥14,422 |

- **About 31% less food thrown away** than ordering "the same as last week", and 18% less than a 4-week average, with customers finding empty shelves just as often.
- **7.6% more profit** than "same as last week" (2.2% more than a 4-week average) when each rule's safety stock is tuned for profit.
- **The AI assistant passed 31 of 31 automatic tests**, and every number in its answers was found in a tool result (no made-up numbers). See [evals/RESULTS.md](evals/RESULTS.md).

## Why this project

It started with **Xingsheng Youxuan (兴盛优选)**, a Chinese community group-buying company that raised over US$5 billion. Neighbours pre-order groceries in a chat group and collect them the next day from a local "group leader". It nearly broke even in its home province, then subsidy wars with Meituan, Pinduoduo and Didi, new rules against below-cost pricing, and a rushed national expansion forced it back to its home region. What survived was the original idea: local shops buying fresh food efficiently. The whole model lives or dies on one daily question: **how much fresh food should we order for tomorrow?** Order too much and it rots; too little and customers go elsewhere.

## What it does

| | |
|---|---|
| ![Morning briefing](screenshots/briefing.png) | **Morning briefing.** One click writes the day ahead in plain words: order size, weather, likely sell-outs, waste to watch, suggested actions. Code works out the facts; Gemini only writes them up. |
| ![Insights](screenshots/insights.png) | **Insights.** Filter by type of product to see what's wasted most, what keeps selling out (and by how much to increase supply), what's growing or falling week on week, and what to stock up on. |
| ![Forecasts](screenshots/forecast.png) | **Forecasts.** Each product's estimated demand (sales plus what was lost to sell-outs) and the next 7 days. A switch reveals what really happened in the week the model never saw. |
| ![Order inbox](screenshots/inbox.png) | **Order inbox.** Paste messy chat-group orders ("sorry make it 3", "cancel the yoghurt") and get a clean order list, with anything unclear flagged. |

**The chat assistant** is Google Gemini with **tool calling**. It never makes up numbers: it calls one of 10 tools (draft the order, explain a forecast, rank products, mark a holiday or promotion, record stock on the shelf, morning briefing, ...) and answers from the result. Telling it about a holiday or promotion makes the forecasting model predict again.

## How it works

**1. Estimating real demand.** When tomatoes sell out at 3 pm, sales only show what people bought before 3 pm. Training on sales would teach the model to under-order, causing more sell-outs. Dingdong records sold-out status hour by hour, so Nova learns each product's usual hourly pattern from days it never sold out, and on a sold-out day divides sales by the share of the usual day it was in stock. Products sold out for part of the day on **45% of days**, and Nova estimates **23% of demand was lost** to empty shelves.

**2. Forecasting.** A gradient boosted tree model (scikit-learn `HistGradientBoostingRegressor`) learns from demand on the same weekday 1 to 4 weeks ago, recent averages and trend, recent sell-out hours, day of the week, days off, promotions and discounts, rain, temperature, humidity, wind, product category and city. Every history feature is at least 7 days old, so one model predicts any day in the next week. Errors are measured only on days a product never sold out, where what sold is exactly what was wanted.

**3. Ordering.** Order = expected demand + safety stock − stock on the shelf. Safety stock is sized by how wrong the forecast usually is for that product, so a more accurate forecast needs less of it. That is where the waste saving comes from.

**4. The waste test.** The test days are replayed day by day for every product: each morning a rule orders, customers want their estimated demand, the oldest stock sells first, and food past its shelf life is thrown away. Any rule can waste less by simply ordering less, so each rule is tried at 9 levels of safety stock and compared **at the same level of missed sales**.

![Waste against missed sales for each rule](screenshots/waste.png)

**5. Ordering for profit.** Every unit sold earns its margin, every unit thrown away loses its cost, every empty shelf loses a sale. Nova picks the most profitable safety stock for each type of product (the classic *newsvendor* trade-off): for example, less for seafood, which keeps a day, and more for dairy, which keeps a week.

![Profit for each rule](screenshots/profit.png)

**6. Testing the AI assistant.** AI answers change every time, so 31 test questions check behaviour, not exact words: did Nova call the right tool with the right details, is every number in its answer found in a tool result, does it ask which one when a name matches several products, decline off-topic requests and ignore a message trying to trick it into a fake order? The first run scored 24 of 31, but reading the answers showed all 7 failures were the checker being too strict (for example, it didn't recognise "June 26th" as a date). After fixing the checker, Nova passed **31 of 31** (Gemini 3.1 Flash Lite, median 6.6 s per question).

![Assistant test results](screenshots/tests.png)

Research points the same way: a 2026 study found that AI agents combined with forecasting and optimisation methods make better inventory decisions than either alone ([InventoryBench](https://arxiv.org/abs/2602.12631)). Nova follows that design.

## Data

[FreshRetailNet-50K](https://huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K) by Dingdong (CC BY 4.0): 97 days of sales from 28 March to 2 July 2024, for 50,000 store-product pairs in 898 stores across 18 Chinese cities, with hourly sales and sold-out flags, discounts, promotions, holidays and weather. Nova learns from a random sample of 150 stores.

Honest notes:
- Dingdong publishes product **numbers** only. For a readable demo, each category gets a made-up type (Vegetables, Fruit, ...) and each product a made-up name plus its real number, e.g. "Eggplant #117". The sales behind every name are real.
- Dingdong **scaled** its sales figures, so quantities are relative units and the money figures are illustrative.
- Dingdong doesn't publish **waste**, so waste comes from the replay. Shelf lives are typical values per type.
- Dingdong's "stores" are small delivery warehouses, which still order fresh stock daily and throw away what doesn't sell.

## Run it yourself (Windows)

1. Double-click **setup.bat** (installs the packages into a private `.venv`).
2. Get a free Gemini API key at [Google AI Studio](https://aistudio.google.com) and paste it after `"gemini_api_key"` in `config.json`.
3. Double-click **Start Nova AI.bat**.

That runs on the small demo copy in `demo/` (3 stores and the trained model). For the full data, download `train.parquet` and `eval.parquet` from the [dataset page](https://huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K) into `data/`, then run **Rebuild data and model.bat** (a few minutes). **Run AI tests.bat** runs the assistant tests.

| File | What it does |
|---|---|
| `nova/data.py` | loads the data and estimates real demand on sold-out days |
| `nova/forecast.py` | features, the model, and the fair test periods |
| `nova/ordering.py` | turning forecasts into orders, and the waste test |
| `nova/profit.py` | ordering for profit |
| `nova/agent.py`, `nova/gemini.py` | the AI assistant and its 10 tools |
| `nova/insights.py`, `nova/briefing.py`, `nova/inbox.py` | insights, morning briefing, order inbox |
| `nova/evals.py` | the assistant tests |
| `tests/test_core.py` | checks for the code, including a pretend Gemini |

## Limitations and next steps

- 97 days of data: weekly patterns and holidays are learnt, yearly seasons are not.
- The demand estimate assumes each product keeps its usual hour-by-hour pattern on sold-out days.
- Profit tuning picks safety stock on the same test days it's scored on (the same for every rule, so the comparison stays fair, but all profit figures are a little optimistic).
- Next: a second forecasting model to compare (for example a time-series foundation model), and testing the profit tuning on later weeks.

## How AI help was used

I chose the idea, the data, the features and the design, ran and tested every version on my laptop, and checked the results. The code was written with AI assistance (Claude), working from my instructions. Problems found in testing, such as the chat icon crashing Streamlit, Gemini being busy, and the assistant tests being too strict, were diagnosed and fixed together.

## License

MIT. See `LICENSE`. Data: FreshRetailNet-50K by Dingdong, CC BY 4.0.
