#!/usr/bin/env python3
"""Compare the previous RSI/EMA engine with the deep-agent desk on daily EUR/USD.

Both systems see the same data, the same costs and the same holding period:
  - signal decided on the close of day t, entry at the close of day t+1,
  - fixed exit HOLD days later at that day's close,
  - one position at a time,
  - round-trip cost of COST_PIPS pips.

The previous engine (shared/signals.py, with the parameters from config/quotex.yaml)
is run on daily bars built from closes, because the ECB feed has no intraday highs or lows.
The deep desk uses only the three analyst agents. No parameters were tuned on these results.

Outputs go to reports/forex_daily/. Run after scripts/fetch_forex_daily.py.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.deep import data as deep_data  # noqa: E402
from agents.deep.analysts import fundamental, sentiment, technical  # noqa: E402
from agents.deep.supervisor import DeskConfig, combine  # noqa: E402
from shared.signals import Side, evaluate  # noqa: E402

HOLD_DAYS = 5
COST_PIPS = 1.5  # round trip, EUR/USD
PIP = 0.0001
START = pd.Timestamp("2010-01-01")
SPLIT = pd.Timestamp("2017-01-01")  # chronological split, fixed before running
WARMUP_BARS = 300
RANDOM_TRIALS = 1000
SEED = 7
REPORT_DIR = ROOT / "reports" / "forex_daily"


def previous_signals(close: pd.Series, strategy_cfg: dict) -> pd.Series:
    ohlc = pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": 1.0})
    out = pd.Series(0, index=close.index, dtype=int)
    for i in range(WARMUP_BARS, len(ohlc)):
        window = ohlc.iloc[i - WARMUP_BARS : i + 1]
        sig = evaluate(window, strategy_cfg, binary=False)
        if sig.side == Side.BUY:
            out.iloc[i] = 1
        elif sig.side == Side.SELL:
            out.iloc[i] = -1
    return out


def deep_signals(data: deep_data.ForexData) -> tuple[pd.Series, pd.DataFrame]:
    tech = technical(data.close)
    fund = fundamental(data)
    sent = sentiment(data)
    votes = pd.DataFrame(
        {
            "tech_dir": tech["direction"],
            "tech_conf": tech["confidence"],
            "fund_dir": fund["direction"],
            "fund_conf": fund["confidence"],
            "sent_dir": sent["direction"],
            "sent_conf": sent["confidence"],
        },
        index=data.calendar,
    )
    desk = combine(votes, DeskConfig(min_confidence=0.60))
    return desk["direction"].astype(int), desk


def simulate(signals: pd.Series, close: pd.Series) -> pd.DataFrame:
    """One position at a time. Returns one row per trade."""
    cost_frac_per_price = PIP * COST_PIPS
    px = close.values
    dates = close.index
    n = len(close)
    trades = []
    i = 0
    while i < n - 1 - HOLD_DAYS:
        d = int(signals.iloc[i])
        if d == 0 or dates[i] < START:
            i += 1
            continue
        entry_i = i + 1
        exit_i = entry_i + HOLD_DAYS
        entry = px[entry_i]
        exit_ = px[exit_i]
        gross = d * (exit_ / entry - 1.0)
        cost = cost_frac_per_price / entry
        ret = gross - cost
        pips = d * (exit_ - entry) / PIP - COST_PIPS
        trades.append(
            {
                "signal_date": dates[i].date().isoformat(),
                "entry_date": dates[entry_i].date().isoformat(),
                "exit_date": dates[exit_i].date().isoformat(),
                "direction": "long" if d > 0 else "short",
                "entry": round(float(entry), 5),
                "exit": round(float(exit_), 5),
                "return_pct": round(100 * ret, 4),
                "pips": round(float(pips), 1),
                "year": dates[entry_i].year,
            }
        )
        i = exit_i  # next signal may be on the exit day
    return pd.DataFrame(trades)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (centre - half, centre + half)


def stats(trades: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp | None = None) -> dict:
    t = trades
    t = t[pd.to_datetime(t["entry_date"]) >= start] if len(t) else t
    if end is not None and len(t):
        t = t[pd.to_datetime(t["entry_date"]) < end]
    n = len(t)
    if n == 0:
        return {"trades": 0}
    r = t["return_pct"] / 100.0
    wins = int((r > 0).sum())
    lo, hi = wilson(wins, n)
    cum = r.cumsum()
    dd = (cum - cum.cummax()).min()
    gross_win = r[r > 0].sum()
    gross_loss = -r[r < 0].sum()
    years = max((pd.to_datetime(t["entry_date"]).max() - pd.to_datetime(t["entry_date"]).min()).days / 365.25, 1e-9)
    return {
        "trades": n,
        "trades_per_year": round(n / years, 1),
        "wins": wins,
        "win_rate_pct": round(100 * wins / n, 1),
        "win_rate_ci95_pct": [round(100 * lo, 1), round(100 * hi, 1)],
        "mean_return_per_trade_pct": round(100 * r.mean(), 4),
        "total_return_pct_simple_sum": round(100 * r.sum(), 2),
        "profit_factor": round(float(gross_win / gross_loss), 2) if gross_loss > 0 else None,
        "max_drawdown_pct": round(100 * float(dd), 2),
        "mean_pips_per_trade": round(float(t["pips"].mean()), 2),
    }


def random_baseline(close: pd.Series, n_trades: int, start: pd.Timestamp, end: pd.Timestamp | None) -> dict:
    """Random entry days and directions with the same count, hold and costs."""
    rng = np.random.default_rng(SEED)
    px = close.values
    dates = close.index
    valid = np.array(
        [i for i in range(len(close) - 1 - HOLD_DAYS) if dates[i] >= start and (end is None or dates[i] < end)]
    )
    means = []
    totals = []
    for _ in range(RANDOM_TRIALS):
        picks = rng.choice(valid, size=n_trades, replace=False)
        dirs = rng.choice([-1, 1], size=n_trades)
        entry = px[picks + 1]
        exit_ = px[picks + 1 + HOLD_DAYS]
        ret = dirs * (exit_ / entry - 1.0) - (PIP * COST_PIPS) / entry
        means.append(float(ret.mean()))
        totals.append(float(ret.sum()))
    return {
        "trials": RANDOM_TRIALS,
        "mean_return_per_trade_pct_median": round(100 * float(np.median(means)), 4),
        "mean_return_per_trade_pct_p5": round(100 * float(np.percentile(means, 5)), 4),
        "mean_return_per_trade_pct_p95": round(100 * float(np.percentile(means, 95)), 4),
        "share_of_random_means_below_zero_pct": round(100 * float(np.mean(np.array(means) < 0)), 1),
        "_means": means,
    }


def percentile_of(value: float, samples: list[float]) -> float:
    arr = np.array(samples)
    return round(100 * float(np.mean(arr < value)), 1)


def main() -> int:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    cfg_path = ROOT / "config" / "quotex.yaml"
    strategy_cfg = yaml.safe_load(cfg_path.read_text())["strategy"]

    data = deep_data.load()
    close = data.close

    print("Running previous engine (RSI/EMA)...", flush=True)
    prev_sig = previous_signals(close, strategy_cfg)
    print("Running deep-agent desk...", flush=True)
    deep_sig, desk_detail = deep_signals(data)

    prev_trades = simulate(prev_sig, close)
    deep_trades = simulate(deep_sig, close)

    periods = {
        "full_2010_2026": (START, None),
        "in_sample_2010_2016": (START, SPLIT),
        "out_of_sample_2017_2026": (SPLIT, None),
    }
    results: dict = {"hold_days": HOLD_DAYS, "cost_pips_round_trip": COST_PIPS, "periods": {}}
    for name, (s, e) in periods.items():
        prev_s = stats(prev_trades, s, e)
        deep_s = stats(deep_trades, s, e)
        n_deep = deep_s.get("trades", 0)
        base = random_baseline(close, n_deep, s, e) if n_deep > 0 else {}
        means = base.pop("_means", [])
        deep_s["percentile_vs_random_entries_mean_return"] = (
            percentile_of(deep_s["mean_return_per_trade_pct"] / 100.0, means) if means else None
        )
        results["periods"][name] = {
            "previous_rsi_ema": prev_s,
            "deep_agents": deep_s,
            "random_entry_baseline_same_count": base,
        }

    desk_reasons = desk_detail["reason"].value_counts().to_dict()
    results["deep_agent_reasons_all_days"] = {k: int(v) for k, v in desk_reasons.items()}
    last = desk_detail.index[-1]
    results["latest_day_decision"] = {
        "date": last.date().isoformat(),
        "close": round(float(close.iloc[-1]), 5),
        "reason": str(desk_detail["reason"].iloc[-1]),
        "direction": int(desk_detail["direction"].iloc[-1]),
        "confidence": round(float(desk_detail["confidence"].iloc[-1]), 3),
    }

    prev_trades.to_csv(REPORT_DIR / "trades_previous_rsi_ema.csv", index=False)
    deep_trades.to_csv(REPORT_DIR / "trades_deep_agents.csv", index=False)
    (REPORT_DIR / "summary.json").write_text(json.dumps(results, indent=2))

    print(json.dumps(results, indent=2))
    print(f"\nWritten: {REPORT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
