"""Append-only JSONL event stream for the live dashboard."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EVENTS = ROOT / "logs" / "runtime" / "events.jsonl"


def emit(kind: str, message: str, **fields: Any) -> None:
    EVENTS.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "kind": kind,
        "message": message,
        **fields,
    }
    with EVENTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")


def recent(limit: int = 80) -> list[dict[str, Any]]:
    if not EVENTS.exists():
        return []
    lines = EVENTS.read_text(encoding="utf-8").splitlines()
    out: list[dict[str, Any]] = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(out))
