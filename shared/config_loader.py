"""Load YAML configs + environment secrets."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]


def load_env(env_path: Path | None = None) -> None:
    path = env_path or (ROOT / ".env")
    load_dotenv(path, override=False)


def load_yaml(path: Path | str) -> dict[str, Any]:
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    with p.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Config must be a mapping: {p}")
    return data


def load_shared() -> dict[str, Any]:
    return load_yaml("config/shared.yaml")


def load_quotex() -> dict[str, Any]:
    return load_yaml("config/quotex.yaml")


def load_binance() -> dict[str, Any]:
    return load_yaml("config/binance.yaml")


def load_exness() -> dict[str, Any]:
    return load_yaml("config/exness.yaml")


def require_env(*keys: str) -> dict[str, str]:
    missing = [k for k in keys if not os.getenv(k)]
    if missing:
        raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")
    return {k: os.environ[k] for k in keys}


def assert_trading_enabled(shared: dict[str, Any], *, force: bool = False) -> None:
    if force:
        return
    if not shared.get("trading_enabled", False):
        raise RuntimeError(
            "trading_enabled is false in config/shared.yaml. "
            "Set it to true when ready for demo trades, or pass --force-enable for dry tests."
        )
