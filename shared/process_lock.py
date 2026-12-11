"""One desk process per platform, released automatically on process exit."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def platform_lock(platform: str, directory: Path | None = None):
    path = (directory or ROOT/'logs'/'runtime')/f'{platform}.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+') as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f'{platform} desk is already running; refusing a duplicate') from exc
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
