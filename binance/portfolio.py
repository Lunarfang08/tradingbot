"""Balance, position sizing, duplicate-order guard."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


class Portfolio:
    def __init__(self, exchange, cfg: dict[str, Any]):
        self.exchange = exchange
        self.cfg = cfg
        self._last_bar_keys: set[str] = set()

    def free_usdt(self) -> float:
        bal = self.exchange.fetch_balance()
        free = bal.get("USDT", {}).get("free") or bal.get("free", {}).get("USDT") or 0
        return float(free)

    def position_notional(self, free_usdt: float) -> float:
        pos = self.cfg.get("position", {}) or {}
        pct = float(pos.get("risk_percent_of_balance", 0.5))
        notional = max(0.0, free_usdt * (pct / 100.0))
        min_n = float(pos.get("min_notional_usdt", 12))
        max_n = float(pos.get("max_notional_usdt", 30))
        return max(min_n, min(max_n, notional))

    def open_positions_count(self, pairs: list[str]) -> int:
        count = 0
        for symbol in pairs:
            try:
                base = symbol.split("/")[0]
                bal = self.exchange.fetch_balance()
                free = float(bal.get(base, {}).get("free") or 0)
                if free > 0:
                    count += 1
            except Exception as exc:  # noqa: BLE001
                logger.debug("position check %s: %s", symbol, exc)
        return count

    def seen_bar(self, key: str) -> bool:
        if key in self._last_bar_keys:
            return True
        self._last_bar_keys.add(key)
        return False
