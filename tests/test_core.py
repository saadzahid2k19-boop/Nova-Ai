"""Checks the parts that don't need Gemini, plus the agent loop with a pretend Gemini.

Needs the prepared data (run prepare_data.py first).  Run:  python -m tests.test_core
"""
import json

import numpy as np
import pandas as pd

from nova import agent as agent_module
from nova import forecast as fc
from nova import inbox
from nova.data import estimate_demand, load_sales
from nova.ordering import Shelf, load_waste_test, order_quantity


def _planner():
    sales = load_sales()
    store = int(sales.loc[sales["shown"], "store_nbr"].iloc[0])
    return agent_module.Planner(sales, fc.load_future(), fc.load_model()["model"], store, load_waste_test())


def test_demand_estimate():
    """Sold out from 2 pm on a product that sells evenly from 8 am to 8 pm: about half its demand was lost."""
    even = np.zeros(24)
    even[8:20] = 1.0
    days = []
    for _ in range(10):  # ten normal days teach the hourly pattern
        days.append({"store_id": 1, "product_id": 1, "sale_amount": 12.0, "hours_sale": even.copy(),
                     "hours_stock_status": np.zeros(24)})
    sold_out = np.zeros(24)
    sold_out[14:] = 1
    days.append({"store_id": 1, "product_id": 1, "sale_amount": 6.0, "hours_sale": np.r_[even[:14], np.zeros(10)],
                 "hours_stock_status": sold_out})
    demand, available = estimate_demand(pd.DataFrame(days))
    assert demand[0] == 12.0
    assert 10.5 < demand[-1] < 12.5, demand[-1]


def test_shelf():
    shelf = Shelf(life=2)
    assert shelf.day(arriving=10, wanted=4) == (0, 0)      # 6 left
    assert shelf.day(arriving=0, wanted=1) == (5, 0)       # the first batch expires after 2 days
    assert shelf.day(arriving=3, wanted=5) == (0, 2)       # 2 customers missed out


def test_order_quantity():
    assert order_quantity(10, 4, perishable=1) == 13          # 10 + 0.75 x 4
    assert order_quantity(10, 4, perishable=1, on_shelf=20) == 0
    assert order_quantity(10, 0, perishable=1, extra=0.2) == 12


def test_no_peeking_at_the_future():
    planner = _planner()
    assert planner.sales["date"].max() < planner.dates()[0]


def test_agent_tools():
    planner = _planner()
    first = str(planner.dates()[0].date())
    order = planner.run_tool("draft_order", {"date": first})
    assert order["total_units"] > 0, order
    assert "error" in planner.run_tool("get_forecast", {"date": "2030-01-01"})
    before = planner.current_order()["order"].sum()
    family = planner.products["family"].iloc[0]
    planner.run_tool("adjust_order", {"target": family, "change_percent": 50})
    assert planner.current_order()["order"].sum() > before
    product = planner.products["name"].iloc[0]
    explained = planner.run_tool("explain_forecast", {"product": product, "date": first})
    assert explained["product"] == product and "rain_forecast_mm" in explained, explained
    number = str(planner.products["item_nbr"].iloc[0])
    assert planner.run_tool("get_forecast", {"date": first, "product": number})["forecasts"]
    workday = next(d for d in planner.dates() if not planner._rows(d)["holiday"].max())
    event = planner.run_tool("mark_event", {"date": str(workday.date()), "kind": "holiday"})
    print("  day off changed the forecast:", event["total_forecast_before"], "->", event["total_forecast_after"])


def test_rankings():
    planner = _planner()
    for metric in ("most_wasted", "most_sold_out", "growing", "shrinking", "highest_demand"):
        result = planner.run_tool("rank_products", {"metric": metric, "top": 5})
        assert "error" not in result and 0 < len(result["products"]) <= 5, (metric, result)
    wasted = planner.run_tool("rank_products", {"metric": "most_wasted", "top": 5})["products"]
    shares = [float(p["waste_pct"].rstrip("%")) for p in wasted]
    assert shares == sorted(shares, reverse=True), shares
    family = planner.products["family"].iloc[0]
    rows = planner.run_tool("rank_products", {"metric": "most_sold_out", "family": family})["products"]
    names = set(planner.products.loc[planner.products["family"].eq(family), "name"])
    assert all(r["product"] in names for r in rows)
    advice = planner.run_tool("stock_suggestions", {"action": "Increase", "top": 5})
    assert all(p["action"] == "Increase" for p in advice["products"]) and advice["counts"]


def test_profit():
    from nova import profit
    waste = load_waste_test()
    levels = profit.best_levels(waste, price=10, cost=7)
    cheap = profit.best_levels(waste, price=10, cost=1)
    assert set(levels) == set(waste["family"])
    # When throwing food away costs less, the best safety stock can only stay the same or go up
    assert all(cheap[f] >= levels[f] for f in levels), (levels, cheap)
    table = profit.compare(waste, 10, 7)
    assert (table["profit_best"] >= table["profit_normal"] - 1e-6).all()
    planner = _planner()
    normal = planner.current_order()["order"].sum()
    planner.levels = cheap
    assert planner.current_order()["order"].sum() >= normal


def test_briefing():
    from nova import briefing
    planner = _planner()
    info = briefing.facts(planner, planner.dates()[0])
    assert info["order_total_units"] == int(planner.current_order(planner.dates()[0])["order"].sum())
    text = briefing.plain(info)
    assert "Morning briefing" in text and "Suggested actions" in text


def test_eval_number_check():
    from nova.evals import ungrounded_numbers
    trace = [{"result": {"total_units": 1878, "lines": [{"order": 62, "forecast": 41.3}], "waste_pct": "53%"}}]
    good = "1. Order **1,878 units** on 19 June 2024. Garlic #70: 62 units (about 41 expected). Waste 53%."
    assert ungrounded_numbers(good, trace, "What should I order?") == []
    assert ungrounded_numbers("Order 2,450 units, up 35%.", trace, "") == ["2,450", "35%"]


def test_agent_loop():
    """A pretend Gemini that first asks for a tool, then answers using the result."""
    planner = _planner()
    first = str(planner.dates()[0].date())
    replies = iter([
        {"role": "model", "parts": [{"functionCall": {"name": "draft_order", "args": {"date": first}, "id": "a1"}}]},
        {"role": "model", "parts": [{"text": "Order **1,234 units** tomorrow."}]},
    ])
    seen = []
    agent_module.generate = lambda contents, system, tools: (seen.append(list(contents)), next(replies))[1]
    assert "1,234" in planner.ask("What should I order for tomorrow?")
    sent_back = seen[1][-1]["parts"][0]["functionResponse"]
    assert sent_back["name"] == "draft_order" and sent_back["id"] == "a1"
    assert sent_back["response"]["total_units"] > 0


def test_inbox_parse():
    products = _planner().products
    first, second = products["item_nbr"].iloc[:2].tolist()
    reply = json.dumps({"lines": [
        {"customer": "4B", "product_number": first, "asked_for": "2 x", "quantity": 2, "note": ""},
        {"customer": "Li", "product_number": second, "asked_for": "1 y", "quantity": 1, "note": ""},
        {"customer": "Zhang", "product_number": 0, "asked_for": "durian", "quantity": 1, "note": "not sold"},
        {"customer": "Li", "product_number": first, "asked_for": "x", "quantity": 1, "note": ""},
    ], "questions": ["Zhang asked for durian"]})
    lines, questions = inbox.parse(reply, products)
    assert lines["product"].iloc[2] == "Not in catalogue"
    total = inbox.totals(lines)
    assert total.iloc[0]["quantity"] == 3 and questions == ["Zhang asked for durian"]


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"ok  {name}")
