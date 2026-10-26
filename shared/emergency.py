"""Flip emergency_stop / trading_enabled in config/shared.yaml."""

from __future__ import annotations

from pathlib import Path

import yaml

from shared.config_loader import load_shared

ROOT = Path(__file__).resolve().parents[1]
SHARED_PATH = ROOT / "config" / "shared.yaml"


def set_emergency_stop(*, stop: bool = True, disable_trading: bool = True) -> dict:
    data = load_shared()
    data["emergency_stop"] = bool(stop)
    if disable_trading:
        data["trading_enabled"] = False
    SHARED_PATH.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return data
