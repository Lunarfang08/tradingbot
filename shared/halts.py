"""Persist desk halt reasons; clear only after successful reconcile."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
HALTS_PATH = ROOT / "logs" / "runtime" / "halts.json"

# Distinct alert classes for health strip
ALERT_LLM_DOWN = "llm_down"
ALERT_NO_SETUP = "no_setup"
ALERT_LIVE_REFUSE = "live_refuse"
ALERT_SETTLEMENT = "settlement_unresolved"
ALERT_EMERGENCY = "emergency_stop"


def _load() -> dict[str, Any]:
    if not HALTS_PATH.exists():
        return {}
    try:
        return json.loads(HALTS_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save(data: dict[str, Any]) -> None:
    HALTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = HALTS_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    tmp.replace(HALTS_PATH)


def persist_halt(platform: str, reason: str) -> None:
    data = _load()
    data[platform] = {
        "reason": reason,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    _save(data)


def clear_halt(platform: str, *, only_if: str | None = None) -> None:
    data = _load()
    cur = data.get(platform) or {}
    if only_if and cur.get("reason") != only_if:
        return
    data.pop(platform, None)
    _save(data)


def get_halt(platform: str) -> dict[str, Any] | None:
    return _load().get(platform)


def classify_alert(reason: str | None, gate: str | None = None) -> str | None:
    r = (reason or "").lower()
    g = (gate or "").lower()
    if "emergency" in r:
        return ALERT_EMERGENCY
    if "live" in r or g in {"refusing_live_account", "demo_account_unverified"}:
        return ALERT_LIVE_REFUSE
    if "llm" in r or g in {"llm_veto", "llm_error", "llm_timeout", "require_review"}:
        return ALERT_LLM_DOWN
    if "settlement" in r or "unresolved" in r or g == "invalid":
        return ALERT_SETTLEMENT
    if g in {
        "waiting_price_move",
        "below_move_threshold",
        "below_profit_probability",
        "waiting_price",
        "no_setup",
    }:
        return ALERT_NO_SETUP
    return None
