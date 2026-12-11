"""Default demo orders, Quotex demo recovery, and flat-trigger status."""

from __future__ import annotations

import sys
from argparse import Namespace
from unittest.mock import MagicMock

import pytest

from agents.orchestrator import (
    demo_start_block_reason,
    preflight_binance_demo,
    preflight_quotex_cdp,
    quotex_orders_allowed,
    waiting_for_trigger,
    wants_demo_orders,
)
from agents.types import Side, Vote
from quotex.browser_session import QuotexSession


class FakePage:
    def __init__(self, url, text=""):
        self.url, self._text = url, text

    def evaluate(self, *_a, **_k):
        return self._text


class Session:
    def __init__(self, page):
        self.page = page
        self.navigated = 0

    def is_live_account_ui(self):
        return QuotexSession.is_live_account_ui(self)

    def _ensure_demo_mode(self):
        self.navigated += 1


def test_default_start_places_demo_orders_unless_analysis_only():
    assert wants_demo_orders(Namespace(replay=None, dry_run=False))
    assert wants_demo_orders(Namespace(replay=None, dry_run=True)) is False
    assert wants_demo_orders(Namespace(replay="data/sample.csv", dry_run=False)) is False


def test_demo_start_blocks_live_money_and_disabled_trading():
    assert demo_start_block_reason({"allow_live_trading": True, "trading_enabled": True, "emergency_stop": False})
    assert demo_start_block_reason({"allow_live_trading": False, "trading_enabled": False, "emergency_stop": False})
    assert demo_start_block_reason({"allow_live_trading": False, "trading_enabled": True, "emergency_stop": True})
    assert demo_start_block_reason({"allow_live_trading": False, "trading_enabled": True, "emergency_stop": False}) is None


def _block_default_start(monkeypatch, shared):
    from agents import orchestrator

    monkeypatch.setattr(sys, "argv", ["orchestrator", "--platform", "binance"])
    monkeypatch.setattr(orchestrator, "load_env", lambda: None)
    monkeypatch.setattr(orchestrator, "load_shared", lambda: shared)
    with pytest.raises(SystemExit) as error:
        orchestrator.main()
    assert error.value.code == 2


def test_default_start_exits_when_live_trading_is_unlocked(monkeypatch):
    _block_default_start(
        monkeypatch,
        {"trading_enabled": True, "allow_live_trading": True, "emergency_stop": False},
    )


def test_default_start_exits_when_trading_is_disabled(monkeypatch):
    _block_default_start(
        monkeypatch,
        {"trading_enabled": False, "allow_live_trading": False, "emergency_stop": False},
    )


def test_non_demo_url_navigates_once_and_does_not_place():
    session = Session(FakePage("https://quotex.com/en/trade", "TRADE SUPPORT"))
    place = MagicMock()
    allowed, attempted = quotex_orders_allowed(session, False)
    if allowed:
        place("CALL")
    assert session.navigated == 1
    assert attempted is True
    assert allowed is False
    place.assert_not_called()
    allowed_again, attempted_again = quotex_orders_allowed(session, attempted)
    if allowed_again:
        place("PUT")
    assert session.navigated == 1
    assert attempted_again is True
    place.assert_not_called()


def test_demo_navigation_allows_orders_after_the_page_switches():
    session = Session(FakePage("https://quotex.com/en/trade", "LIVE ACCOUNT"))

    def switch():
        session.navigated += 1
        session.page = FakePage("https://quotex.com/en/demo-trade", "DEMO ACCOUNT")

    session._ensure_demo_mode = switch
    place = MagicMock()
    allowed, attempted = quotex_orders_allowed(session, False)
    if allowed:
        place("CALL")
    assert session.navigated == 1
    assert allowed is True
    assert attempted is False
    place.assert_called_once_with("CALL")


def test_flat_council_names_waiting_for_trigger(tmp_path, monkeypatch):
    from shared import runtime_status

    votes = [
        Vote("rsi_ema_bb", Side.FLAT, 0.0, {"reason": "no_setup"}),
        Vote("mtf_alignment", Side.BUY, 0.85, {}),
        Vote("candle_pattern", Side.FLAT, 0.0, {}),
    ]
    cfg = {"voters": {"mtf_alignment": {"confirm_only": True}}}
    flat = waiting_for_trigger(cfg, votes)
    assert flat == ["rsi_ema_bb", "candle_pattern"]
    assert waiting_for_trigger(cfg, [Vote("rsi_ema_bb", Side.BUY, 0.75, {})]) is None
    monkeypatch.setattr(runtime_status, "STATUS_DIR", tmp_path)
    runtime_status.write_status(
        "binance",
        state="running",
        last_signal={"gate": "waiting_for_trigger", "flat_voters": flat, "side": "FLAT"},
    )
    saved = runtime_status.read_status("binance")
    assert saved["last_signal"]["gate"] == "waiting_for_trigger"
    assert saved["last_signal"]["flat_voters"] == ["rsi_ema_bb", "candle_pattern"]


def test_binance_preflight_fails_on_empty_or_raised_balance():
    class Down:
        def fetch_balance(self):
            raise RuntimeError("keys")

    class Empty:
        def fetch_balance(self):
            return {}

    class Ok:
        def fetch_balance(self):
            return {"total": {"USDT": 0}, "free": {"USDT": 0}}

    with pytest.raises(RuntimeError, match="Binance demo access failed"):
        preflight_binance_demo(Down())
    with pytest.raises(RuntimeError, match="empty balance"):
        preflight_binance_demo(Empty())
    preflight_binance_demo(Ok())


def test_quotex_cdp_preflight_names_a_down_endpoint(monkeypatch):
    import urllib.request

    def refused(*_a, **_k):
        raise OSError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", refused)
    with pytest.raises(RuntimeError, match="Quotex CDP is down at http://127.0.0.1:9222"):
        preflight_quotex_cdp({"session": {"connect_cdp": True, "cdp_url": "http://127.0.0.1:9222"}})
