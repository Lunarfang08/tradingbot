"""TrendRider - daily trend-regime position holder for Binance Spot (DEMO only).

Idea ("predict whether the market goes up or down, then trade accordingly"):
  * Every few minutes read the regime score (shared/regime.py) from COMPLETED daily candles.
  * Score >= enter_score and no position  -> market BUY a fixed notional, protected by an ATR stop-limit.
  * Score <= exit_score, or the stop was hit -> exit and book the result in the ledger.
Evidence: scripts/research_trend_rider.py (7 coins, 2020-2026, 0.15%/side costs): similar return to
buy&hold with ~half the max drawdown. It reduces risk; it is NOT a money machine and stays flat in downtrends.
Positions live in logs/runtime/trend_rider_state.json (NOT in open_trades, so the 15m TradeWatcher never touches them).
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from shared.regime import _atr, regime_score

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]


def _env_bool(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


class TrendRider:
    def __init__(self, exchange, ledger, cfg: dict[str, Any], *, dry_run: bool = False, state_path: Path | None = None):
        self.ex = exchange
        self.ledger = ledger
        self.cfg = (cfg or {}).get("trend_rider", {}) or {}
        self.full_cfg = cfg or {}
        self.dry_run = dry_run
        self.state_path = state_path or (ROOT / "logs" / "runtime" / "trend_rider_state.json")
        self.assets: list[str] = list(self.cfg.get("assets") or [])
        self.notional = float(self.cfg.get("notional_usdt", 50.0))
        self.enter_score = float(self.cfg.get("enter_score", 4 / 7))
        self.exit_score = float(self.cfg.get("exit_score", 2 / 7))
        self.atr_mult = float(self.cfg.get("atr_stop_mult", 3.0))
        self.check_seconds = float(self.cfg.get("check_seconds", 600))
        self._last_check = 0.0
        self._score_cache: dict[str, tuple[float, float]] = {}
        self.state: dict[str, dict] = self._load()
        self.demo_ok = bool(self.full_cfg.get("use_demo")) or bool(self.full_cfg.get("use_testnet")) \
            or _env_bool("BINANCE_USE_DEMO") or _env_bool("BINANCE_USE_TESTNET")

    # ---------- state ----------
    def _load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text())
        except Exception:  # noqa: BLE001
            return {}

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.state, indent=2, default=str))

    # ---------- regime ----------
    def daily_frame(self, asset: str) -> pd.DataFrame | None:
        try:
            raw = self.ex.fetch_ohlcv(asset, "1d", limit=400)
        except Exception as exc:  # noqa: BLE001
            logger.warning("trend daily fetch %s failed: %s", asset, exc)
            return None
        if not raw or len(raw) < 220:
            return None
        df = pd.DataFrame(raw, columns=["ts", "open", "high", "low", "close", "volume"])
        df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
        df = df.set_index("ts")
        if df.index[-1].date() >= datetime.now(timezone.utc).date():
            df = df.iloc[:-1]                       # drop today's forming bar -> completed days only
        return df

    def score(self, asset: str, max_age: float = 300.0) -> float | None:
        """Regime score in [0,1] from completed daily bars (cached ~5 min)."""
        hit = self._score_cache.get(asset)
        if hit and time.time() - hit[0] < max_age:
            return hit[1]
        df = self.daily_frame(asset)
        if df is None:
            return None
        s = float(regime_score(df).iloc[-1])
        self._score_cache[asset] = (time.time(), s)
        return s

    # ---------- trading ----------
    def step_all(self) -> list[dict]:
        if not self.cfg.get("enabled", False) or time.time() - self._last_check < self.check_seconds:
            return []
        self._last_check = time.time()
        out = []
        for a in self.assets:
            try:
                r = self.step(a)
                if r:
                    out.append(r)
            except Exception as exc:  # noqa: BLE001
                logger.warning("trend step %s failed: %s", a, exc)
        return out

    def step(self, asset: str) -> dict | None:
        df = self.daily_frame(asset)
        if df is None:
            return None
        sc = float(regime_score(df).iloc[-1])
        self._score_cache[asset] = (time.time(), sc)
        pos = self.state.get(asset)
        logger.info("trend %s score=%.2f (%s)", asset, sc, "HOLD" if pos else "flat")
        if pos:
            return self._maybe_exit(asset, pos, sc)
        if self.cfg.get("entries_enabled", True) and sc >= self.enter_score:
            return self._enter(asset, df, sc)
        return None

    def _enter(self, asset: str, df: pd.DataFrame, sc: float) -> dict | None:
        if not self.demo_ok:
            logger.error("trend entry refused: not a demo/testnet account")
            return None
        last = float(self.ex.fetch_ticker(asset).get("last") or 0)
        if last <= 0:
            return None
        atr = float(_atr(df, 14).iloc[-1])
        stop = max(last - self.atr_mult * atr, last * 0.5)
        amount = float(self.ex.amount_to_precision(asset, self.notional / last))
        if self.dry_run:
            logger.info("trend DRY-RUN would BUY %s %.6f @~%.2f stop=%.2f score=%.2f", asset, amount, last, stop, sc)
            return {"asset": asset, "action": "dry_buy", "score": sc}
        try:
            od = self.ex.create_market_buy_order(asset, amount)
        except Exception as exc:  # noqa: BLE001
            logger.warning("trend BUY failed %s: %s", asset, exc)
            return None
        entry = float(od.get("average") or od.get("price") or last)
        sl_id = None
        try:
            lim = stop * 0.999
            sl = self.ex.create_order(asset, "STOP_LOSS_LIMIT", "sell", float(self.ex.amount_to_precision(asset, amount * 0.995)),
                                      float(self.ex.price_to_precision(asset, lim)),
                                      {"stopPrice": float(self.ex.price_to_precision(asset, stop)), "timeInForce": "GTC"})
            sl_id = sl.get("id")
        except Exception as exc:  # noqa: BLE001
            logger.warning("trend protective stop failed %s: %s (regime exit still active)", asset, exc)
        key = f"trend:{asset}:{int(time.time())}"
        self.ledger.record_trade(platform="binance", asset=asset, direction="BUY", stake=amount * entry, entry_price=entry,
                                 result="pending", reason=f"trend_rider score={sc:.2f}", idempotency_key=key,
                                 extra={"mode": "trend", "amount": amount, "stop": stop, "sl_id": sl_id})
        self.state[asset] = {"key": key, "entry": entry, "amount": amount, "stop": stop, "sl_id": sl_id,
                             "opened": datetime.now(timezone.utc).isoformat()}
        self._save()
        logger.info("trend BUY %s %.6f @ %.2f stop=%.2f score=%.2f", asset, amount, entry, stop, sc)
        return {"asset": asset, "action": "buy", "entry": entry, "score": sc}

    def _base_total(self, asset: str) -> float:
        base = asset.split("/")[0]
        bal = self.ex.fetch_balance()
        row = bal.get(base) or {}
        return float(row.get("total") or 0)

    def _close(self, asset: str, pos: dict, exit_price: float, why: str) -> dict:
        pnl = (exit_price - pos["entry"]) * pos["amount"] - 0.002 * pos["entry"] * pos["amount"]
        result = "win" if pnl > 0 else "loss"
        self.ledger.update_trade_result(pos["key"], result, float(pnl))
        self.state.pop(asset, None)
        self._save()
        logger.info("trend EXIT %s %s @ %.2f pnl=%.3f (%s)", asset, result, exit_price, pnl, why)
        return {"asset": asset, "action": "exit", "result": result, "pnl": pnl, "why": why}

    def _maybe_exit(self, asset: str, pos: dict, sc: float) -> dict | None:
        last = float(self.ex.fetch_ticker(asset).get("last") or 0)
        if self.dry_run:
            return None
        sl_id = pos.get("sl_id")
        if sl_id:  # protective stop already filled?
            try:
                od = self.ex.fetch_order(str(sl_id), asset)
                if str(od.get("status")).lower() in {"closed", "filled"}:
                    return self._close(asset, pos, float(od.get("average") or od.get("price") or pos["stop"]), "stop_hit")
            except Exception as exc:  # noqa: BLE001
                logger.debug("trend sl lookup: %s", exc)
        if sc > self.exit_score:
            return None
        if sl_id:  # release the coins locked in the stop order
            try:
                self.ex.cancel_order(str(sl_id), asset)
                time.sleep(0.4)
            except Exception as exc:  # noqa: BLE001
                logger.debug("trend cancel sl: %s", exc)
        free = float((self.ex.fetch_balance().get(asset.split("/")[0]) or {}).get("free") or 0)
        amt = float(self.ex.amount_to_precision(asset, min(free, pos["amount"])))
        if amt <= 0:
            return self._close(asset, pos, last or pos["entry"], "no_balance")
        try:
            od = self.ex.create_market_sell_order(asset, amt)
        except Exception as exc:  # noqa: BLE001
            logger.warning("trend SELL failed %s: %s (will retry)", asset, exc)
            return None                              # never book a result for a position still open
        px = float(od.get("average") or last or pos["entry"])
        return self._close(asset, pos, px, f"regime_off score={sc:.2f}")
