"""Sentinel Desk orchestrator — run multi-agent loop for Quotex demo or Binance testnet."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.confidence_gate import ConfidenceGate  # noqa: E402
from agents.executor_agent import ExecutorAgent  # noqa: E402
from agents.learner import Learner  # noqa: E402
from agents.llm_oracle import LLMOracle  # noqa: E402
from agents.market_sentinel import MarketSentinel  # noqa: E402
from agents.risk_warden import RiskWarden  # noqa: E402
from agents.signal_council import SignalCouncil  # noqa: E402
from agents.trade_watcher import TradeWatcher  # noqa: E402
from agents.types import Side  # noqa: E402
from shared.config_loader import load_binance, load_env, load_quotex, load_shared, load_yaml  # noqa: E402
from shared.event_log import emit  # noqa: E402
from shared.ledger import Ledger  # noqa: E402
from shared.logging_utils import setup_logging  # noqa: E402
from shared.runtime_status import write_status  # noqa: E402
from shared.safety import assert_demo_only  # noqa: E402
from shared.telegram_notify import TelegramNotifier  # noqa: E402

logger = logging.getLogger("agents.orchestrator")


def _load_weights() -> dict[str, Any]:
    path = ROOT / "config" / "weights.yaml"
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _notify() -> TelegramNotifier:
    shared = load_shared()
    tg = shared.get("telegram", {})
    return TelegramNotifier(
        os.getenv("TELEGRAM_BOT_TOKEN"),
        os.getenv("TELEGRAM_CHAT_ID"),
        enabled=bool(tg.get("enabled", True)),
    )


def _resample_ohlcv(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    if df is None or df.empty:
        return df
    ohlc = df.resample(rule).agg(
        {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    ).dropna()
    return ohlc


class Desk:
    def __init__(self, platform: str, *, dry_run: bool = True, replay_csv: str | None = None):
        self.platform = platform
        self.dry_run = dry_run
        self.replay_csv = replay_csv
        self.shared = load_shared()
        self.agents_cfg = load_yaml("config/agents.yaml")
        self.weights = _load_weights()
        self.ledger = Ledger()
        self.notify = _notify()

        min_conf = float(self.weights.get("min_confidence") or self.agents_cfg.get("min_confidence", 0.80))
        voter_weights = self.weights.get("voters")

        if platform == "quotex":
            self.platform_cfg = load_quotex()
            assert_demo_only(self.shared, self.platform_cfg, "quotex")
            strategy = self.platform_cfg.get("strategy", {})
            self.assets = self.agents_cfg.get("platforms", {}).get("quotex", {}).get("assets") or self.platform_cfg.get(
                "assets", ["EURUSD"]
            )
            desk_plat = self.agents_cfg.get("platforms", {}).get("quotex", {}) or {}
            if desk_plat.get("min_confidence") is not None:
                min_conf = max(min_conf, float(desk_plat["min_confidence"]))
        else:
            self.platform_cfg = load_binance()
            assert_demo_only(self.shared, self.platform_cfg, "binance")
            strategy = self.platform_cfg.get("strategy", {})
            self.assets = self.agents_cfg.get("platforms", {}).get("binance", {}).get("pairs") or self.platform_cfg.get(
                "pairs", ["BTC/USDT"]
            )
            desk_plat = {
                **(self.agents_cfg.get("platforms", {}).get("binance", {}) or {}),
                "exits": self.platform_cfg.get("exits", {}),
                "hold_minutes": int(self.agents_cfg.get("platforms", {}).get("binance", {}).get("hold_minutes", 45)),
            }
            # Align Spot floor between agents.yaml platform block and weights.yaml
            if desk_plat.get("min_confidence") is not None:
                min_conf = max(
                    float(self.agents_cfg.get("min_confidence") or 0),
                    float(desk_plat["min_confidence"]),
                )

        self.market = MarketSentinel(self.agents_cfg)
        self.council = SignalCouncil(self.agents_cfg, strategy, weights=voter_weights)
        self.risk = RiskWarden(self.agents_cfg, self.shared, dry_run=dry_run)
        if replay_csv:
            # Replay is not wall-clock synced — don't block on candle edges
            self.risk.edge_block = 0
            self.risk.base_cooldown = 0
            self.risk.cooldown = 0
            # Walking replay needs many ticks to fill Stage B (100+) — don't stall at 30
            replay_limit = int(
                self.agents_cfg.get("risk", {}).get("replay_daily_trade_limit")
                or self.agents_cfg.get("risk", {}).get("daily_trade_limit", 500)
            )
            self.risk.rm.risk_cfg["daily_trade_limit"] = replay_limit
            # Shorter careful pause so walking replay still shows recovery
            self.risk.careful.pause_seconds_after_loss = float(
                self.agents_cfg.get("careful", {}).get("replay_pause_seconds_after_loss", 0)
            )
            logger.info("Replay risk: daily_trade_limit=%s (demo collection)", replay_limit)
        self.oracle = LLMOracle(self.agents_cfg.get("llm", {}))
        # Disable LLM on replay unless key present (abstain is fine either way)
        self.base_min_confidence = min_conf
        self.gate = ConfidenceGate(min_conf)
        self.learner = Learner(self.agents_cfg, self.ledger)
        self.quotex_session = None
        self.quotex_feed = None
        self.quotex_market = None
        self._quotex_reconnect_attempts = 0
        self.binance_exchange = None
        self.binance_feed = None
        self._store = None
        self._seen: set[str] = set()
        self._replay_full: dict[str, pd.DataFrame] = {}
        self._replay_cursor: int = 80
        self._replay_step: int = int(self.agents_cfg.get("replay_step_bars", 1))

        qx_exec = None
        if platform == "quotex" and not replay_csv:
            # Optional browser — only if not dry skip; for dry+replay we skip browser
            pass

        self.executor = ExecutorAgent(
            platform,
            dry_run=dry_run,
            quotex_executor=qx_exec,
            binance_exchange=None,
            platform_cfg=desk_plat,
        )
        self.watcher = TradeWatcher(self.ledger, platform, on_settled=self._on_settled)

    def _ensure_binance(self) -> None:
        if self.platform != "binance" or self.binance_exchange is not None:
            return
        from binance.exchange import make_exchange
        from binance.feed import BinanceFeed

        self.binance_exchange = make_exchange(self.platform_cfg)
        self.binance_feed = BinanceFeed(self.binance_exchange)
        self.executor.binance_exchange = self.binance_exchange
        self.watcher.binance_exchange = self.binance_exchange

    def _reconcile_binance_opens(self) -> None:
        """Drop ledger opens that have no base balance left on the demo exchange."""
        if self.binance_exchange is None:
            return
        try:
            bal = self.binance_exchange.fetch_balance()
        except Exception as exc:  # noqa: BLE001
            logger.warning("binance reconcile balance failed: %s", exc)
            return
        for row in self.ledger.list_open_trades(self.platform, exclude_dry_run=True):
            asset = str(row.get("asset") or "")
            base = asset.split("/")[0] if "/" in asset else asset
            free = float((bal.get(base) or {}).get("free") or 0)
            if free <= 0:
                key = row["idempotency_key"]
                logger.info("Reconcile: closing orphan open %s (no %s balance)", key, base)
                self.ledger.update_trade_result(key, "invalid", 0.0)

    def _ensure_quotex_browser(self) -> None:
        if self.platform != "quotex" or self.replay_csv or self.quotex_session is not None:
            return
        if self.dry_run and os.getenv("QUOTEX_FORCE_BROWSER", "").lower() not in {"1", "true"}:
            # Replay/CSV path preferred for dry demo without browser
            return
        from quotex.browser_session import QuotexSession, credentials_from_env
        from quotex.executor import QuotexExecutor
        from quotex.feed import QuotexFeed
        from quotex.market_data import CandleStore

        from quotex.market_data import QuotexMarketData

        email, password = credentials_from_env()
        self._store = CandleStore()
        self.quotex_session = QuotexSession(self.platform_cfg, email, password)
        page = self.quotex_session.start()
        self.quotex_market = QuotexMarketData(page, self.platform_cfg, store=self._store)
        self.quotex_feed = QuotexFeed(page, store=self._store)
        # CDP attach often happens after sockets are already open — bind CDP + soft-refresh.
        self.quotex_feed.attach(soft_refresh=True)
        # Open EUR/USD + GBP/USD (etc.) as chart tabs so the desk can switch without manual UI
        try:
            tabs = self.quotex_market.ensure_asset_tabs(list(self.assets))
            logger.info("Quotex asset tabs at start: %s", tabs)
        except Exception as exc:  # noqa: BLE001
            logger.warning("ensure_asset_tabs failed: %s", exc)
        self.executor.quotex_executor = QuotexExecutor(
            page, self.platform_cfg, market_data=self.quotex_market, feed=self.quotex_feed
        )
        self.watcher.quotex_feed = self.quotex_feed
        self._quotex_reconnect_attempts = 0
        self._qx_select_fail_bucket: dict[str, int] = {}

    def _load_replay(self) -> dict[str, pd.DataFrame]:
        from quotex.market_data import CandleStore

        store = CandleStore()
        path = self.replay_csv
        asset = self.assets[0]
        # For binance pairs use first symbol sanitized
        name = asset.replace("/", "") if self.platform == "binance" else asset
        store.load_csv(name if self.platform == "quotex" else asset.replace("/", ""), path)
        # Also store under original asset key
        key = name if self.platform == "quotex" else asset.replace("/", "")
        df = store.get(key, min_bars=10)
        if df is None:
            # try asset as-is
            store.load_csv(asset, path)
            df = store.get(asset, min_bars=10)
            key = asset
        out = {}
        if df is not None:
            out[asset] = df
            out[name] = df
            out[key] = df
            # Keep full history for walking cursor (live-feel replay)
            self._replay_full[asset] = df.copy()
            self._replay_full[key] = df.copy()
            self._replay_cursor = max(80, min(120, len(df) // 5))
            # Only loop assets that actually have replay candles
            self.assets = [a for a in self.assets if a in self._replay_full or a.replace("/", "") in self._replay_full]
            if not self.assets:
                self.assets = [asset]
        self._store = store
        self._sync_replay_window()
        return out

    def _sync_replay_window(self) -> None:
        """Push only bars[:cursor] into CandleStore so each loop sees 'new' data."""
        if self._store is None:
            return
        for key, full in self._replay_full.items():
            end = min(self._replay_cursor, len(full))
            if end < 60:
                continue
            self._store.update(key, full.iloc[:end])

    def _advance_replay(self) -> None:
        if not self._replay_full:
            return
        max_len = max(len(df) for df in self._replay_full.values())
        self._replay_cursor = min(max_len, self._replay_cursor + self._replay_step)
        if self._replay_cursor >= max_len:
            # Loop the demo tape so the dashboard keeps updating
            self._replay_cursor = 80
            self._seen.clear()
            emit("replay", "replay_loop_restart", platform=self.platform, cursor=self._replay_cursor)
        self._sync_replay_window()

    def _on_settled(self, pnl: float, result: str = "") -> None:
        """Risk bookkeeping + careful mode + online learner after every settled trade."""
        result_s = (result or ("win" if pnl > 0 else "loss" if pnl < 0 else "invalid")).lower()
        if result_s not in {"win", "loss"}:
            return
        won = result_s == "win"
        risk_info = self.risk.on_trade_result(won=won, pnl=pnl)
        learn_info = self.learner.on_settled(self.platform, won=won, pnl=pnl)
        if learn_info.get("updated"):
            self._reload_learned_weights()
        # Keep gate threshold = learned base + careful boost after mistakes
        self.gate.min_confidence = self.risk.effective_min_confidence(self.base_min_confidence)
        emit(
            "learn",
            f"settled {result_s} pnl={pnl:.2f} careful={risk_info.get('careful')} learn={learn_info.get('notes') or learn_info.get('reason')}",
            platform=self.platform,
            result=result_s,
            pnl=pnl,
            careful=risk_info.get("careful"),
            learner_updated=bool(learn_info.get("updated")),
            min_confidence=self.gate.min_confidence,
        )
        logger.info(
            "Post-trade learn: %s pnl=%.2f stake_mult=%.2f min_conf=%.2f (+careful) updated=%s",
            result_s,
            pnl,
            self.risk.stake_multiplier(),
            self.gate.min_confidence,
            learn_info.get("updated"),
        )

    def _reload_learned_weights(self) -> None:
        self.weights = _load_weights()
        if self.weights.get("min_confidence") is not None:
            self.base_min_confidence = float(self.weights["min_confidence"])
        voters = self.weights.get("voters")
        if isinstance(voters, dict) and voters:
            total = sum(float(v) for v in voters.values()) or 1.0
            self.council.weights = {k: float(v) / total for k, v in voters.items()}
        self.gate.min_confidence = self.risk.effective_min_confidence(self.base_min_confidence)
        logger.info(
            "Reloaded weights v%s min_conf_base=%.2f voters=%s",
            self.weights.get("version"),
            self.base_min_confidence,
            self.council.weights,
        )

    def _candles(self, asset: str) -> tuple[pd.DataFrame | None, pd.DataFrame | None]:
        if self.replay_csv and self._store is not None:
            key = asset if self.platform == "quotex" else asset.replace("/", "")
            df = self._store.get(key, min_bars=60)
            if df is None:
                df = self._store.get(asset, min_bars=60)
            if df is None:
                return None, None
            higher = _resample_ohlcv(df, "5min")
            return df, higher

        if self.platform == "binance":
            self._ensure_binance()
            assert self.binance_feed is not None
            df = self.binance_feed.get_ohlcv(asset, self.platform_cfg.get("timeframe", "15m"), limit=200)
            higher = self.binance_feed.get_ohlcv(asset, "1h", limit=200)
            return df, higher

        # Quotex live store
        if self._store is not None:
            need = int(self.platform_cfg.get("loop", {}).get("min_candles", 60))
            df = self._store.get(asset, min_bars=need)
            if df is not None:
                return df, _resample_ohlcv(df, "5min")
            # Surface partial progress for DOM/WS warmup
            partial = self._store.get(asset, min_bars=1)
            if partial is not None:
                return partial, None
        return None, None

    def step_asset(self, asset: str) -> dict[str, Any]:
        need = int(self.platform_cfg.get("loop", {}).get("min_candles", 60))
        df, higher = self._candles(asset)
        if df is None or len(df) < need:
            have = 0 if df is None else len(df)
            return {"asset": asset, "status": f"waiting_candles ({have}/{need})", "bars": have}

        payout = None
        if self.platform == "quotex":
            if self.quotex_market is not None:
                try:
                    # Read payout only if already on this chart — do not switch tabs here
                    active = self.quotex_market.detect_active_asset()
                    want = str(asset).replace("/", "").upper()
                    if active == want or active is None:
                        payout = self.quotex_market.read_payout_percent()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("live payout read: %s", exc)
            elif self.quotex_feed is None:
                # Replay/dry without browser — assume filter pass
                payout = 85.0

        market = self.market.evaluate(asset, df.iloc[:-1], payout_percent=payout)
        binary = self.platform == "quotex"
        council = self.council.evaluate(df, df_higher=higher, binary=binary)
        self.risk.set_open_count(
            len(self.ledger.list_open_trades(self.platform, exclude_dry_run=True))
        )
        # Demand higher confidence after recent losses
        self.gate.min_confidence = self.risk.effective_min_confidence(self.base_min_confidence)

        # Skip Groq when risk already blocks — avoids burning free-tier quota while stuck
        from agents.llm_oracle import OracleResult

        ask_llm_floor = float(self.agents_cfg.get("llm", {}).get("min_confidence_to_ask", 0.45))
        risk_precheck = self.risk.allow(asset, council.side, payout_percent=payout)
        if council.side == Side.FLAT or council.confidence < ask_llm_floor:
            oracle = OracleResult(False, "skipped_low_setup", 0.0, abstained=True)
        elif not risk_precheck.allowed:
            oracle = OracleResult(False, f"skipped_risk:{risk_precheck.reason}", 0.0, abstained=True)
        else:
            oracle = self.oracle.review(market, council)

        decision = self.gate.decide(
            market,
            council,
            self.risk,
            llm_veto=oracle.veto and not oracle.abstained,
            llm_reason=oracle.reason,
        )

        bar_key = f"{asset}:{council.bar_time}:{council.side.value}"
        votes_payload = [
            {"agent": v.agent, "side": v.side.value, "confidence": v.confidence, "detail": v.detail}
            for v in council.votes
        ]
        decision_id = self.ledger.record_decision(
            platform=self.platform,
            asset=asset,
            bar_time=council.bar_time,
            side=decision.side.value,
            confidence=decision.confidence,
            gate_action="approved" if decision.approved else "rejected",
            gate_reason=decision.reason,
            regime=market.regime.value,
            llm_veto=decision.llm_veto,
            llm_reason=decision.llm_reason,
            votes=votes_payload,
            context=decision.context,
        )

        write_status(
            self.platform,
            state="running",
            desk="sentinel",
            dry_run=self.dry_run,
            last_signal={
                "asset": asset,
                "side": council.side.value,
                "confidence": council.confidence,
                "gate": decision.reason,
                "regime": market.regime.value,
                "llm_veto": decision.llm_veto,
                "min_confidence": self.gate.min_confidence,
                "stake_mult": self.risk.stake_multiplier(),
                "careful": self.risk.careful.snapshot(),
            },
            last_votes=votes_payload,
            decision_id=decision_id,
        )

        result = {
            "asset": asset,
            "side": council.side.value,
            "confidence": council.confidence,
            "approved": decision.approved,
            "reason": decision.reason,
            "regime": market.regime.value,
            "llm_veto": decision.llm_veto,
            "decision_id": decision_id,
        }

        if not decision.approved or decision.side == Side.FLAT:
            return result
        # Hard payout gate at place time (Quotex UI can show ~74%)
        enforce_payout = bool(self.agents_cfg.get("risk", {}).get("enforce_min_payout", True))
        min_payout = float(self.agents_cfg.get("risk", {}).get("min_payout_percent", 80))
        if (
            self.platform == "quotex"
            and enforce_payout
            and not self.dry_run
            and market.payout_percent is not None
            and float(market.payout_percent) < min_payout
        ):
            result["status"] = "payout_below_min"
            result["reason"] = "payout_below_min"
            result["approved"] = False
            emit(
                "reject",
                f"{asset} payout={market.payout_percent}% < {min_payout}%",
                platform=self.platform,
                asset=asset,
                payout=market.payout_percent,
            )
            return result
        # Binance Spot v1 is long-only — never send SELL entries to the exchange
        if self.platform == "binance" and decision.side in {Side.SELL, Side.PUT}:
            result["status"] = "spot_long_only_skip"
            result["reason"] = "spot_long_only_skip"
            return result
        # Do not stack another BUY while this asset already has a *live* open position
        if self.platform == "binance":
            open_assets = {
                str(r.get("asset"))
                for r in self.ledger.list_open_trades(self.platform, exclude_dry_run=True)
            }
            if asset in open_assets:
                result["status"] = "already_open"
                result["reason"] = "already_open"
                return result
        if bar_key in self._seen:
            result["status"] = "duplicate_bar"
            return result
        self._seen.add(bar_key)

        order = self.executor.execute(
            asset,
            decision,
            bar_time=council.bar_time,
            stake_multiplier=self.risk.stake_multiplier(),
        )
        if order.ok:
            self.watcher.register_open(
                order,
                asset,
                decision_reason=decision.reason,
                decision_id=decision_id,
            )
            self.risk.note_trade(asset)
            # Replay dry-run: settle immediately from next bar so dashboard P/L moves
            if self.dry_run and self.replay_csv and df is not None and len(df) >= 2:
                entry = float(df.iloc[-2]["close"])
                exit_p = float(df.iloc[-1]["close"])
                side = order.direction.upper()
                if side in {"CALL", "BUY"}:
                    won = exit_p >= entry
                else:
                    won = exit_p <= entry
                payout = float(market.payout_percent or 80) / 100.0
                pnl = order.stake * payout if won else -order.stake
                result_s = "win" if won else "loss"
                self.ledger.update_trade_result(order.idempotency_key, result_s, pnl)
                self._on_settled(pnl, result_s)
                try:
                    self.ledger.export_csv(self.platform)
                except Exception:  # noqa: BLE001
                    pass
                emit(
                    "trade",
                    f"{result_s.upper()} {asset} {side} pnl={pnl:.2f}",
                    platform=self.platform,
                    asset=asset,
                    result=result_s,
                    pnl=pnl,
                )
                result["settled"] = result_s
                result["pnl"] = pnl
            self.notify.notify_entry(
                self.platform,
                asset=asset,
                direction=order.direction,
                stake=order.stake,
                confidence=decision.confidence,
                dry_run=order.dry_run,
                regime=market.regime.value,
            )
            result["executed"] = True
            result["dry_run"] = order.dry_run
            emit(
                "signal",
                f"EXECUTE {asset} {order.direction} conf={decision.confidence:.2f}",
                platform=self.platform,
                asset=asset,
                side=order.direction,
                confidence=decision.confidence,
            )
        else:
            result["executed"] = False
            result["exec_error"] = order.message
        return result

    def run(self, *, once: bool = False) -> int:
        setup_logging(os.getenv("LOG_LEVEL", "INFO"))
        write_status(self.platform, state="starting", desk="sentinel", dry_run=self.dry_run)

        if self.replay_csv:
            self._load_replay()
            logger.info("Replay mode CSV=%s assets=%s", self.replay_csv, self.assets)
        elif self.platform == "binance":
            self._ensure_binance()
            if not self.dry_run:
                purged = self.ledger.purge_dry_run_opens(self.platform)
                if purged:
                    logger.info("Purged %s dry-run ghost open_trades before live-demo", purged)
                self._reconcile_binance_opens()
        elif self.platform == "quotex":
            self._ensure_quotex_browser()
            if not self.dry_run:
                purged = self.ledger.purge_dry_run_opens(self.platform)
                if purged:
                    logger.info("Purged %s dry-run ghost open_trades before live-demo", purged)
            if self._store is None and self.replay_csv is None:
                # Allow CSV via env for dry quotex without browser
                sample = ROOT / "data" / "sample_eurusd_1m.csv"
                if sample.exists():
                    self.replay_csv = str(sample)
                    self._load_replay()
                    logger.info("Quotex dry fallback: using %s", sample)

        emit(
            "status",
            f"Sentinel Desk started platform={self.platform} dry_run={self.dry_run} replay={bool(self.replay_csv)}",
            platform=self.platform,
            dry_run=self.dry_run,
        )
        # Non-blocking — Telegram often times out on this network
        self.notify.notify_status(
            self.platform,
            f"Sentinel Desk started dry_run={self.dry_run} assets={self.assets}",
        )
        poll = float(self.agents_cfg.get("replay_poll_seconds" if self.replay_csv else "poll_seconds", 3 if self.replay_csv else 15))
        if self.replay_csv:
            poll = float(self.agents_cfg.get("replay_poll_seconds", 3))
        try:
            while True:
                if self.shared.get("emergency_stop"):
                    logger.warning("emergency_stop — halting desk")
                    write_status(self.platform, state="emergency_stop")
                    emit("status", "emergency_stop", platform=self.platform)
                    break
                # reload configs each loop (emergency stop, trading_enabled, chaos/learning knobs)
                self.shared = load_shared()
                self.risk.rm.shared_cfg = self.shared
                self.agents_cfg = load_yaml("config/agents.yaml")
                self.market.cfg = self.agents_cfg.get("regime", {}) or {}
                self.market.session_cfg = self.agents_cfg.get("session", {}) or {}
                if self.platform == "binance":
                    self.platform_cfg = load_binance()
                    self.council.strategy = self.platform_cfg.get("strategy", {})
                    desk_bn = self.agents_cfg.get("platforms", {}).get("binance", {}) or {}
                    self.executor.platform_cfg = {
                        **desk_bn,
                        "exits": self.platform_cfg.get("exits", {}),
                        "hold_minutes": int(desk_bn.get("hold_minutes", 45)),
                    }

                if self.replay_csv:
                    self._advance_replay()

                # Quotex live: DOM candle fallback + session reconnect
                if self.platform == "quotex" and self.quotex_session is not None and not self.replay_csv:
                    try:
                        # Soft recover from Tournaments bounce before declaring session dead
                        self.quotex_session.ensure_trade_page()
                        alive = self.quotex_session._looks_logged_in()
                    except Exception:  # noqa: BLE001
                        alive = False
                    sess_cfg = self.platform_cfg.get("session", {}) or {}
                    if not alive and bool(sess_cfg.get("auto_reconnect", True)):
                        max_att = int(sess_cfg.get("max_reconnect_attempts", 5))
                        self._quotex_reconnect_attempts += 1
                        if self._quotex_reconnect_attempts > max_att:
                            raise RuntimeError(f"Quotex reconnect exhausted ({max_att})")
                        logger.warning(
                            "Quotex session lost — reconnect %s/%s",
                            self._quotex_reconnect_attempts,
                            max_att,
                        )
                        page = self.quotex_session.reconnect()
                        from quotex.market_data import QuotexMarketData
                        from quotex.executor import QuotexExecutor

                        self.quotex_market = QuotexMarketData(page, self.platform_cfg, store=self._store)
                        if self.quotex_feed is not None:
                            self.quotex_feed.rebind(page, soft_refresh=True)
                        self.executor.quotex_executor = QuotexExecutor(
                            page,
                            self.platform_cfg,
                            market_data=self.quotex_market,
                            feed=self.quotex_feed,
                        )
                        self.watcher.quotex_feed = self.quotex_feed
                    elif alive:
                        self._quotex_reconnect_attempts = 0
                    if self.quotex_feed is not None:
                        # Stick to the open chart — never flip tabs every poll (breaks candles)
                        active = None
                        if self.quotex_market is not None:
                            try:
                                active = self.quotex_market.detect_active_asset()
                            except Exception:  # noqa: BLE001
                                active = None
                        stick = bool(
                            (self.platform_cfg.get("loop") or {}).get("stick_to_active_chart", True)
                        )
                        matched = False
                        if stick:
                            # Map active chart → config asset and scrape only that
                            for asset in self.assets:
                                want = str(asset).replace("/", "").upper()
                                if active and active == want:
                                    self.quotex_feed.poll_dom_fallback(asset)
                                    matched = True
                                    break
                            if not matched and self.assets:
                                # Chart unknown/mismatch: scrape into primary config asset
                                # without switching UI (user should leave GBP/USD open)
                                primary = self.assets[0]
                                self.quotex_feed.poll_dom_fallback(primary)
                                matched = True
                                now_m = int(time.time() // 120)
                                if active and getattr(self, "_qx_pair_warn_bucket", None) != now_m:
                                    self._qx_pair_warn_bucket = now_m
                                    logger.warning(
                                        "Chart shows %s; config focus is %s — leave %s open in "
                                        "Chrome for Testing (no auto-switching).",
                                        active,
                                        primary,
                                        primary,
                                    )
                        else:
                            for asset in self.assets:
                                want = str(asset).replace("/", "").upper()
                                if active == want:
                                    self.quotex_feed.poll_dom_fallback(asset)
                                    matched = True
                        if self.quotex_feed.ws_frame_count == 0:
                            # Throttle: once per ~2 minutes
                            now_m = int(time.time() // 120)
                            if getattr(self, "_qx_ws_warn_bucket", None) != now_m:
                                self._qx_ws_warn_bucket = now_m
                                logger.info(
                                    "Quotex feed: 0 WS frames — DOM candles only "
                                    "(need %s bars; leave running)",
                                    int(self.platform_cfg.get("loop", {}).get("min_candles", 60)),
                                )
                    # Do not place while UI shows live money
                    try:
                        if self.quotex_session.is_live_account_ui():
                            logger.error(
                                "LIVE account in UI — skipping ticks. "
                                "In Chromium: open balance → select DEMO ACCOUNT, or go to /en/demo-trade"
                            )
                            write_status(self.platform, state="refusing_live_account")
                            time.sleep(poll)
                            continue
                    except Exception:  # noqa: BLE001
                        pass

                step_assets = list(self.assets)
                # Stick-to-chart: only evaluate the open pair (others would stay at 0 bars forever)
                if (
                    self.platform == "quotex"
                    and self.quotex_market is not None
                    and not self.replay_csv
                    and bool((self.platform_cfg.get("loop") or {}).get("stick_to_active_chart", True))
                ):
                    try:
                        active_sym = self.quotex_market.detect_active_asset()
                    except Exception:  # noqa: BLE001
                        active_sym = None
                    if active_sym:
                        focused = [
                            a
                            for a in self.assets
                            if str(a).replace("/", "").upper() == active_sym
                        ]
                        if focused:
                            step_assets = focused

                for asset in step_assets:
                    try:
                        out = self.step_asset(asset)
                        logger.info(
                            "%s %s side=%s conf=%.2f gate=%s regime=%s cursor=%s",
                            self.platform,
                            asset,
                            out.get("side"),
                            float(out.get("confidence") or 0),
                            out.get("reason") or out.get("status"),
                            out.get("regime"),
                            self._replay_cursor if self.replay_csv else "-",
                        )
                        emit(
                            "tick",
                            f"{asset} {out.get('side')} conf={float(out.get('confidence') or 0):.2f} gate={out.get('reason') or out.get('status')}",
                            platform=self.platform,
                            asset=asset,
                            side=out.get("side"),
                            confidence=out.get("confidence"),
                            gate=out.get("reason") or out.get("status"),
                            regime=out.get("regime"),
                            cursor=self._replay_cursor if self.replay_csv else None,
                        )
                    except Exception:  # noqa: BLE001
                        logger.exception("step failed for %s", asset)
                        emit("error", f"step failed for {asset}", platform=self.platform, asset=asset)
                self.watcher.poll()
                health: dict[str, Any] = {}
                alerts: list[str] = []
                try:
                    import json as _json

                    opens_live = self.ledger.list_open_trades(self.platform, exclude_dry_run=True)
                    acc = self.ledger.accuracy_stats(self.platform)
                    rows = self.ledger.trades_df_rows(self.platform)[-50:]
                    invalid_n = sum(1 for r in rows if str(r.get("result", "")).lower() == "invalid")
                    pending_n = sum(1 for r in rows if str(r.get("result", "")).lower() == "pending")
                    health = {
                        "open_count": len(opens_live),
                        "dry_run": self.dry_run,
                        "mode": "dry" if self.dry_run else "live_demo",
                        "settled_accuracy": acc.get("accuracy_percent"),
                        "settled_n": int(acc.get("wins", 0)) + int(acc.get("losses", 0)),
                        "invalid_rate": round(invalid_n / max(len(rows), 1) * 100, 2),
                        "pending": pending_n,
                        "invalids": invalid_n,
                        "last_20": [
                            {
                                "asset": r.get("asset"),
                                "result": r.get("result"),
                                "pnl": r.get("pnl"),
                                "direction": r.get("direction"),
                            }
                            for r in rows[-20:]
                        ],
                    }
                    if self.platform == "quotex" and self.quotex_feed is not None:
                        fh = self.quotex_feed.health()
                        health["feed"] = fh
                        if int(fh.get("ws_frames") or 0) == 0:
                            alerts.append("quotex_ws_silent_dom_fallback")
                    if self.platform == "binance":
                        health["reconciled_opens"] = len(opens_live)
                        ghost_dry = 0
                        for r in self.ledger.list_open_trades(self.platform):
                            meta = r.get("meta_json") or "{}"
                            try:
                                md = _json.loads(meta) if isinstance(meta, str) else (meta or {})
                            except Exception:  # noqa: BLE001
                                md = {}
                            if md.get("dry_run"):
                                ghost_dry += 1
                        if ghost_dry:
                            alerts.append(f"binance_ghost_dry_opens:{ghost_dry}")
                            health["ghost_dry_opens"] = ghost_dry
                except Exception as exc:  # noqa: BLE001
                    logger.debug("health status build: %s", exc)
                write_status(
                    self.platform,
                    state="running",
                    desk="sentinel",
                    dry_run=self.dry_run,
                    replay=bool(self.replay_csv),
                    replay_cursor=self._replay_cursor if self.replay_csv else None,
                    mode="walking_replay" if self.replay_csv else ("dry" if self.dry_run else "live_demo"),
                    health=health,
                    alerts=alerts,
                )
                if once:
                    break
                time.sleep(poll)
            return 0
        finally:
            write_status(self.platform, state="stopped", desk="sentinel")
            emit("status", "desk_stopped", platform=self.platform)
            if self.quotex_session:
                self.quotex_session.close()
            try:
                self.ledger.export_csv(self.platform)
            except Exception:  # noqa: BLE001
                pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Sentinel Desk multi-agent orchestrator")
    parser.add_argument("--platform", choices=["quotex", "binance"], required=True)
    parser.add_argument("--dry-run", action="store_true", default=True)
    parser.add_argument("--live-demo", action="store_true", help="Place demo/testnet orders (NOT real money)")
    parser.add_argument("--replay", help="OHLCV CSV path for offline/replay mode")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--learn", action="store_true", help="Run Learner then exit")
    args = parser.parse_args()
    load_env()

    if args.learn:
        cfg = load_yaml("config/agents.yaml")
        print(Learner(cfg).run(args.platform))
        return 0

    dry = not args.live_demo
    if args.live_demo:
        shared = load_shared()
        if not shared.get("trading_enabled") and not shared.get("allow_live_trading"):
            # live-demo still requires trading_enabled for non-dry; allow with warning if force
            logger.warning("trading_enabled is false — staying in dry-run unless you set it true")
            dry = True

    desk = Desk(args.platform, dry_run=dry, replay_csv=args.replay)
    return desk.run(once=args.once)


if __name__ == "__main__":
    raise SystemExit(main())
