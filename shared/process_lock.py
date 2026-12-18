"""One desk process per platform, released automatically on process exit.

Uses fcntl on macOS/Linux and a PID-file lock on Windows (fcntl is unavailable).
"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _pid_alive_windows(pid: int) -> bool:
    from shared.os_compat import pid_alive

    return pid_alive(pid)


@contextmanager
def platform_lock(platform: str, directory: Path | None = None):
    path = (directory or ROOT / "logs" / "runtime") / f"{platform}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)

    if sys.platform == "win32":
        if path.exists():
            try:
                raw = path.read_text(encoding="utf-8").strip()
                old_pid = int(raw) if raw else None
            except Exception:  # noqa: BLE001
                old_pid = None
            if old_pid and _pid_alive_windows(old_pid):
                raise RuntimeError(f"{platform} desk is already running; refusing a duplicate")
        path.write_text(str(os.getpid()), encoding="utf-8")
        try:
            yield
        finally:
            try:
                if path.exists() and path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                    path.unlink(missing_ok=True)
            except OSError:
                pass
        return

    import fcntl

    with path.open("a+", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"{platform} desk is already running; refusing a duplicate") from exc
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
