"""Morning briefing: one short note for the manager about the day ahead.

The facts are worked out in code (order total, weather, likely sell-outs, waste to watch,
biggest changes), then Gemini writes them up in plain words. Without a Gemini key, or if
Gemini is busy, a simple written version is used, so the briefing always works.
"""
import pandas as pd

from nova import insights
from nova.gemini import GeminiError, generate, text_of

PROMPT = """Write a short morning briefing for the manager of a fresh-grocery store, using ONLY these facts
(JSON below). Don't add any number that isn't in the facts.

Format (Markdown, under 170 words):
**{title}**
- 2 to 3 bullets: the day at a glance (order size and how it compares, weather, day off, events)
**Watch out**
- 2 to 3 bullets: likely sell-outs and items that tend to be wasted
**Suggested actions**
- 2 to 3 short, concrete bullets

Facts:
{facts}"""


def facts(planner, date):
    """Everything worth knowing about one day, worked out from the forecasts and history."""
    date = pd.Timestamp(date)
    day = planner._rows(date)
    order = planner.current_order(date)
    same_day_last_week = float(day["lag_7"].sum())
    forecast_total = float(day["forecast"].sum())
    movers = day.assign(change=day["forecast"] / day["lag_7"].replace(0, float("nan")) - 1)
    movers = movers[movers["lag_7"].ge(5) | movers["forecast"].ge(5)].dropna(subset=["change"])
    sold_out = insights.most_sold_out(planner.sales, planner.store, days=7, top=5)
    sold_out = sold_out[sold_out["lost_pct"].ge(0.15)]
    wasted = (insights.most_wasted(planner.waste, planner.store, top=3) if planner.waste is not None
              else pd.DataFrame(columns=["product", "waste_pct"]))
    wasted = wasted[wasted["waste_pct"].ge(0.15)]
    return {
        "date": f"{date:%A %d %B %Y}",
        "day_off": bool(day["holiday"].max()),
        "weather": {"rain_mm": round(float(day["rain"].iloc[0]), 1),
                    "temperature_c": round(float(day["temperature"].iloc[0]), 1)},
        "events_told_to_nova": planner.events_text(),
        "order_total_units": int(order["order"].sum()),
        "products": int(len(order)),
        "expected_demand_units": round(forecast_total),
        "demand_same_day_last_week_units": round(same_day_last_week),
        "change_vs_same_day_last_week": f"{forecast_total / same_day_last_week - 1:+.0%}" if same_day_last_week else None,
        "biggest_order_lines": [{"product": r.product, "order": int(r.order)}
                                for r in order.nlargest(5, "order").itertuples()],
        "rising_vs_last_week": [{"product": r.name, "change": f"{r.change:+.0%}"}
                                for r in movers.nlargest(3, "change").itertuples() if r.change > 0.1],
        "falling_vs_last_week": [{"product": r.name, "change": f"{r.change:+.0%}"}
                                 for r in movers.nsmallest(3, "change").itertuples() if r.change < -0.1],
        "selling_out_recently": [{"product": r.product, "demand_lost_to_sell_outs": f"{r.lost_pct:.0%}",
                                  "suggestion": r.suggestion} for r in sold_out.itertuples()],
        "waste_watch": [{"product": r.product, "waste_in_test": f"{r.waste_pct:.0%}"} for r in wasted.itertuples()],
        "pre_orders_from_inbox": int(sum(planner.pre_orders.get(date, {}).values())),
    }


def plain(info):
    """The briefing without Gemini: a simple written version of the facts."""
    lines = [f"**Morning briefing: {info['date']}**",
             f"- Order **{info['order_total_units']:,} units** across {info['products']} products. Expected demand "
             f"{info['expected_demand_units']:,} ({info['change_vs_same_day_last_week'] or 'n/a'} vs the same day last week).",
             f"- Weather: {info['weather']['temperature_c']}°C, {info['weather']['rain_mm']} mm rain."
             + (" It's a day off." if info["day_off"] else "")]
    if info["events_told_to_nova"]:
        lines.append("- Planned: " + "; ".join(info["events_told_to_nova"]))
    lines.append("**Watch out**")
    for item in info["selling_out_recently"][:3]:
        lines.append(f"- {item['product']} lost {item['demand_lost_to_sell_outs']} of demand to sell-outs this week.")
    for item in info["waste_watch"][:2]:
        lines.append(f"- {item['product']} wasted {item['waste_in_test']} in the waste test.")
    if len(lines) and lines[-1] == "**Watch out**":
        lines.append("- Nothing unusual.")
    lines.append("**Suggested actions**")
    for item in info["selling_out_recently"][:2]:
        lines.append(f"- {item['product']}: {item['suggestion'].lower()}.")
    if info["rising_vs_last_week"]:
        lines.append("- Check stock of " + ", ".join(i["product"] for i in info["rising_vs_last_week"]) + " (rising).")
    return "\n".join(lines)


def write(planner, date):
    """(briefing text, source) where source says whether Gemini wrote it."""
    import json
    info = facts(planner, date)
    try:
        reply = generate([{"role": "user", "parts": [{"text": PROMPT.format(
            title=f"Morning briefing: {info['date']}", facts=json.dumps(info, ensure_ascii=False, indent=1))}]}],
            temperature=0.3)
        text = text_of(reply).strip()
        if text:
            return text, "Gemini"
    except GeminiError:
        pass
    return plain(info), "template (Gemini unavailable)"
