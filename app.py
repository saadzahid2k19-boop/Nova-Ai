"""Nova AI: the app. Start it with "Start Nova AI.bat" (or: streamlit run app.py)."""
import pandas as pd
import streamlit as st

from nova import forecast as fc
from nova import briefing, evals, inbox, insights, profit
from nova.agent import Planner
from nova.config import gemini_key, using_demo
from nova.data import data_ready, load_sales, stats
from nova.gemini import GeminiError, model_name
from nova.ordering import COVER_FRESH, POLICIES, load_waste_test, summarise, tradeoff, waste_at_same_service

st.set_page_config(page_title="Nova AI", page_icon="🛒", layout="wide")
st.markdown("""<style>
.block-container {padding-top: 2rem; max-width: 1400px}
[data-testid="stMetricValue"] {font-size: 1.6rem}
</style>""", unsafe_allow_html=True)
COLOURS = {"Nova AI": "#2dd4bf", "Same day last week": "#f59e0b", "4-week average": "#a78bfa"}

EXAMPLE_MESSAGES = """[08:02] Mrs Wang (4B): morning! 2 tomatoes and a box of tofu pls
[08:05] Li 7A: pak choy x2, and some pork belly
[08:06] Li 7A: oh and 3 fresh milk
[08:11] Chen 2C: can I get chicken thighs x1 and yoghurt
[08:15] Mrs Wang (4B): sorry make it 3 tomatoes
[08:20] Zhang 9F: 2 durian if got 😄
[08:24] Chen 2C: cancel the yoghurt, 2 bananas instead"""

if not data_ready():
    st.title("Nova AI")
    st.error("The data isn't here yet. Download train.parquet and eval.parquet from "
             "huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K (Files and versions, data folder), "
             "put them in the data folder, then restart Nova AI.")
    st.stop()


# ---------- data and model (prepared once, then kept in memory) ----------
@st.cache_resource(show_spinner=False)
def resources():
    saved = fc.load_model()
    if saved is None:
        from prepare_data import prepare
        with st.status("First start: preparing the data and training the model (a few minutes)…",
                       expanded=True) as status:
            prepare(progress=st.write)
            status.update(label="Ready", state="complete")
        saved = fc.load_model()
    return load_sales(), saved, fc.load_future(), fc.load_test(), load_waste_test()


sales, saved, future, test, waste = resources()
results = saved["results"]
facts = stats(sales)
DEMO_QUESTION_LIMIT = 20  # the online demo shares one free Gemini key, so each visitor gets a few questions
stores = sorted(sales.loc[sales["shown"], "store_nbr"].unique())
today = pd.Timestamp(saved["last_known"])

# ---------- sidebar ----------
with st.sidebar:
    st.markdown("## 🛒 Nova AI")
    st.caption("AI ordering assistant for a fresh-grocery store")
    store = st.selectbox("Store", stores, format_func=lambda s: f"Store {s}")
    st.markdown(f"**Today in the data:** {today:%A %d %B %Y}")
    st.markdown(f"**AI model:** {model_name() if gemini_key() else 'no Gemini key yet'}")
    if st.button("Start a new conversation", width="stretch"):
        st.session_state.pop(f"planner_{store}", None)
        st.session_state.pop(f"chat_{store}", None)
        st.rerun()
    with st.expander("💰 Prices, for profit"):
        st.caption("Dingdong publishes no prices, so set your own. Used by the profit view and "
                   "\"order for maximum profit\".")
        price = st.number_input("Selling price per unit (¥)", 0.5, 1000.0, profit.DEFAULT_PRICE, 0.5)
        cost = st.number_input("Cost price per unit (¥)", 0.1, 1000.0, min(profit.DEFAULT_COST, price - 0.1), 0.5)
        if cost >= price:
            st.warning("Cost should be below the selling price.")
    st.divider()
    st.caption("**Data:** real sales from Dingdong, a Chinese online fresh-grocery company "
               "(FreshRetailNet-50K, spring 2024, CC BY 4.0). Product names are made up to make the demo "
               "readable; the number after # is Dingdong's real product number. Dingdong published scaled "
               "sales figures, so quantities are relative units, not real counts.")

planner_key, chat_key = f"planner_{store}", f"chat_{store}"
if planner_key not in st.session_state:
    st.session_state[planner_key] = Planner(sales, future, saved["model"], store, waste)
    st.session_state[chat_key] = []
planner: Planner = st.session_state[planner_key]
chat = st.session_state[chat_key]
dates = planner.dates()

# Quick questions that fit this store
first_day = planner.current_order(dates[0])
top_product = first_day.sort_values("forecast", ascending=False)["product"].iloc[0]
workday = next((d for d in dates[1:] if not planner._rows(d)["holiday"].max()), dates[1])
QUICK_QUESTIONS = ["What should I order for tomorrow?", f"Why so much {top_product}?",
                   f"{workday:%A} is a public holiday this year. Adjust the order.",
                   "Order 20% more vegetables for the weekend",
                   "Top 10 items with the most waste", "Which items keep selling out?"]

plan_tab, insights_tab, inbox_tab, forecast_tab, test_tab = st.tabs(
    ["🛒  Plan orders", "💡  Insights", "📥  Order inbox", "📈  Forecasts", "🧪  Waste test"])

# ---------- Plan orders: chat on the left, the live order on the right ----------
with plan_tab:
    left, right = st.columns([5, 6], gap="large")
    with left:
        st.subheader("Ask Nova")
        if not gemini_key():
            st.warning("Add your free Gemini API key to config.json (\"gemini_api_key\") and restart to chat. "
                       "The order table, forecasts and waste test work without it.")
        messages = st.container(height=480)
        for role, text in chat:
            messages.chat_message(role, avatar=":material/auto_awesome:" if role == "assistant" else None).markdown(text)
        quick = st.columns(2)
        clicked = None
        for i, question in enumerate(QUICK_QUESTIONS):
            if quick[i % 2].button(question, key=f"q{i}", width="stretch"):
                clicked = question
        typed = st.chat_input("Ask about the order…")
        question = typed or clicked
        asked = sum(1 for role, _ in chat if role == "user")
        if question and using_demo() and asked >= DEMO_QUESTION_LIMIT:
            st.warning(f"The online demo allows {DEMO_QUESTION_LIMIT} questions per visit. To keep going, run "
                       "Nova AI on your own computer (see the README).")
            question = None
        if question:
            chat.append(("user", question))
            messages.chat_message("user").markdown(question)
            with messages.chat_message("assistant", avatar=":material/auto_awesome:"):
                steps = st.empty()
                shown = []

                def show_tool(name, args):
                    shown.append(f"`{name}` {', '.join(f'{k}={v}' for k, v in args.items())}")
                    steps.caption("Using tools: " + " → ".join(shown))
                try:
                    with st.spinner("Thinking…"):
                        answer = planner.ask(question, on_tool=show_tool)
                except GeminiError as problem:
                    answer = f"⚠️ {problem}"
                st.markdown(answer)
            chat.append(("assistant", answer))
            st.rerun()

    with right:
        index = dates.index(planner.order_date) if planner.order_date in dates else 0
        chosen = st.selectbox("Order for", dates, index=index, format_func=lambda d: f"{d:%A %d %B %Y}")
        planner.order_date = pd.Timestamp(chosen)
        max_profit = st.toggle("Order for maximum profit", value=bool(planner.levels),
                               help="Tunes the safety stock for each type of product to make the most money at the "
                                    "prices in the sidebar, using the waste test. Off: the normal safety stock.")
        planner.levels = profit.best_levels(waste, price, cost) if max_profit else {}
        order = planner.current_order()
        day = planner._rows(planner.order_date).iloc[0]
        a, b, c, d = st.columns(4)
        a.metric("Units to order", f"{int(order['order'].sum()):,}")
        b.metric("Products", len(order))
        c.metric("Weather", f"{day['temperature']:.0f}°C", f"{day['rain']:.1f} mm rain", delta_color="off")
        d.metric("Day", "Day off" if day["holiday"] else "Workday")
        if planner.events_text():
            st.info("Told Nova about: " + "; ".join(planner.events_text()))
        brief_key = f"briefing_{store}_{planner.order_date:%Y%m%d}"
        if st.button(f"☀️ Morning briefing for {planner.order_date:%A}", width="stretch"):
            with st.spinner("Writing the briefing…"):
                st.session_state[brief_key] = briefing.write(planner, planner.order_date)
        if brief_key in st.session_state:
            text, source = st.session_state[brief_key]
            with st.container(border=True):
                st.markdown(text)
                st.caption(f"Written by {source} from Nova's numbers.")
                st.download_button("Download briefing", text, file_name=f"nova-briefing-{planner.order_date:%Y-%m-%d}.md")
        st.dataframe(
            order.drop(columns=["item_nbr"]), hide_index=True, width="stretch", height=440,
            column_config={
                "product": "Product", "family": "Type",
                "forecast": st.column_config.NumberColumn("Expected demand", format="%.1f"),
                "safety": st.column_config.NumberColumn("Safety stock", format="%.1f",
                                                        help="Extra to cover the forecast being wrong"),
                "extra": st.column_config.NumberColumn("Your change", format="percent"),
                "on_shelf": st.column_config.NumberColumn("On shelf", format="%.0f"),
                "pre_orders": st.column_config.NumberColumn("Pre-orders", format="%.0f"),
                "order": st.column_config.NumberColumn("Order", format="%d"),
            })
        st.download_button("Download order (CSV)", order.to_csv(index=False),
                           file_name=f"nova-order-store{store}-{planner.order_date:%Y-%m-%d}.csv")

# ---------- Insights: what's wasted, what sells out, what's growing ----------
def percent(label, help=None):
    return st.column_config.NumberColumn(label, format="percent", help=help)


def units(label, help=None):
    return st.column_config.NumberColumn(label, format="%.0f", help=help)


with insights_tab:
    st.subheader(f"Insights for store {store}")
    f1, f2, f3 = st.columns(3)
    families = ["All types"] + sorted(planner.products["family"].unique())
    family_pick = f1.selectbox("Type of product", families)
    family = None if family_pick == "All types" else family_pick
    top = f2.select_slider("Show top", [5, 10, 15, 20, 30], value=10)
    days = f3.select_slider("Sell-outs over the last", [7, 14, 28], value=14, format_func=lambda d: f"{d} days")

    wasted_tab, sold_out_tab, change_tab, advice_tab = st.tabs(
        ["🗑️ Most wasted", "📦 Selling out", "📊 Weekly change", "✅ What to stock up on"])

    with wasted_tab:
        table = insights.most_wasted(waste, store, family, top)
        st.caption(f"From the waste test: the {results['test_start']:%d %b} to {results['test_end']:%d %b} days replayed, "
                   "ordering the Nova way. Dingdong doesn't publish real waste, so this is \"what would be thrown away "
                   "if you ordered like this\". Short shelf life plus unpredictable demand means more waste.")
        if table.empty:
            st.info("No products with enough sales for this filter.")
        else:
            st.bar_chart(table.set_index("product")[["waste_pct", "simple_rule_waste_pct"]].rename(columns={
                "waste_pct": "Nova AI", "simple_rule_waste_pct": "Same day last week"}) * 100,
                horizontal=True, stack=False, color=["#2dd4bf", "#f59e0b"], y_label="", x_label="% of ordered thrown away")
            st.dataframe(table.drop(columns=["store_nbr", "item_nbr"]), hide_index=True, width="stretch", column_config={
                "product": "Product", "family": "Type", "ordered": units("Ordered"), "wasted": units("Thrown away"),
                "waste_pct": percent("Waste, Nova AI"), "simple_rule_waste_pct": percent("Waste, same day last week"),
                "missed_pct": percent("Missed sales, Nova AI"), "suggestion": "Suggestion"})

    with sold_out_tab:
        table = insights.most_sold_out(planner.sales, store, family, days, top)
        st.caption(f"Real sold-out hours from the last {days} days. Demand includes Nova's estimate of what customers "
                   "wanted after the shelf was empty; the lost part is what better supply could have sold.")
        if table.empty:
            st.info("No products with enough sales for this filter.")
        else:
            st.bar_chart(table.set_index("product")[["sold", "lost"]].rename(
                columns={"sold": "Sold", "lost": "Lost to sell-outs"}), horizontal=True,
                color=["#64748b", "#f43f5e"], y_label="", x_label="Units")
            st.dataframe(table.drop(columns=["store_nbr", "item_nbr", "days"]), hide_index=True, width="stretch",
                         column_config={"product": "Product", "family": "Type", "demand": units("Demand"),
                                        "sold": units("Sold"), "lost": units("Lost"), "lost_pct": percent("Lost share"),
                                        "days_sold_out": st.column_config.NumberColumn("Days it sold out", format="%d"),
                                        "avg_sold_out_hours": st.column_config.NumberColumn(
                                            "Sold-out hours a day", format="%.1f"),
                                        "suggestion": "Suggestion"})

    with change_tab:
        view = st.radio("Compare", ["This week vs last week", "Next week (Nova's forecast) vs this week"], horizontal=True)
        ahead = view.startswith("Next")
        column = "next_change_pct" if ahead else "change_pct"
        changes = insights.weekly_change(planner.sales, planner.future, store, family).dropna(subset=[column])
        if changes.empty:
            st.info("No products with enough sales for this filter.")
        else:
            this_total, last_total = changes["this_week"].sum(), changes["last_week"].sum()
            next_total = changes["next_week_forecast"].sum()
            m1, m2, m3 = st.columns(3)
            m1.metric("Demand last week", f"{last_total:,.0f}")
            m2.metric("Demand this week", f"{this_total:,.0f}", f"{this_total / last_total - 1:+.1%}")
            m3.metric("Forecast next week", f"{next_total:,.0f}", f"{next_total / this_total - 1:+.1%}")
            risers = changes.nlargest(top, column).set_index("product")[[column]] * 100
            fallers = changes.nsmallest(top, column).set_index("product")[[column]] * 100
            c1, c2 = st.columns(2)
            c1.markdown("**Growing fastest**")
            c1.bar_chart(risers.rename(columns={column: "% change"}), horizontal=True, color="#2dd4bf",
                         y_label="", x_label="% change")
            c2.markdown("**Falling fastest**")
            c2.bar_chart(fallers.rename(columns={column: "% change"}), horizontal=True, color="#f43f5e",
                         y_label="", x_label="% change")
            st.dataframe(changes.sort_values(column, ascending=False).drop(columns=["store_nbr", "item_nbr"]),
                         hide_index=True, width="stretch", column_config={
                             "product": "Product", "family": "Type", "last_week": units("Last week"),
                             "this_week": units("This week"), "next_week_forecast": units("Next week (forecast)"),
                             "change_pct": percent("This vs last week"), "next_change_pct": percent("Next vs this week")})
            st.caption("Weeks are the 7 days up to today and the 7 before. Products selling under 20 units a week are "
                       "left out, because a few units make percentages jump around.")

    with advice_tab:
        advice = insights.stock_suggestions(planner.sales, planner.future, waste, store, family, days)
        counts = advice["action"].value_counts()
        cols = st.columns(4)
        for col, action in zip(cols, ["Increase", "Decrease", "Check", "Keep"]):
            col.metric(action, int(counts.get(action, 0)))
        show = st.multiselect("Show", ["Increase", "Decrease", "Check", "Keep"], default=["Increase", "Decrease", "Check"])
        st.dataframe(advice[advice["action"].isin(show)][["product", "family", "action", "reason", "this_week",
                                                         "next_week_forecast", "lost_pct", "waste_pct"]],
                     hide_index=True, width="stretch", column_config={
                         "product": "Product", "family": "Type", "action": "Action", "reason": "Why",
                         "this_week": units("This week"), "next_week_forecast": units("Next week (forecast)"),
                         "lost_pct": percent("Lost to sell-outs"), "waste_pct": percent("Waste in the test")})
        st.caption("Increase: lost at least 15% of demand to sell-outs, or forecast to grow 20% or more. "
                   "Decrease: forecast to fall 20% or more, or rarely sells out but spoils a lot in the waste test. "
                   "Check: signals point both ways.")

# ---------- Order inbox ----------
with inbox_tab:
    st.subheader("Order inbox")
    st.caption("Paste orders from your neighbourhood chat group. Nova turns them into a clean list, "
               "follows changes and cancellations, and flags anything to check.")
    text = st.text_area("Chat messages", EXAMPLE_MESSAGES, height=210)
    if st.button("Read orders", type="primary"):
        try:
            with st.spinner("Reading the messages…"):
                st.session_state["inbox"] = inbox.read_orders(text, planner.products)
        except (GeminiError, ValueError) as problem:
            st.error(str(problem))
    if "inbox" in st.session_state:
        lines, questions = st.session_state["inbox"]
        st.dataframe(lines.drop(columns=["product_number"]), hide_index=True, width="stretch")
        for q in questions:
            st.warning(f"Check: {q}")
        total = inbox.totals(lines)
        st.markdown("**Total per product**")
        st.dataframe(total.drop(columns=["product_number"]), hide_index=True)
        pickup = st.selectbox("Pickup day", dates, format_func=lambda d: f"{d:%A %d %B}")
        if st.button("Add to that day's order"):
            planner.pre_orders[pd.Timestamp(pickup)] = dict(zip(total["product_number"].astype(int), total["quantity"]))
            st.success(f"Added as pre-orders to the order for {pickup:%A %d %B}. See the Plan orders tab.")

# ---------- Forecasts ----------
with forecast_tab:
    st.subheader("Forecasts")
    names = planner.products.sort_values("name")
    pick = st.selectbox("Product", names["item_nbr"], format_func=dict(zip(names["item_nbr"], names["name"])).get)
    history = planner.sales[planner.sales["item_nbr"] == pick].set_index("date")
    ahead = planner.future[(planner.future["store_nbr"] == store) & (planner.future["item_nbr"] == pick)].set_index("date")
    reveal = st.toggle("Show what really happened in the plan week",
                       help="Nova never sees these days. This compares its forecast with what customers actually wanted.")
    chart = pd.DataFrame({"Sold": history["sold"].tail(42), "Demand (estimated)": history["unit_sales"].tail(42)})
    chart = chart.join(ahead["forecast"].rename("Forecast"), how="outer")
    colours = ["#a78bfa", "#64748b", "#2dd4bf"]
    if reveal:
        chart = chart.join(ahead["actual_demand"].rename("What really happened"), how="outer")
        colours.append("#f43f5e")
    st.markdown("**Last 6 weeks and the next 7 days**")
    st.line_chart(chart, color=colours)
    st.caption("Demand is higher than sold on days the product sold out: the gap is the estimate of sales lost.")

    st.markdown("**The test weeks: what customers wanted vs each rule's prediction**")
    past = test[(test["store_nbr"] == store) & (test["item_nbr"] == pick)].set_index("date")
    st.line_chart(past[["unit_sales", "nova", "simple"]].rename(
        columns={"unit_sales": "Demand", "nova": "Nova AI", "simple": "Same day last week"}),
        color=["#e5e7eb", "#2dd4bf", "#f59e0b"])

# ---------- Waste test ----------
with test_tab:
    st.subheader("Waste test")
    st.caption(f"The model was trained without the test days ({results['test_start']:%d %b} to "
               f"{results['test_end']:%d %b %Y}). Those days are replayed one by one for every product in "
               f"{facts['stores']} stores: each morning a rule orders stock, customers want what they "
               "really wanted (including the estimate for sold-out hours), the oldest stock sells first, and food "
               "past its shelf life is thrown away.")

    st.markdown("**1. How accurate is the forecast?**")
    cols = st.columns(3)
    for col, (rule, score) in zip(cols, results["scores"].items()):
        col.metric(rule, f"{score:.1%}",
                   None if rule == "Nova AI" else f"{score - results['scores']['Nova AI']:+.1%} more error",
                   delta_color="off")
    st.caption("Forecast error on days the product never sold out (so what sold is exactly what was wanted): "
               "total units the forecast was off by, as a share of units sold. Lower is better. "
               f"In the plan week, which the model never saw, Nova AI's error was "
               f"{results['plan_scores']['Nova AI']:.1%}.")

    st.markdown("**2. How much food is wasted?**")
    st.caption("Any rule can waste less by ordering less, but then more customers find empty shelves. "
               "So each rule is tried with several amounts of safety stock, and compared at the same level of "
               "missed sales.")
    points = tradeoff(waste)
    st.scatter_chart(points.assign(**{"Missed sales": points["missed_pct"] * 100, "Waste": points["waste_pct"] * 100}),
                     x="Missed sales", y="Waste", color="rule", x_label="Missed sales (% of demand)",
                     y_label="Thrown away (% of ordered)")
    same = waste_at_same_service(waste, 0.10)
    cols = st.columns(3)
    for col, (rule, value) in zip(cols, same.items()):
        col.metric(f"{rule}: waste at 10% missed sales", f"{value:.1%}",
                   None if rule == "Nova AI" else f"Nova wastes {1 - same['Nova AI'] / value:.0%} less",
                   delta_color="off")

    st.markdown(f"**3. At Nova's normal safety stock ({COVER_FRESH} × its usual error)**")
    st.dataframe(summarise(waste), width="stretch", column_config={
        "Waste (% of ordered)": st.column_config.NumberColumn(format="percent"),
        "Missed sales (% of demand)": st.column_config.NumberColumn(format="percent")})
    st.markdown("**4. How much money does it make?**")
    st.caption(f"At ¥{price:g} selling price and ¥{cost:g} cost price (change them in the sidebar): every unit sold "
               f"earns ¥{price - cost:g}, every unit thrown away loses ¥{cost:g}. Each rule gets its own most profitable "
               "safety stock for each type of product, picked on the same test days (a little optimistic for all "
               "rules alike). Dingdong's sales are scaled, so the money is illustrative.")
    curve = profit.profit_curve(waste, price, cost)
    st.line_chart(curve.pivot(index="cover", columns="rule", values="profit")[list(POLICIES.values())],
                  color=[COLOURS[r] for r in POLICIES.values()], x_label="Safety stock (× usual error)",
                  y_label="Profit over the test days (¥)")
    gains = profit.headline(waste, price, cost)
    table = profit.compare(waste, price, cost)
    cols = st.columns(3)
    cols[0].metric("Nova AI: profit per store per week", f"¥{table.loc['Nova AI', 'per_store_per_week']:,.0f}")
    for col, (rule, (yuan, share)) in zip(cols[1:], gains.items()):
        col.metric(f"vs {rule}", f"¥{yuan:+,.0f} a week", f"{share:+.1%} profit", delta_color="normal")
    st.dataframe(table, width="stretch", column_config={
        "profit_normal": st.column_config.NumberColumn("Profit, normal safety stock (¥)", format="%.0f"),
        "profit_best": st.column_config.NumberColumn("Profit, best safety stock (¥)", format="%.0f"),
        "waste_pct_best": st.column_config.NumberColumn("Waste at best", format="percent"),
        "missed_pct_best": st.column_config.NumberColumn("Missed sales at best", format="percent"),
        "per_store_per_week": st.column_config.NumberColumn("Per store per week (¥)", format="%.0f")})

    st.markdown("**5. How reliable is the AI assistant?**")
    tested = evals.load_summary()
    if tested is None:
        st.info("Not tested yet. Double-click \"Run AI tests.bat\" in the Nova AI folder: it asks Nova about 30 "
                "questions and checks each answer automatically (right tool, real numbers, good behaviour).")
    else:
        summary, cases = tested
        cols = st.columns(4)
        cols[0].metric("Tests passed", f"{summary['passed']} of {summary['cases']}", f"{summary['pass_rate']:.0%}",
                       delta_color="off")
        cols[1].metric("Answers with only real numbers", f"{summary['grounded_rate']:.0%}")
        cols[2].metric("Median time per question", f"{summary['median_seconds']:.1f} s")
        cols[3].metric("Tested", summary["date"], summary["model"], delta_color="off")
        st.dataframe(pd.DataFrame(summary["by_category"].items(), columns=["Category", "Passed"]), hide_index=True)
        with st.expander("Every test"):
            st.dataframe(cases[["passed", "id", "category", "question", "tools", "seconds", "problems"]],
                         hide_index=True, width="stretch", column_config={
                             "passed": st.column_config.CheckboxColumn("Passed"), "id": "Test",
                             "seconds": st.column_config.NumberColumn("Time (s)", format="%.1f")})
        st.caption("Each answer is checked for behaviour, not exact words: did Nova use the right tool with the "
                   "right details, is every number in its answer found in a tool result, does it ask when a "
                   "name is unclear, stay on topic and ignore attempts to trick it. Full answers: evals/RESULTS.md.")

    st.markdown("**Forecast error by type of product**")
    st.dataframe(results["by_family"], width="stretch",
                 column_config={c: st.column_config.NumberColumn(format="percent")
                                for c in results["by_family"].columns})
    st.caption(f"Sold-out hours: products sold out for part of the day on {facts['sold_out_day_share']:.0%} "
               f"of days; Nova estimates {facts['lost_share']:.0%} of demand was lost to sell-outs. Limits: the demand estimate "
               "assumes each product's usual hour-by-hour pattern; shelf lives are typical values per type.")
