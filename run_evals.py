"""Runs the assistant tests (about 30 questions) and writes evals/RESULTS.md.

Needs the prepared data and a Gemini key. Takes a few minutes: it pauses between questions to
stay inside Gemini's free per-minute limit.

Run:  python run_evals.py            (or double-click "Run AI tests.bat")
      python run_evals.py top-waste holiday     (only some tests)
"""
import sys

from nova import evals
from nova import forecast as fc
from nova.agent import Planner
from nova.config import gemini_key
from nova.data import load_sales
from nova.ordering import load_waste_test


def main(only=None):
    if not gemini_key():
        raise SystemExit("Add your Gemini key to config.json first.")
    sales, future, saved, waste = load_sales(), fc.load_future(), fc.load_model(), load_waste_test()
    store = int(sorted(sales.loc[sales["shown"], "store_nbr"].unique())[0])
    print(f"Testing Nova AI on store {store}: {len(evals.CASES) if not only else len(only)} questions\n")
    results = evals.run(lambda: Planner(sales, future, saved["model"], store, waste), only=only)
    summary = evals.report(results, store)
    print(f"\nPassed {summary['passed']} of {summary['cases']} ({summary['pass_rate']:.0%}). "
          f"Answers with only real numbers: {summary['grounded_rate']:.0%}. Details: evals/RESULTS.md")


if __name__ == "__main__":
    main(sys.argv[1:] or None)
