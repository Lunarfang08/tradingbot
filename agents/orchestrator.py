"""Sentinel Desk orchestrator — run multi-agent loop for Quotex demo or Binance testnet."""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import sys
import time
from pathlib import Path
from time import monotonic
from typing import Any

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.confidence_gate import ConfidenceGate  # noqa: E402
from agents.demo_trade_agent import DemoTradeAgent
from agents.demo_comparison import PaperComparison, ReversalSignal  # noqa: E402
from agents.executor_agent import ExecutorAgent, ExecutedOrder, entry_key, client_order_id  # noqa: E402
from agents.learner import Learner  # noqa: E402
from agents.llm_oracle import LLMOracle  # noqa: E402
from agents.market_sentinel import MarketSentinel  # noqa: E402
from agents.risk_warden import RiskWarden  # noqa: E402
from agents.signal_council import SignalCouncil  # noqa: E402
from agents.trade_watcher import TradeWatcher  # noqa: E402
from agents.types import CouncilResult, GateDecision, MarketContext, Regime, Side, Vote  # noqa: E402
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
    def __init__(self, platform: str, *, dry_run: bool = True, replay_csv: str | None = None,
                 price_move_demo: bool = False):
        self.stop_requested = False
        self.validation = None
        self.platform = platform
        self.dry_run = dry_run
        self.replay_csv = replay_csv
        self.shared = load_shared()
        self.agents_cfg = load_yaml("config/agents.yaml")
        self.price_move_demo = None
        if price_move_demo and not dry_run and not replay_csv:
            self.price_move_demo = self.agents_cfg["price_move_demo"]
        self._price_started: dict[str, float] = {}
        self._last_prices: dict[str, tuple[float, float, str]] = {}
        self._demo_retry_after: dict[str, float] = {}
        self.weights = _load_weights()
        self.ledger = Ledger()
        self.notify = _notify()

        min_conf = float(self.weights.get("min_confidence") or self.agents_cfg.get("min_confidence", 0.80))
        voter_weights = self.weights.get("voters")

        if platform == "quotex":
            self.platform_cfg = load_quotex()
            assert_demo_only(self.shared, self.platform_cfg, "quotex")
            from shared.risk_ssot import assert_platform_risk_aligned

            assert_platform_risk_aligned("quotex", self.agents_cfg, self.platform_cfg)
            if self.price_move_demo:
                # Intentional demo payout floor from price_move_demo (after SSOT assert).
                self.platform_cfg["payout_filter"] = {
                    **self.platform_cfg.get("payout_filter", {}),
                    "min_payout_percent": self.price_move_demo["min_payout_percent"],
                }
            strategy = self.platform_cfg.get("strategy", {})
            self.assets = self.agents_cfg.get("platforms", {}).get("quotex", {}).get("assets") or self.platform_cfg.get(
                "assets", ["EURUSD"]
            )
            if self.price_move_demo:
                self.assets = [*self.assets, *self.price_move_demo.get("quotex_otc_assets", [])]
            # Dashboard currency picker overrides config when set.
            try:
                from shared.desk_controls import effective_assets, read_operator_controls

                if (read_operator_controls().get("assets") or {}).get("quotex"):
                    self.assets = effective_assets("quotex")
            except Exception:  # noqa: BLE001
                pass
            desk_plat = self.agents_cfg.get("platforms", {}).get("quotex", {}) or {}
            if desk_plat.get("min_confidence") is not None:
                min_conf = max(min_conf, float(desk_plat["min_confidence"]))
        elif platform == "exness":
            from shared.config_loader import load_exness

            self.platform_cfg = load_exness()
            assert_demo_only(self.shared, self.platform_cfg, "exness")
            strategy = self.platform_cfg.get("strategy", {})
            self.assets = list(
                self.agents_cfg.get("platforms", {}).get("exness", {}).get("assets")
                or self.platform_cfg.get("assets")
                or ["BTCUSDm"]
            )
            try:
                from shared.desk_controls import effective_assets, read_operator_controls

                if (read_operator_controls().get("assets") or {}).get("exness"):
                    self.assets = effective_assets("exness")
            except Exception:  # noqa: BLE001
                pass
            exness_plat = self.agents_cfg.get("platforms", {}).get("exness", {}) or {}
            desk_plat = {
                **exness_plat,
                "exits": self.platform_cfg.get("exits", {}),
                "hold_minutes": int(exness_plat.get("hold_minutes", 30)),
                # PaperComparison expects binance-style notional keys for non-binary desks.
                "max_notional_usdt": float(exness_plat.get("max_lot") or 0.10),
                "min_notional_usdt": float(exness_plat.get("max_lot") or 0.10),
                "stake": float(exness_plat.get("max_lot") or 0.10),
            }
            if desk_plat.get("min_confidence") is not None:
                min_conf = max(
                    float(self.agents_cfg.get("min_confidence") or 0),
                    float(desk_plat["min_confidence"]),
                )
        else:
            self.platform_cfg = load_binance()
            assert_demo_only(self.shared, self.platform_cfg, "binance")
            from shared.risk_ssot import assert_platform_risk_aligned

            assert_platform_risk_aligned("binance", self.agents_cfg, self.platform_cfg)
            strategy = self.platform_cfg.get("strategy", {})
            self.assets = self.agents_cfg.get("platforms", {}).get("binance", {}).get("pairs") or self.platform_cfg.get(
                "pairs", ["BTC/USDT"]
            )
            try:
                from shared.desk_controls import effective_assets, read_operator_controls

                if (read_operator_controls().get("assets") or {}).get("binance"):
                    self.assets = effective_assets("binance")
            except Exception:  # noqa: BLE001
                pass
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
        self.council = None if self.price_move_demo else SignalCouncil(
            self.agents_cfg, strategy, weights=voter_weights, binary=platform == "quotex"
        )
        risk_cfg = self.agents_cfg
        if self.price_move_demo:
            # Keep hard loss/trade caps from agents.yaml; only relax cooldowns/careful
            # for demo fill rate. Never null daily_loss. Consecutive-loss halt stays off.
            agent_demo = (self.price_move_demo.get("agent") or {})
            base_risk = dict(risk_cfg.get("risk") or {})
            demo_daily_loss = agent_demo.get("daily_loss_limit_usd")
            if demo_daily_loss is not None:
                base_risk["daily_loss_limit_usd"] = demo_daily_loss
            base_risk["min_payout_percent"] = self.price_move_demo["min_payout_percent"]
            # Exness and Binance respect configured max_concurrent_trades and stay free of loss pauses.
            plat_cfg_cur = (self.agents_cfg.get("platforms") or {}).get(platform) or {}
            max_conc = int(
                plat_cfg_cur.get("max_concurrent_trades")
                or (3 if platform == "exness" else (2 if platform in {"quotex", "binance"} else 1))
            )
            risk_cfg = {
                **risk_cfg,
                "asset_cooldown_seconds": int(self.agents_cfg.get("asset_cooldown_seconds") or 60)
                if platform == "exness"
                else 0,
                "candle_edge_block_seconds": 0,
                "max_concurrent_trades": max_conc,
                "careful": {"enabled": False},
                "risk": base_risk,
            }
        self.risk = RiskWarden(risk_cfg, self.shared, dry_run=dry_run)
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
        agent_cfg = (self.price_move_demo or {}).get("agent")
        cost = self.platform_cfg.get("backtest", {}) if platform == "binance" else {}
        cost_rate = 2 * (float(cost.get("fee_rate", 0)) + float(cost.get("slippage_bps", 0)) / 10_000)
        self.demo_agent = DemoTradeAgent(platform, agent_cfg, self.agents_cfg.get("llm", {}), self.ledger,
                                         cost_rate=cost_rate) if agent_cfg else None
        self.demo_paper = PaperComparison(self.ledger, platform, desk_plat, cost, agent_cfg["daily_loss_limit_usd"]) if agent_cfg else None
        self.candidates = None
        meta_cfg = self.agents_cfg.get("meta_labeling", {})
        gate_cfg = self.agents_cfg.get("meta_gate", {})
        if self.demo_agent and meta_cfg.get("llm_regime_tag"):
            self.demo_agent.oracle.cfg["tag_regime"] = True
        self.ledger.capture_settlement_time = bool(self.agents_cfg.get("stacking_capture", {}).get("enabled"))
        if self.demo_paper and not dry_run and (meta_cfg.get("enabled")
                or gate_cfg.get("shadow") or gate_cfg.get("enabled")
                or (platform == "binance" and any(meta_cfg.get(k, {}).get("enabled")
                     for k in ("binance_cost", "maker_paper")))):
            from agents.meta.market_data import BinanceSnapshot
            from agents.meta.recorder import CandidateRecorder
            gate = None
            if gate_cfg.get("shadow") or gate_cfg.get("enabled"):
                from agents.meta.gate import MetaGate
                gate = MetaGate(platform, gate_cfg)
            market_data = BinanceSnapshot(self.assets, self.platform_cfg) if platform == "binance" and meta_cfg.get("binance_depth") else None
            self.candidates = CandidateRecorder(
                self.ledger, platform, self.demo_paper, self.market, meta_cfg, market_data=market_data, gate=gate,
            )
        # Disable LLM on replay unless key present (abstain is fine either way)
        self.base_min_confidence = min_conf
        self.gate = ConfidenceGate(min_conf)
        self.learner = Learner(self.agents_cfg, self.ledger)
        if not replay_csv:
            try:  # cooldown must survive restarts (in-memory only before)
                from datetime import datetime as _dt, timezone as _tz

                for row in self.ledger.trades_df_rows(platform):
                    ts = _dt.fromisoformat(str(row.get("ts")).replace("Z", "+00:00")).timestamp()
                    if time.time() - ts < self.risk.base_cooldown * 4 and row.get("asset"):
                        self.risk._last_trade_at[row["asset"]] = max(self.risk._last_trade_at.get(row["asset"], 0.0), ts)
            except Exception as exc:  # noqa: BLE001
                logger.debug("cooldown seed from ledger failed: %s", exc)
        self.quotex_session = None
        self.quotex_feed = None
        self.quotex_market = None
        self._quotex_reconnect_attempts = 0
        self._qx_live_recover_attempted = False
        self.binance_exchange = None
        self.trend_rider = None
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
        from agents.trend_rider import TrendRider

        trend_cfg = self.platform_cfg
        if self.price_move_demo:
            trend_cfg = {**trend_cfg, "trend_rider": {**trend_cfg.get("trend_rider", {}), "entries_enabled": False}}
        self.trend_rider = TrendRider(self.binance_exchange, self.ledger, trend_cfg, dry_run=self.dry_run)
        self.executor.binance_exchange = self.binance_exchange
        self.watcher.binance_exchange = self.binance_exchange

    def _reconcile_binance_opens(self) -> None:
        """Use confirmed exit receipts; a zero/locked balance is not a fill price."""
        self.watcher.poll()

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

        if not self.dry_run:
            preflight_quotex_cdp(self.platform_cfg)
        email, password = credentials_from_env()
        self._store = CandleStore()
        self.quotex_session = QuotexSession(self.platform_cfg, email, password)
        page = self.quotex_session.start()
        self.quotex_market = QuotexMarketData(page, self.platform_cfg, store=self._store)
        self.quotex_feed = QuotexFeed(page, store=self._store, track_ticks=self.candidates is not None)
        # CDP attach often happens after sockets are already open — bind CDP + soft-refresh.
        self.quotex_feed.attach(soft_refresh=True)
        try:
            if self.price_move_demo:
                active = self.quotex_market.detect_active_asset()
                if active in self.assets:
                    logger.info("Keeping supported Quotex chart %s", active)
                else:
                    for asset in self.assets:
                        if self.quotex_market.select_asset(asset):
                            break
            else:
                tabs = self.quotex_market.ensure_asset_tabs(list(self.assets))
                logger.info("Quotex asset tabs at start: %s", tabs)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Quotex chart setup failed: %s", exc)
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
        if result_s == "flat":
            return
        if result_s not in {"win", "loss"}:
            if not self.dry_run:
                self.risk.rm.set_halt("settlement_unresolved", platform=self.platform)
            return
        won = result_s == "win"
        risk_info = self.risk.on_trade_result(won=won, pnl=pnl)
        if self.price_move_demo:
            return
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

    def _refresh_selected_assets(self) -> None:
        """Apply dashboard currency selection (operator_controls.json)."""
        from shared.desk_controls import effective_assets

        selected = effective_assets(self.platform)
        if selected and list(selected) != list(self.assets):
            logger.info("Assets updated via dashboard: %s -> %s", self.assets, selected)
            self.assets = list(selected)

    def _refresh_confidence_threshold(self) -> None:
        """Re-read thresholds from config + dashboard operator overrides (no desk restart)."""
        from shared.desk_controls import effective_min_confidence, effective_move_threshold_bps, read_operator_controls

        self.weights = _load_weights()
        new_base = float(effective_min_confidence())
        if abs(new_base - float(self.base_min_confidence)) >= 1e-6:
            logger.info("Confidence threshold updated via dashboard/config: %.2f -> %.2f", self.base_min_confidence, new_base)
        self.base_min_confidence = new_base
        self.gate.min_confidence = self.risk.effective_min_confidence(self.base_min_confidence)
        if self.price_move_demo:
            refreshed = self.agents_cfg.get("price_move_demo")
            if isinstance(refreshed, dict):
                self.price_move_demo = refreshed
                if self.demo_agent is not None:
                    agent_cfg = dict(refreshed.get("agent") or {})
                    move = effective_move_threshold_bps()
                    agent_cfg["min_move_bps"] = {
                        **(agent_cfg.get("min_move_bps") or {}),
                        **move,
                    }
                    # Keep ask/review floors aligned when operator sets confidence.
                    op = read_operator_controls()
                    if op.get("min_confidence") is not None:
                        self.demo_agent.oracle.cfg["min_confidence_to_ask"] = float(op["min_confidence"])
                    self.demo_agent.cfg = {**self.demo_agent.cfg, **agent_cfg}

    def _reload_learned_weights(self) -> None:
        self._refresh_confidence_threshold()
        voters = self.weights.get("voters")
        if isinstance(voters, dict) and voters and self.council is not None:
            total = sum(float(v) for v in voters.values()) or 1.0
            self.council.weights = {k: float(v) / total for k, v in voters.items()}
        logger.info(
            "Reloaded weights v%s min_conf_base=%.2f voters=%s",
            self.weights.get("version"),
            self.base_min_confidence,
            getattr(self.council, "weights", None),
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

        # Quotex analysis needs the forming tail: downstream excludes that row once.
        if self._store is not None:
            need = int(self.platform_cfg.get("loop", {}).get("min_candles", 60))
            reader = self.quotex_feed.analysis_candles if self.quotex_feed is not None else self._store.get
            df = reader(asset, min_bars=need)
            if df is not None:
                return df, _resample_ohlcv(df, "5min")
            # Surface partial progress for DOM/WS warmup
            partial = reader(asset, min_bars=1)
            if partial is not None:
                return partial, None
        return None, None

    def _sync_daily_risk(self) -> None:
        from datetime import datetime, timezone
        import json
        today = datetime.now(timezone.utc).date().isoformat()
        rows = [r for r in self.ledger.trades_df_rows(self.platform)
                if str(r.get("ts", "")).startswith(today)
                and not json.loads(r.get("extra_json") or "{}").get("dry_run", False)]
        self.risk.rm.reset_day_if_needed()
        self.risk.rm.state.trades_today = len(rows)
        invalid = [r for r in rows if r.get("result") == "invalid"]
        repaired = self.watcher.reconcile_quotex_flats(invalid) if invalid and self.platform == "quotex" else set()
        if any(r.get("idempotency_key") not in repaired for r in invalid):
            self.risk.rm.set_halt("settlement_unresolved", platform=self.platform)
        settled = [r for r in rows if r.get("result") in {"win", "loss"}]
        self.risk.rm.state.realized_pnl_today = sum(float(r.get("pnl") or 0) for r in settled)
        consecutive = 0
        for row in reversed(settled):
            if row["result"] != "loss":
                break
            consecutive += 1
        self.risk.rm.state.consecutive_losses = consecutive

    def _recover_pending_entries(self) -> None:
        import ccxt
        from datetime import datetime, timezone
        import json
        trades = {r["idempotency_key"] for r in self.ledger.trades_df_rows(self.platform)}
        opens = {r["idempotency_key"]: r for r in self.ledger.list_open_trades(self.platform, exclude_dry_run=True)}
        for attempt in self.ledger.pending_order_attempts(self.platform):
            key, asset = attempt["idempotency_key"], attempt["asset"]
            if key in trades:
                self.ledger.finish_order_attempt(key, "recorded")
                continue
            if key in opens:
                row = opens[key]
                meta = json.loads(row.get("meta_json") or "{}")
                # Crash after open registration but before trade insertion: keep protection IDs and opening time.
                self.ledger.record_trade(platform=self.platform, asset=asset, direction=row["direction"],
                    stake=row["stake"], entry_price=meta.get("entry_price"), result="pending", pnl=0,
                    idempotency_key=key, decision_id=meta.get("decision_id"), ts=row.get("opened_at"),
                    reason=meta.get("reason"),
                    extra={"dry_run": False, "message": "recovered_ledger_registration", "entry_review": meta.get("entry_review")})
                self.ledger.finish_order_attempt(key, "recorded")
                continue
            if self.platform != "binance":
                self.risk.rm.set_halt("unresolved_quotex_submission", platform=self.platform)
                logger.error("Unresolved Quotex submission: %s; inspect broker history before resuming", key)
                continue
            try:
                order = self.binance_exchange.fetch_order(None, asset, {"origClientOrderId": client_order_id(key)})
                amount, price = float(order.get("filled") or 0), float(order.get("average") or 0)
                status = str(order.get("status") or "").lower()
                if status in {"closed", "filled", "canceled"} and amount > 0 and price > 0:
                    recovered = ExecutedOrder(False, key, "BUY", amount * price, False, "recovered_entry",
                        expiry_at=datetime.now(timezone.utc).isoformat(), entry_price=price,
                        raw={"id": order.get("id"), "amount": amount})
                    self.watcher.register_open(recovered, asset, decision_reason="recovered_entry")
                    self.ledger.finish_order_attempt(key, "recorded")
                    self.risk.rm.set_halt("recovered_entry_pending_flatten", platform=self.platform)
                elif status in {"canceled", "rejected", "expired"} and amount == 0:
                    self.ledger.finish_order_attempt(key, "rejected")
                else:
                    self.risk.rm.set_halt("unresolved_binance_submission", platform=self.platform)
            except ccxt.OrderNotFound:
                self.ledger.finish_order_attempt(key, "not_found")
            except Exception as exc:
                self.risk.rm.set_halt("unresolved_binance_submission", platform=self.platform)
                logger.error("Entry recovery blocked: %s", type(exc).__name__)

    def _step_price_move(self, asset: str) -> dict[str, Any]:
        binary = self.platform == "quotex"
        spot_long_only = self.platform == "binance"
        source = "ticker"
        ticker: dict = {}
        timestamp = None
        if binary:
            active = self.quotex_market.detect_active_asset() if self.quotex_market else None
            if active != asset.replace("/", "").upper():
                self._last_prices.pop(asset, None)
                reason = f"Active chart {active} is outside the demo watchlist" if active else "Active chart could not be verified"
                return {"asset": active or asset, "status": "active_asset_unverified", "reason": reason}
            price = self.quotex_feed.last_price(asset, max_age_s=10.0)
            source = "websocket"
            if price is None:
                price = self.quotex_feed.poll_dom_fallback(asset)
                source = "dom"
            if price is not None and self.quotex_market.detect_active_asset() != active:
                return {"asset": asset, "status": "active_asset_unverified", "reason": "Chart changed while reading price"}
        elif self.platform == "exness":
            from exness.agent_io import read_live_quote

            # EA tick preferred; Binance public proxy fallback keeps the agent desk alive
            # when MT5 hasn't been recompiled / isn't writing ticks yet.
            tick = read_live_quote(asset)
            if not tick:
                return {
                    "asset": asset,
                    "status": "waiting_price",
                    "reason": "no_ea_tick_or_proxy",
                }
            price = float(tick.get("mid") or tick.get("last") or tick.get("bid") or tick.get("ask") or 0)
            bid = float(tick.get("bid") or price)
            ask = float(tick.get("ask") or price)
            ticker = {"last": price, "bid": bid, "ask": ask}
            source = str(tick.get("_source") or "mt5_ea")
            timestamp = int(float(tick.get("ts") or time.time()) * 1000)
        else:
            ticker = self.binance_exchange.fetch_ticker(asset)
            price = float(ticker.get("last") or 0)
            timestamp = ticker.get("timestamp")
            if timestamp is not None and abs(time.time() - timestamp / 1000) > 15:
                price = None

        if price is None or not math.isfinite(price) or price <= 0:
            self._last_prices.pop(asset, None)
            return {"asset": asset, "status": "waiting_price"}
        now = monotonic()
        started = self._price_started.setdefault(asset, now)
        last_at, previous, last_source = self._last_prices.get(asset, (now, price, source))
        self._last_prices[asset] = (now, price, source)
        move_bps = self.demo_agent.observe(asset, now, price, source) if self.demo_agent else None
        stamp = time.time()
        if binary:
            bid = ask = price
        elif self.platform == "exness":
            bid = float(ticker.get("bid") or price)
            ask = float(ticker.get("ask") or price)
        else:
            bid = float(ticker.get("bid") or price)
            ask = float(ticker.get("ask") or price)
        has_book = binary or (
            all(math.isfinite(value) and value > 0 for value in (bid, ask))
            and bool(ticker.get("bid") and ticker.get("ask"))
        )
        recorder = getattr(self, "candidates", None)
        if recorder:
            recorder.quote(asset=asset, ts=stamp, price=price, bid=bid, ask=ask,
                           source=source, valid=has_book and ask >= bid)
        candidate = setup = None
        if self.demo_agent:
            self.demo_paper.mark(asset, stamp, price, bid, source if has_book else "missing_book")
            signal = self.demo_agent.signals.setdefault(asset, ReversalSignal())
            setup_side = ("PUT" if binary else "SELL") if (move_bps or 0) > 0 else ("CALL" if binary else "BUY")
            min_move = self.demo_agent.min_move_bps(asset)
            floor = self.demo_agent.thresholds.get((asset, setup_side), min_move)
            candidate = signal.tick(asset, stamp, price, move_bps, floor, binary, bid=bid if has_book else None)
            setup = signal.setups.get(1 if (move_bps or 0) > 0 else -1)
        remaining = math.ceil(self.price_move_demo["warmup_seconds"] - (now - started))
        if remaining > 0:
            return {"asset": asset, "status": f"price_warmup ({remaining}s left)", "price": price}
        if source != last_source or now - last_at > 15 or (price == previous and not candidate):
            return {"asset": asset, "status": "waiting_price_move", "price": price}

        rising = price > previous
        side = (Side.PUT if rising else Side.CALL) if binary else (Side.SELL if rising else Side.BUY)
        payout = self.quotex_market.read_payout_percent() if binary else None
        payout_ok = not binary or (payout is not None and math.isfinite(payout) and payout >= self.price_move_demo["min_payout_percent"])
        if self.demo_agent and payout_ok:
            # Exness (and Quotex) treat SELL/PUT as entries; Binance SELL is a long exit.
            sell_is_entry = not spot_long_only
            signed_move = (move_bps or 0) * (1 if side in {Side.PUT, Side.SELL} else -1)
            moving_entry = price != previous and (side != Side.SELL or sell_is_entry)
            if moving_entry and signed_move >= min_move:
                self.demo_paper.enter("fixed", asset, side.value, stamp, ask, payout, f"{asset}/{stamp:.6f}")
            baseline = moving_entry and signed_move >= floor
            target = signal.reclaimable_bid
            room = target / ask - 1 if target and has_book else None
            cost_ok = spot_long_only and room is not None and room >= 1.5 * self.demo_agent.cost_rate
            if has_book and (baseline or candidate):
                entries = {}
                if baseline:
                    entries["v2_baseline"] = side.value
                    if cost_ok:
                        entries["v2_cost"] = side.value
                    if binary and payout >= 80:
                        entries["v2_payout80"] = side.value
                if candidate:
                    entries["v2_reversal"] = candidate.side
                    if cost_ok:
                        entries["v2_cost_rebound"] = candidate.side
                for arm, direction in entries.items():
                    key = candidate.key if arm in {"v2_reversal", "v2_cost_rebound"} else f"{asset}/{stamp:.6f}"
                    self.demo_paper.enter(arm, asset, direction, stamp, ask, payout, key)
                self.demo_paper.opportunity(asset, candidate.side if candidate else side.value,
                    stamp, f"{asset}/{stamp:.6f}", bid=bid, ask=ask, price=price, payout=payout,
                    move_bps=move_bps, threshold_bps=floor, reclaimable_bid=target, source=source,
                    round_trip_cost_bps=self.demo_agent.cost_rate * 10000, rules=entries)
        reversal_mode = self.demo_agent and self.demo_agent.entry_mode == "reversal"
        opens = self.ledger.list_open_trades(self.platform, exclude_dry_run=True)
        spot_exit = spot_long_only and rising and any(r["asset"] == asset for r in opens)
        if reversal_mode and not spot_exit:
            if not candidate:
                return {"asset": asset, "status": "waiting_for_reversal", "price": price}
            side, setup = Side(candidate.side), candidate
        elif price == previous:
            return {"asset": asset, "status": "waiting_price_move", "price": price}
        candidate_id = p_win = None
        expected_move = spread = cost_bps = None
        primary_move = candidate.move if reversal_mode and candidate else move_bps
        threshold = self.demo_agent.thresholds.get((asset, side.value), min_move) if recorder else None
        signed_primary_move = round(primary_move, 3) * (1 if side == Side.PUT else -1) if primary_move is not None else None
        if (recorder and side != Side.SELL and primary_move is not None
                and signed_primary_move >= min_move):
            has_book = has_book and ask >= bid
            spread = 10000 * (ask - bid) / ((ask + bid) / 2) if has_book and not binary else None
            target = signal.reclaimable_bid
            expected_move = 10000 * (target / ((ask + bid) / 2) - 1) if target and has_book and not binary else None
            from agents.meta.costs import round_trip_bps
            if not binary and spread is not None:
                cost_cfg = recorder.cfg.get("binance_cost", {})
                cost_bps = round_trip_bps({**cost_cfg, "entry_liquidity": "taker"}, self.demo_paper.fee, spread)
            age = (self.quotex_feed.seconds_since_last_tick(asset) if source == "websocket" else None) if binary else (
                max(0.0, stamp - timestamp / 1000) if timestamp is not None else None)
            safe_payout = payout if binary and payout is not None and math.isfinite(payout) and payout > 0 else None
            tick_count = self.quotex_feed.tick_count(asset, stamp) if source == "websocket" else None
            inputs = dict(move_bps=move_bps, threshold_bps=threshold, staleness_s=age,
                          above_observed_threshold=int(signed_primary_move >= threshold),
                          payout=safe_payout, spread_bps=spread, cost_bps=cost_bps,
                          expected_move_bps=expected_move, is_put=int(side == Side.PUT))
            if tick_count is not None:
                inputs["tick_count"] = tick_count
            candidate_id, p_win = recorder.candidate(
                asset=asset, ts=stamp, price=price, bid=bid, ask=ask, source=source, valid=has_book,
                direction=side.value, payout=safe_payout, inputs=inputs,
            )
        held = next((row for row in opens if row["asset"] == asset
                     and (not binary or row["direction"] == side.value)), None)
        if side == Side.SELL and spot_long_only:
            approved, reason = (True, "price_rise") if held else (False, "no_spot_position")
            if held and self.demo_agent:
                entry = float(json.loads(held.get("meta_json") or "{}").get("entry_price") or 0)
                sell_price = float(ticker.get("bid") or price)
                if not entry or sell_price < entry * (1 + self.demo_agent.cost_rate):
                    approved, reason = False, "below_estimated_exit_cost"
        elif held:
            approved, reason = False, "already_open"
        elif now < self._demo_retry_after.get(asset, 0):
            approved, reason = False, "broker_retry_cooldown"
        elif binary and (payout is None or not math.isfinite(payout)):
            approved, reason = False, "payout_unverified"
        else:
            self.risk.set_open_count(len(opens))
            verdict = self.risk.allow(asset, side, payout_percent=payout)
            approved = verdict.allowed
            reason = ("price_rise" if rising else "price_drop") if approved else verdict.reason

        observed_at = pd.Timestamp.now(tz="UTC").isoformat()
        context = {"previous_price": previous, "price": price, "payout": payout,
                   "source": source, "move_bps": round(move_bps, 3) if move_bps is not None else None}
        decision = GateDecision(approved, side, 0.0, reason, context=context)
        decision_id = None
        opportunity_key = None
        review_at = None
        # Binance SELL = exit long; Exness/Quotex SELL/PUT = new entry (agent review applies).
        entry_side = side != Side.SELL or not spot_long_only
        if decision.approved and entry_side and self.demo_agent:
            if setup and setup.side != side.value:
                setup = None
            if setup:
                context.update(setup_key=setup.key, reversal_confirmed=setup.confirmed,
                               setup_move_bps=setup.move if reversal_mode else context["move_bps"],
                               previous_closed_price=setup.previous_close, confirming_close=setup.confirming_close)
            context.update(last_completed_close=signal.previous_close,
                           current_bid=bid, current_ask=ask, entry_rule="reversal" if reversal_mode else "price_move")
            decision, decision_id = self.demo_agent.assess(asset, side, context, setup=setup)
            review = context.get("review")
            if recorder and review in {"accepted", "veto", "advisory_veto"}:
                review_at = time.time()
            context["entry_review"] = {"advisory_veto": "model advised skip", "accepted": "model-reviewed"}.get(review, "rules-only")
            if review in {"veto", "advisory_veto", "accepted"}:
                # Each reviewed excursion contributes one matched outcome, including a zero when skipped.
                pair_key = f"review/{setup.key if setup else observed_at}/{bool(setup and setup.confirmed)}"
                if self.demo_paper.enter("v2_llm_rules", asset, side.value, stamp, ask, payout, pair_key):
                    self.demo_paper.enter("v2_llm_model", asset, side.value, stamp, ask, payout, pair_key,
                                         skip=review != "accepted")
            if decision.approved or decision.llm_veto:
                key = f"{asset}/{stamp:.6f}"
                opportunity_key = key
                self.demo_paper.opportunity(asset, side.value, stamp, key, review=review,
                    review_reused=context.get("review_reused", False), setup_key=context.get("setup_key"),
                    gate=decision.reason, payout=payout, bid=bid, ask=ask, source=source, decision_id=decision_id)
                self.demo_paper.enter("before_review", asset, side.value, stamp, ask, payout, key)
                if decision.approved and review != "advisory_veto":
                    self.demo_paper.enter("after_review", asset, side.value, stamp, ask, payout, key)
            if decision_id and (decision.llm_veto or review == "advisory_veto"):
                self.demo_paper.enter("veto", asset, side.value, stamp, ask, payout, setup.key if setup else key)
            if decision_id and decision.approved:
                controls = load_shared()
                if self.stop_requested or demo_start_block_reason(controls) or monotonic() - now > 8:
                    decision.approved = False
                    decision.reason = "review_expired_or_trading_paused"
                    self.ledger.finish_demo_review(decision_id, decision)
        eligible = decision.approved and entry_side
        cost_blocked = gated = maker_eligible = False
        if recorder and eligible and spot_long_only:
            from agents.meta.costs import cost_block_reason
            cost_cfg = recorder.cfg.get("binance_cost", {})
            cost_reason = cost_block_reason(cost_cfg, expected_move, cost_bps,
                                            self.executor.platform_cfg["max_notional_usdt"])
            if cost_reason:
                decision.approved, decision.reason, cost_blocked = False, cost_reason, True
            elif cost_cfg.get("enabled"):
                context["min_entry_notional"] = float(cost_cfg.get("min_notional_usdt", 12))
            maker_eligible = decision.approved and recorder.cfg.get("maker_paper", {}).get("enabled", False)
        if candidate_id and decision.approved and recorder.gate:
            gated = recorder.gate.blocks(p_win, payout)
            if gated:
                decision.approved, decision.reason = False, "meta_gate"
        if decision_id and (cost_blocked or gated):
            self.ledger.finish_demo_review(decision_id, decision)
        if decision_id is None and (decision.approved or not self.demo_agent or cost_blocked or gated):
            decision_id = self.ledger.record_decision(
                platform=self.platform, asset=asset, bar_time=observed_at, side=side.value,
                gate_action="approved" if decision.approved else "rejected", gate_reason=decision.reason, context=context,
                confidence=decision.confidence, llm_reason=("cached_" + decision.llm_reason) if decision.llm_reason else "",
            )
        result = {"asset": asset, "side": side.value, "approved": decision.approved, "reason": decision.reason,
                  "price": price, "decision_id": decision_id, "confidence": decision.confidence,
                  "agent": context if self.demo_agent else None}
        observed_done = time.time() if candidate_id else None
        def finish_candidate(execution=None):
            if candidate_id:
                review = context.get("review")
                recorder.finish(
                    candidate_id, decision_taken=int(bool(result.get("executed"))),
                    skip_reason=None if result.get("executed") else execution or decision.reason,
                    decision_id=decision_id, attempt_key=entry_key(self.platform, asset, observed_at) if decision.approved else None,
                    review=review, review_confidence=decision.confidence if review in {"accepted", "veto", "advisory_veto"} else None,
                    review_at=review_at,
                    execution=execution, eligible=int(eligible), gated=int(gated),
                    cost_blocked=int(cost_blocked or execution == "below_cost_min_notional"),
                    p_win=p_win, review_reused=int(bool(context.get("review_reused"))), maker_eligible=int(maker_eligible),
                    llm_regime=context.get("llm_regime"),
                    would_gate=int(recorder.gate.would_block(p_win, payout)) if p_win is not None else None,
                    observed_done=observed_done,
                )
        if not decision.approved:
            finish_candidate()
            return result
        if side == Side.SELL and spot_long_only:
            self.watcher.request_price_exit(held)
            result["status"] = "exit_requested"
            return result
        try:
            result = self._submit_entry(asset, decision, observed_at, result)
        except Exception:
            finish_candidate("execution_uncertain")
            raise
        finish_candidate(result.get("status") or result.get("exec_error") or
                         ("submitted" if result.get("executed") else "rejected"))
        if opportunity_key:
            self.demo_paper.opportunity(asset, side.value, stamp, opportunity_key, decision_id=decision_id,
                execution=result.get("status") or result.get("exec_error") or
                          ("submitted" if result.get("executed") else "rejected"))
        if self.demo_agent and not result.get("executed"):
            self._demo_retry_after[asset] = monotonic() + 60
        return result

    def _strategy_mode(self) -> str:
        """Resolve active strategy mode for this platform (operator override > agents.yaml > price_move)."""
        try:
            from shared.desk_controls import read_operator_controls

            op_modes = read_operator_controls().get("strategy_mode") or {}
            if op_modes.get(self.platform):
                return str(op_modes[self.platform]).strip().lower()
        except Exception:  # noqa: BLE001
            pass
        plat_cfg = (self.agents_cfg.get("platforms") or {}).get(self.platform) or {}
        if plat_cfg.get("strategy_mode"):
            return str(plat_cfg["strategy_mode"]).strip().lower()
        return "price_move"

    def _step_trend_breakout(self, asset: str) -> dict[str, Any]:
        """Donchian(20) Breakout + EMA(50/200) + ADX(14) strategy for Binance & Exness."""
        from agents.trend_breakout import evaluate_trend_breakout

        spot_long_only = self.platform == "binance"
        plat_cfg = (self.agents_cfg.get("platforms") or {}).get(self.platform) or {}
        tf = str(plat_cfg.get("timeframe") or self.platform_cfg.get("timeframe") or ("1h" if spot_long_only else "15m"))

        df = None
        source = "binance_feed"
        if self.platform == "binance":
            self._ensure_binance()
            assert self.binance_feed is not None
            df = self.binance_feed.get_ohlcv(asset, tf, limit=260)
        elif self.platform == "exness":
            from exness.agent_io import fetch_proxy_ohlcv

            source = "exness_proxy_ohlcv"
            df = fetch_proxy_ohlcv(asset, timeframe=tf, limit=260)

        bd = evaluate_trend_breakout(df, allow_short=not spot_long_only)
        min_conf = float(self.gate.min_confidence or self.base_min_confidence or 0.60)
        context = {
            "strategy": "trend_breakout",
            "timeframe": tf,
            "source": source,
            "price": bd.price,
            "adx": bd.adx,
            "rsi": bd.rsi,
            "atr_pct": bd.atr_pct,
            "ema_fast": bd.ema_fast,
            "ema_slow": bd.ema_slow,
            "donchian_high": bd.donchian_high,
            "donchian_low": bd.donchian_low,
            **(bd.extras or {}),
        }

        if bd.side == "FLAT":
            return {
                "asset": asset,
                "side": "FLAT",
                "confidence": bd.confidence,
                "approved": False,
                "reason": bd.reason,
                "regime": bd.regime,
                "price": bd.price,
                "agent": context,
            }

        side = Side.BUY if bd.side == "BUY" else Side.SELL
        opens = self.ledger.list_open_trades(self.platform, exclude_dry_run=True)
        held = next((row for row in opens if row.get("asset") == asset), None)
        if held:
            return {
                "asset": asset,
                "side": side.value,
                "confidence": bd.confidence,
                "approved": False,
                "reason": "already_open",
                "regime": bd.regime,
                "price": bd.price,
                "agent": context,
            }
        if monotonic() < self._demo_retry_after.get(asset, 0):
            return {
                "asset": asset,
                "side": side.value,
                "confidence": bd.confidence,
                "approved": False,
                "reason": "broker_retry_cooldown",
                "regime": bd.regime,
                "price": bd.price,
                "agent": context,
            }
        if bd.confidence < min_conf:
            return {
                "asset": asset,
                "side": side.value,
                "confidence": bd.confidence,
                "approved": False,
                "reason": f"below_confidence_{bd.confidence:.2f}<{min_conf:.2f}",
                "regime": bd.regime,
                "price": bd.price,
                "agent": context,
            }

        self.risk.set_open_count(len(opens))
        verdict = self.risk.allow(asset, side)
        if not verdict.allowed:
            return {
                "asset": asset,
                "side": side.value,
                "confidence": bd.confidence,
                "approved": False,
                "reason": verdict.reason,
                "regime": bd.regime,
                "price": bd.price,
                "agent": context,
            }

        bar_time = str(bd.bar_time) if bd.bar_time is not None else pd.Timestamp.now(tz="UTC").isoformat()
        decision = GateDecision(True, side, bd.confidence, bd.reason, regime=Regime.UNKNOWN, context=context)
        decision_id = self.ledger.record_decision(
            platform=self.platform,
            asset=asset,
            bar_time=bar_time,
            side=side.value,
            confidence=bd.confidence,
            gate_action="approved",
            gate_reason=bd.reason,
            regime=bd.regime,
            context=context,
        )
        result = {
            "asset": asset,
            "side": side.value,
            "confidence": bd.confidence,
            "approved": True,
            "reason": bd.reason,
            "regime": bd.regime,
            "price": bd.price,
            "decision_id": decision_id,
            "agent": context,
        }
        result = self._submit_entry(asset, decision, bar_time, result)
        if not result.get("executed"):
            self._demo_retry_after[asset] = monotonic() + 60
        return result

    def step_asset(self, asset: str) -> dict[str, Any]:
        if self.platform in {"binance", "exness"} and not self.replay_csv and self._strategy_mode() == "trend_breakout":
            return self._step_trend_breakout(asset)
        if self.price_move_demo:
            return self._step_price_move(asset)
        need = int(self.platform_cfg.get("loop", {}).get("min_candles", 60))
        df, higher = self._candles(asset)
        if df is None or len(df) < need:
            have = 0 if df is None else len(df)
            return {"asset": asset, "status": f"waiting_candles ({have}/{need})", "bars": have}

        if not self.dry_run and not self.replay_csv:
            from shared.market_checks import candle_problem
            problem = candle_problem(df, self.platform_cfg.get("timeframe", "1m" if self.platform == "quotex" else "15m"))
            if problem:
                return {"asset": asset, "status": problem, "approved": False}
            self._sync_daily_risk()

        payout = None
        if self.platform == "quotex":
            if self.quotex_market is not None:
                try:
                    # Read payout only if already on this chart — do not switch tabs here
                    active = self.quotex_market.detect_active_asset()
                    want = str(asset).replace("/", "").upper()
                    if active != want:
                        return {"asset": asset, "status": "active_asset_unverified", "approved": False}
                    payout = self.quotex_market.read_payout_percent()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("live payout read: %s", exc)
            elif self.quotex_feed is None:
                # Replay/dry without browser — assume filter pass
                payout = 85.0

        market = self.market.evaluate(asset, df.iloc[:-1], payout_percent=payout)
        binary = self.platform == "quotex"
        self.risk.set_open_count(
            len(self.ledger.list_open_trades(self.platform, exclude_dry_run=True))
        )
        # Check direction-independent limits before paying the primary predictor.
        precheck = self.risk.allow(asset, Side.CALL if binary else Side.BUY, payout_percent=payout)
        council = self.council.evaluate(
            df, df_higher=higher, binary=binary, asset=asset, payout=market.payout_percent,
            allow_llm=not market.block and precheck.allowed,
        )
        # Demand higher confidence after recent losses
        self.gate.min_confidence = self.risk.effective_min_confidence(self.base_min_confidence)

        # Skip paid review when the final gate would reject the setup anyway
        from agents.llm_oracle import OracleResult

        ask_llm_floor = float(self.agents_cfg.get("llm", {}).get("min_confidence_to_ask", 0.45))
        risk_precheck = self.risk.allow(asset, council.side, payout_percent=payout)
        if market.block or council.side == Side.FLAT or council.confidence < max(ask_llm_floor, self.gate.min_confidence):
            oracle = OracleResult(False, "skipped_low_setup", 0.0, abstained=True)
        elif not risk_precheck.allowed:
            oracle = OracleResult(False, f"skipped_risk:{risk_precheck.reason}", 0.0, abstained=True)
        else:
            oracle = self.oracle.review(market, council)

        decision = self.gate.decide(
            market,
            council,
            self.risk,
            llm_veto=(oracle.veto and not oracle.abstained) or (
                oracle.abstained and bool(self.agents_cfg.get("llm", {}).get("require_review", False))
            ),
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

        gate_reason = decision.reason
        flat_voters: list[str] = []
        if decision.reason == "no_setup" and council.side == Side.FLAT:
            flat_voters = waiting_for_trigger(self.agents_cfg, council.votes) or []
            if flat_voters:
                gate_reason = "waiting_for_trigger"
        write_status(
            self.platform,
            state="running",
            desk="sentinel",
            dry_run=self.dry_run,
            last_signal={
                "asset": asset,
                "side": council.side.value,
                "confidence": council.confidence,
                "gate": gate_reason,
                "flat_voters": flat_voters,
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
            "reason": gate_reason,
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
        if (
            self.platform == "binance"
            and self.trend_rider is not None
            and bool((self.platform_cfg.get("trend_rider") or {}).get("scalper_regime_gate", False))
        ):
            min_sc = float((self.platform_cfg.get("trend_rider") or {}).get("scalper_min_score", 0.4286))
            sc = self.trend_rider.score(asset)
            if sc is not None and sc < min_sc:
                result["status"] = "regime_gate"
                result["reason"] = f"regime_gate score={sc:.2f}<{min_sc:.2f}"
                return result
        if not self.dry_run:
            interval = pd.Timedelta(self.platform_cfg.get("timeframe", "1m" if self.platform == "quotex" else "15m"))
            closed_bar = pd.Timestamp(council.bar_time)
            closed_bar = closed_bar.tz_localize("UTC") if closed_bar.tzinfo is None else closed_bar.tz_convert("UTC")
            if pd.Timestamp.now(tz="UTC") >= closed_bar + 2 * interval:
                result["status"] = "signal_expired"
                result["approved"] = False
                return result
        if bar_key in self._seen:
            result["status"] = "duplicate_bar"
            return result
        self._seen.add(bar_key)
        return self._submit_entry(asset, decision, council.bar_time, result, df=df)

    def _submit_entry(self, asset: str, decision: GateDecision, bar_time: Any,
                      result: dict[str, Any], *, df: pd.DataFrame | None = None) -> dict[str, Any]:
        decision_id = result["decision_id"]
        attempt = entry_key(self.platform, asset, bar_time)
        if not self.dry_run and not self.ledger.claim_order_attempt(attempt, self.platform, asset, bar_time):
            result["status"] = "duplicate_persisted_attempt"
            return result

        emit("order_attempt", "Submitting approved decision", platform=self.platform,
             idempotency_key=attempt, decision_id=decision_id, asset=asset,
             side=decision.side.value, confidence=decision.confidence, dry_run=self.dry_run)
        try:
            order = self.executor.execute(
                asset, decision, bar_time=bar_time,
                stake_multiplier=self.risk.stake_multiplier(),
            )
        except Exception as exc:
            emit("order_error", "Execution raised; outcome needs reconciliation", platform=self.platform,
                 idempotency_key=attempt, decision_id=decision_id, asset=asset, error_type=type(exc).__name__)
            if not self.dry_run:
                self.risk.rm.set_halt("execution_uncertain", platform=self.platform)
            raise
        if decision.context.get("entry_review"):
            order.raw = {**(order.raw or {}), "entry_review": decision.context["entry_review"]}
        raw = order.raw or {}
        emit("order_result", order.message, platform=self.platform, decision_id=decision_id,
             idempotency_key=order.idempotency_key, asset=asset, ok=order.ok, dry_run=order.dry_run,
             entry_price=order.entry_price, stake=order.stake,
             broker_order_id=raw.get("id") or raw.get("order_id"),
             tp_id=raw.get("tp_id"), sl_id=raw.get("sl_id"), exit_mode=raw.get("exit_mode"))
        if not self.dry_run and not order.ok:
            if "submission_uncertain" in order.message:
                if self.platform == "quotex" and raw.get("click_started_at") is not None:
                    from datetime import datetime, timezone
                    self.ledger.record_quotex_uncertainty(attempt, asset=asset, direction=order.direction,
                        stake=order.stake, payout=raw.get("payout"), expiry=raw["expiry"],
                        opened_at=datetime.fromtimestamp(raw["click_started_at"], timezone.utc).isoformat(),
                        reason=decision.reason, decision_id=decision_id)
                self.risk.rm.set_halt("unresolved_order_submission", platform=self.platform)
            elif order.message != "exits_failed":
                self.ledger.finish_order_attempt(attempt, "rejected")
        if not order.ok and order.message == "exits_failed" and order.entry_price and (order.raw or {}).get("amount"):
            from datetime import datetime, timezone
            order.expiry_at = datetime.now(timezone.utc).isoformat()
            self.watcher.register_open(order, asset, decision_reason="exits_failed", decision_id=decision_id)
            self.ledger.finish_order_attempt(attempt, "recorded")
            self.risk.rm.set_halt("protective_exits_failed", platform=self.platform)
            result["status"] = "exits_failed_pending_flatten"
        if order.ok:
            self.watcher.register_open(
                order,
                asset,
                decision_reason=decision.reason,
                decision_id=decision_id,
            )
            if not self.dry_run:
                self.ledger.finish_order_attempt(attempt, "recorded")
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
                payout = float(decision.context.get("payout") or 80) / 100.0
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
                regime=decision.regime.value,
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
        setup_logging(os.getenv("LOG_LEVEL", "INFO"), platform=self.platform)
        write_status(self.platform, state="starting", desk="sentinel", dry_run=self.dry_run)

        if self.replay_csv:
            self._load_replay()
            logger.info("Replay mode CSV=%s assets=%s", self.replay_csv, self.assets)
        elif self.platform == "binance":
            self._ensure_binance()
            if not self.dry_run and not self.replay_csv:
                preflight_binance_demo(self.binance_exchange)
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

        if not self.dry_run:
            self._recover_pending_entries()
            self._sync_daily_risk()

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
        if self.price_move_demo:
            poll = float(self.price_move_demo["poll_seconds"])
        elif self.replay_csv:
            poll = float(self.agents_cfg.get("replay_poll_seconds", 3))
        else:
            poll = float(self.agents_cfg.get("poll_seconds", 15))
        try:
            while True:
                # Reload shared controls before admitting any new entries.
                self.shared = load_shared()
                self.risk.rm.shared_cfg = self.shared
                if self.shared.get("emergency_stop"):
                    self.stop_requested = True
                    logger.warning("emergency_stop: entries blocked; managing existing positions")
                    if self.platform == "binance" and not getattr(self, "_emergency_flatten_done", False):
                        self._emergency_flatten_done = True
                        try:
                            from binance.flatten import flatten_open_from_ledger

                            if self.executor.binance_exchange is not None:
                                flat_res = flatten_open_from_ledger(
                                    self.executor.binance_exchange, self.ledger, "binance"
                                )
                                logger.warning("emergency flatten binance: %s", flat_res)
                        except Exception as exc:  # noqa: BLE001
                            logger.error("emergency flatten failed: %s", exc)
                    write_status(
                        self.platform,
                        state="emergency_stop",
                        alerts=["emergency_stop active — new entries blocked"],
                    )
                if self.price_move_demo and self.shared.get("allow_live_trading"):
                    self.stop_requested = True
                    logger.warning("Demo lock lifted: managing existing demo positions only")
                if self.stop_requested and not self.ledger.list_open_trades(self.platform, exclude_dry_run=True):
                    break
                self.agents_cfg = load_yaml("config/agents.yaml")
                if self.candidates and self.candidates.gate:
                    self.candidates.gate.cfg["kill_switch"] = bool(self.agents_cfg.get("meta_gate", {}).get("kill_switch"))
                self.market.cfg = self.agents_cfg.get("regime", {}) or {}
                self.market.session_cfg = self.agents_cfg.get("session", {}) or {}
                # Pick up dashboard threshold / asset edits without restarting the desk.
                self._refresh_confidence_threshold()
                self._refresh_selected_assets()
                if self.platform == "binance":
                    self.platform_cfg = load_binance()
                    if self.council is not None:
                        self.council.strategy = self.platform_cfg.get("strategy", {})
                    desk_bn = self.agents_cfg.get("platforms", {}).get("binance", {}) or {}
                    self.executor.platform_cfg = {
                        **desk_bn,
                        "exits": self.platform_cfg.get("exits", {}),
                        "hold_minutes": int(desk_bn.get("hold_minutes", 180)),
                    }
                elif self.platform == "exness":
                    desk_ex = self.agents_cfg.get("platforms", {}).get("exness", {}) or {}
                    self.executor.platform_cfg = {
                        **desk_ex,
                        "exits": self.platform_cfg.get("exits", {}),
                        "hold_minutes": int(desk_ex.get("hold_minutes", 120)),
                        "max_notional_usdt": float(desk_ex.get("max_lot") or 0.10),
                        "min_notional_usdt": float(desk_ex.get("max_lot") or 0.10),
                        "stake": float(desk_ex.get("max_lot") or 0.10),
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
                    if self.quotex_feed is not None and not self.price_move_demo:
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
                                primary = self.assets[0]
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
                    # Do not place while UI shows live money. Try the demo page once per stall.
                    allowed, self._qx_live_recover_attempted = quotex_orders_allowed(
                        self.quotex_session,
                        self._qx_live_recover_attempted,
                    )
                    if not allowed:
                        logger.error(
                            "LIVE account in UI — skipping ticks. %s",
                            DEMO_ACCOUNT_RECOVERY,
                        )
                        write_status(
                            self.platform,
                            state="refusing_live_account",
                            desk="sentinel",
                            dry_run=self.dry_run,
                            alerts=[DEMO_ACCOUNT_RECOVERY],
                        )
                        time.sleep(poll)
                        continue

                # If Quotex reports the open chart as unavailable, rotate to another configured pair
                if (
                    self.platform == "quotex"
                    and self.quotex_market is not None
                    and not self.replay_csv
                    and time.time() - getattr(self, "_last_unavail_check", 0.0) > 30
                ):
                    self._last_unavail_check = time.time()
                    try:
                        page = self.quotex_market.page
                        unavailable = bool(
                            page.evaluate(
                                "() => /chart is not\\s+available|cannot show the chart/i.test(document.body.innerText || '')"
                            )
                        )
                        if unavailable:
                            cur = self.quotex_market.detect_active_asset()
                            logger.warning("Quotex chart for %s unavailable - switching pair", cur)
                            for a in self.assets:
                                if str(a).replace("/", "").upper() != cur and self.quotex_market.select_asset(a):
                                    break
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("unavailable-chart check failed: %s", exc)

                # Frozen-feed watchdog: no WS tick for >120 s -> reload the page and re-bind the feed
                if (
                    self.platform == "quotex"
                    and self.quotex_market is not None
                    and self.quotex_feed is not None
                    and not self.replay_csv
                    and time.time() - getattr(self, "_last_stale_check", 0.0) > 30
                ):
                    self._last_stale_check = time.time()
                    try:
                        # Watch the pair we are actually trading, not "any pair" (other pairs may keep ticking)
                        try:
                            active = self.quotex_market.detect_active_asset()
                        except Exception:  # noqa: BLE001
                            active = None
                        age = self.quotex_feed.seconds_since_last_tick(active) if active else None
                        if age is None:
                            age = self.quotex_feed.seconds_since_last_tick()
                        if age is not None and age > 120 and active:
                            for a in self.assets:
                                if str(a).replace("/", "").upper() != str(active).upper():
                                    other = self.quotex_feed.seconds_since_last_tick(a)
                                    if other is not None and other < 60 and self.quotex_market.select_asset(a):
                                        logger.warning("Active pair %s has no ticks for %.0fs - switched to %s", active, age, a)
                                        age = 0.0
                                        break
                        if age is None:
                            self._started_at = getattr(self, "_started_at", time.time())
                            age = time.time() - self._started_at
                        if age > 120 and time.time() - getattr(self, "_last_reload", 0.0) > 300:
                            self._last_reload = time.time()
                            logger.warning("Quotex price feed stale for %.0fs - reloading page", age)
                            emit("alert", f"price feed stale {age:.0f}s - reloading page", platform=self.platform)
                            page = self.quotex_market.page
                            page.reload(wait_until="domcontentloaded", timeout=30000)
                            time.sleep(8)
                            self.quotex_feed.rebind(page, soft_refresh=True)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("stale-feed watchdog failed: %s", exc)
                        if "closed" in str(exc).lower():
                            # Browser/tab was replaced (Chrome restarted): our page handle is dead.
                            # Exit non-zero so systemd restarts the desk and re-attaches to the new tab.
                            logger.error("Quotex page handle is dead - exiting so the service restarts and re-attaches")
                            raise SystemExit(1)

                if self.platform == "binance" and self.trend_rider is not None and not self.replay_csv:
                    try:
                        if not self.price_move_demo or self.trend_rider.state:
                            self.trend_rider.step_all()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("trend rider step failed: %s", exc)

                step_assets = [] if self.stop_requested else list(self.assets)
                if self.validation and not self.validation.snapshot()["accept_entries"]:
                    step_assets = []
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
                    if self.validation and not self.validation.snapshot()["accept_entries"]:
                        break
                    try:
                        out = self.step_asset(asset)
                        gate = out.get("reason") or out.get("status")
                        if self.price_move_demo:
                            gate = out.get("status") or out.get("exec_error") or gate
                            write_status(self.platform, last_signal={
                                **out, "side": out.get("side", Side.FLAT.value),
                                "gate": gate,
                            })
                        logger.info(
                            "%s %s side=%s conf=%.2f gate=%s regime=%s cursor=%s",
                            self.platform,
                            asset,
                            out.get("side"),
                            float(out.get("confidence") or 0),
                            gate,
                            out.get("regime"),
                            self._replay_cursor if self.replay_csv else "-",
                        )
                        emit(
                            "tick",
                            f"{asset} {out.get('side')} conf={float(out.get('confidence') or 0):.2f} gate={gate}",
                            platform=self.platform,
                            asset=asset,
                            side=out.get("side"),
                            confidence=out.get("confidence"),
                            gate=gate,
                            regime=out.get("regime"),
                            cursor=self._replay_cursor if self.replay_csv else None,
                        )
                    except Exception:  # noqa: BLE001
                        logger.exception("step failed for %s", asset)
                        emit("error", f"step failed for {asset}", platform=self.platform, asset=asset)
                settlements = [] if self.dry_run else self.watcher.poll()
                for settlement in settlements:
                    emit("settlement", "Trade outcome recorded", platform=self.platform, **settlement)
                if (self.platform == "quotex" and any(s.get("reconciled_uncertain") for s in settlements)
                        and self.risk.rm.state.halt_reason in {"unresolved_order_submission", "unresolved_quotex_submission"}
                        and not self.ledger.pending_order_attempts(self.platform)):
                    self.risk.rm.clear_halt(platform=self.platform)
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
                    if self.candidates:
                        health["candidate_dropped"] = self.candidates.dropped
                        health["candidate_labels"] = self.candidates.labeled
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
                    mode=("price_move_demo" if self.price_move_demo else
                          "walking_replay" if self.replay_csv else "dry" if self.dry_run else "live_demo"),
                    health=health,
                    alerts=alerts,
                )
                if self.validation:
                    validation = self.validation.snapshot()
                    logger.info("Demo validation %s: %s/%s completed; open=%s entry_stop=%s",
                                self.platform, validation["completed"], validation["target"],
                                validation["open_positions"], validation["stop_entry_reason"])
                    if validation["done"]:
                        break
                if self.stop_requested and not self.ledger.list_open_trades(self.platform, exclude_dry_run=True):
                    break
                if once:
                    break
                time.sleep(poll)
            return 0
        finally:
            if self.candidates:
                self.candidates.close()
            write_status(self.platform, state="stopped", desk="sentinel")
            emit("status", "desk_stopped", platform=self.platform)
            if self.quotex_session:
                self.quotex_session.close()
            try:
                self.ledger.export_csv(self.platform)
            except Exception:  # noqa: BLE001
                pass


DEMO_LOCK_ERROR = (
    "Demo orders require allow_live_trading=false, trading_enabled=true, emergency_stop=false"
)
DEMO_ACCOUNT_RECOVERY = (
    "In Chromium: open balance → select DEMO ACCOUNT, or go to /en/demo-trade"
)


def wants_demo_orders(args: argparse.Namespace) -> bool:
    """Demo orders are the normal start. Replay and --dry-run stay analysis-only."""
    if getattr(args, "replay", None) or getattr(args, "dry_run", False):
        return False
    return True


def demo_start_block_reason(shared: dict) -> str | None:
    if shared.get("allow_live_trading") or not shared.get("trading_enabled") or shared.get("emergency_stop"):
        return DEMO_LOCK_ERROR
    return None


def waiting_for_trigger(agents_cfg: dict, votes: list[Vote]) -> list[str] | None:
    """Voter names when every trigger is flat. None when a trigger already fired."""
    confirm = {
        name
        for name, cfg in (agents_cfg.get("voters") or {}).items()
        if isinstance(cfg, dict) and cfg.get("confirm_only")
    }
    flat: list[str] = []
    for vote in votes:
        if vote.agent in confirm:
            continue
        if vote.side != Side.FLAT and float(vote.confidence or 0) > 0:
            return None
        flat.append(vote.agent)
    return flat or None


def guard_quotex_account(session: Any, attempted: bool) -> tuple[str, bool]:
    """Open the demo trade page once per stall. Stay refused while DEMO is unproven.

    Fail-closed: any exception while reading the account UI refuses trading.
    """
    if session is None:
        return "ok", attempted
    try:
        live = bool(session.is_live_account_ui())
    except Exception as exc:  # noqa: BLE001
        logger.error("Quotex account UI check failed (refusing): %s", exc)
        return "refusing_live_account", attempted
    if not live:
        return "ok", False
    if not attempted:
        attempted = True
        try:
            session._ensure_demo_mode()
        except Exception as exc:  # noqa: BLE001
            logger.error("Quotex demo recovery failed: %s", exc)
        try:
            live = bool(session.is_live_account_ui())
        except Exception as exc:  # noqa: BLE001
            logger.error("Quotex account UI recheck failed (refusing): %s", exc)
            live = True
        if not live:
            logger.info("Quotex demo account confirmed after recovery")
            return "ok", False
    return "refusing_live_account", attempted


def quotex_orders_allowed(session: Any, attempted: bool) -> tuple[bool, bool]:
    state, attempted = guard_quotex_account(session, attempted)
    return state == "ok", attempted


def preflight_quotex_cdp(cfg: dict) -> None:
    session = cfg.get("session") or {}
    endpoint = str(session.get("cdp_url") or "").strip()
    use_cdp = bool(session.get("connect_cdp", False)) or bool(endpoint)
    if not use_cdp:
        return
    endpoint = (endpoint or "http://127.0.0.1:9222").rstrip("/")
    import urllib.request

    try:
        with urllib.request.urlopen(endpoint + "/json/version", timeout=3) as resp:
            ok = getattr(resp, "status", 200) == 200
    except Exception as exc:  # noqa: BLE001
        from shared.os_compat import chrome_launcher_hint

        raise RuntimeError(
            f"Quotex CDP is down at {endpoint}. "
            f"Start Chrome with {chrome_launcher_hint()}, sign in to the demo account, then re-run."
        ) from exc
    if not ok:
        from shared.os_compat import chrome_launcher_hint

        raise RuntimeError(
            f"Quotex CDP is down at {endpoint}. "
            f"Start Chrome with {chrome_launcher_hint()}, sign in to the demo account, then re-run."
        )


def preflight_binance_demo(exchange: Any) -> None:
    try:
        balance = exchange.fetch_balance()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Binance demo access failed: {exc}") from exc
    if not isinstance(balance, dict) or not (balance.get("total") or balance.get("free")):
        raise RuntimeError("Binance demo access failed: empty balance response")
    logger.info("Binance demo preflight ok")


def validate_llm_environment(cfg: dict, platform: str) -> None:
    roles = ["llm"] + (["llm_predictor"] if platform == "quotex" else [])
    keys = {"openai": "OPENAI_API_KEY", "groq": "GROQ_API_KEY", "openrouter": "OPENROUTER_API_KEY"}
    for role in roles:
        settings = cfg.get(role, {})
        if not settings.get("enabled"):
            if role == "llm" and settings.get("require_review"):
                raise ValueError("Required LLM review is disabled")
            continue
        provider = str(os.getenv("LLM_PROVIDER") or settings.get("provider") or "none").lower()
        key = keys.get(provider)
        if key is None or not os.getenv(key):
            raise ValueError(f"{role}: configure a supported provider and its API key before demo startup")


def main() -> int:
    parser = argparse.ArgumentParser(description="Sentinel Desk multi-agent orchestrator")
    parser.add_argument("--platform", choices=["quotex", "binance", "exness"], required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="Analyse only. Do not place demo orders")
    modes.add_argument(
        "--live-demo",
        action="store_true",
        help="Place demo orders (also the default when --dry-run and --replay are omitted)",
    )
    modes.add_argument("--continuous-demo", action="store_true",
                       help="Run the demo trading agent after a five-minute warmup")
    modes.add_argument("--check-agent", action="store_true", help="Test the configured LLM with one sample setup")
    parser.add_argument("--replay", help="OHLCV CSV path for offline/replay mode")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--demo-target", type=int, default=0, help="Forward-demo entry target; stop entries then drain open positions")
    parser.add_argument("--entry-minutes", type=float, default=360)
    parser.add_argument("--max-llm-calls", type=int, default=200)
    parser.add_argument("--learn", action="store_true", help="Run Learner then exit")
    parser.add_argument("--execute-demo", action="store_true",
                        help="Place small operator-controlled demo orders without strategy/LLM selection; Quotex CALL then PUT, Binance BUY then SELL")
    parser.add_argument("--demo-hold-seconds", type=int, default=30,
                        help="Binance maximum hold for --execute-demo (5-120 seconds)")
    args = parser.parse_args()
    if args.continuous_demo:
        if args.execute_demo or args.demo_target or args.once or args.replay or args.learn:
            parser.error("--continuous-demo uses the continuous strategy; omit execute-demo/demo-target/once/replay/learn")
        args.live_demo = True
    load_env()

    if args.check_agent:
        cfg = load_yaml("config/agents.yaml")
        llm_cfg = {**cfg["llm"], "timeout_seconds": cfg["price_move_demo"]["agent"]["review_timeout_seconds"]}
        oracle = LLMOracle(llm_cfg)
        asset, side = ("BTC/USDT", Side.BUY) if args.platform == "binance" else ("EURUSD", Side.CALL)
        market = MarketContext(asset, Regime.UNKNOWN, True, 0, 0, 0, extras={"sample": True, "move_bps": -7})
        review = oracle.review(market, CouncilResult(side, 0.0, [], "synthetic_check"))
        print(f"LLM provider {oracle.provider} | " + (f"unavailable ({review.reason})" if review.abstained else "valid review received"))
        return 1 if review.abstained else 0

    if args.execute_demo:
        if not args.live_demo or args.replay or args.learn or args.once or args.demo_target:
            parser.error("Use --execute-demo with --live-demo only; omit replay/learn/once/demo-target")
        from scripts.demo_execution_test import main as execute_demo
        return execute_demo(["--platform", args.platform, "--live-demo",
                             "--hold-seconds", str(args.demo_hold_seconds)])

    if args.learn:
        cfg = load_yaml("config/agents.yaml")
        print(Learner(cfg).run(args.platform))
        return 0

    if args.live_demo and args.replay:
        parser.error("--live-demo cannot be combined with --replay")
    place_demo = wants_demo_orders(args)
    price_move_demo = False
    if place_demo:
        reason = demo_start_block_reason(load_shared())
        if reason:
            parser.error(reason)
        if args.once:
            parser.error("Demo orders require continuous exit monitoring; omit --once")
        config = load_yaml("config/agents.yaml")
        # price_move_demo is the configured fill path for live-demo (incl. --demo-target).
        # Selective council runs only when price_move_demo is absent from agents.yaml.
        price_move_demo = bool(config.get("price_move_demo"))
        if not price_move_demo:
            try:
                validate_llm_environment(config, args.platform)
            except ValueError as exc:
                parser.error(str(exc))
    dry = not place_demo
    if args.demo_target and (dry or args.replay):
        parser.error("--demo-target requires --live-demo without replay")

    from shared.process_lock import platform_lock
    import signal
    with platform_lock(args.platform):
        desk = Desk(args.platform, dry_run=dry, replay_csv=args.replay, price_move_demo=price_move_demo)
        def request_stop(signum, frame):
            desk.stop_requested = True
            logger.warning("Stop requested: no new entries; waiting for open positions to settle")
        signal.signal(signal.SIGINT, request_stop)
        signal.signal(signal.SIGTERM, request_stop)
        if args.demo_target:
            from agents.demo_validation import DemoValidation
            desk.validation = DemoValidation(desk.ledger, args.platform, args.demo_target,
                                             entry_minutes=args.entry_minutes, max_llm_calls=args.max_llm_calls)
        return desk.run(once=args.once)


if __name__ == "__main__":
    raise SystemExit(main())
