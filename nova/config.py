"""Where files live and the settings in config.json."""
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"          # put train.parquet and eval.parquet from FreshRetailNet-50K here
CACHE = DATA / "cache"        # the prepared table, trained model and waste test results
DEMO = ROOT / "demo"          # a small ready-made copy (3 stores + the model) for the online demo
CONFIG_FILE = ROOT / "config.json"

DEFAULTS = {
    "gemini_api_key": "",
    # The full dataset has 898 stores. The model learns from a random sample of them (more = slower
    # but a little more accurate), and the app shows the busiest few.
    "training_stores": 150,
    "app_stores": 3,
    # Dingdong rescaled its sales figures (a typical product sells about 1.0 a day), so they are
    # multiplied by this to read as whole units. They are not real unit counts.
    "unit_scale": 10,
}


def settings():
    """config.json merged over the defaults. Created with the defaults the first time."""
    if not CONFIG_FILE.exists():
        CONFIG_FILE.write_text(json.dumps(DEFAULTS, indent=2), encoding="utf-8")
    try:
        saved = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except ValueError:
        saved = {}
    return {**DEFAULTS, **saved}


def gemini_key():
    """The Gemini key from config.json, Streamlit secrets (for the online demo), the environment or .env."""
    key = settings().get("gemini_api_key", "").strip()
    if key:
        return key
    try:
        import streamlit as st
        if "GEMINI_API_KEY" in st.secrets:
            return str(st.secrets["GEMINI_API_KEY"]).strip()
    except Exception:
        pass
    if os.environ.get("GEMINI_API_KEY"):
        return os.environ["GEMINI_API_KEY"].strip()
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "GEMINI_API_KEY" and value.strip():
                return value.strip().strip('"').strip("'")
    return ""


def using_demo():
    """True when the full data isn't here but the small demo copy is (e.g. the online demo)."""
    return (not (DATA / "train.parquet").exists() and not os.environ.get("NOVA_SAMPLE_CSV")
            and (DEMO / "meta.json").exists())


def cache_folder():
    CACHE.mkdir(parents=True, exist_ok=True)
    return CACHE
