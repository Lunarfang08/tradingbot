from __future__ import annotations

import pytest

from shared.safety import LiveTradingBlocked, assert_demo_only


def test_quotex_real_mode_is_blocked_while_live_is_locked():
    with pytest.raises(LiveTradingBlocked):
        assert_demo_only({"allow_live_trading": False}, {"account_mode": "real"}, "quotex")


def test_quotex_demo_mode_is_allowed():
    assert_demo_only({"allow_live_trading": False}, {"account_mode": "demo"}, "quotex")


def test_binance_without_demo_or_testnet_is_blocked():
    with pytest.raises(LiveTradingBlocked):
        assert_demo_only({"allow_live_trading": False}, {"use_demo": False, "use_testnet": False}, "binance")


def test_binance_demo_is_allowed():
    assert_demo_only({"allow_live_trading": False}, {"use_demo": True, "use_testnet": False}, "binance")


def test_exness_real_mode_is_blocked():
    with pytest.raises(LiveTradingBlocked):
        assert_demo_only({"allow_live_trading": False}, {"account_mode": "live"}, "exness")


def test_owner_flag_is_the_only_way_past_the_gate():
    # This documents the current behaviour: the gate is a single switch in shared.yaml.
    # Keep allow_live_trading: false unless the project owner authorises live trading.
    assert_demo_only({"allow_live_trading": True}, {"account_mode": "real"}, "quotex")


def test_shared_config_keeps_live_locked():
    from shared.config_loader import load_shared

    assert load_shared().get("allow_live_trading") is False
