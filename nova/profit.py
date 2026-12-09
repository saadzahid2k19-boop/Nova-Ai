"""Ordering for profit, not just less waste.

Every unit sold earns its margin (selling price - cost price). Every unit thrown away
loses its cost price. Every customer who finds an empty shelf is a margin not earned.
So the best amount of safety stock depends on the money:
- expensive to waste, small margin  -> order a little under the forecast
- cheap to waste, big margin        -> keep more safety stock

The waste test already replayed every product with 9 safety stock levels, so profit is
worked out for each one and the best level is picked, per type of product.

Dingdong publishes no prices and scaled its sales, so the prices are your own assumptions
and the money figures are illustrative.
"""
import pandas as pd

from nova.forecast import TEST_DAYS
from nova.ordering import COVER_FRESH, POLICIES

DEFAULT_PRICE = 10.0   # selling price per unit, yuan
DEFAULT_COST = 7.0     # cost price per unit, yuan (fresh grocery margins are often 20 to 30%)


def with_profit(detail, price=DEFAULT_PRICE, cost=DEFAULT_COST):
    """Adds sold units and profit to the waste test rows."""
    detail = detail.copy()
    detail["sold"] = detail["demand"] - detail["short"]
    detail["profit"] = (price - cost) * detail["sold"] - cost * detail["wasted"]
    return detail


def profit_curve(detail, price=DEFAULT_PRICE, cost=DEFAULT_COST):
    """Total profit for each rule at each safety stock level."""
    return (with_profit(detail, price, cost).groupby(["rule", "cover"])[["profit", "sold", "wasted", "short"]]
            .sum().reset_index())


def best_levels(detail, price=DEFAULT_PRICE, cost=DEFAULT_COST, rule="Nova AI"):
    """The most profitable safety stock level for each type of product, for one rule."""
    rows = with_profit(detail[detail["rule"].eq(rule)], price, cost)
    by_family = rows.groupby(["family", "cover"])["profit"].sum().reset_index()
    best = by_family.loc[by_family.groupby("family")["profit"].idxmax()]
    return dict(zip(best["family"], best["cover"]))


def compare(detail, price=DEFAULT_PRICE, cost=DEFAULT_COST):
    """Each rule's profit at its normal level and at its own best level per type, plus waste and missed sales.

    Every rule gets the same tuning, so the comparison stays fair. The best levels are picked on the
    same test days they are scored on, so the 'best level' figures are a little optimistic for all rules.
    """
    rows = with_profit(detail, price, cost)
    stores = rows["store_nbr"].nunique()
    result = []
    for rule in POLICIES.values():
        mine = rows[rows["rule"].eq(rule)]
        normal = mine[mine["cover"].eq(COVER_FRESH)]
        levels = best_levels(detail, price, cost, rule)
        tuned = mine[mine["cover"].eq(mine["family"].map(levels))]
        result.append({
            "rule": rule,
            "profit_normal": normal["profit"].sum(), "profit_best": tuned["profit"].sum(),
            "waste_pct_best": tuned["wasted"].sum() / max(tuned["ordered"].sum(), 1e-9),
            "missed_pct_best": tuned["short"].sum() / max(tuned["demand"].sum(), 1e-9),
        })
    table = pd.DataFrame(result).set_index("rule")
    table["per_store_per_week"] = table["profit_best"] / stores / TEST_DAYS * 7
    return table


def headline(detail, price=DEFAULT_PRICE, cost=DEFAULT_COST):
    """Extra profit per store per week from Nova AI vs each simple rule, all tuned for profit: {rule: (yuan, share)}."""
    table = compare(detail, price, cost)
    nova = table.loc["Nova AI", "per_store_per_week"]
    return {rule: (nova - table.loc[rule, "per_store_per_week"], nova / table.loc[rule, "per_store_per_week"] - 1)
            for rule in table.index if rule != "Nova AI"}
