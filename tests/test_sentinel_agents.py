from __future__ import annotations

import numpy as np
import pandas as pd

from agents.confidence_gate import ConfidenceGate
from agents.market_sentinel import MarketSentinel
from agents.risk_warden import RiskWarden
from agents.signal_council import SignalCouncil
from agents.types import Side
from shared.ledger import Ledger


def _df(n: int = 200, seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    price = 1.1 + np.cumsum(rng.normal(0, 0.00025, n))
    idx = pd.date_range("2026-09-01", periods=n, freq="min", tz="UTC")
    return pd.DataFrame(
        {
            "open": np.roll(price, 1),
            "high": price + 0.0003,
            "low": price - 0.0003,
            "close": price,
            "volume": 100,
        },
        index=idx,
    )


def test_market_sentinel_returns_regime():
    cfg = {"regime": {"block_chaos": True}, "session": {"block_outside_session": False}}
    ctx = MarketSentinel(cfg).evaluate("EURUSD", _df())
    assert ctx.regime.value in {"trend", "range", "chaos", "unknown"}


def test_signal_council_runs():
    agents_cfg = {
        "voters": {
            "rsi_ema_bb": {"weight": 0.35},
            "candle_pattern": {"weight": 0.15},
            "mtf_alignment": {"weight": 0.3},
            "mean_reversion_band": {"weight": 0.2},
        }
    }
    strategy = {
        "rsi_period": 14,
        "rsi_oversold": 30,
        "rsi_overbought": 70,
        "rsi_lookback_bars": 12,
        "ema_fast": 9,
        "ema_slow": 21,
        "bollinger_filter": True,
        "bollinger_period": 20,
        "bollinger_std": 2.0,
        "candle_pattern_filter": False,
    }
    res = SignalCouncil(agents_cfg, strategy).evaluate(_df(250), binary=True)
    assert res.side in {Side.FLAT, Side.CALL, Side.PUT}
    assert len(res.votes) == 4


def test_gate_rejects_low_confidence():
    from agents.types import CouncilResult, MarketContext, Regime, Vote

    gate = ConfidenceGate(0.9)
    market = MarketContext("EURUSD", Regime.RANGE, True, 0.001, 40, 15)
    council = CouncilResult(Side.CALL, 0.4, [Vote("rsi_ema_bb", Side.CALL, 0.4)])
    risk = RiskWarden({"risk": {"min_payout_percent": 80}}, {"trading_enabled": True}, dry_run=True)
    risk.edge_block = 0
    d = gate.decide(market, council, risk)
    assert d.approved is False


def test_ledger_roundtrip(tmp_path):
    db = tmp_path / "t.db"
    led = Ledger(db)
    did = led.record_decision(
        platform="quotex",
        asset="EURUSD",
        side="CALL",
        confidence=0.9,
        gate_action="approved",
        gate_reason="ok",
        regime="range",
        votes=[{"agent": "rsi_ema_bb", "side": "CALL", "confidence": 0.8}],
    )
    assert did > 0
    led.record_trade(
        platform="quotex",
        asset="EURUSD",
        direction="CALL",
        stake=2,
        result="win",
        pnl=1.6,
        idempotency_key="k1",
        decision_id=did,
    )
    stats = led.accuracy_stats("quotex")
    assert stats["wins"] == 1
    assert stats["accuracy_percent"] == 100.0


def test_careful_mode_tightens_after_loss():
    from agents.careful_mode import CarefulMode

    cm = CarefulMode(
        {
            "enabled": True,
            "conf_boost_per_loss": 0.05,
            "stake_cut_per_loss": 0.35,
            "min_stake_mult": 0.25,
            "pause_seconds_after_loss": 0,
            "wins_to_ease": 2,
        }
    )
    cm.on_result(won=False, pnl=-2.0)
    assert cm.effective_min_confidence(0.40) == 0.45
    assert cm.stake_multiplier() == 0.65
    assert cm.pause_reason() is None
    cm.on_result(won=True, pnl=1.7)
    cm.on_result(won=True, pnl=1.7)
    assert cm.stake_multiplier() >= 0.65


def test_risk_warden_careful_and_learner_online(tmp_path):
    from agents.learner import Learner
    from agents.risk_warden import RiskWarden

    risk = RiskWarden(
        {
            "risk": {"min_payout_percent": 80, "consecutive_loss_stop": 5},
            "careful": {"enabled": True, "pause_seconds_after_loss": 0, "conf_boost_per_loss": 0.05},
            "asset_cooldown_seconds": 0,
        },
        {"trading_enabled": True},
        dry_run=True,
    )
    risk.edge_block = 0
    info = risk.on_trade_result(won=False, pnl=-2.0)
    assert info["careful"]["conf_boost"] == 0.05
    assert risk.effective_min_confidence(0.40) == 0.45
    assert risk.stake_multiplier() < 1.0

    db = tmp_path / "learn.db"
    weights = tmp_path / "weights.yaml"
    weights.write_text("version: 1\nmin_confidence: 0.40\nvoters: {}\nchangelog: []\n", encoding="utf-8")
    led = Ledger(db)
    cfg = {
        "learner": {
            "online_enabled": True,
            "online_min_samples": 1000,  # skip full recompute
            "online_every_n_trades": 99,
            "online_loss_conf_step": 0.03,
            "online_recompute_on_loss": False,
            "weights_path": "config/weights.yaml",
        }
    }
    learner = Learner(cfg, led)
    learner.weights_path = weights
    out = learner.on_settled("quotex", won=False, pnl=-2.0)
    assert out.get("updated") is True
    import yaml

    saved = yaml.safe_load(weights.read_text(encoding="utf-8"))
    assert saved["min_confidence"] >= 0.43


def test_confirm_only_voter_cannot_trigger_trade_alone():
    import pandas as pd
    from agents.signal_council import SignalCouncil
    from agents.types import Side, Vote

    cfg = {"voters": {"mtf_alignment": {"weight": 0.3, "confirm_only": True}, "mean_reversion_band": {"weight": 0.2}}}
    c = SignalCouncil(cfg, {})
    assert c.confirm_only == {"mtf_alignment"}
    c._vote_rsi_ema_bb = lambda df, b: Vote("rsi_ema_bb", Side.FLAT, 0.0, {})
    c._vote_candle = lambda df, b: Vote("candle_pattern", Side.FLAT, 0.0, {})
    c._vote_mean_reversion = lambda df, b: Vote("mean_reversion_band", Side.FLAT, 0.0, {})
    c._vote_mtf = lambda f, s, b: Vote("mtf_alignment", Side.PUT, 0.85, {})
    df = pd.DataFrame({"close": [1.0] * 60}, index=pd.date_range("2026-01-01", periods=60, freq="min"))
    assert c.evaluate(df).side == Side.FLAT  # trend alone: no trade
    c._vote_mean_reversion = lambda df, b: Vote("mean_reversion_band", Side.PUT, 0.78, {})
    assert c.evaluate(df).side == Side.PUT  # trigger + trend confirmation: trade
