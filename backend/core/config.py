"""Configuration loading for the Pump.fun Intelligence Terminal.

Loads the YAML files in ``config/`` (settings, providers, strategies,
risk limits). PAPER-ONLY is enforced here at the code level (spec Part 19):
``paper_only`` is a constant True and any config value attempting to disable
it is rejected.
"""
from __future__ import annotations

import pathlib
from functools import lru_cache
from typing import Any

import yaml

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"

# Hard-coded: there is no live-trading mode (spec Part 19).
PAPER_ONLY = True


def _load(name: str) -> dict[str, Any]:
    path = CONFIG_DIR / name
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


@lru_cache(maxsize=1)
def load_settings() -> dict[str, Any]:
    settings = _load("settings.yaml")
    if settings.get("paper_only") is not True:
        raise ValueError("settings.yaml must set paper_only: true — live trading is not supported")
    return settings


@lru_cache(maxsize=1)
def load_providers() -> dict[str, Any]:
    return _load("providers.yaml")


@lru_cache(maxsize=1)
def load_strategies() -> dict[str, Any]:
    return _load("strategies.yaml")


@lru_cache(maxsize=1)
def load_risk_limits() -> dict[str, Any]:
    return _load("risk_limits.yaml")


def database_path() -> pathlib.Path:
    """Absolute path of the configured SQLite database file."""
    settings = load_settings()
    rel = settings.get("database", {}).get("path", "data/pumpfun.db")
    path = pathlib.Path(rel)
    return path if path.is_absolute() else PROJECT_ROOT / path
