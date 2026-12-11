#!/usr/bin/env python3
"""Sensitivity check for the deep-agent desk on daily EUR/USD.

Varies the confidence threshold, holding period and round-trip cost, and reports the
out-of-sample result (2017-2026) for every combination. This is a robustness check, not a
selection step: the production defaults stay at min_confidence 0.60, hold 5 days, 1.5 pips.
If the edge only appears in a few cells, it is probably noise.

Run after scripts/fetch_forex_daily.py:  python scripts/robustness_forex_daily.py
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.deep import data as deep_data  # noqa: E402
from agents.deep.supervisor import DeskConfig, combine  # noqa: E402
from agents.deep.analysts import fundamental, sentiment, technical  # noqa: E402
import pandas as pd  # noqa: E402

_spec = importlib.util.spec_from_file_location("bt", ROOT / "scripts" / "backtest_forex_daily.py")
bt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bt)  # type: ignore[union-attr]

MIN_CONF = [0.40, 0.50, 0.60, 0.70]
HOLD = [3, 5, 10]
COST = [1.5, 3.0]
OUT = ROOT / "reports" / "forex_daily" / "robustness.json"


def votes_frame(data: deep_data.ForexData) -> pd.DataFrame:
    tech = technical(data.close)
    fund = fundamental(data)
    sent = sentiment(data)
    return pd.DataFrame(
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


def main() -> int:
    data = deep_data.load()
    close = data.close
    votes = votes_frame(data)
    rows = []
    for mc, hold, cost in itertools.product(MIN_CONF, HOLD, COST):
        desk = combine(votes, DeskConfig(min_confidence=mc))
        bt.HOLD_DAYS = hold
        bt.COST_PIPS = cost
        trades = bt.simulate(desk["direction"].astype(int), close)
        s = bt.stats(trades, bt.SPLIT, None)
        if s.get("trades", 0) == 0:
            rows.append({"min_confidence": mc, "hold_days": hold, "cost_pips": cost, "trades": 0})
            continue
        rows.append(
            {
                "min_confidence": mc,
                "hold_days": hold,
                "cost_pips": cost,
                "trades": s["trades"],
                "win_rate_pct": s["win_rate_pct"],
                "mean_return_per_trade_pct": s["mean_return_per_trade_pct"],
                "profit_factor": s["profit_factor"],
                "max_drawdown_pct": s["max_drawdown_pct"],
            }
        )

    df = pd.DataFrame(rows)
    traded = df[df["trades"] > 0]
    summary = {
        "cells": int(len(df)),
        "cells_with_trades": int(len(traded)),
        "cells_positive_mean_oos": int((traded["mean_return_per_trade_pct"] > 0).sum()),
        "median_mean_return_per_trade_pct_oos": float(traded["mean_return_per_trade_pct"].median()),
        "best_cell": traded.sort_values("mean_return_per_trade_pct", ascending=False).head(1).to_dict("records"),
        "worst_cell": traded.sort_values("mean_return_per_trade_pct").head(1).to_dict("records"),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"summary": summary, "grid": rows}, indent=2, default=float))
    print(df.to_string(index=False))
    print(json.dumps(summary, indent=2, default=float))
    print(f"\nWritten: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
