"""SQLite ledger for Sentinel Desk decisions, trades, and agent votes."""

from __future__ import annotations

import csv
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "logs" / "ledger.db"


class Ledger:
    def __init__(self, db_path: Path | str | None = None):
        self.path = Path(db_path) if db_path else DEFAULT_DB
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    asset TEXT NOT NULL,
                    bar_time TEXT,
                    side TEXT,
                    confidence REAL,
                    gate_action TEXT,
                    gate_reason TEXT,
                    regime TEXT,
                    llm_veto INTEGER,
                    llm_reason TEXT,
                    context_json TEXT
                );
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    asset TEXT NOT NULL,
                    direction TEXT,
                    expiry TEXT,
                    stake REAL,
                    payout REAL,
                    entry_price REAL,
                    result TEXT,
                    pnl REAL,
                    reason TEXT,
                    bar_time TEXT,
                    decision_id INTEGER,
                    idempotency_key TEXT UNIQUE,
                    extra_json TEXT
                );
                CREATE TABLE IF NOT EXISTS agent_votes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    decision_id INTEGER,
                    platform TEXT,
                    asset TEXT,
                    agent TEXT,
                    side TEXT,
                    confidence REAL,
                    detail_json TEXT
                );
                CREATE TABLE IF NOT EXISTS open_trades (
                    idempotency_key TEXT PRIMARY KEY,
                    platform TEXT,
                    asset TEXT,
                    direction TEXT,
                    opened_at TEXT,
                    expiry_at TEXT,
                    stake REAL,
                    meta_json TEXT
                );
                """
            )

    def record_decision(self, **fields: Any) -> int:
        ts = fields.get("ts") or datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO decisions
                (ts, platform, asset, bar_time, side, confidence, gate_action, gate_reason,
                 regime, llm_veto, llm_reason, context_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    fields.get("platform", ""),
                    fields.get("asset", ""),
                    str(fields.get("bar_time", "")),
                    fields.get("side", "FLAT"),
                    float(fields.get("confidence") or 0),
                    fields.get("gate_action", ""),
                    fields.get("gate_reason", ""),
                    fields.get("regime", ""),
                    1 if fields.get("llm_veto") else 0,
                    fields.get("llm_reason", ""),
                    json.dumps(fields.get("context") or {}, default=str),
                ),
            )
            decision_id = int(cur.lastrowid)
            for vote in fields.get("votes") or []:
                conn.execute(
                    """
                    INSERT INTO agent_votes
                    (ts, decision_id, platform, asset, agent, side, confidence, detail_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts,
                        decision_id,
                        fields.get("platform", ""),
                        fields.get("asset", ""),
                        vote.get("agent", ""),
                        vote.get("side", "FLAT"),
                        float(vote.get("confidence") or 0),
                        json.dumps(vote.get("detail") or {}, default=str),
                    ),
                )
            return decision_id

    def record_trade(self, **fields: Any) -> int | None:
        ts = fields.get("ts") or datetime.now(timezone.utc).isoformat()
        key = fields.get("idempotency_key")
        with self._connect() as conn:
            try:
                cur = conn.execute(
                    """
                    INSERT INTO trades
                    (ts, platform, asset, direction, expiry, stake, payout, entry_price,
                     result, pnl, reason, bar_time, decision_id, idempotency_key, extra_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts,
                        fields.get("platform", ""),
                        fields.get("asset", ""),
                        fields.get("direction", ""),
                        fields.get("expiry", ""),
                        float(fields.get("stake") or 0),
                        fields.get("payout"),
                        fields.get("entry_price"),
                        fields.get("result", "pending"),
                        float(fields.get("pnl") or 0),
                        fields.get("reason", ""),
                        str(fields.get("bar_time", "")),
                        fields.get("decision_id"),
                        key,
                        json.dumps(fields.get("extra") or {}, default=str),
                    ),
                )
                return int(cur.lastrowid)
            except sqlite3.IntegrityError:
                return None

    def update_trade_result(self, idempotency_key: str, result: str, pnl: float) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE trades SET result = ?, pnl = ? WHERE idempotency_key = ?",
                (result, float(pnl), idempotency_key),
            )
            conn.execute("DELETE FROM open_trades WHERE idempotency_key = ?", (idempotency_key,))

    def open_trade(self, **fields: Any) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO open_trades
                (idempotency_key, platform, asset, direction, opened_at, expiry_at, stake, meta_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fields["idempotency_key"],
                    fields.get("platform", ""),
                    fields.get("asset", ""),
                    fields.get("direction", ""),
                    fields.get("opened_at") or datetime.now(timezone.utc).isoformat(),
                    fields.get("expiry_at", ""),
                    float(fields.get("stake") or 0),
                    json.dumps(fields.get("meta") or {}, default=str),
                ),
            )

    def list_open_trades(
        self,
        platform: str | None = None,
        *,
        exclude_dry_run: bool = False,
    ) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if platform:
                rows = conn.execute("SELECT * FROM open_trades WHERE platform = ?", (platform,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM open_trades").fetchall()
            out = [dict(r) for r in rows]
        if not exclude_dry_run:
            return out
        filtered: list[dict[str, Any]] = []
        for r in out:
            meta = r.get("meta_json") or "{}"
            try:
                meta_d = json.loads(meta) if isinstance(meta, str) else (meta or {})
            except json.JSONDecodeError:
                meta_d = {}
            if meta_d.get("dry_run"):
                continue
            filtered.append(r)
        return filtered

    def purge_dry_run_opens(self, platform: str | None = None) -> int:
        """Remove dry-run ghost rows from open_trades (and mark matching trades invalid)."""
        opens = self.list_open_trades(platform)
        removed = 0
        for r in opens:
            meta = r.get("meta_json") or "{}"
            try:
                meta_d = json.loads(meta) if isinstance(meta, str) else (meta or {})
            except json.JSONDecodeError:
                meta_d = {}
            if not meta_d.get("dry_run"):
                continue
            key = r["idempotency_key"]
            self.update_trade_result(key, "invalid", 0.0)
            removed += 1
        return removed

    def close_open_trade(self, idempotency_key: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM open_trades WHERE idempotency_key = ?", (idempotency_key,))

    def recent_decisions(self, limit: int = 50, platform: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if platform:
                rows = conn.execute(
                    "SELECT * FROM decisions WHERE platform = ? ORDER BY id DESC LIMIT ?",
                    (platform, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]

    def recent_votes(self, decision_id: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM agent_votes WHERE decision_id = ? ORDER BY id",
                (decision_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def trades_df_rows(self, platform: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if platform:
                rows = conn.execute(
                    "SELECT * FROM trades WHERE platform = ? ORDER BY id", (platform,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM trades ORDER BY id").fetchall()
            return [dict(r) for r in rows]

    def export_csv(self, platform: str, log_dir: Path | str | None = None) -> Path:
        directory = Path(log_dir) if log_dir else ROOT / "logs"
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        out = directory / f"{platform}_trades_{stamp}.csv"
        rows = self.trades_df_rows(platform)
        fieldnames = [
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
        with out.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            w.writeheader()
            for r in rows:
                w.writerow(
                    {
                        "timestamp": r.get("ts", ""),
                        "platform": r.get("platform", ""),
                        "asset": r.get("asset", ""),
                        "direction": r.get("direction", ""),
                        "expiry": r.get("expiry", ""),
                        "stake": r.get("stake", ""),
                        "payout": r.get("payout", ""),
                        "entry_price": r.get("entry_price", ""),
                        "result": r.get("result", ""),
                        "pnl": r.get("pnl", ""),
                        "reason": r.get("reason", ""),
                        "bar_time": r.get("bar_time", ""),
                        "extra": r.get("extra_json", ""),
                    }
                )
        return out

    def accuracy_stats(self, platform: str | None = None) -> dict[str, Any]:
        rows = self.trades_df_rows(platform)
        wins = sum(1 for r in rows if str(r.get("result", "")).lower() == "win")
        losses = sum(1 for r in rows if str(r.get("result", "")).lower() == "loss")
        n = wins + losses
        pnl = sum(float(r.get("pnl") or 0) for r in rows)
        return {
            "evaluated": n,
            "wins": wins,
            "losses": losses,
            "accuracy_percent": round(wins / n * 100, 2) if n else 0.0,
            "net_pnl": round(pnl, 4),
            "total_trades": len(rows),
        }
