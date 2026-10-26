"""Stage A offline backtest for Quotex strategy (candle replay)."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.config_loader import load_env, load_quotex  # noqa: E402
from shared.reporting import write_report  # noqa: E402
from shared.signals import Side, evaluate  # noqa: E402


def simulate(
    df: pd.DataFrame,
    cfg: dict,
    asset: str,
    *,
    payout_percent: float = 80.0,
    step: int = 1,
) -> pd.DataFrame:
    """Replay closed candles; settle binary CALL/PUT vs next N closes."""
    strategy = cfg.get("strategy", {})
    expiry = cfg.get("expiry", "1m")
    minutes = int(str(expiry).replace("m", "") or 1)
    stake_cfg = cfg.get("stake", {})
    stake = float(stake_cfg.get("fixed_amount", 2.0))
    min_payout = float(cfg.get("payout_filter", {}).get("min_payout_percent", 80))
    if payout_percent < min_payout:
        return pd.DataFrame()

    rows = []
    # Sliding lookback keeps indicator windows bounded
    lookback = 200
    step = max(1, int(step))
    last_side = None
    last_bar = None
    for i in range(50, len(df) - minutes, step):
        start = max(0, i + 1 - lookback)
        window = df.iloc[start : i + 1]
        sig = evaluate(window, strategy, binary=True)
        if sig.side == Side.FLAT:
            continue
        # Deduplicate same bar signal
        if sig.bar_time == last_bar and sig.side == last_side:
            continue
        last_bar, last_side = sig.bar_time, sig.side
        entry = float(df.iloc[i]["close"])
        exit_price = float(df.iloc[i + minutes]["close"])
        if sig.side == Side.CALL:
            won = exit_price >= entry
        else:
            won = exit_price <= entry
        pnl = stake * (payout_percent / 100.0) if won else -stake
        rows.append(
            {
                "timestamp": str(df.index[i]) if hasattr(df.index[i], "isoformat") else str(i),
                "platform": "quotex",
                "asset": asset,
                "direction": sig.side.value,
                "expiry": expiry,
                "stake": stake,
                "payout": payout_percent,
                "entry_price": entry,
                "result": "win" if won else "loss",
                "pnl": round(pnl, 4),
                "reason": sig.reason,
                "bar_time": str(sig.bar_time),
            }
        )
    return pd.DataFrame(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="Quotex Stage A backtest")
    parser.add_argument("--csv", required=True, help="OHLCV CSV with open/high/low/close")
    parser.add_argument("--asset", default="EURUSD")
    parser.add_argument("--payout", type=float, default=80.0)
    args = parser.parse_args()

    load_env()
    cfg = load_quotex()
    path = Path(args.csv)
    if not path.is_absolute():
        path = ROOT / path
    df = pd.read_csv(path)
    rename = {c: c.lower() for c in df.columns}
    df = df.rename(columns=rename)
    if "timestamp" in df.columns:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
        df = df.set_index("timestamp")
    elif "time" in df.columns:
        df["time"] = pd.to_datetime(df["time"], utc=True, errors="coerce")
        df = df.set_index("time")

    trades = simulate(df, cfg, args.asset, payout_percent=args.payout)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = write_report(run_id, "quotex", trades, cfg, notes=f"backtest csv={path.name}")
    print(f"Wrote report → {out}")
    if not trades.empty:
        wins = (trades["result"] == "win").sum()
        n = len(trades)
        print(f"Accuracy: {wins / n * 100:.2f}% on {n} trades")
    else:
        print("No trades generated (check data length / filters)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
