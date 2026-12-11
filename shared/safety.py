"""Hard safety gates: demo/testnet only until owner explicitly allows live."""

from __future__ import annotations

from typing import Any


class LiveTradingBlocked(RuntimeError):
    pass


def assert_demo_only(shared: dict[str, Any], platform_cfg: dict[str, Any], platform: str) -> None:
    """Raise if config tries to leave demo/testnet while allow_live_trading is false."""
    if shared.get("allow_live_trading", False):
        return

    if platform == "quotex":
        mode = str(platform_cfg.get("account_mode", "demo")).lower()
        if mode in {"real", "live"}:
            raise LiveTradingBlocked(
                "Quotex real/live trading is BLOCKED. "
                "Keep account_mode: demo until the owner explicitly enables allow_live_trading."
            )
    elif platform == "binance":
        use_demo = bool(platform_cfg.get("use_demo", False))
        use_testnet = bool(platform_cfg.get("use_testnet", False))
        # Demo Trading (demo.binance.com) and classic Spot Testnet are both fake money.
        if not use_demo and not use_testnet:
            raise LiveTradingBlocked(
                "Binance live trading is BLOCKED. "
                "Keep use_demo: true or use_testnet: true until the owner enables allow_live_trading."
            )
    elif platform == "exness":
        # EA should only be attached to demo accounts until allowed
        if str(platform_cfg.get("account_mode", "demo")).lower() in {"real", "live"}:
            raise LiveTradingBlocked(
                "Exness real trading is BLOCKED until allow_live_trading is enabled."
            )


def assert_demo_exchange(exchange) -> None:
    """Check the actual private Spot endpoint, not just a YAML flag."""
    from urllib.parse import urlparse
    urls = getattr(exchange, "urls", {})
    api = urls.get("api", {}) if isinstance(urls, dict) else {}
    private = api.get("private", "") if isinstance(api, dict) else ""
    if urlparse(str(private)).hostname not in {"demo-api.binance.com", "testnet.binance.vision"}:
        raise LiveTradingBlocked("Refusing order: Binance private endpoint is not demo/testnet")
