"""Bot heartbeat / live signal status written for the dashboard."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
STATUS_DIR = ROOT / "logs" / "runtime"
STATUS_DIR.mkdir(parents=True, exist_ok=True)


def _path(platform: str) -> Path:
    return STATUS_DIR / f"{platform}.json"


def write_status(platform: str, **fields: Any) -> None:
    payload = {} if fields.get("state") == "starting" else (read_status(platform) or {})
    payload.update({
        "platform": platform,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        **fields,
    })
    path = _path(platform)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, default=str, indent=2), encoding="utf-8")
    temp.replace(path)


def read_status(platform: str) -> dict[str, Any] | None:
    path = _path(platform)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def read_all() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for platform in ("quotex", "binance", "exness"):
        out[platform] = read_status(platform)
    return out
