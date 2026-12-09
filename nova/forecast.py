"""Predicts how much of each product customers will want on each of the next 7 days.

Each product's history is turned into clues the model can learn from ("features"):
demand on the same weekday 1 to 4 weeks ago, recent averages, how often it sold out,
the day of the week, holidays, promotions and discounts, and the weather. All the
history clues are at least 7 days old, so one model can predict any day up to a week ahead.

The model is a gradient boosted tree model (many small decision trees, each one
correcting the mistakes of the ones before). It is compared with two simple rules
shops use: "same as the same day last week" and "average of the last 4 same weekdays".

Time periods (the data has 97 days):
  learn  | check (14 days) | test (14 days) | plan (the last 7 days)
The plan week is treated as "the next 7 days": the app pretends today is the day before it.
"""
import pickle

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from nova.config import DEMO, cache_folder, using_demo

PLAN_DAYS = 7
TEST_DAYS = 14
FEATURES = ["lag_7", "lag_14", "lag_21", "lag_28", "weekday_avg_4w", "mean_7", "mean_28", "trend",
            "sold_out_hours_7d", "dayofweek", "onpromotion", "discount", "holiday", "day_before_holiday",
            "day_after_holiday", "rain", "temperature", "humidity", "wind", "group", "cat1", "cat2", "cat3", "city"]


def make_features(table):
    """Adds the feature columns. Every history feature only looks 7 or more days back."""
    table = table.sort_values(["store_nbr", "item_nbr", "date"]).copy()
    keys = [table["store_nbr"], table["item_nbr"]]
    demand = table.groupby(keys)["unit_sales"]
    for weeks in (1, 2, 3, 4):
        table[f"lag_{7 * weeks}"] = demand.shift(7 * weeks)
    table["weekday_avg_4w"] = table[["lag_7", "lag_14", "lag_21", "lag_28"]].mean(axis=1)
    week_ago = demand.shift(7)
    table["mean_7"] = week_ago.groupby(keys).transform(lambda s: s.rolling(7, min_periods=3).mean())
    table["mean_28"] = week_ago.groupby(keys).transform(lambda s: s.rolling(28, min_periods=7).mean())
    table["trend"] = table["mean_7"] / (table["mean_28"] + 1)
    stockouts = table.groupby(keys)["stockout_hours"].shift(7)
    table["sold_out_hours_7d"] = stockouts.groupby(keys).transform(lambda s: s.rolling(7, min_periods=1).mean())
    table["dayofweek"] = table["date"].dt.dayofweek
    table["onpromotion"] = table["onpromotion"].astype(int)
    # Holidays (including weekends) are known in advance, so the days around them can be used
    by_day = table.groupby("date")["holiday"].max()
    table["day_before_holiday"] = table["date"].map(by_day.shift(-1)).fillna(0).astype(int) * (1 - table["holiday"])
    table["day_after_holiday"] = table["date"].map(by_day.shift(1)).fillna(0).astype(int) * (1 - table["holiday"])
    return table


def _new_model():
    return HistGradientBoostingRegressor(max_iter=500, learning_rate=0.05, max_leaf_nodes=63,
                                         min_samples_leaf=50, l2_regularization=1.0, random_state=0)


def _fit(rows):
    rows = rows.dropna(subset=["lag_28", "mean_28"])
    model = _new_model()
    model.fit(rows[FEATURES], np.log1p(rows["unit_sales"]))  # log keeps big sellers from dominating
    return model


def predict(model, rows):
    return np.clip(np.expm1(model.predict(rows[FEATURES])), 0, None)


def wape(actual, predicted):
    """Weighted absolute percentage error: total units off, as a share of total units."""
    return float(np.abs(actual - predicted).sum() / max(actual.sum(), 1e-9))


def _error_spread(rows, column):
    """How far off a rule usually is for each product (root mean squared error, in units)."""
    rows = rows.assign(error=(rows["unit_sales"] - rows[column].fillna(0)) ** 2)
    return np.sqrt(rows.groupby(["store_nbr", "item_nbr"])["error"].mean())


def _scores(rows):
    """Errors on days the product never sold out, where what was sold is exactly what was wanted."""
    clean = rows[rows["stockout_hours"].eq(0)]
    return {rule: wape(clean["sold"], clean[column]) for rule, column in
            (("Nova AI", "nova"), ("Same day last week", "simple"), ("4-week average", "average"))}


def train_and_test(table, progress=print):
    """Tests the model fairly, then retrains on everything before the plan week."""
    features = make_features(table)
    features["simple"] = features["lag_7"]
    features["average"] = features["weekday_avg_4w"]
    plan_start = table["date"].max() - pd.Timedelta(days=PLAN_DAYS - 1)
    test_start = plan_start - pd.Timedelta(days=TEST_DAYS)
    check_start = test_start - pd.Timedelta(days=TEST_DAYS)
    known = features[features["date"] < plan_start]

    progress(f"Measuring how wrong each rule usually is ({check_start:%d %b} to {test_start - pd.Timedelta(days=1):%d %b})")
    check = known[(known["date"] >= check_start) & (known["date"] < test_start)].copy()
    check["nova"] = predict(_fit(known[known["date"] < check_start]), check)
    spread = pd.DataFrame({f"sigma_{rule}": _error_spread(check, rule)
                           for rule in ("nova", "simple", "average")}).reset_index()

    progress(f"Training the test model on days before {test_start:%d %b %Y}")
    test = known[known["date"] >= test_start].copy()
    test["nova"] = predict(_fit(known[known["date"] < test_start]), test)
    test[["simple", "average"]] = test[["simple", "average"]].fillna(0)
    test = test.merge(spread, on=["store_nbr", "item_nbr"], how="left")
    scores = _scores(test)
    by_family = test.groupby("family").apply(lambda g: pd.Series(_scores(g)), include_groups=False)
    progress("Test error on days with no sell-out (lower is better): "
             + ", ".join(f"{rule} {score:.1%}" for rule, score in scores.items()))

    progress("Training the final model on everything before the plan week")
    final_model = _fit(known)
    future = features[features["date"] >= plan_start].copy()
    future["actual_demand"], future["actual_sold"] = future["unit_sales"], future["sold"]
    future["forecast"] = predict(final_model, future)
    future = future.merge(_error_spread(test, "nova").rename("sigma").reset_index(),
                          on=["store_nbr", "item_nbr"], how="left")
    plan = _scores(future.rename(columns={"forecast": "nova"}))

    results = {"test_start": test_start, "test_end": plan_start - pd.Timedelta(days=1),
               "plan_start": plan_start, "scores": scores, "plan_scores": plan, "by_family": by_family}
    folder = cache_folder()
    test.to_pickle(folder / "test_predictions.pkl")
    future.to_pickle(folder / "future_forecast.pkl")
    with open(folder / "model.pkl", "wb") as f:
        pickle.dump({"model": final_model, "results": results,
                     "last_known": plan_start - pd.Timedelta(days=1)}, f)
    return results


def load_model():
    if using_demo():
        import json
        meta = json.loads((DEMO / "meta.json").read_text(encoding="utf-8"))
        with open(DEMO / "model.pkl", "rb") as f:
            model = pickle.load(f)
        results = meta["results"]
        for key in ("test_start", "test_end", "plan_start"):
            results[key] = pd.Timestamp(results[key])
        results["by_family"] = pd.DataFrame(results["by_family"])
        return {"model": model, "results": results, "last_known": pd.Timestamp(meta["last_known"])}
    path = cache_folder() / "model.pkl"
    if not path.exists():
        return None
    with open(path, "rb") as f:
        return pickle.load(f)


def load_future():
    if using_demo():
        return pd.read_parquet(DEMO / "future.parquet")
    return pd.read_pickle(cache_folder() / "future_forecast.pkl")


def load_test():
    if using_demo():
        return pd.read_parquet(DEMO / "test.parquet")
    return pd.read_pickle(cache_folder() / "test_predictions.pkl")


def forecast_with_changes(model, future, changes=()):
    """Predicts again after the manager's changes, such as a holiday or a promotion they are planning.

    changes: list of dicts like {"date": "2024-06-28", "item_nbr": 38, "onpromotion": True}
    """
    future = future.copy()
    for change in changes:
        mask = future["date"].eq(pd.Timestamp(change["date"]))
        if change.get("item_nbr") is not None:
            mask &= future["item_nbr"].eq(int(change["item_nbr"]))
        if change.get("store_nbr") is not None:
            mask &= future["store_nbr"].eq(int(change["store_nbr"]))
        for column in ("onpromotion", "holiday", "day_before_holiday", "day_after_holiday"):
            if column in change:
                future.loc[mask, column] = int(bool(change[column]))
        if "discount" in change:
            future.loc[mask, "discount"] = float(change["discount"])
    future["forecast"] = predict(model, future)
    return future
