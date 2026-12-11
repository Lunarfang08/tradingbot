from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from agents.trend_rider import TrendRider
from shared.ledger import Ledger
from shared.regime import regime_score


def _ohlcv(kind: str, n: int = 400):
    end = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)   # today's forming bar is last
    t0 = end - timedelta(days=n - 1)
    rng = np.random.default_rng(1)
    drift = {"up": 0.004, "down": -0.004, "flat": 0.0}[kind]
    px = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.01, n)))
    rows = []
    for i in range(n):
        c = px[i]; o = px[i - 1] if i else c
        rows.append([int((t0 + timedelta(days=i)).timestamp() * 1000), o, max(o, c) * 1.003, min(o, c) * 0.997, c, 1000.0])
    return rows


class FakeEx:
    def __init__(self, kind):
        self.kind, self.base, self.orders = kind, 0.0, []
    def fetch_ohlcv(self, *_a, **_k): return _ohlcv(self.kind)
    def fetch_ticker(self, _s): return {"last": 100.0}
    def amount_to_precision(self, _s, a): return f"{a:.5f}"
    def price_to_precision(self, _s, p): return f"{p:.2f}"
    def create_market_buy_order(self, _s, a): self.base += float(a); self.orders.append(("buy", float(a))); return {"average": 100.0}
    def create_order(self, *a, **k): self.orders.append(("stop",)); return {"id": "sl1"}
    def fetch_order(self, *_a): return {"status": "open"}
    def cancel_order(self, *_a): self.orders.append(("cancel",))
    def fetch_balance(self): return {"BTC": {"free": self.base, "total": self.base}}
    def create_market_sell_order(self, _s, a): self.base -= float(a); self.orders.append(("sell", float(a))); return {"average": 110.0}


def _rider(tmp_path, kind, **kw):
    cfg = {"use_demo": True, "trend_rider": {"enabled": True, "assets": ["BTC/USDT"], "notional_usdt": 50, "check_seconds": 0}}
    return TrendRider(FakeEx(kind), Ledger(tmp_path / "l.db"), cfg, state_path=tmp_path / "s.json", **kw)


def test_regime_scores_trend_direction():
    import pandas as pd
    def df(kind):
        r = _ohlcv(kind); d = pd.DataFrame(r, columns=["ts", "open", "high", "low", "close", "v"]); return d.iloc[:-1]
    assert float(regime_score(df("up")).iloc[-1]) >= 0.57
    assert float(regime_score(df("down")).iloc[-1]) <= 0.29


def test_enters_in_uptrend_and_records_pending_trade(tmp_path):
    r = _rider(tmp_path, "up")
    out = r.step("BTC/USDT")
    assert out and out["action"] == "buy"
    assert ("buy", 0.5) in r.ex.orders and ("stop",) in r.ex.orders
    assert "BTC/USDT" in r.state and r.ledger.trades_df_rows("binance")[0]["result"] == "pending"


def test_stays_flat_in_downtrend(tmp_path):
    r = _rider(tmp_path, "down")
    assert r.step("BTC/USDT") is None and r.ex.orders == [] and r.state == {}


def test_exit_sells_and_books_win(tmp_path):
    r = _rider(tmp_path, "up")
    r.step("BTC/USDT")
    r.ex.kind = "down"                                  # regime flips bearish
    out = r.step("BTC/USDT")
    assert out and out["action"] == "exit" and out["result"] == "win"
    assert r.state == {} and r.ledger.trades_df_rows("binance")[0]["result"] == "win"


def test_dry_run_places_no_orders(tmp_path):
    r = _rider(tmp_path, "up", dry_run=True)
    out = r.step("BTC/USDT")
    assert out["action"] == "dry_buy" and r.ex.orders == []


def test_refuses_without_demo_flag(tmp_path, monkeypatch):
    monkeypatch.delenv("BINANCE_USE_DEMO", raising=False); monkeypatch.delenv("BINANCE_USE_TESTNET", raising=False)
    cfg = {"trend_rider": {"enabled": True, "assets": ["BTC/USDT"], "check_seconds": 0}}
    r = TrendRider(FakeEx("up"), Ledger(tmp_path / "l.db"), cfg, state_path=tmp_path / "s.json")
    assert r.step("BTC/USDT") is None and r.ex.orders == []


def test_disabled_independent_entries_preserve_exit_management(tmp_path):
    r = _rider(tmp_path, "up")
    r.cfg["entries_enabled"] = False
    assert r.step("BTC/USDT") is None and not r.ex.orders
    r.cfg["entries_enabled"] = True
    r.step("BTC/USDT")
    r.cfg["entries_enabled"] = False
    r.ex.kind = "down"
    assert r.step("BTC/USDT")["action"] == "exit"
