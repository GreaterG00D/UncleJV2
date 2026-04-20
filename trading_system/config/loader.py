from pathlib import Path
import yaml

CONFIG_DIR = Path(__file__).parent


def load(name: str) -> dict:
    path = CONFIG_DIR / name
    if not path.suffix:
        path = path.with_suffix(".yaml")
    with open(path) as f:
        return yaml.safe_load(f) or {}


def rules() -> dict:
    return load("rules.yaml")


def regime_strategy() -> dict:
    return load("regime_strategy.yaml")


def universe() -> dict:
    return load("universe.yaml")
