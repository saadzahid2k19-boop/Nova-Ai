"""Prepares everything Nova AI needs: the demand table, the trained model and the waste test.

Needs train.parquet and eval.parquet from FreshRetailNet-50K in the data folder.
The app runs this by itself the first time; run it again after changing config.json.

Run:  python prepare_data.py
"""
from nova.data import build_table, data_ready
from nova.forecast import load_test, train_and_test
from nova.ordering import summarise, waste_at_same_service, waste_test


def prepare(progress=print):
    if not data_ready():
        raise SystemExit("Put train.parquet and eval.parquet from FreshRetailNet-50K in the data folder first.")
    table = build_table(progress)
    train_and_test(table, progress)
    progress("Replaying the test days to count waste and missed sales")
    detail = waste_test(load_test())
    progress("At the normal safety stock:\n" + summarise(detail).to_string(float_format=lambda v: f"{v:.3f}"))
    same = waste_at_same_service(detail, 0.10)
    progress("Waste when every rule misses 10% of demand: "
             + ", ".join(f"{rule} {value:.1%}" for rule, value in same.items()))


if __name__ == "__main__":
    prepare()
