"""Build accuracy-protocol reports (summary.json / summary.md / trades.csv)."""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class ReportMetrics:
    platform: str
    accuracy_percent: float
    wins: int
    losses: int
    evaluated_trades: int
    invalids: int
    net_pnl: float
    max_drawdown: float
    profit_factor: float
    avg_win: float
    avg_loss: float
    date_range: str
    assets: list[str]
    notes: str = ""


def _max_drawdown(pnls: list[float]) -> float:
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in pnls:
        equity += p
        peak = max(peak, equity)
        dd = peak - equity
        max_dd = max(max_dd, dd)
    return max_dd


def compute_metrics(
    trades: pd.DataFrame,
    *,
    platform: str,
    assets: list[str] | None = None,
    notes: str = "",
) -> ReportMetrics:
    if trades.empty:
        return ReportMetrics(
            platform=platform,
            accuracy_percent=0.0,
            wins=0,
            losses=0,
            evaluated_trades=0,
            invalids=0,
            net_pnl=0.0,
            max_drawdown=0.0,
            profit_factor=0.0,
            avg_win=0.0,
            avg_loss=0.0,
            date_range="",
            assets=assets or [],
            notes=notes or "no trades",
        )

    df = trades.copy()
    evaluated = df[df["result"].isin(["win", "loss"])]
    wins = int((evaluated["result"] == "win").sum())
    losses = int((evaluated["result"] == "loss").sum())
    n = wins + losses
    accuracy = (wins / n * 100.0) if n else 0.0
    pnls = evaluated["pnl"].astype(float).tolist()
    net = float(sum(pnls))
    win_pnls = [p for p in pnls if p > 0]
    loss_pnls = [p for p in pnls if p < 0]
    gross_win = sum(win_pnls)
    gross_loss = abs(sum(loss_pnls))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0)
    date_range = ""
    if "timestamp" in evaluated.columns and len(evaluated):
        date_range = f"{evaluated['timestamp'].iloc[0]} → {evaluated['timestamp'].iloc[-1]}"
    return ReportMetrics(
        platform=platform,
        accuracy_percent=round(accuracy, 4),
        wins=wins,
        losses=losses,
        evaluated_trades=n,
        invalids=int((df["result"] == "invalid").sum()) if "result" in df.columns else 0,
        net_pnl=round(net, 4),
        max_drawdown=round(_max_drawdown(pnls), 4),
        profit_factor=round(pf, 4) if pf != float("inf") else 999.0,
        avg_win=round(sum(win_pnls) / len(win_pnls), 4) if win_pnls else 0.0,
        avg_loss=round(sum(loss_pnls) / len(loss_pnls), 4) if loss_pnls else 0.0,
        date_range=date_range,
        assets=assets or sorted(df["asset"].dropna().unique().tolist()) if "asset" in df.columns else [],
        notes=notes,
    )


def write_report(
    run_id: str,
    platform: str,
    trades: pd.DataFrame,
    config_snapshot: dict[str, Any],
    *,
    invalids: pd.DataFrame | None = None,
    notes: str = "",
) -> Path:
    out = ROOT / "reports" / platform / run_id
    out.mkdir(parents=True, exist_ok=True)
    trades_path = out / "trades.csv"
    trades.to_csv(trades_path, index=False)
    if invalids is not None:
        invalids.to_csv(out / "invalids.csv", index=False)
    else:
        (out / "invalids.csv").write_text("event\n", encoding="utf-8")

    metrics = compute_metrics(trades, platform=platform, notes=notes)
    with (out / "summary.json").open("w", encoding="utf-8") as f:
        json.dump(asdict(metrics), f, indent=2)
    with (out / "config_snapshot.yaml").open("w", encoding="utf-8") as f:
        yaml.safe_dump(config_snapshot, f, sort_keys=False)

    md = f"""# {platform} test report — {run_id}

Generated: {datetime.now(timezone.utc).isoformat()}

## Accuracy formula

Accuracy = winning settled trades / total evaluated settled trades × 100

## Dataset

- Date range: {metrics.date_range}
- Assets: {', '.join(metrics.assets) or 'n/a'}
- Notes: {metrics.notes or 'n/a'}

## Metrics

| Metric | Value |
|--------|-------|
| Accuracy % | {metrics.accuracy_percent} |
| Evaluated trades | {metrics.evaluated_trades} |
| Wins / Losses | {metrics.wins} / {metrics.losses} |
| Invalids | {metrics.invalids} |
| Net P/L | {metrics.net_pnl} |
| Max drawdown | {metrics.max_drawdown} |
| Profit factor | {metrics.profit_factor} |
| Avg win | {metrics.avg_win} |
| Avg loss | {metrics.avg_loss} |

## Disclaimer

Results do **not** guarantee future live performance. Acceptance uses the written accuracy protocol on demo/test data only.
"""
    (out / "summary.md").write_text(md, encoding="utf-8")
    return out


def copy_config_snapshot(src: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest_dir / src.name)
