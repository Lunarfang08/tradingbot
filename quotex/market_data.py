"""Market data helpers for Quotex.

Primary path for live trading: read payout from the Quotex UI and use OHLCV
provided by a candle source (chart scrape adapter or offline CSV for backtests).

Quotex does not expose an official candle API. For Stage A backtests we replay
CSV OHLCV. For live, the bot can ingest candles from `CandleStore` which the
browser session or an external feed updates.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parents[1]


class CandleStore:
    """In-memory OHLCV store keyed by asset symbol."""

    def __init__(self):
        self._data: dict[str, pd.DataFrame] = {}

    def update(self, asset: str, df: pd.DataFrame) -> None:
        need = {"open", "high", "low", "close"}
        if not need.issubset(df.columns):
            raise ValueError(f"OHLCV missing columns: {need - set(df.columns)}")
        self._data[asset] = df.copy()

    def get(self, asset: str, min_bars: int = 50) -> pd.DataFrame | None:
        df = self._data.get(asset)
        if df is None or len(df) < min_bars:
            return None
        return df.copy()

    def load_csv(self, asset: str, path: Path | str) -> pd.DataFrame:
        p = Path(path)
        if not p.is_absolute():
            p = ROOT / p
        df = pd.read_csv(p)
        # normalize column names
        cols = {c.lower(): c for c in df.columns}
        rename = {}
        for want in ("open", "high", "low", "close", "volume", "timestamp", "time", "date"):
            for c in df.columns:
                if c.lower() == want:
                    rename[c] = want if want not in ("time", "date") else "timestamp"
        df = df.rename(columns=rename)
        if "timestamp" in df.columns:
            df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
            df = df.set_index("timestamp")
        self.update(asset, df)
        return df


def parse_payout_text(text: str) -> float | None:
    if not text:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*%", text)
    if not m:
        m = re.search(r"(\d+(?:[.,]\d+)?)", text)
    if not m:
        return None
    return float(m.group(1).replace(",", "."))


class QuotexMarketData:
    def __init__(self, page, cfg: dict[str, Any], store: CandleStore | None = None):
        self.page = page
        self.cfg = cfg
        self.selectors = cfg.get("selectors", {})
        self.store = store or CandleStore()

    def read_payout_percent(self) -> float | None:
        sel = self.selectors.get("payout_label", ".section-deal__profit, .payout")
        try:
            loc = self.page.locator(sel)
            if loc.count() == 0:
                return None
            text = loc.first.inner_text(timeout=3000)
            return parse_payout_text(text)
        except Exception as exc:  # noqa: BLE001
            logger.debug("payout read failed: %s", exc)
            return None

    def select_asset(self, asset: str) -> bool:
        """Best-effort asset selection via search box. Returns False if UI not found."""
        search = self.selectors.get("asset_search", 'input[type="search"]')
        try:
            box = self.page.locator(search)
            if box.count() == 0:
                logger.warning("Asset search box not found — select %s manually", asset)
                return False
            box.first.click()
            box.first.fill(asset)
            self.page.wait_for_timeout(800)
            # click first result containing asset name
            result = self.page.locator(f"text={asset}").first
            result.click(timeout=5000)
            self.page.wait_for_timeout(1000)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("Could not select asset %s: %s", asset, exc)
            return False

    def candles(self, asset: str, min_bars: int = 50) -> pd.DataFrame | None:
        return self.store.get(asset, min_bars=min_bars)
