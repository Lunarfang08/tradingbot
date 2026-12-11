"""Read-only datasets, chronological folds and paired expectancy reports."""
from dataclasses import dataclass
from math import sqrt
from pathlib import Path
import json
import sqlite3

import numpy as np
import pandas as pd

from agents.meta.features import NUMERIC, VERSION

HORIZONS = {"quotex": 60, "binance": 600}


def read_frame(path, sql, params=(), *, tables=()):
    path = Path(path).resolve()
    if not path.is_file():
        return pd.DataFrame()
    with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as db:
        existing = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return pd.read_sql_query(sql, db, params=params) if set(tables) <= existing else pd.DataFrame()


def dataset(path, platform):
    data = read_frame(path, """
        SELECT c.*, l.end_at, l.pnl, l.stake, l.outcome
        FROM candidate_setups c JOIN candidate_labels l ON c.id=l.candidate_id
        WHERE c.platform=? AND c.feature_version=? AND l.label_source='hypothetical'
          AND l.pnl IS NOT NULL AND l.stake>0 AND l.entry_at>=c.ts AND l.end_at>l.entry_at
          AND c.eligible IS NOT NULL AND COALESCE(c.skip_reason,'') != 'below_move_threshold'
          AND (c.eligible=1 OR COALESCE(json_extract(c.features_json,'$.above_observed_threshold'),1)=1)
        ORDER BY c.ts,c.id
    """, (platform, VERSION), tables=("candidate_setups", "candidate_labels"))
    if data.empty:
        return data
    features = pd.DataFrame([json.loads(v) for v in data.pop("features_json")])
    data["regime"] = features.get("regime", "unknown")
    for name in NUMERIC:
        data[name] = pd.to_numeric(features.get(name, np.nan), errors="coerce")
    data["net_return"] = data.pnl / data.stake
    data["win"] = (data.pnl > 0).astype(int)
    return data


@dataclass(frozen=True)
class Fold:
    train: pd.DataFrame
    calibration: pd.DataFrame
    test: pd.DataFrame


def walk_forward(data, horizon, folds=4):
    if len(data) < 60 or folds < 1:
        return
    data = data.sort_values("ts", kind="stable")
    dates = np.sort(data.ts.unique())
    if len(dates) < 20:
        return
    boundaries = np.linspace(len(dates) // 2, len(dates), folds + 1, dtype=int)
    for left, right in zip(boundaries[:-1], boundaries[1:]):
        test_start = dates[left]
        test_end = dates[right] if right < len(dates) else np.inf
        calibration_start = dates[max(1, left - max(10, len(dates) // 8))]
        train = data[(data.ts < calibration_start - horizon) & (data.end_at < calibration_start)]
        calibration = data[(data.ts >= calibration_start) & (data.ts < test_start - horizon) & (data.end_at < test_start)]
        test = data[(data.ts >= test_start) & (data.ts < test_end) & (data.end_at < test_end)]
        if not (train.empty or calibration.empty or test.empty):
            yield Fold(train, calibration, test)


def wilson(wins, n):
    if not n:
        return None
    z = 1.959964
    p = wins / n
    den = 1 + z * z / n
    midpoint = (p + z * z / (2 * n)) / den
    half = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0, midpoint - half), min(1, midpoint + half)


def bootstrap_daily(ts, returns, counts=None, *, samples=2000):
    if len(returns) == 0:
        return None
    frame = pd.DataFrame({"day": np.asarray(ts) // 86400, "sum": returns,
                          "count": np.ones(len(returns)) if counts is None else counts})
    blocks = frame.groupby("day")[["sum", "count"]].sum().to_numpy()
    if len(blocks) < 5:
        return None
    picks = np.random.default_rng(156).integers(len(blocks), size=(samples, len(blocks)))
    totals = blocks[picks].sum(axis=1)
    ratios = totals[totals[:, 1] > 0, 0] / totals[totals[:, 1] > 0, 1]
    return tuple(np.quantile(ratios, (0.025, 0.975))) if len(ratios) else None


def select_policy(frame, mask, platform):
    """Apply demo inventory constraints to a common eligible opportunity stream."""
    selected = np.zeros(len(frame), dtype=bool)
    live = []
    days = {}
    limit = 2 if platform == "quotex" else 1
    for i, (row, allow) in enumerate(zip(frame.itertuples(index=False), mask)):
        if not allow or not row.eligible or getattr(row, "cost_blocked", False):
            continue
        remaining = []
        for open_row in live:
            if open_row.end_at <= row.ts:
                day = int(open_row.end_at // 86400)
                days[day] = days.get(day, 0) + open_row.pnl
            else:
                remaining.append(open_row)
        live = remaining
        if (len(live) >= limit or any(r.asset == row.asset and r.direction == row.direction for r in live)
                or days.get(int(row.ts // 86400), 0) <= -5):
            continue
        live.append(row)
        selected[i] = True
    return selected


def returns_summary(ts, returns):
    values = np.asarray(returns, dtype=float)
    n = len(values)
    wins = int((values > 0).sum())
    losses = -values[values < 0].sum()
    return {"n": n, "wins": wins, "win_ci": wilson(wins, n),
            "mean": float(values.mean()) if n else None, "total": float(values.sum()),
            "ci": bootstrap_daily(ts, values),
            "pf": float(values[values > 0].sum() / losses) if losses else None}
