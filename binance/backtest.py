"""Binance Spot backtest with fees + slippage."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.config_loader import load_binance, load_env  # noqa: E402
from shared.reporting import write_report  # noqa: E402
from shared.signals import Side, evaluate  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", required=True)
    parser.add_argument("--symbol", default="BTC/USDT")
    args = parser.parse_args()
    load_env()
    cfg = load_binance()
    path = Path(args.csv)
    if not path.is_absolute():
        path = ROOT / path
    df = pd.read_csv(path)
    df = df.rename(columns={c: c.lower() for c in df.columns})
    if "timestamp" in df.columns:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
        df = df.set_index("timestamp")

    fee = float(cfg.get("backtest", {}).get("fee_rate", 0.001))
    slip = float(cfg.get("backtest", {}).get("slippage_bps", 5)) / 10000.0
    risk_pct = float(cfg.get("position", {}).get("risk_percent_of_balance", 2.0)) / 100.0
    sl_pct = float(cfg.get("exits", {}).get("stop_loss_percent", 2.0)) / 100.0
    tp_pct = float(cfg.get("exits", {}).get("take_profit_percent", 4.0)) / 100.0

    equity = 10_000.0
    rows = []
    i = 50
    while i < len(df) - 1:
        window = df.iloc[: i + 1]
        sig = evaluate(window, cfg.get("strategy", {}), binary=False)
        if sig.side != Side.BUY:
            i += 1
            continue
        entry = float(df.iloc[i]["close"]) * (1 + slip)
        notional = equity * risk_pct
        stop = entry * (1 - sl_pct)
        take = entry * (1 + tp_pct)
        exit_price = entry
        result = "loss"
        for j in range(i + 1, min(i + 50, len(df))):
            bar = df.iloc[j]
            if float(bar["low"]) <= stop:
                exit_price = stop * (1 - slip)
                result = "loss"
                i = j
                break
            if float(bar["high"]) >= take:
                exit_price = take * (1 - slip)
                result = "win"
                i = j
                break
        else:
            i += 1
            continue
        pnl = notional * ((exit_price - entry) / entry) - notional * fee * 2
        equity += pnl
        rows.append(
            {
                "timestamp": str(df.index[i]),
                "platform": "binance",
                "asset": args.symbol,
                "direction": "BUY",
                "stake": round(notional, 4),
                "entry_price": entry,
                "result": result,
                "pnl": round(pnl, 4),
                "reason": sig.reason,
            }
        )
        i += 1

    trades = pd.DataFrame(rows)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = write_report(run_id, "binance", trades, cfg, notes=f"backtest {path.name}")
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
