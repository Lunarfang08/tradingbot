from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pandas as pd

from agents.trend_breakout import evaluate_trend_breakout
from scripts.exness_status_bridge import import_deals, import_status, reconcile_open_trades
from shared import desk_controls
from shared.ledger import Ledger
from shared.risk import RiskManager


def _make_trend_df(direction: str = "up", n: int = 240) -> pd.DataFrame:
    idx = pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC")
    wave = np.sin(np.linspace(0, 56, n)) * 2.2
    if direction == "up":
        base = np.linspace(100.0, 120.0, n) + wave
        # Clear close above prior 20-bar high (which is base + 0.35)
        base[-2] = float(np.max(base[-22:-2])) + 0.65
        base[-1] = base[-2] + 0.05
    elif direction == "down":
        # Milder slope so RSI stays comfortably above oversold guard (22) on breakout
        base = np.linspace(112.0, 100.0, n) + wave
        # Gentle bounce before final breakout close below prior 20-bar low
        base[-6:-2] = base[-6:-2] + 1.8
        base[-2] = float(np.min(base[-22:-2])) - 0.55
        base[-1] = base[-2] - 0.05
    else:
        base = 100.0 + np.sin(np.linspace(0, 20, n)) * 0.1
    return pd.DataFrame(
        {
            "open": base - 0.1,
            "high": base + 0.35,
            "low": base - 0.35,
            "close": base,
            "volume": np.linspace(100.0, 200.0, n),
        },
        index=idx,
    )


def test_trend_breakout_signals_and_regimes():
    up = evaluate_trend_breakout(_make_trend_df("up"), allow_short=False)
    assert up.side == "BUY"
    assert up.regime == "trending_up"
    assert 0.55 <= up.confidence <= 0.95

    dn_spot = evaluate_trend_breakout(_make_trend_df("down"), allow_short=False)
    assert dn_spot.side == "FLAT"
    assert dn_spot.regime == "trending_down"

    dn_cfd = evaluate_trend_breakout(_make_trend_df("down"), allow_short=True)
    assert dn_cfd.side == "SELL"
    assert dn_cfd.regime == "trending_down"
    assert 0.55 <= dn_cfd.confidence <= 0.95

    flat = evaluate_trend_breakout(_make_trend_df("flat"), allow_short=True)
    assert flat.side == "FLAT"


def test_risk_zero_limits_never_lock_out_after_losses():
    rm = RiskManager(
        {
            "daily_loss_limit_usd": 0.0,
            "daily_loss_limit_percent": 0.0,
            "daily_trade_limit": 0,
            "consecutive_loss_stop": 0,
        },
        {"trading_enabled": True, "emergency_stop": False},
    )
    rm.reset_day_if_needed(equity=100.0)
    for _ in range(10):
        rm.record_result(-50.0)
        decision = rm.allow_trade(equity=100.0)
        assert decision.allowed, f"unexpected lockout: {decision.reason}"


def test_exness_bridge_reconciles_rejected_flat_and_deals(tmp_path: Path):
    ledger = Ledger(tmp_path / "ledger.db")
    files_dir = tmp_path / "mt5"
    files_dir.mkdir()

    # 1. Rejected ack clears open_trade immediately
    ledger.open_trade(
        idempotency_key="exness:BTCUSDm:cmd1",
        platform="exness",
        asset="BTCUSDm",
        direction="BUY",
        opened_at=datetime.now(timezone.utc).isoformat(),
        expiry_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        stake=0.1,
    )
    ledger.record_trade(
        platform="exness",
        asset="BTCUSDm",
        direction="BUY",
        stake=0.1,
        result="pending",
        pnl=0.0,
        idempotency_key="exness:BTCUSDm:cmd1",
    )
    (files_dir / "raflay_agent_ack.ini").write_text(
        "id=exness:BTCUSDm:cmd1\nresult=rejected\nsymbol=BTCUSDm\n", encoding="utf-8"
    )
    assert reconcile_open_trades([files_dir], ledger, None) == 1
    assert ledger.list_open_trades("exness") == []

    # 2. Deal import closes matching open_trade
    ledger.open_trade(
        idempotency_key="exness:EURUSDm:cmd2",
        platform="exness",
        asset="EURUSDm",
        direction="SELL",
        opened_at=datetime.now(timezone.utc).isoformat(),
        expiry_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        stake=0.1,
    )
    ledger.record_trade(
        platform="exness",
        asset="EURUSDm",
        direction="SELL",
        stake=0.1,
        result="pending",
        pnl=0.0,
        idempotency_key="exness:EURUSDm:cmd2",
    )
    (files_dir / "raflay_exness_deals.csv").write_text(
        "deal_id,symbol,direction,volume,pnl,result,ts\n"
        "9991,EURUSDm,SELL,0.10,12.50,win,2026.12.24 10:00:00\n",
        encoding="utf-8",
    )
    assert import_deals([files_dir], ledger) == 1
    assert ledger.list_open_trades("exness") == []

    # 3. EA reporting total_open_count == 0 clears old ghost open_trade
    old = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    ledger.open_trade(
        idempotency_key="exness:USDJPYm:cmd3",
        platform="exness",
        asset="USDJPYm",
        direction="BUY",
        opened_at=old,
        expiry_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        stake=0.1,
    )
    ledger.record_trade(
        platform="exness",
        asset="USDJPYm",
        direction="BUY",
        stake=0.1,
        result="pending",
        pnl=0.0,
        idempotency_key="exness:USDJPYm:cmd3",
    )
    (files_dir / "raflay_exness_status.json").write_text(
        json.dumps({"state": "running", "symbol": "BTCUSDm", "open_count": 0, "total_open_count": 0}),
        encoding="utf-8",
    )
    status = import_status([files_dir])
    assert isinstance(status, dict)
    assert reconcile_open_trades([files_dir], ledger, status) == 1
    assert ledger.list_open_trades("exness") == []


def test_per_bot_duration_timer_and_best_defaults(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(desk_controls, "RUNTIME", tmp_path)
    monkeypatch.setattr(desk_controls, "PROCESSES_PATH", tmp_path / "processes.json")
    monkeypatch.setattr(desk_controls, "OPERATOR_PATH", tmp_path / "operator_controls.json")
    monkeypatch.setattr(desk_controls, "EXNESS_DROP_DIR", tmp_path / "exness")
    monkeypatch.setattr(desk_controls, "_pid_alive", lambda pid: False)

    # Best defaults apply fee-aware thresholds and trend_breakout
    res = desk_controls.apply_best_defaults()
    assert res["ok"] is True
    assert res["threshold"]["min_confidence"] == 0.60
    assert res["move_threshold_bps"]["binance"] == 28.0
    assert res["strategy_mode"]["binance"] == "trend_breakout"
    assert res["strategy_mode"]["exness"] == "trend_breakout"

    # Individual per-bot durations stay independent
    assert desk_controls.set_service_duration("binance", 240)["duration_minutes"] == 240
    assert desk_controls.set_service_duration("exness", 60)["duration_minutes"] == 60
    assert desk_controls.set_service_duration("quotex", 300)["duration_minutes"] == 300
    assert desk_controls.service_status("binance")["duration_minutes"] == 240
    assert desk_controls.service_status("exness")["duration_minutes"] == 60

    # Expired timer triggers stop_service for ONLY the expired bot
    past = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
    future = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    desk_controls._write_registry(
        {
            "services": {
                "binance": {"pid": 111, "stop_at": past, "duration_minutes": 60},
                "exness": {"pid": 222, "stop_at": future, "duration_minutes": 120},
            }
        }
    )
    stop_mock = MagicMock(return_value={"ok": True, "stopped": True, "running": False})
    monkeypatch.setattr(desk_controls, "stop_service", stop_mock)
    stopped = desk_controls.enforce_service_timers()
    assert stopped == ["binance"]
    stop_mock.assert_called_once_with("binance")
