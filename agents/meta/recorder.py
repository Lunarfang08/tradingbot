"""Use a bounded queue to isolate hypothetical labels and SQLite from execution."""
from collections import defaultdict, deque
import json
import logging
from queue import Full, Queue
import threading
import time
from uuid import uuid4

from agents.meta.features import VERSION, snapshot
from agents.meta.labels import outcome

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS candidate_setups (
    id TEXT PRIMARY KEY, ts REAL NOT NULL, platform TEXT NOT NULL, asset TEXT NOT NULL,
    direction TEXT NOT NULL, decision_taken INTEGER NOT NULL DEFAULT 0, skip_reason TEXT,
    feature_version INTEGER NOT NULL, features_json TEXT NOT NULL,
    decision_id INTEGER, attempt_key TEXT, review TEXT, review_confidence REAL,
    review_at REAL, execution TEXT, p_win REAL, eligible INTEGER, gated INTEGER DEFAULT 0,
    cost_blocked INTEGER DEFAULT 0, review_reused INTEGER DEFAULT 0,
    maker_eligible INTEGER DEFAULT 0, model_id TEXT, llm_regime TEXT, would_gate INTEGER
);
CREATE INDEX IF NOT EXISTS candidates_platform_ts ON candidate_setups(platform, ts);
CREATE TABLE IF NOT EXISTS candidate_labels (
    candidate_id TEXT PRIMARY KEY REFERENCES candidate_setups(id), label_source TEXT NOT NULL,
    entry_at REAL NOT NULL, end_at REAL NOT NULL, outcome TEXT NOT NULL, pnl REAL, stake REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS candidate_review_labels (
    candidate_id TEXT PRIMARY KEY REFERENCES candidate_setups(id), label_source TEXT NOT NULL,
    entry_at REAL NOT NULL, end_at REAL NOT NULL, outcome TEXT NOT NULL, pnl REAL, stake REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS maker_paper (
    candidate_id TEXT PRIMARY KEY REFERENCES candidate_setups(id), asset TEXT NOT NULL, status TEXT NOT NULL,
    placed_at REAL NOT NULL, limit_price REAL NOT NULL, filled_at REAL, entry_price REAL, checked_at REAL, adverse_bps REAL
);
"""


class CandidateRecorder:
    def __init__(self, ledger, platform, paper, sentinel, cfg, *, market_data=None, gate=None):
        self.ledger, self.platform = ledger, platform
        self.paper, self.sentinel, self.cfg = paper, sentinel, cfg
        self.market_data, self.gate = market_data, gate
        self.queue = Queue(maxsize=int(cfg.get("queue_capacity", 4096)))
        self.history = defaultdict(lambda: deque(maxlen=7500))
        self.pending = defaultdict(dict)
        self.review_waiting = defaultdict(dict)
        self.stats = {}
        self.dropped = 0
        self.refresh_at = 0.0
        self.labeled = 0
        self.sequence = 0
        self.previous_sequence = 0
        self.thread = threading.Thread(target=self._run, name=f"meta-{platform}", daemon=True)
        self.thread.start()

    def _put(self, event, payload):
        self.sequence += 1
        try:
            self.queue.put_nowait((self.sequence, event, payload))
        except Full:
            self.dropped += 1

    def quote(self, **quote):
        self._put("quote", quote)

    def candidate(self, **row):
        row["id"] = uuid4().hex
        row["market"] = self.market_data.get(row["asset"], row["ts"]) if self.market_data else {}
        row["history"] = self.stats.get((row["asset"], row["direction"]), ())
        score = None
        if self.gate and self.gate.model is not None and row["ts"] > self.gate.model["validated_through"]:
            try:
                samples = self.history[row["asset"]].copy()
                if samples and (row["ts"] - samples[-1][0] > 15 or samples[-1][2] != row["source"]):
                    samples.clear()
                if not samples or samples[-1][0] < row["ts"]:
                    samples.append((row["ts"], row["price"], row["source"]))
                row["features"] = self._features(samples, row)
                score = self.gate.score(row["features"])
            except Exception as exc:
                log.warning("Meta score unavailable (%s)", type(exc).__name__)
        self._put("candidate", row)
        return row["id"], score

    def finish(self, candidate_id, **details):
        if candidate_id:
            self._put("finish", (candidate_id, details))

    def close(self):
        if self.market_data:
            self.market_data.close()
        try:
            self.queue.put(None, timeout=0.5)
        except Full:
            return
        self.thread.join(timeout=2)

    def _run(self):
        try:
            with self.ledger._connect() as db:
                db.executescript(SCHEMA)
                db.execute("""INSERT OR IGNORE INTO candidate_labels
                    SELECT id,'hypothetical',ts,ts,'interrupted',NULL,? FROM candidate_setups
                    WHERE platform=?""", (self.paper.stake, self.platform))
        except Exception as exc:
            self.dropped += 1
            log.warning("Candidate schema unavailable (%s)", type(exc).__name__)
            return
        while (item := self.queue.get()) is not None:
            sequence, event, payload = item
            try:
                with self.ledger._connect() as db:
                    if sequence != self.previous_sequence + 1:
                        self._expire(db, time.time(), all_open=True)
                        self.history.clear()
                    self.previous_sequence = sequence
                    if event == "quote":
                        self._quote(db, payload)
                    elif event == "candidate":
                        self._candidate(db, payload)
                    else:
                        self._finish(db, *payload)
            except Exception as exc:
                self.dropped += 1
                self.pending.clear()
                self.history.clear()
                log.warning("Candidate event dropped (%s)", type(exc).__name__)
        with self.ledger._connect() as db:
            self._expire(db, time.time(), all_open=True)

    def _save_label(self, db, row, ts, result, pnl):
        table = "candidate_review_labels" if row.get("after_review") else "candidate_labels"
        db.execute(f"INSERT OR IGNORE INTO {table} VALUES (?, 'hypothetical', ?, ?, ?, ?, ?)",
                   (row["id"], row["ts"], ts, result, pnl, self.paper.stake))
        self.labeled += 1

    def _expire(self, db, ts, *, all_open=False):
        for asset, pending in self.pending.items():
            last = self.history[asset][-1][0] if self.history[asset] else 0
            if all_open or ts - last > 15:
                for row in pending.values():
                    self._save_label(db, row, max(row["ts"], min(ts, last + 15)), "missing_quotes", None)
                pending.clear()

    def _quote(self, db, quote):
        asset, ts, price = quote["asset"], quote["ts"], quote["price"]
        samples = self.history[asset]
        previous = samples[-1] if samples else None
        gap = (previous is None or ts - previous[0] > 15 or ts < previous[0]
               or previous[2] != quote["source"])
        self._expire(db, ts)
        for candidate_id, row in list(self.pending[asset].items()):
            label = outcome(binary=self.paper.binary, age=ts - row["ts"], hold=self.paper.hold,
                            direction=row["direction"], entry=row["entry"], stake=self.paper.stake,
                            payout=row["payout"], price=price, bid=quote["bid"],
                            previous_price=previous[1] if previous else price, gap=gap or not quote["valid"],
                            stop=self.paper.stop, take=self.paper.take, fee=self.paper.fee, slip=self.paper.slip)
            if label is not None:
                self._save_label(db, row, ts, *label)
                del self.pending[asset][candidate_id]
        for candidate_id, row in list(self.review_waiting[asset].items()):
            if ts <= row["review_at"]:
                continue
            del self.review_waiting[asset][candidate_id]
            row.update(ts=ts, entry=quote["ask"] * (1 if self.paper.binary else 1 + self.paper.slip))
            if (gap or not quote["valid"] or ts - row["review_at"] > 10
                    or quote["source"] != row["source"]):
                self._save_label(db, row, ts, "missing_entry", None)
            else:
                self.pending[asset]["review:" + candidate_id] = row
        if gap:
            samples.clear()
        samples.append((ts, price, quote["source"]))
        if self.platform == "binance" and self.cfg.get("maker_paper", {}).get("enabled"):
            from agents.meta.costs import mark_maker
            mark_maker(db, quote, self.cfg["maker_paper"], gap)
        if ts >= self.refresh_at:
            self.refresh_at = ts + 10
            self._refresh(db)

    def _refresh(self, db):
        rows = db.execute("""
            SELECT t.asset, t.direction, t.result
            FROM trades t LEFT JOIN settlement_receipts r ON r.trade_key=t.idempotency_key
            WHERE t.platform=? AND t.result IN ('win','loss')
              AND NOT COALESCE(json_extract(t.extra_json,'$.dry_run'),0)
              AND (r.trade_key IS NOT NULL OR json_extract(t.extra_json,'$.fees_complete')=1)
            ORDER BY t.id DESC
        """, (self.platform,))
        by_side = defaultdict(list)
        for asset, direction, result in rows:
            if len(by_side[asset, direction]) < 20:
                by_side[asset, direction].append(result == "win")
        self.stats = by_side
        if self.gate:
            self.gate.refresh_calibration(db, self.platform)

    def _features(self, samples, row):
        return snapshot(samples, row["ts"], row["price"], sentinel=self.sentinel, asset=row["asset"],
                        prior=row["history"], inputs={**row["inputs"], **row["market"]})

    def _candidate(self, db, row):
        features = row.get("features") or self._features(self.history[row["asset"]], row)
        db.execute("""INSERT INTO candidate_setups
            (id, ts, platform, asset, direction, feature_version, features_json, model_id)
            VALUES (?,?,?,?,?,?,?,?)""", (row["id"], row["ts"], self.platform, row["asset"], row["direction"],
                                          VERSION, json.dumps(features, allow_nan=False),
                                          self.gate.model["model_id"] if self.gate and self.gate.model else None))
        if row["valid"] and (not self.paper.binary or row["payout"] is not None):
            row["entry"] = row["ask"] * (1 if self.paper.binary else 1 + self.paper.slip)
            self.pending[row["asset"]][row["id"]] = row
        else:
            self._save_label(db, row, row["ts"], "missing_entry", None)

    def _finish(self, db, candidate_id, details):
        db.execute("""UPDATE candidate_setups SET decision_taken=:decision_taken, skip_reason=:skip_reason,
            decision_id=:decision_id, attempt_key=:attempt_key, review=:review,
            review_confidence=:review_confidence, review_at=:review_at, execution=:execution,
            eligible=:eligible, gated=:gated, cost_blocked=:cost_blocked, p_win=:p_win,
            review_reused=:review_reused, maker_eligible=:maker_eligible, llm_regime=:llm_regime,
            would_gate=:would_gate WHERE id=:id""",
                   {"id": candidate_id, **details})
        if details["maker_eligible"]:
            from agents.meta.costs import place_maker
            place_maker(db, candidate_id, details["observed_done"])
        if details["llm_regime"] and details["review_at"] and not details["review_reused"]:
            row = db.execute("SELECT asset FROM candidate_setups WHERE id=?", (candidate_id,)).fetchone()
            if row and (original := self.pending[row[0]].get(candidate_id)):
                self.review_waiting[row[0]][candidate_id] = {
                    **original, "after_review": True, "review_at": details["review_at"],
                }
