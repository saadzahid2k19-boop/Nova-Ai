"""Gets Nova AI ready for GitHub. Run it after prepare_data.py (and, ideally, run_evals.py).

1. results/summary.json: the headline numbers for the README
2. demo/: a small ready-made copy (the 3 app stores, the waste test and the trained model),
   so the online demo runs without the 106 MB dataset, which is too big for GitHub
3. ../Nova-AI-github: a clean copy of the project to upload (no key, no .venv, no raw data)

Run:  python prepare_github.py     (or double-click "Prepare for GitHub.bat")
"""
import json
import pickle
import platform
import shutil
from importlib.metadata import version

from nova.config import DEMO, ROOT, cache_folder
from nova.data import stats
from nova.forecast import TEST_DAYS
from nova.ordering import COVER_FRESH, summarise, waste_at_same_service
from nova import profit

CLEAN = ROOT.parent / "Nova-AI-github"
KEEP = [".env.example", ".gitignore", ".streamlit/config.toml", "LICENSE", "README.md", "app.py", "requirements.txt",
        "prepare_data.py", "prepare_github.py", "run_evals.py", "inspect_data.py", "setup.bat", "Start Nova AI.bat",
        "Rebuild data and model.bat", "Run AI tests.bat", "Inspect data.bat", "Prepare for GitHub.bat"]
KEEP_FOLDERS = ["nova", "tests", "demo", "evals", "results", "screenshots"]


def main():
    import pandas as pd
    folder = cache_folder()
    if not (folder / "model.pkl").exists():
        raise SystemExit("Run prepare_data.py first (or start the app once).")
    print("Reading the prepared data")
    sales = pd.read_pickle(folder / "sales.pkl")
    saved = pickle.load(open(folder / "model.pkl", "rb"))
    future = pd.read_pickle(folder / "future_forecast.pkl")
    test = pd.read_pickle(folder / "test_predictions.pkl")
    waste = pd.read_pickle(folder / "waste_test.pkl")
    results = saved["results"]
    facts = stats(sales)

    # 1. Headline numbers
    print("Working out the headline numbers")
    same = waste_at_same_service(waste, 0.10)
    normal = summarise(waste)
    money = profit.compare(waste)
    gains = profit.headline(waste)
    evals_file = ROOT / "evals" / "results.json"
    summary = {
        "data": facts,
        "test_days": f"{results['test_start']:%d %b} to {results['test_end']:%d %b %Y}",
        "plan_week_start": f"{results['plan_start']:%d %b %Y}",
        "forecast_error_test": results["scores"],
        "forecast_error_plan_week": results["plan_scores"],
        "forecast_error_by_type": results["by_family"].round(4).to_dict(),
        "waste_at_10pct_missed": same.round(4).to_dict(),
        "at_normal_safety_stock": {rule: {"waste": round(float(r["Waste (% of ordered)"]), 4),
                                          "missed": round(float(r["Missed sales (% of demand)"]), 4)}
                                   for rule, r in normal.iterrows()},
        "normal_safety_level": COVER_FRESH,
        "profit_prices": {"price": profit.DEFAULT_PRICE, "cost": profit.DEFAULT_COST},
        "profit_per_store_per_week": money["per_store_per_week"].round(1).to_dict(),
        "profit_gain_vs": {rule: {"yuan_per_store_per_week": round(y, 1), "share": round(sh, 4)}
                           for rule, (y, sh) in gains.items()},
        "profit_best_levels": profit.best_levels(waste),
        "assistant_tests": json.loads(evals_file.read_text(encoding="utf-8"))["summary"] if evals_file.exists() else None,
    }
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "summary.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")

    # 2. Demo copy
    print("Making the demo copy")
    DEMO.mkdir(exist_ok=True)
    shown = sales["shown"]
    stores = sorted(sales.loc[shown, "store_nbr"].unique())
    sales[shown].reset_index(drop=True).to_parquet(DEMO / "sales.parquet", index=False)
    future[future["store_nbr"].isin(stores)].reset_index(drop=True).to_parquet(DEMO / "future.parquet", index=False)
    test[test["store_nbr"].isin(stores)].reset_index(drop=True).to_parquet(DEMO / "test.parquet", index=False)
    waste.to_parquet(DEMO / "waste_test.parquet", index=False)
    with open(DEMO / "model.pkl", "wb") as f:
        pickle.dump(saved["model"], f)
    meta = {
        "last_known": str(saved["last_known"].date()), "stats": facts,
        "results": {"test_start": str(results["test_start"].date()), "test_end": str(results["test_end"].date()),
                    "plan_start": str(results["plan_start"].date()), "scores": results["scores"],
                    "plan_scores": results["plan_scores"], "by_family": results["by_family"].to_dict()},
        "versions": {"python": platform.python_version(),
                     **{name: version(name) for name in ("scikit-learn", "pandas", "numpy", "pyarrow", "streamlit")}},
    }
    (DEMO / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    size = sum(p.stat().st_size for p in DEMO.iterdir()) / 1e6
    print(f"  demo copy: stores {stores}, {size:.1f} MB")
    (ROOT / "results" / "versions.json").write_text(json.dumps(meta["versions"], indent=1), encoding="utf-8")

    # 3. Clean copy for GitHub
    print(f"Making the clean GitHub copy in {CLEAN}")
    if CLEAN.exists():
        shutil.rmtree(CLEAN)
    for name in KEEP:
        source = ROOT / name
        if source.exists():
            (CLEAN / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, CLEAN / name)
    for name in KEEP_FOLDERS:
        if (ROOT / name).exists():
            shutil.copytree(ROOT / name, CLEAN / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (CLEAN / "data").mkdir()
    (CLEAN / "data" / "README.md").write_text(
        "Put `train.parquet` and `eval.parquet` from "
        "[FreshRetailNet-50K](https://huggingface.co/datasets/Dingdong-Inc/FreshRetailNet-50K) here.\n", encoding="utf-8")
    files = [p for p in CLEAN.rglob("*") if p.is_file()]
    secret = [p for p in files if p.name in ("config.json", ".env") or ".venv" in p.parts]
    if secret:
        raise SystemExit(f"Stopped: private files ended up in the copy: {secret}")
    print(f"  {len(files)} files, {sum(p.stat().st_size for p in files) / 1e6:.1f} MB, no key, no .venv, no raw data")
    print("\nDone. Tell Claude it has finished.")


if __name__ == "__main__":
    main()
