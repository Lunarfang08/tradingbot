"""Bot heartbeat / live signal status written for the dashboard."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
STATUS_DIR = ROOT / "logs" / "runtime"
STATUS_DIR.mkdir(parents=True, exist_ok=True)

logger = logging.getLogger(__name__)

_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_REPLACE_ATTEMPTS = 25
_REPLACE_DELAY_S = 0.05


def _path(platform: str) -> Path:
    return STATUS_DIR / f"{platform}.json"


def _lock_for(platform: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(platform)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[platform] = lock
        return lock


def _is_windows_lock(exc: OSError) -> bool:
    winerror = getattr(exc, "winerror", None)
    return isinstance(exc, PermissionError) or winerror in {5, 32}


def _replace_with_retry(temp: Path, path: Path) -> None:
    last_err: OSError | None = None
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(temp, path)
            return
        except OSError as exc:
            if not _is_windows_lock(exc):
                raise
            last_err = exc
            time.sleep(_REPLACE_DELAY_S * (1 + attempt // 5))
    if last_err is not None:
        raise last_err


def write_status(platform: str, **fields: Any) -> None:
    with _lock_for(platform):
        payload = {} if fields.get("state") == "starting" else (read_status(platform) or {})
        payload.update({
            "platform": platform,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            **fields,
        })
        path = _path(platform)
        temp = path.with_name(f"{platform}.{os.getpid()}.{threading.get_ident()}.tmp")
        temp.write_text(json.dumps(payload, default=str, indent=2), encoding="utf-8")
        try:
            _replace_with_retry(temp, path)
        except OSError as exc:
            # A locked heartbeat file must not stop the trading desk.
            logger.warning("status write skipped for %s: %s", platform, exc)
        finally:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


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
