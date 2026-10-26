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
    # Inject frequent oversold/overbought swings so Stage A can reach ≥200 evaluated trades
    for start in range(120, max(121, n - 50), 90):
        dip_end = min(start + 18, n - 1)
        bounce_end = min(dip_end + 18, n - 1)
        if dip_end <= start or bounce_end <= dip_end:
            continue
        base = close[start - 1]
        close[start:dip_end] = np.linspace(base, base - 0.006, dip_end - start)
        close[dip_end:bounce_end] = np.linspace(close[dip_end - 1], close[dip_end - 1] + 0.007, bounce_end - dip_end)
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
