"""Looks inside the FreshRetailNet-50K files and writes a summary and a small sample.

Writes data/inspect.txt and data/sample_stores.csv (10 stores, every column).
Run:  python inspect_data.py   (or double-click "Inspect data.bat")
"""
import io
import json
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).resolve().parent / "data"
out = io.StringIO()


def say(*parts):
    print(*parts)
    print(*parts, file=out)


for name in ("train", "eval"):
    df = pd.read_parquet(DATA / f"{name}.parquet")
    say(f"===== {name}.parquet: {len(df):,} rows, {df.shape[1]} columns")
    say(df.dtypes.to_string())
    say("--- first 3 rows")
    for row in df.head(3).to_dict("records"):
        say(json.dumps({k: (list(v) if isinstance(v, np.ndarray) else v) for k, v in row.items()}, default=str))
    say("--- dates:", df["dt"].min(), "to", df["dt"].max(), "|", df["dt"].nunique(), "days")
    for column in ("city_id", "store_id", "product_id", "management_group_id",
                   "first_category_id", "second_category_id", "third_category_id"):
        say(f"--- {column}: {df[column].nunique()} distinct")
    flat = [c for c in df.columns if not isinstance(df[c].iloc[0], np.ndarray)]
    say("--- numbers")
    say(df[flat].describe().T.to_string())
    hours = np.stack(df["hours_stock_status"].head(200_000).to_numpy())
    say("--- hours_stock_status values:", np.unique(hours)[:10], "share of hours = 1:", round(float(hours.mean()), 3))
    sales_h = np.stack(df["hours_sale"].head(200_000).to_numpy())
    say("--- hours_sale: shape", sales_h.shape, "| daily sale_amount vs sum of hours_sale (first 5):")
    say(list(zip(df["sale_amount"].head(5).round(4), sales_h[:5].sum(axis=1).round(4))))
    say("--- smallest non-zero sale_amount values:", np.sort(df.loc[df["sale_amount"] > 0, "sale_amount"].unique())[:15])
    say("--- rows per store-product:", df.groupby(["store_id", "product_id"]).size().describe().to_string())
    if name == "train":
        stores = df["store_id"].drop_duplicates().sample(10, random_state=1)
        sample = df[df["store_id"].isin(stores)].copy()
        for column in sample.columns:
            if isinstance(sample[column].iloc[0], np.ndarray):
                sample[column] = sample[column].map(lambda a: ";".join(f"{x:g}" for x in a))
        sample.to_csv(DATA / "sample_stores.csv", index=False)
        say(f"--- wrote sample_stores.csv: {len(sample):,} rows from 10 stores")

(DATA / "inspect.txt").write_text(out.getvalue(), encoding="utf-8")
print("\nDone. Tell Claude it has finished.")
