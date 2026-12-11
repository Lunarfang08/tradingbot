"""MarketIntel - background worker that gathers the most recent internet data through MCP tools and keeps a short,
cached brief per asset for the LLM Predictor.

Everything it returns is UNTRUSTED third-party text (headlines, feeds). It is passed to the LLM as clearly labelled
data; the LLM can only answer CALL/PUT/NONE, so a hostile headline cannot trigger any action beyond a trade call that
still passes every risk gate. Any additional MCP server can be plugged in via config (servers + extra_calls).
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

from agents.mcp_client import McpToolbox

logger = logging.getLogger(__name__)
for noisy in ("mcp", "httpx", "httpcore"):
    logging.getLogger(noisy).setLevel(logging.WARNING)


class MarketIntel:
    def __init__(self, cfg: dict[str, Any] | None = None, toolbox: McpToolbox | None = None):
        cfg = cfg or {}
        self.cfg = cfg
        self.refresh = float(cfg.get("refresh_seconds", 300))
        self.assets: dict[str, dict] = {str(k).upper().replace("/", ""): v for k, v in (cfg.get("assets") or {}).items()}
        self.toolbox = toolbox or McpToolbox(cfg.get("servers"))
        self._brief: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._warned: set[str] = set()

    # ---------- public ----------
    def start(self) -> None:
        if self._thread is None and self.cfg.get("enabled", False):
            self._thread = threading.Thread(target=self._loop, name="market-intel", daemon=True)
            self._thread.start()

    def brief(self, asset: str) -> dict | None:
        with self._lock:
            return self._brief.get(str(asset).upper().replace("/", "").replace("_OTC", ""))

    # ---------- internals ----------
    def _loop(self) -> None:
        while True:
            for asset in list(self.assets):
                try:
                    self.refresh_asset(asset)
                except Exception as exc:  # noqa: BLE001
                    self._warn_once(asset, f"intel refresh failed: {exc}")
            time.sleep(self.refresh)

    def _warn_once(self, key: str, msg: str) -> None:
        if key not in self._warned:
            self._warned.add(key)
            logger.warning(msg)

    def _json(self, server: str, tool: str, args: dict | None = None) -> Any:
        try:
            return json.loads(self.toolbox.call(server, tool, args or {}))
        except Exception as exc:  # noqa: BLE001
            self._warn_once(f"{server}.{tool}", f"MCP {server}.{tool} failed: {type(exc).__name__}: {str(exc)[:80]}")
            return None

    def refresh_asset(self, asset: str) -> dict:
        spec = self.assets.get(asset, {})
        heads: list[dict] = []
        seen: set[str] = set()
        for q in spec.get("queries", []):
            for h in self._json("market_intel", "search_news", {"query": q, "limit": int(self.cfg.get("headlines_per_query", 5))}) or []:
                key = h.get("title", "")[:60].lower()
                if key and key not in seen:
                    seen.add(key)
                    heads.append(h)
        heads.sort(key=lambda h: h.get("age_min") if h.get("age_min") is not None else 10**9)
        brief: dict[str, Any] = {"fetched_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                 "headlines": [f"{h.get('age_min', '?')}m ago | {h.get('source', '')} | {h.get('title', '')}" for h in heads[:8]]}
        if self.cfg.get("central_banks", True):
            cb = self._json("market_intel", "central_bank_news", {"limit": 3}) or {}
            recent = [f"{bank} {x.get('age_min')}m ago: {x.get('title')}" for bank, items in cb.items() for x in items
                      if x.get("age_min") is not None and x["age_min"] < 1440]
            if recent:
                brief["central_banks_last_24h"] = recent[:6]
        extras = []
        for call in self.cfg.get("extra_calls") or []:          # any other MCP server/tool the owner configured
            try:
                out = self.toolbox.call(call["server"], call["tool"], call.get("args") or {})
                extras.append(out[:600])
            except Exception as exc:  # noqa: BLE001
                self._warn_once(f"extra:{call.get('server')}.{call.get('tool')}", f"extra MCP call failed: {exc}")
        if extras:
            brief["extra"] = extras
        with self._lock:
            self._brief[asset] = brief
        logger.info("market intel refreshed %s: %d headlines", asset, len(brief["headlines"]))
        return brief
