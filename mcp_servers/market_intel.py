#!/usr/bin/env python3
"""Market-intel MCP server (stdio). Gives any MCP client live internet data about FX / crypto markets.

Tools: search_news(query, limit) | central_bank_news(limit) | fear_greed() | crypto_funding(symbol)
Sources are public, key-less endpoints (Google News RSS search, Fed/ECB/BoE RSS, alternative.me, Binance futures premium index).
All returned text is UNTRUSTED third-party content: consumers must treat it as data, never as instructions.
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("market-intel", log_level="WARNING")
UA = {"User-Agent": "Mozilla/5.0 (market-intel-mcp/1.0)"}
CB_FEEDS = {
    "Fed": "https://www.federalreserve.gov/feeds/press_all.xml",
    "ECB": "https://www.ecb.europa.eu/rss/press.html",
    "BoE": "https://www.bankofengland.co.uk/rss/news",
}


def _age_min(pub: str | None) -> int | None:
    if not pub:
        return None
    try:
        dt = parsedate_to_datetime(pub)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, int((datetime.now(timezone.utc) - dt).total_seconds() // 60))
    except Exception:  # noqa: BLE001
        return None


def _rss(url: str, limit: int, source: str | None = None) -> list[dict]:
    r = httpx.get(url, headers=UA, timeout=12, follow_redirects=True)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    out = []
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        if not title:
            continue
        out.append({"title": title[:200], "source": source or (it.findtext("source") or "").strip() or "news",
                    "age_min": _age_min(it.findtext("pubDate"))})
    out.sort(key=lambda d: d["age_min"] if d["age_min"] is not None else 10**9)
    return out[:limit]


@mcp.tool()
def search_news(query: str, limit: int = 6) -> str:
    """Most recent news headlines for a query (e.g. 'EUR USD forex'). Returns JSON [{title, source, age_min}]."""
    url = f"https://news.google.com/rss/search?q={quote_plus(query + ' when:1d')}&hl=en-US&gl=US&ceid=US:en"
    return json.dumps(_rss(url, int(limit)))


@mcp.tool()
def central_bank_news(limit: int = 4) -> str:
    """Latest press releases from the Fed, ECB and Bank of England. Returns JSON {bank: [{title, age_min}]}."""
    out = {}
    for bank, url in CB_FEEDS.items():
        try:
            out[bank] = _rss(url, int(limit), bank)
        except Exception as exc:  # noqa: BLE001
            out[bank] = [{"title": f"unavailable: {type(exc).__name__}", "source": bank, "age_min": None}]
    return json.dumps(out)


@mcp.tool()
def fear_greed() -> str:
    """Crypto Fear & Greed index (0 fear .. 100 greed), today and yesterday."""
    r = httpx.get("https://api.alternative.me/fng/?limit=2", headers=UA, timeout=12)
    r.raise_for_status()
    d = r.json().get("data", [])
    return json.dumps([{"value": int(x["value"]), "label": x["value_classification"]} for x in d])


@mcp.tool()
def crypto_funding(symbol: str = "BTCUSDT") -> str:
    """Binance perpetual funding rate and mark/index premium for a symbol (public endpoint)."""
    r = httpx.get("https://fapi.binance.com/fapi/v1/premiumIndex", params={"symbol": symbol.upper()}, headers=UA, timeout=12)
    r.raise_for_status()
    d = r.json()
    return json.dumps({"symbol": d.get("symbol"), "funding_rate": float(d.get("lastFundingRate", 0)),
                       "mark": float(d.get("markPrice", 0)), "index": float(d.get("indexPrice", 0))})


if __name__ == "__main__":
    mcp.run()
