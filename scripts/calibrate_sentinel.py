#!/usr/bin/env python3
"""Replay-calibrate Sentinel Desk min_confidence and write Stage A report."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents.confidence_gate import ConfidenceGate  # noqa: E402
from agents.market_sentinel import MarketSentinel  # noqa: E402
from agents.risk_warden import RiskWarden  # noqa: E402
from agents.signal_council import SignalCouncil  # noqa: E402
from agents.types import Side  # noqa: E402
from shared.config_loader import load_env, load_quotex, load_shared, load_yaml  # noqa: E402
from shared.reporting import write_report  # noqa: E402


def load_df(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    df = df.rename(columns={c: c.lower() for c in df.columns})
    if "timestamp" in df.columns:
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
        df = df.set_index("timestamp")
    return df


def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    return (
        df.resample(rule)
        .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
        .dropna()
    )


def simulate(df: pd.DataFrame, agents_cfg: dict, strategy: dict, min_conf: float, payout: float = 85.0) -> pd.DataFrame:
    shared = {"trading_enabled": True, "emergency_stop": False}
    market_a = MarketSentinel(agents_cfg)
    council = SignalCouncil(agents_cfg, strategy)
    risk = RiskWarden(agents_cfg, shared, dry_run=True)
    risk.edge_block = 0
    risk.cooldown = 0
    gate = ConfidenceGate(min_conf)
    higher_full = resample(df, "5min")
    stake = float(agents_cfg.get("platforms", {}).get("quotex", {}).get("stake", 2.0))
    rows = []
    minutes = 1
    for i in range(60, len(df) - minutes):
        window = df.iloc[: i + 1]
        # align higher TF up to same timestamp
        ts = window.index[-1]
        higher = higher_full.loc[:ts] if len(higher_full) else None
        mkt = market_a.evaluate("EURUSD", window.iloc[:-1] if len(window) > 60 else window, payout_percent=payout)
        if mkt.block:
            continue
        council_res = council.evaluate(window, df_higher=higher, binary=True)
        if council_res.side == Side.FLAT:
            continue
        decision = gate.decide(mkt, council_res, risk, llm_veto=False, llm_reason="calibrate_no_llm")
        if not decision.approved:
            continue
        entry = float(df.iloc[i]["close"])
        exit_p = float(df.iloc[i + minutes]["close"])
        if council_res.side == Side.CALL:
            won = exit_p >= entry
        else:
            won = exit_p <= entry
        pnl = stake * (payout / 100.0) if won else -stake
        rows.append(
            {
                "timestamp": str(df.index[i]),
                "platform": "quotex",
                "asset": "EURUSD",
                "direction": council_res.side.value,
                "expiry": "1m",
                "stake": stake,
                "payout": payout,
                "entry_price": entry,
                "result": "win" if won else "loss",
                "pnl": round(pnl, 4),
                "reason": f"sentinel_conf={council_res.confidence:.2f}",
                "bar_time": str(council_res.bar_time),
            }
        )
        risk.note_trade("EURUSD")
        risk.record_result(pnl)
    return pd.DataFrame(rows)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", default="data/sample_eurusd_1m.csv")
    parser.add_argument("--write-weights", action="store_true")
    args = parser.parse_args()
    load_env()
    agents_cfg = load_yaml("config/agents.yaml")
    strategy = load_quotex().get("strategy", {})
    path = Path(args.csv)
    if not path.is_absolute():
        path = ROOT / path
    df = load_df(path)

    best = None
    for conf in [0.55, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90]:
        trades = simulate(df, agents_cfg, strategy, conf)
        n = len(trades)
        if n == 0:
            acc = 0.0
            wins = 0
        else:
            wins = int((trades["result"] == "win").sum())
            acc = wins / n * 100
        print(f"min_confidence={conf:.2f} trades={n} accuracy={acc:.2f}%")
        # Prefer accuracy >95 with as many trades as possible; else best accuracy
        score = (acc > 95) * 1000 + acc + min(n, 50) * 0.1
        if best is None or score > best["score"]:
            best = {"conf": conf, "trades": trades, "acc": acc, "n": n, "score": score, "wins": wins}

    assert best is not None
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = write_report(
        run_id,
        "quotex",
        best["trades"] if best["n"] else pd.DataFrame(),
        {"agents": agents_cfg, "min_confidence": best["conf"]},
        notes=f"sentinel calibrate conf={best['conf']}",
    )
    print(f"Best conf={best['conf']} acc={best['acc']:.2f}% n={best['n']} → {out}")

    if args.write_weights:
        weights_path = ROOT / "config" / "weights.yaml"
        current = yaml.safe_load(weights_path.read_text(encoding="utf-8")) if weights_path.exists() else {}
        current = current or {}
        current["min_confidence"] = best["conf"]
        current["updated_at"] = datetime.now(timezone.utc).isoformat()
        current["version"] = int(current.get("version") or 1) + 1
        current.setdefault("changelog", []).append(
            f"calibrate conf={best['conf']} acc={best['acc']:.2f}% n={best['n']}"
        )
        weights_path.write_text(yaml.safe_dump(current, sort_keys=False), encoding="utf-8")
        print("Updated", weights_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
