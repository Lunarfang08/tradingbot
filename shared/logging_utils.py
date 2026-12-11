"""Structured trade logging to CSV/JSONL."""

from __future__ import annotations

import csv
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for name, value in os.environ.items():
            if name.endswith(("_API_KEY", "_API_SECRET", "_TOKEN", "_PASSWORD")) and len(value) >= 4:
                text = text.replace(value, "[REDACTED]")
        return text


def setup_logging(level: str = "INFO", log_dir: str | Path = "logs", *, platform: str | None = None) -> Path:
    directory = Path(log_dir)
    if not directory.is_absolute():
        directory = ROOT / directory
    directory.mkdir(parents=True, exist_ok=True)
    prefix = f"bot_{platform}" if platform else "bot"
    log_file = directory / f"{prefix}_{datetime.now(timezone.utc).strftime('%Y%m%d')}.log"

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    fmt = RedactingFormatter("%(asctime)s UTC %(levelname)s pid=%(process)d [%(name)s] %(message)s")
    fmt.converter = time.gmtime

    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in root.handlers):
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)

    if not any(isinstance(h, logging.FileHandler) and getattr(h, "baseFilename", "") == str(log_file) for h in root.handlers):
        fh = logging.FileHandler(log_file)
        fh.setFormatter(fmt)
        root.addHandler(fh)

    return log_file


class TradeLogger:
    FIELDNAMES = [
        "timestamp",
        "platform",
        "asset",
        "direction",
        "expiry",
        "stake",
        "payout",
        "entry_price",
        "result",
        "pnl",
        "reason",
        "bar_time",
        "extra",
    ]

    def __init__(self, platform: str, log_dir: str | Path = "logs"):
        self.platform = platform
        directory = Path(log_dir)
        if not directory.is_absolute():
            directory = ROOT / directory
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        self.csv_path = directory / f"{platform}_trades_{stamp}.csv"
        self.jsonl_path = directory / f"{platform}_trades_{stamp}.jsonl"
        if not self.csv_path.exists():
            with self.csv_path.open("w", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, fieldnames=self.FIELDNAMES).writeheader()

    def log_trade(self, **fields: Any) -> dict[str, Any]:
        row = {k: fields.get(k, "") for k in self.FIELDNAMES}
        row["timestamp"] = fields.get("timestamp") or datetime.now(timezone.utc).isoformat()
        row["platform"] = self.platform
        if isinstance(row.get("extra"), (dict, list)):
            row["extra"] = json.dumps(row["extra"])
        with self.csv_path.open("a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=self.FIELDNAMES).writerow(row)
        with self.jsonl_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")
        return row
