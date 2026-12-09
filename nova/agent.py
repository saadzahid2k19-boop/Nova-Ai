"""The ordering assistant: a Gemini agent that uses the forecasts as tools.

The model never makes up numbers. When the shop owner asks something, Gemini picks a
tool (get_forecast, draft_order, adjust_order, ...), this code runs it on the real
forecasts and sends the result back, and Gemini writes the answer from that result.
"""
import json

import numpy as np
import pandas as pd

from nova import forecast as fc
from nova import briefing, insights
from nova.gemini import generate, text_of
from nova.ordering import draft_order

MAX_TOOL_ROUNDS = 6

SYSTEM = """You are Nova AI, an ordering assistant for the manager of a small fresh-grocery store in China.
You help decide how much fresh food to order. Today is {today}. Orders can be planned for these days:
{days}. The store is store {store}. The forecasts know the weather forecast, holidays and planned
promotions and discounts for those days.

Rules:
- Get every number from the tools. Never guess or invent sales, forecasts or quantities.
- When asked what to order, call draft_order and give a short summary: the total, the biggest lines,
  and anything unusual. The full order table is shown to the manager next to the chat, so don't list every line.
- When asked why, call explain_forecast and explain in plain words (weekday pattern, recent trend,
  holidays and weekends, promotions and discounts, rain, how often it sold out). Mention the main one
  or two reasons, not everything.
- Past demand already includes an estimate of sales lost when a product sold out, so say "demand", not "sales",
  when talking about it.
- If the manager tells you about a holiday, event or promotion, call mark_event so the model
  re-forecasts. If they ask for more or less of something, call adjust_order.
- For "top", "most", "which items" or overview questions (most wasted, selling out, growing, shrinking,
  biggest sellers, what to stock up on), call rank_products or stock_suggestions. Never say you don't
  have access to the data: you do, through these tools. Show the results as a short numbered list
  with the key number for each item.
- Waste figures come from Nova's replay of the 14 test days (Dingdong doesn't publish real waste);
  sell-out figures are real. Mention this briefly when you report waste.
- For a morning briefing or "what should I know about tomorrow", call morning_briefing and write a short
  briefing from its facts: the day at a glance, what to watch out for, and 2 to 3 suggested actions.
- If a product name matches several products, ask which one.
- Only help with the store's ordering, stock and sales. Politely decline anything else.
- Quantities are in units. Product names are display names for the demo; the number after # is the real product number.
- Keep answers short and friendly. Use simple Markdown (bold, short lists)."""


def _declare(name, description, properties=None, required=()):
    return {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties or {}, "required": list(required)}}


DATE = {"type": "string", "description": "Date as YYYY-MM-DD"}
PRODUCT = {"type": "string", "description": "Product name (or part of it) or product number"}
TOOLS = [
    _declare("list_products", "List the products the shop sells, optionally filtered.",
             {"search": {"type": "string", "description": "Part of a product name"},
              "family": {"type": "string", "description": "Type such as Vegetables, Fruit, Meat, Seafood, Dairy, Bakery"}}),
    _declare("get_forecast", "Predicted sales for a day, for one product, one category or everything.",
             {"date": DATE, "product": PRODUCT, "family": {"type": "string"}}, ["date"]),
    _declare("draft_order", "Draft the order for a day, including the manager's adjustments and stock on the shelf.",
             {"date": DATE}, ["date"]),
    _declare("adjust_order", "Order more or less of a product or a whole category, as a percentage.",
             {"target": {"type": "string", "description": "Product name or number, or a category"},
              "change_percent": {"type": "number", "description": "e.g. 20 for 20% more, -15 for 15% less, 0 to reset"},
              "reason": {"type": "string"}}, ["target", "change_percent"]),
    _declare("mark_event", "Tell the forecast model about a day off (holiday) or a promotion (with a discount), "
             "then re-forecast.",
             {"date": DATE, "kind": {"type": "string", "enum": ["holiday", "promotion"]},
              "product": {"type": "string", "description": "For a promotion: product name or number"}},
             ["date", "kind"]),
    _declare("set_stock", "Record how many units of a product are already on the shelf.",
             {"product": PRODUCT, "units": {"type": "number"}}, ["product", "units"]),
    _declare("explain_forecast", "The facts behind one product's forecast for a day.",
             {"product": PRODUCT, "date": DATE}, ["product", "date"]),
    _declare("rank_products", "Rank this store's products. most_wasted: highest share thrown away in the waste "
             "test. most_sold_out: biggest share of demand lost to empty shelves recently. growing / shrinking: "
             "biggest % change in demand this week vs last week (or, with ahead=true, Nova's forecast for next "
             "week vs this week). highest_demand: biggest forecast for next week.",
             {"metric": {"type": "string", "enum": ["most_wasted", "most_sold_out", "growing", "shrinking",
                                                    "highest_demand"]},
              "family": {"type": "string", "description": "Optional type, e.g. Vegetables"},
              "top": {"type": "integer", "description": "How many products (default 10)"},
              "ahead": {"type": "boolean", "description": "growing/shrinking: compare next week's forecast instead"},
              "days": {"type": "integer", "description": "most_sold_out: how many recent days (default 14)"}},
             ["metric"]),
    _declare("morning_briefing", "Facts for a morning briefing about one day: order size, weather, day off, "
             "likely sell-outs, waste to watch, biggest changes vs last week.", {"date": DATE}, ["date"]),
    _declare("stock_suggestions", "Which products to increase, decrease or keep, with the reason for each.",
             {"family": {"type": "string"}, "action": {"type": "string", "enum": ["Increase", "Decrease", "Check", "Keep"]},
              "top": {"type": "integer"}}),
]


class Planner:
    """Everything the assistant knows and has changed during one conversation."""

    def __init__(self, sales, future, model, store, waste=None):
        # Only the history before the plan week: the assistant must not see "the future"
        self.sales = sales[sales["store_nbr"].eq(store) & (sales["date"] < future["date"].min())]
        self.base_future = future
        self.model = model
        self.waste = waste      # the waste test results, for the most_wasted ranking
        self.store = int(store)
        self.events = []        # holidays and promotions the manager told us about
        self.adjustments = {}   # item_nbr or family -> extra share
        self.stock = {}         # item_nbr -> units on the shelf
        self.pre_orders = {}    # date -> {item_nbr: units} from the order inbox
        self.levels = {}        # family -> safety stock level, when ordering for maximum profit
        self.trace = []         # the tools called for the last question, with their results (for the tests)
        self.future = future
        self.order_date = future["date"].min()
        self.history = []       # the conversation in Gemini's format
        self.products = self.sales.drop_duplicates("item_nbr")[["item_nbr", "name", "family"]]

    # ----- helpers -----
    def dates(self):
        return sorted(self.future["date"].unique())

    def _date(self, text):
        date = pd.Timestamp(text)
        if date not in set(self.dates()):
            raise ValueError(f"{date:%d %b %Y} can't be planned. Choose one of: "
                             + ", ".join(f"{d:%a %d %b}" for d in self.dates()))
        return date

    def find(self, text):
        """Products matching a name or number."""
        text = str(text).strip()
        if text.isdigit():
            return self.products[self.products["item_nbr"].eq(int(text))]
        return self.products[self.products["name"].str.contains(text, case=False, regex=False)]

    def _one(self, text):
        found = self.find(text)
        if found.empty:
            raise ValueError(f"No product matches '{text}'.")
        if len(found) > 1:
            exact = found[found["name"].str.lower().eq(str(text).lower())]
            if len(exact) == 1:
                return exact.iloc[0]
            raise ValueError("Several products match: " + ", ".join(found["name"].head(8)) + ". Ask which one.")
        return found.iloc[0]

    def _rows(self, date):
        return self.future[self.future["date"].eq(date) & self.future["store_nbr"].eq(self.store)]

    # ----- tools -----
    def list_products(self, search="", family=""):
        found = self.products
        if search:
            found = found[found["name"].str.contains(search, case=False, regex=False)]
        if family:
            found = found[found["family"].str.upper().eq(family.upper())]
        return {"products": found.rename(columns={"item_nbr": "number"}).to_dict("records")}

    def get_forecast(self, date, product="", family=""):
        date = self._date(date)
        rows = self._rows(date)
        if product:
            rows = rows[rows["item_nbr"].eq(self._one(product)["item_nbr"])]
        if family:
            rows = rows[rows["family"].str.upper().eq(family.upper())]
        return {"date": f"{date:%A %d %B %Y}", "forecasts": [
            {"product": r.name, "family": r.family, "forecast": round(float(r.forecast), 1),
             "same_day_last_week": _num(r.lag_7), "average_last_4_same_weekdays": _num(r.weekday_avg_4w),
             "on_promotion": bool(r.onpromotion), "day_off": bool(r.holiday),
             "rain_mm": _num(r.rain)} for r in rows.itertuples()]}

    def draft_order(self, date):
        self.order_date = self._date(date)
        order = self.current_order()
        top = order.sort_values("order", ascending=False).head(5)
        return {"date": f"{self.order_date:%A %d %B %Y}", "total_units": int(order["order"].sum()),
                "lines": len(order),
                "biggest_lines": top[["product", "order", "forecast"]].to_dict("records"),
                "adjusted_lines": order[order["extra"].ne(0)][["product", "extra", "order"]].to_dict("records"),
                "events": self.events_text(),
                "ordering_mode": "maximum profit (safety stock tuned per type)" if self.levels else "normal"}

    def adjust_order(self, target, change_percent, reason=""):
        families = {f.upper(): f for f in self.products["family"].unique()}
        if str(target).upper() in families:
            key, label = families[str(target).upper()], families[str(target).upper()]
        else:
            product = self._one(target)
            key, label = int(product["item_nbr"]), product["name"]
        if change_percent == 0:
            self.adjustments.pop(key, None)
        else:
            self.adjustments[key] = float(change_percent) / 100
        return {"done": f"{label}: {change_percent:+g}%", "order_total_now": int(self.current_order()["order"].sum())}

    def mark_event(self, date, kind, product=""):
        date = self._date(date)
        before = self._rows(date)[["item_nbr", "forecast"]].set_index("item_nbr")["forecast"]
        if kind == "holiday":
            self.events.append({"date": str(date.date()), "holiday": True})
            day_before = date - pd.Timedelta(days=1)
            if day_before in set(self.dates()):
                self.events.append({"date": str(day_before.date()), "day_before_holiday": True})
            day_after = date + pd.Timedelta(days=1)
            if day_after in set(self.dates()):
                self.events.append({"date": str(day_after.date()), "day_after_holiday": True})
        else:
            item = self._one(product)["item_nbr"] if product else None
            self.events.append({"date": str(date.date()), "onpromotion": True, "discount": 0.85,
                                "item_nbr": item, "store_nbr": self.store})
        self.future = fc.forecast_with_changes(self.model, self.base_future, self.events)
        after = self._rows(date)[["item_nbr", "forecast"]].set_index("item_nbr")["forecast"]
        changed = (after - before).round(1)
        names = self.products.set_index("item_nbr")["name"]
        biggest = changed.abs().sort_values(ascending=False).head(5).index
        return {"done": f"Marked {kind} on {date:%A %d %B}", "total_forecast_before": round(float(before.sum()), 1),
                "total_forecast_after": round(float(after.sum()), 1),
                "biggest_changes": [{"product": names[i], "before": round(float(before[i]), 1),
                                     "after": round(float(after[i]), 1)} for i in biggest]}

    def set_stock(self, product, units):
        item = self._one(product)
        self.stock[int(item["item_nbr"])] = float(units)
        return {"done": f"{item['name']}: {units:g} on the shelf"}

    def explain_forecast(self, product, date):
        date = self._date(date)
        item = self._one(product)
        row = self._rows(date)[lambda r: r["item_nbr"].eq(item["item_nbr"])].iloc[0]
        history = self.sales[self.sales["item_nbr"].eq(item["item_nbr"])].set_index("date")["unit_sales"]
        last_8_weeks = history[history.index > history.index.max() - pd.Timedelta(weeks=8)]
        weekday = last_8_weeks.groupby(last_8_weeks.index.day_name()).mean()
        return {
            "product": item["name"], "date": f"{date:%A %d %B %Y}",
            "forecast": round(float(row["forecast"]), 1),
            "same_weekday_last_4_weeks": [_num(row[f"lag_{d}"]) for d in (7, 14, 21, 28)],
            "average_per_day_last_week_of_data": round(float(history.tail(7).mean()), 1),
            "average_per_day_last_4_weeks_of_data": round(float(history.tail(28).mean()), 1),
            "average_by_weekday_last_8_weeks": {d: round(float(v), 1) for d, v in weekday.items()},
            "holiday_that_day": bool(row["holiday"]), "day_before_a_holiday": bool(row["day_before_holiday"]),
            "day_after_a_holiday": bool(row["day_after_holiday"]),
            "on_promotion": bool(row["onpromotion"]), "price_vs_normal": _num(row["discount"]),
            "rain_forecast_mm": _num(row["rain"]), "temperature_forecast_c": _num(row["temperature"]),
            "average_sold_out_hours_per_day_recently": _num(row["sold_out_hours_7d"]),
            "usual_forecast_error_units": _num(row.get("sigma")),
        }

    def rank_products(self, metric, family="", top=10, ahead=False, days=14):
        top = max(1, min(int(top or 10), 30))
        if metric == "most_wasted":
            if self.waste is None:
                raise ValueError("The waste test results aren't loaded.")
            table = insights.most_wasted(self.waste, self.store, family, top)
            columns = ["product", "waste_pct", "simple_rule_waste_pct", "missed_pct", "suggestion"]
        elif metric == "most_sold_out":
            table = insights.most_sold_out(self.sales, self.store, family, int(days or 14), top)
            columns = ["product", "lost_pct", "days_sold_out", "avg_sold_out_hours", "suggestion"]
        elif metric in ("growing", "shrinking"):
            table = getattr(insights, metric)(self.sales, self.future, self.store, family, top, bool(ahead))
            columns = ["product", "last_week", "this_week", "next_week_forecast", "change_pct", "next_change_pct"]
        elif metric == "highest_demand":
            table = insights.highest_demand(self.sales, self.future, self.store, family, top)
            columns = ["product", "this_week", "next_week_forecast", "next_change_pct"]
        else:
            raise ValueError(f"Unknown metric {metric}")
        period = {"most_wasted": "the 14 test days replayed by Nova", "most_sold_out": f"the last {int(days or 14)} days",
                  "highest_demand": "next week's forecast"}.get(metric, "this week vs last week"
                                                                    + (" and next week's forecast" if ahead else ""))
        return {"metric": metric, "period": period, "products": _rounded(table[columns])}

    def stock_suggestions(self, family="", action="", top=15):
        table = insights.stock_suggestions(self.sales, self.future, self.waste, self.store, family)
        counts = table["action"].value_counts().to_dict()
        if action:
            table = table[table["action"].str.lower().eq(action.lower())]
        top = max(1, min(int(top or 15), 40))
        return {"counts": counts, "products": _rounded(table[["product", "action", "reason", "this_week",
                                                                "next_week_forecast"]].head(top))}

    def morning_briefing(self, date):
        return briefing.facts(self, self._date(date))

    # ----- order and events for the screen -----
    def current_order(self, date=None):
        date = pd.Timestamp(date or self.order_date)
        return draft_order(self.future, date, self.store, self.adjustments, self.stock, self.pre_orders.get(date),
                           self.levels)

    def events_text(self):
        return [f"{e['date']}: " + ("day off" if e.get("holiday") else "promotion")
                for e in self.events if e.get("holiday") or e.get("onpromotion")]

    # ----- the conversation -----
    def ask(self, question, on_tool=None):
        """Answers one message from the manager, calling tools as Gemini asks for them."""
        days = ", ".join(f"{d:%A %d %B %Y} ({d:%Y-%m-%d})" for d in self.dates())
        today = pd.Timestamp(self.dates()[0]) - pd.Timedelta(days=1)
        system = SYSTEM.format(today=f"{today:%A %d %B %Y}", days=days, store=self.store)
        start = len(self.history)
        self.trace = []
        self.history.append({"role": "user", "parts": [{"text": question}]})
        try:
            return self._answer(system, on_tool)
        except Exception:
            del self.history[start:]  # forget the unanswered question so the next one starts clean
            raise

    def _answer(self, system, on_tool):
        for _ in range(MAX_TOOL_ROUNDS):
            reply = generate(self._trimmed(), system, TOOLS)
            self.history.append(reply)  # kept whole, including any hidden "thought signatures"
            calls = [p["functionCall"] for p in reply["parts"] if "functionCall" in p]
            if not calls:
                return text_of(reply).strip() or "Done."
            responses = []
            for call in calls:
                if on_tool:
                    on_tool(call["name"], call.get("args", {}))
                result = self.run_tool(call["name"], call.get("args", {}))
                self.trace.append({"name": call["name"], "args": call.get("args", {}), "result": result})
                response = {"name": call["name"], "response": result}
                if call.get("id"):
                    response["id"] = call["id"]  # newer models match each result to its call
                responses.append({"functionResponse": response})
            self.history.append({"role": "user", "parts": responses})
        return "Sorry, that took too many steps. Could you ask in a simpler way?"

    def _trimmed(self):
        """The recent conversation, starting at a plain question so tool calls and results stay paired."""
        recent = self.history[-30:]
        for i, turn in enumerate(recent):
            if turn["role"] == "user" and any("text" in p for p in turn["parts"]):
                return recent[i:]
        return recent

    def run_tool(self, name, args):
        try:
            if name not in {t["name"] for t in TOOLS}:
                raise ValueError(f"Unknown tool {name}")
            return _clean(getattr(self, name)(**args))
        except (ValueError, KeyError, TypeError) as problem:
            return {"error": str(problem)}


def _rounded(table):
    """Table rows as plain records, with shares as whole percentages and units to one decimal."""
    records = []
    for row in table.to_dict("records"):
        clean = {}
        for key, value in row.items():
            if isinstance(value, (float, np.floating)):
                value = None if pd.isna(value) else (f"{value:.0%}" if key.endswith("pct") else round(float(value), 1))
            clean[key] = value
        records.append(clean)
    return records


def _num(value):
    return None if value is None or pd.isna(value) else round(float(value), 1)


def _clean(value):
    """Makes tool results plain JSON (no numpy numbers or dates)."""
    return json.loads(json.dumps(value, default=lambda v: v.item() if isinstance(v, np.generic) else str(v)))
