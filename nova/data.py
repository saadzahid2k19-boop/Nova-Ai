"""Loads FreshRetailNet-50K and turns it into one tidy daily table.

The data comes from Dingdong, a Chinese online fresh-grocery company: 90 days of sales
(28 March to 25 June 2024, train.parquet) plus the week after (eval.parquet), for 50,000
store-product pairs in 898 stores. For every hour it records sales and whether the
product was sold out.

The important step here is estimating real demand. When a product sells out at 3 pm,
the sales figure only shows what people bought before 3 pm, not what they wanted.
Using the product's usual hour-by-hour pattern, we estimate the missing part:
    demand = sales / share of the day's usual sales that happen in the hours it was in stock
"""
import os

import numpy as np
import pandas as pd

import json

from nova.config import DATA, DEMO, cache_folder, settings, using_demo
from nova.names import families_by_size, name_for

OPEN_HOURS = slice(6, 23)   # stock outs are counted from 6 am to 10 pm, like Dingdong does
MIN_AVAILABLE = 0.3         # never scale sales up more than about 3 times
PRIOR_WEIGHT = 1.0          # how strongly a product's hourly pattern leans on the overall pattern
COLUMNS = ["city_id", "store_id", "management_group_id", "first_category_id", "second_category_id",
           "third_category_id", "product_id", "dt", "sale_amount", "hours_sale", "stock_hour6_22_cnt",
           "hours_stock_status", "discount", "holiday_flag", "activity_flag", "precpt",
           "avg_temperature", "avg_humidity", "avg_wind_level"]


def data_ready():
    return (DATA / "train.parquet").exists() or bool(os.environ.get("NOVA_SAMPLE_CSV")) or using_demo()


def _read(stores=None):
    """Reads train (and eval, if there) for the chosen stores. NOVA_SAMPLE_CSV is for testing."""
    sample = os.environ.get("NOVA_SAMPLE_CSV")
    if sample:
        frame = pd.read_csv(sample)
        for column in ("hours_sale", "hours_stock_status"):
            frame[column] = frame[column].map(lambda s: np.array(s.split(";"), dtype=float))
        return frame if stores is None else frame[frame["store_id"].isin(stores)]
    filters = [("store_id", "in", list(map(int, stores)))] if stores is not None else None
    parts = [pd.read_parquet(DATA / f"{name}.parquet", columns=COLUMNS, filters=filters)
             for name in ("train", "eval") if (DATA / f"{name}.parquet").exists()]
    return pd.concat(parts, ignore_index=True)


def choose_stores():
    """A random sample of stores to learn from, and the busiest of them to show in the app."""
    config = settings()
    if os.environ.get("NOVA_SAMPLE_CSV"):
        everything = _read()
    else:
        everything = pd.read_parquet(DATA / "train.parquet", columns=["store_id", "product_id", "sale_amount"])
    all_stores = np.sort(everything["store_id"].unique())
    rng = np.random.default_rng(42)
    training = rng.choice(all_stores, size=min(config["training_stores"], len(all_stores)), replace=False)
    size = (everything[everything["store_id"].isin(training)]
            .groupby("store_id").agg(products=("product_id", "nunique"), sales=("sale_amount", "sum")))
    shown = size.sort_values(["products", "sales"], ascending=False).head(config["app_stores"]).index
    return sorted(map(int, training)), sorted(map(int, shown))


def estimate_demand(frame):
    """Adds 'demand': sales, scaled up on days the product sold out for part of the day."""
    sales = np.stack(frame["hours_sale"].to_numpy()).astype(float)
    out = np.stack(frame["hours_stock_status"].to_numpy()).astype(float)  # 1 = sold out that hour
    in_stock = 1.0 - out
    clean_day = out[:, OPEN_HOURS].sum(axis=1) == 0

    # Each product's usual share of sales per hour, learnt from days it never sold out,
    # gently pulled towards the overall pattern when it has few clean days
    overall = sales[clean_day].sum(axis=0)
    overall = overall / overall.sum()
    keys = frame["store_id"].astype(np.int64) * 10_000 + frame["product_id"].astype(np.int64)
    codes, uniques = pd.factorize(keys)
    totals = np.zeros((len(uniques), 24))
    np.add.at(totals, codes[clean_day], sales[clean_day])
    profile = (totals + PRIOR_WEIGHT * overall) / (totals.sum(axis=1, keepdims=True) + PRIOR_WEIGHT)

    available = (profile[codes] * in_stock).sum(axis=1)
    sold = frame["sale_amount"].to_numpy(dtype=float)
    demand = np.where(clean_day, sold, sold / np.maximum(available, MIN_AVAILABLE))
    # Sold out the whole day: there's nothing to scale up, so demand is unknown for now
    demand = np.where(out[:, OPEN_HOURS].sum(axis=1) == 17, np.nan, demand)
    return demand, available


def build_table(progress=print):
    """Makes the tidy table: one row per store, product and day."""
    config = settings()
    progress("Choosing stores")
    training, shown = choose_stores()
    progress(f"Reading {len(training)} stores (the app shows stores {shown})")
    frame = _read(training)
    progress(f"Estimating real demand on sold-out days ({len(frame):,} rows)")
    demand, available = estimate_demand(frame)
    scale = config["unit_scale"]

    table = pd.DataFrame({
        "store_nbr": frame["store_id"].astype("int32"), "item_nbr": frame["product_id"].astype("int32"),
        "date": pd.to_datetime(frame["dt"]), "city": frame["city_id"].astype("int16"),
        "sold": frame["sale_amount"].to_numpy() * scale,
        "unit_sales": demand * scale,                       # estimated demand: what the model learns
        "in_stock_share": available,                        # share of usual sales hours it was in stock
        "stockout_hours": frame["stock_hour6_22_cnt"].astype("int16"),
        "discount": frame["discount"], "onpromotion": frame["activity_flag"].astype(bool),
        "holiday": frame["holiday_flag"].astype("int8"),
        "rain": frame["precpt"], "temperature": frame["avg_temperature"],
        "humidity": frame["avg_humidity"], "wind": frame["avg_wind_level"],
        "group": frame["management_group_id"].astype("int16"), "cat1": frame["first_category_id"].astype("int16"),
        "cat2": frame["second_category_id"].astype("int16"), "cat3": frame["third_category_id"].astype("int16"),
    })
    # Fill unknown demand (sold out all day) with that product's typical demand on nearby days
    table = table.sort_values(["store_nbr", "item_nbr", "date"]).reset_index(drop=True)
    typical = table.groupby(["store_nbr", "item_nbr"])["unit_sales"].transform(
        lambda s: s.rolling(15, center=True, min_periods=3).median())
    table["demand_was_unknown"] = table["unit_sales"].isna()
    table["unit_sales"] = table["unit_sales"].fillna(typical).fillna(table["sold"])

    table["family"] = table["cat1"].map(families_by_size(table.groupby("cat1")["unit_sales"].sum()))
    table["name"] = [name_for(p, f) for p, f in zip(table["item_nbr"], table["family"])]
    table["perishable"] = 1
    table["shown"] = table["store_nbr"].isin(shown)
    table.to_pickle(cache_folder() / "sales.pkl")

    sold_out = (table["stockout_hours"] > 0).mean()
    lost = 1 - table["sold"].sum() / table["unit_sales"].sum()
    progress(f"{table['date'].min():%d %b} to {table['date'].max():%d %b %Y}, "
             f"{table[['store_nbr', 'item_nbr']].drop_duplicates().shape[0]:,} store-products. "
             f"Sold out for part of the day on {sold_out:.0%} of days; estimated sales lost to sell-outs: {lost:.1%}")
    return table


def load_sales():
    """The prepared table, building it the first time (or the demo copy's 3 stores)."""
    if using_demo():
        return pd.read_parquet(DEMO / "sales.parquet")
    path = cache_folder() / "sales.pkl"
    return pd.read_pickle(path) if path.exists() else build_table()


def stats(sales):
    """Facts about the whole prepared data (the demo copy keeps these, as it only has 3 stores)."""
    if using_demo():
        return json.loads((DEMO / "meta.json").read_text(encoding="utf-8"))["stats"]
    return {"stores": int(sales["store_nbr"].nunique()),
            "store_products": int(sales[["store_nbr", "item_nbr"]].drop_duplicates().shape[0]),
            "cities": int(sales["city"].nunique()),
            "sold_out_day_share": float((sales["stockout_hours"] > 0).mean()),
            "lost_share": float(1 - sales["sold"].sum() / sales["unit_sales"].sum()),
            "first_day": f"{sales['date'].min():%d %b %Y}", "last_day": f"{sales['date'].max():%d %b %Y}"}
