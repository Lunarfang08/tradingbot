import pytest

from shared.risk_ssot import RiskConfigMismatch, assert_platform_risk_aligned


def test_quotex_aligned_passes():
    agents = {
        "risk": {
            "daily_loss_limit_usd": 5,
            "daily_trade_limit": 30,
            "consecutive_loss_stop": 3,
            "min_payout_percent": 80,
        },
        "platforms": {"quotex": {"stake": 1.0}},
    }
    plat = {
        "risk": {
            "daily_loss_limit_usd": 5,
            "daily_trade_limit": 30,
            "consecutive_loss_stop": 3,
        },
        "payout_filter": {"min_payout_percent": 80},
        "stake": {"fixed_amount": 1.0},
    }
    assert_platform_risk_aligned("quotex", agents, plat)


def test_quotex_mismatch_raises():
    agents = {
        "risk": {
            "daily_loss_limit_usd": 5,
            "daily_trade_limit": 30,
            "consecutive_loss_stop": 3,
            "min_payout_percent": 80,
        },
        "platforms": {"quotex": {"stake": 1.0}},
    }
    plat = {
        "risk": {
            "daily_loss_limit_usd": 20,
            "daily_trade_limit": 30,
            "consecutive_loss_stop": 3,
        },
        "payout_filter": {"min_payout_percent": 80},
        "stake": {"fixed_amount": 1.0},
    }
    with pytest.raises(RiskConfigMismatch):
        assert_platform_risk_aligned("quotex", agents, plat)
