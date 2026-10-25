#!/usr/bin/env python3
"""Generate sample OHLCV CSV for Quotex/Binance dry tests."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bars", type=int, default=500)
    parser.add_argument("--start-price", type=float, default=1.10)
    parser.add_argument("--out", default="data/sample_eurusd_1m.csv")
    args = parser.parse_args()
    rng = np.random.default_rng(7)
    n = args.bars
    close = args.start_price + np.cumsum(rng.normal(0, 0.00025, size=n))
    # Inject an oversold bounce mid-series to help signals fire in demos
    close[200:230] = np.linspace(close[199], close[199] - 0.004, 30)
    close[230:260] = np.linspace(close[229], close[229] + 0.005, 30)
    high = close + rng.uniform(0.00005, 0.0003, size=n)
    low = close - rng.uniform(0.00005, 0.0003, size=n)
    open_ = np.roll(close, 1)
    open_[0] = close[0]
    idx = pd.date_range("2026-09-01", periods=n, freq="min", tz="UTC")
    df = pd.DataFrame(
        {"timestamp": idx, "open": open_, "high": high, "low": low, "close": close, "volume": 100},
    )
    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    print(f"Wrote {out} ({n} bars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
