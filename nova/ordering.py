"""Turns forecasts into an order, and tests ordering rules against past weeks.

Ordering rule:  order = forecast + safety stock - what is already on the shelf
Safety stock covers the forecast being wrong, so it is sized by how wrong the forecast
usually is for that product. A better forecast needs less safety stock, which is how
it saves waste. Fresh food gets less cover than long-life food, because left-overs rot.
"""
import math

import numpy as np
import pandas as pd

from nova.config import DEMO, cache_folder, using_demo
from nova.names import SHELF_LIFE  # days each type of product stays sellable (typical values)

LONG_LIFE = 365
# How many "usual errors" of cover to keep. 0.75 covers about 3 days in 4, 1.3 about 9 in 10.
COVER_FRESH = 0.75
COVER_LONG_LIFE = 1.3

POLICIES = {"nova": "Nova AI", "simple": "Same day last week", "average": "4-week average"}


def shelf_life(family):
    return SHELF_LIFE.get(family, LONG_LIFE)


def cover(perishable):
    return COVER_FRESH if perishable else COVER_LONG_LIFE


def order_quantity(forecast, sigma, perishable, on_shelf=0.0, extra=0.0, level=None):
    """Units to order: forecast (plus any extra the owner asked for) and safety stock, minus stock on the shelf.

    level: how many "usual errors" of safety stock; None means the normal amount. It can be
    negative: when waste is very costly, ordering a little under the forecast makes more money.
    """
    sigma = 0.0 if sigma is None or (isinstance(sigma, float) and math.isnan(sigma)) else sigma
    level = cover(perishable) if level is None else level
    need = forecast * (1 + extra) + level * sigma - on_shelf
    return max(0, math.ceil(need))


def draft_order(future, date, store_nbr, adjustments=None, stock=None, pre_orders=None, levels=None):
    """The order for one store and day.

    adjustments: {item_nbr or family name: extra share, e.g. 0.2 for 20% more, -0.1 for 10% less}
    stock: {item_nbr: units already on the shelf}
    pre_orders: {item_nbr: units neighbours ordered through the chat group, added on top}
    levels: {family: safety stock level}, e.g. from the most-profitable setting; normal level otherwise
    """
    adjustments, stock, pre_orders, levels = adjustments or {}, stock or {}, pre_orders or {}, levels or {}
    rows = future[future["date"].eq(pd.Timestamp(date)) & future["store_nbr"].eq(int(store_nbr))]
    lines = []
    for row in rows.itertuples():
        extra = adjustments.get(row.item_nbr, adjustments.get(str(row.item_nbr), adjustments.get(row.family, 0.0)))
        on_shelf = float(stock.get(row.item_nbr, 0))
        sigma = 0.0 if pd.isna(row.sigma) else float(row.sigma)
        level = levels.get(row.family, cover(row.perishable))
        lines.append({
            "item_nbr": int(row.item_nbr), "product": row.name, "family": row.family,
            "forecast": round(float(row.forecast) * (1 + extra), 1),
            "safety": round(level * sigma, 1),
            "extra": float(extra), "on_shelf": on_shelf,
            "pre_orders": float(pre_orders.get(row.item_nbr, 0)),
            "order": order_quantity(row.forecast, sigma, row.perishable, on_shelf, extra, level)
                     + math.ceil(pre_orders.get(row.item_nbr, 0)),
        })
    return pd.DataFrame(lines).sort_values(["family", "product"]).reset_index(drop=True)


class Shelf:
    """The stock of one product on the shelf, in batches that each expire after its shelf life."""

    def __init__(self, life):
        self.life = life
        self.batches = []  # [units, days left]

    def units(self):
        return sum(units for units, _ in self.batches)

    def day(self, arriving, wanted):
        """One day of selling. Returns (units thrown away tonight, units customers wanted but couldn't get)."""
        self.batches.append([arriving, self.life])
        remaining = wanted
        for batch in self.batches:  # oldest stock sells first
            sold = min(batch[0], remaining)
            batch[0] -= sold
            remaining -= sold
        for batch in self.batches:
            batch[1] -= 1
        wasted = sum(units for units, left in self.batches if left <= 0)
        self.batches = [b for b in self.batches if b[1] > 0 and b[0] > 0]
        return wasted, remaining


def replay(group, rule, cover_level=None):
    """Replays the test days for one product, ordering each morning with one rule."""
    perishable = int(group["perishable"].iloc[0])
    level = cover(perishable) if cover_level is None else cover_level
    shelf = Shelf(shelf_life(group["family"].iloc[0]))
    sigma = group[f"sigma_{rule}"].iloc[0]
    sigma = 0.0 if pd.isna(sigma) else float(sigma)
    ordered = wasted = short = 0.0
    for wanted, forecast in zip(group["unit_sales"], group[rule]):
        arriving = max(0, math.ceil(forecast + level * sigma - shelf.units()))
        thrown, missing = shelf.day(arriving, wanted)
        ordered, wasted, short = ordered + arriving, wasted + thrown, short + missing
    return ordered, wasted, short


COVER_LEVELS = (-0.5, -0.25, 0.0, 0.25, 0.5, 0.75, 1.0, 1.5, 2.0)


def waste_test(test, cover_levels=COVER_LEVELS):
    """Replays the test days for every product, with each rule and several safety stock levels.

    Customers 'want' the estimated demand, so sell-outs in the real data don't hide lost sales.
    """
    rows = []
    for (store, item), group in test.groupby(["store_nbr", "item_nbr"]):
        group = group.sort_values("date")
        for rule, label in POLICIES.items():
            for level in cover_levels:
                ordered, wasted, short = replay(group, rule, level)
                rows.append({"store_nbr": store, "item_nbr": item, "product": group["name"].iloc[0],
                             "family": group["family"].iloc[0], "perishable": int(group["perishable"].iloc[0]),
                             "rule": label, "cover": level, "demand": float(group["unit_sales"].sum()),
                             "ordered": ordered, "wasted": wasted, "short": short})
    detail = pd.DataFrame(rows)
    detail.to_pickle(cache_folder() / "waste_test.pkl")
    return detail


def tradeoff(detail):
    """Waste and missed sales for each rule at each safety stock level (one row per point)."""
    totals = detail.groupby(["rule", "cover"])[["demand", "ordered", "wasted", "short"]].sum().reset_index()
    totals["waste_pct"] = totals["wasted"] / totals["ordered"]
    totals["missed_pct"] = totals["short"] / totals["demand"]
    return totals


def waste_at_same_service(detail, missed=0.10):
    """Each rule's waste when its safety stock is set so that the same share of demand is missed.

    This is the fair comparison: any rule can waste less by ordering less, so compare at equal service.
    """
    points = tradeoff(detail)
    result = {}
    for rule, group in points.groupby("rule"):
        group = group.sort_values("missed_pct")
        result[rule] = float(np.interp(missed, group["missed_pct"], group["waste_pct"]))
    return pd.Series(result).reindex([label for label in POLICIES.values() if label in result])


def summarise(detail, fresh_only=True):
    """Waste and missed sales per rule, at the normal safety stock level."""
    detail = detail[detail["cover"].eq(COVER_FRESH)]
    if fresh_only:
        detail = detail[detail["perishable"].eq(1)]
    totals = detail.groupby("rule")[["demand", "ordered", "wasted", "short"]].sum()
    summary = pd.DataFrame({
        "Units ordered": totals["ordered"].round(0),
        "Thrown away": totals["wasted"].round(0),
        "Waste (% of ordered)": totals["wasted"] / totals["ordered"],
        "Missed sales (% of demand)": totals["short"] / totals["demand"],
    })
    return summary.reindex([label for label in POLICIES.values() if label in summary.index])


def load_waste_test():
    if using_demo():
        return pd.read_parquet(DEMO / "waste_test.parquet")
    path = cache_folder() / "waste_test.pkl"
    return pd.read_pickle(path) if path.exists() else None
