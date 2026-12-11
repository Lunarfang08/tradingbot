"""Flip emergency_stop / trading_enabled and publish kill flags for all desks."""

from __future__ import annotations

from pathlib import Path

import yaml

from shared.config_loader import load_shared

ROOT = Path(__file__).resolve().parents[1]
SHARED_PATH = ROOT / "config" / "shared.yaml"
RUNTIME_DIR = ROOT / "logs" / "runtime"
EMERGENCY_FLAG = RUNTIME_DIR / "emergency.flag"
# Copied by exness_status_bridge into MT5 MQL5/Files when available.
EXNESS_EMERGENCY_NAME = "raflay_emergency.stop"


def emergency_flag_path() -> Path:
    return EMERGENCY_FLAG


def write_emergency_flags(*, active: bool) -> None:
    """Publish/clear project-local emergency flag consumed by desks and Exness bridge."""
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    if active:
        EMERGENCY_FLAG.write_text("1\n", encoding="utf-8")
    elif EMERGENCY_FLAG.exists():
        EMERGENCY_FLAG.unlink()


def is_emergency_flag_set() -> bool:
    return EMERGENCY_FLAG.exists()


def set_emergency_stop(
    *,
    stop: bool = True,
    disable_trading: bool = True,
    flatten_binance: bool = True,
) -> dict:
    """Flip shared.yaml, write kill flags, optionally attempt Binance flatten."""
    data = load_shared()
    data["emergency_stop"] = bool(stop)
    if disable_trading and stop:
        data["trading_enabled"] = False
    elif not stop:
        # Clearing emergency does not auto-enable trading — operator must re-enable.
        pass
    SHARED_PATH.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    write_emergency_flags(active=bool(stop))

    result: dict = {
        **data,
        "emergency_flag": str(EMERGENCY_FLAG) if stop else None,
        "binance_flatten": None,
    }
    if stop and flatten_binance:
        try:
            from binance.flatten import emergency_flatten_binance

            result["binance_flatten"] = emergency_flatten_binance()
        except Exception as exc:  # noqa: BLE001
            result["binance_flatten"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return result
