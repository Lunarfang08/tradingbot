"""Single source of truth for desk risk: agents.yaml wins; platform YAML must match."""

from __future__ import annotations

from typing import Any


class RiskConfigMismatch(RuntimeError):
    pass


def _f(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _i(v: Any) -> int | None:
    if v is None:
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def expected_risk_from_agents(agents_cfg: dict[str, Any], platform: str) -> dict[str, Any]:
    risk = dict(agents_cfg.get("risk") or {})
    plat = (agents_cfg.get("platforms") or {}).get(platform) or {}
    out = {
        "daily_loss_limit_usd": _f(risk.get("daily_loss_limit_usd")),
        "daily_trade_limit": _i(risk.get("daily_trade_limit")),
        "consecutive_loss_stop": _i(risk.get("consecutive_loss_stop")),
        "min_payout_percent": _f(risk.get("min_payout_percent")),
    }
    if platform == "quotex":
        stake = plat.get("stake")
        if stake is None:
            stake = ((agents_cfg.get("price_move_demo") or {}).get("agent") or {}).get("stake")
        out["stake"] = _f(stake)
    if platform == "binance":
        out["min_notional_usdt"] = _f(plat.get("min_notional_usdt"))
        out["max_notional_usdt"] = _f(plat.get("max_notional_usdt"))
    return out


def assert_platform_risk_aligned(
    platform: str,
    agents_cfg: dict[str, Any],
    platform_cfg: dict[str, Any],
) -> None:
    """Fail startup when platform YAML disagrees with agents.yaml desk risk knobs."""
    expected = expected_risk_from_agents(agents_cfg, platform)
    plat_risk = platform_cfg.get("risk") or {}
    errors: list[str] = []

    if platform == "quotex":
        got_loss = _f(plat_risk.get("daily_loss_limit_usd"))
        if expected["daily_loss_limit_usd"] is not None and got_loss != expected["daily_loss_limit_usd"]:
            errors.append(
                f"daily_loss_limit_usd agents={expected['daily_loss_limit_usd']} quotex.yaml={got_loss}"
            )
        got_trades = _i(plat_risk.get("daily_trade_limit"))
        if expected["daily_trade_limit"] is not None and got_trades != expected["daily_trade_limit"]:
            errors.append(
                f"daily_trade_limit agents={expected['daily_trade_limit']} quotex.yaml={got_trades}"
            )
        got_consec = _i(plat_risk.get("consecutive_loss_stop"))
        if expected["consecutive_loss_stop"] is not None and got_consec != expected["consecutive_loss_stop"]:
            errors.append(
                f"consecutive_loss_stop agents={expected['consecutive_loss_stop']} quotex.yaml={got_consec}"
            )
        payout = _f((platform_cfg.get("payout_filter") or {}).get("min_payout_percent"))
        if expected["min_payout_percent"] is not None and payout != expected["min_payout_percent"]:
            errors.append(
                f"min_payout_percent agents={expected['min_payout_percent']} quotex.yaml={payout}"
            )
        stake = _f((platform_cfg.get("stake") or {}).get("fixed_amount"))
        if expected.get("stake") is not None and stake != expected["stake"]:
            errors.append(f"stake agents={expected['stake']} quotex.yaml={stake}")

    if platform == "binance":
        got_trades = _i(plat_risk.get("daily_trade_limit"))
        if expected["daily_trade_limit"] is not None and got_trades != expected["daily_trade_limit"]:
            errors.append(
                f"daily_trade_limit agents={expected['daily_trade_limit']} binance.yaml={got_trades}"
            )
        got_consec = _i(plat_risk.get("consecutive_loss_stop"))
        if expected["consecutive_loss_stop"] is not None and got_consec != expected["consecutive_loss_stop"]:
            errors.append(
                f"consecutive_loss_stop agents={expected['consecutive_loss_stop']} binance.yaml={got_consec}"
            )
        got_usd = _f(plat_risk.get("daily_loss_limit_usd"))
        if expected["daily_loss_limit_usd"] is not None and got_usd is not None and got_usd != expected["daily_loss_limit_usd"]:
            errors.append(
                f"daily_loss_limit_usd agents={expected['daily_loss_limit_usd']} binance.yaml={got_usd}"
            )
        pos = platform_cfg.get("position") or {}
        for key in ("min_notional_usdt", "max_notional_usdt"):
            exp = expected.get(key)
            got = _f(pos.get(key))
            if exp is not None and got is not None and got != exp:
                errors.append(f"{key} agents={exp} binance.yaml={got}")

    if errors:
        raise RiskConfigMismatch(
            "Risk config mismatch — agents.yaml is the desk source of truth. "
            "Align platform YAML or update agents.yaml. " + "; ".join(errors)
        )
