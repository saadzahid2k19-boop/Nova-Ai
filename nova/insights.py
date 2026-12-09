"""Rankings for the Insights tab and Nova's rank_products tool.

Three questions a store manager asks:
- What is being wasted? (from the waste test replay: Dingdong doesn't publish real waste)
- What keeps selling out? (real sold-out hours, and the demand estimate for what was lost)
- What is growing or shrinking? (demand this week vs last week, and Nova's forecast for next week)
"""
import numpy as np
import pandas as pd

from nova.ordering import COVER_FRESH

MIN_UNITS = 20   # ignore products that barely sell: a few units make percentages jump around


def _filter(frame, store=None, family=None):
    if store is not None:
        frame = frame[frame["store_nbr"].eq(int(store))]
    if family:
        frame = frame[frame["family"].str.lower().eq(str(family).lower())]
    return frame


def _round_to_5(share):
    """0.23 -> 25 (percent), for suggestions that read like a person wrote them."""
    return int(5 * round(share * 100 / 5))


def most_wasted(waste, store=None, family=None, top=10):
    """Products with the highest share thrown away in the waste test, ordering the Nova way."""
    detail = _filter(waste[waste["cover"].eq(COVER_FRESH)], store, family)
    table = detail.pivot_table(index=["store_nbr", "item_nbr", "product", "family"], columns="rule",
                               values=["ordered", "wasted", "short", "demand"], aggfunc="sum")
    nova = table.xs("Nova AI", axis=1, level="rule")
    simple = table.xs("Same day last week", axis=1, level="rule")
    result = pd.DataFrame({
        "ordered": nova["ordered"], "wasted": nova["wasted"],
        "waste_pct": nova["wasted"] / nova["ordered"].replace(0, np.nan),
        "simple_rule_waste_pct": simple["wasted"] / simple["ordered"].replace(0, np.nan),
        "missed_pct": nova["short"] / nova["demand"].replace(0, np.nan),
    }).reset_index()
    result = result[result["ordered"].ge(MIN_UNITS)].sort_values("waste_pct", ascending=False).head(top)
    result["suggestion"] = [
        "Hard to predict: order smaller amounts more often" if w >= 0.08 and m >= 0.10
        else f"Order about {_round_to_5(min(w, 0.4))}% less" if w >= 0.08 else "Keep as is"
        for w, m in zip(result["waste_pct"], result["missed_pct"])]
    return result.reset_index(drop=True)


def most_sold_out(sales, store=None, family=None, days=14, top=10):
    """Products that lost the biggest share of demand to empty shelves in the last few days."""
    recent = _filter(sales[sales["date"] > sales["date"].max() - pd.Timedelta(days=days)], store, family)
    grouped = recent.groupby(["store_nbr", "item_nbr", "name", "family"])
    result = pd.DataFrame({
        "demand": grouped["unit_sales"].sum(), "sold": grouped["sold"].sum(),
        "days_sold_out": grouped["stockout_hours"].apply(lambda h: int((h > 0).sum())),
        "avg_sold_out_hours": grouped["stockout_hours"].mean(),
    }).reset_index().rename(columns={"name": "product"})
    result["lost"] = result["demand"] - result["sold"]
    result["lost_pct"] = result["lost"] / result["demand"].replace(0, np.nan)
    result = result[result["demand"].ge(MIN_UNITS)].sort_values("lost_pct", ascending=False).head(top)
    # To meet the lost demand too, supply needs to grow by demand / sold - 1
    result["suggestion"] = [f"Increase supply by about {_round_to_5(min(d / max(s, 1e-9) - 1, 1.0))}%"
                            if p >= 0.1 else "Supply is about right"
                            for d, s, p in zip(result["demand"], result["sold"], result["lost_pct"])]
    result["days"] = days
    return result.reset_index(drop=True)


def weekly_change(sales, future, store=None, family=None):
    """Demand this week vs last week, and Nova's forecast for next week vs this week, per product."""
    history = _filter(sales[sales["date"] < future["date"].min()], store, family)
    end = history["date"].max()
    this_week = history[history["date"] > end - pd.Timedelta(days=7)]
    last_week = history[(history["date"] <= end - pd.Timedelta(days=7)) & (history["date"] > end - pd.Timedelta(days=14))]
    keys = ["store_nbr", "item_nbr", "name", "family"]
    ahead = _filter(future, store, family)
    result = pd.DataFrame({
        "last_week": last_week.groupby(keys)["unit_sales"].sum(),
        "this_week": this_week.groupby(keys)["unit_sales"].sum(),
        "next_week_forecast": ahead.groupby(keys)["forecast"].sum(),
    }).reset_index().rename(columns={"name": "product"}).fillna(0)
    result["change_pct"] = result["this_week"] / result["last_week"].replace(0, np.nan) - 1
    result["next_change_pct"] = result["next_week_forecast"] / result["this_week"].replace(0, np.nan) - 1
    result = result[result[["last_week", "this_week"]].max(axis=1).ge(MIN_UNITS)]
    return result.reset_index(drop=True)


def growing(sales, future, store=None, family=None, top=10, ahead=False):
    column = "next_change_pct" if ahead else "change_pct"
    return weekly_change(sales, future, store, family).sort_values(column, ascending=False).head(top).reset_index(drop=True)


def shrinking(sales, future, store=None, family=None, top=10, ahead=False):
    column = "next_change_pct" if ahead else "change_pct"
    return weekly_change(sales, future, store, family).sort_values(column).head(top).reset_index(drop=True)


def highest_demand(sales, future, store=None, family=None, top=10):
    return weekly_change(sales, future, store, family).sort_values("next_week_forecast", ascending=False).head(top)


def stock_suggestions(sales, future, waste, store=None, family=None, days=14):
    """One line per product: increase, decrease or keep, with the reason."""
    change = weekly_change(sales, future, store, family)
    lost = most_sold_out(sales, store, family, days, top=10_000)[["store_nbr", "item_nbr", "lost_pct"]]
    wasted = (most_wasted(waste, store, family, top=10_000)[["store_nbr", "item_nbr", "waste_pct"]] if waste is not None
              else pd.DataFrame(columns=["store_nbr", "item_nbr", "waste_pct"]))
    table = change.merge(lost, on=["store_nbr", "item_nbr"], how="left").merge(
        wasted, on=["store_nbr", "item_nbr"], how="left").fillna({"lost_pct": 0, "waste_pct": 0})
    actions, reasons = [], []
    for row in table.itertuples():
        # Sell-outs are real (Dingdong's own ordering); waste comes from Nova's replay of the test days
        up, down = [], []
        if row.lost_pct >= 0.15:
            up.append(f"lost {row.lost_pct:.0%} of demand to sell-outs")
        if row.next_change_pct >= 0.20:
            up.append(f"forecast {row.next_change_pct:+.0%} next week")
        if row.next_change_pct <= -0.20:
            down.append(f"forecast {row.next_change_pct:+.0%} next week")
        if row.lost_pct < 0.02 and row.waste_pct >= 0.25:
            down.append(f"rarely sells out and {row.waste_pct:.0%} spoils in the waste test")
        if up and down:
            actions.append("Check")
            reasons.append("mixed signals: " + ", ".join(up + down))
        elif up:
            actions.append("Increase")
            reasons.append(", ".join(up))
        elif down:
            actions.append("Decrease")
            reasons.append(", ".join(down))
        else:
            actions.append("Keep")
            reasons.append("steady")
    table["action"], table["reason"] = actions, reasons
    order = {"Increase": 0, "Decrease": 1, "Check": 2, "Keep": 3}
    return table.sort_values(["action", "next_week_forecast"], key=lambda s: s.map(order) if s.name == "action" else -s
                             ).reset_index(drop=True)
