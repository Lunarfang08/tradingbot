"""Optional demo Binance depth snapshots and aggregate-trade stream."""
from collections import defaultdict, deque
import asyncio
import logging
import threading
import time

import aiohttp
import ccxt

log = logging.getLogger(__name__)


def depth_features(book):
    bids = [(float(p), float(q)) for p, q, *_ in book["bids"]]
    asks = [(float(p), float(q)) for p, q, *_ in book["asks"]]
    if not bids or not asks or bids[0][0] <= 0 or asks[0][0] < bids[0][0]:
        return {}
    features = {}
    for n in (5, 10):
        if min(len(bids), len(asks)) < n:
            continue
        buy, sell = (sum(q for _, q in side[:n]) for side in (bids, asks))
        if buy + sell > 0:
            features[f"book_{n}"] = (buy - sell) / (buy + sell)
    bid, b_qty = bids[0]
    ask, a_qty = asks[0]
    if b_qty + a_qty > 0:
        microprice = (ask * b_qty + bid * a_qty) / (b_qty + a_qty)
        features["microprice_bps"] = 10000 * (microprice / ((bid + ask) / 2) - 1)
    return features


def taker_imbalance(trades, start_ms, end_ms):
    buy = sell = 0.0
    for trade in trades:
        if start_ms <= int(trade["T"]) <= end_ms:
            volume = float(trade["q"])
            if trade["m"]:
                sell += volume
            else:
                buy += volume
    return (buy - sell) / (buy + sell) if buy + sell else None


class BinanceSnapshot:
    def __init__(self, assets, cfg):
        self.assets = tuple(assets)
        self.exchange = ccxt.binance({"timeout": 2500, "enableRateLimit": True, "options": {"defaultType": "spot"}})
        if cfg.get("use_demo"):
            self.exchange.enable_demo_trading(True)
            self.stream_url = "wss://demo-stream.binance.com/ws"
        elif cfg.get("use_testnet"):
            self.exchange.set_sandbox_mode(True)
            self.stream_url = "wss://stream.testnet.binance.vision/ws"
        else:
            raise ValueError("Binance measurement requires demo or testnet")
        self.cache = {}
        self.flow = {}
        self.stop = threading.Event()
        threading.Thread(target=self._run_depth, name="meta-binance-depth", daemon=True).start()
        threading.Thread(target=self._run_trades, name="meta-binance-trades", daemon=True).start()

    def get(self, asset, cutoff):
        stamp, features = self.cache.get(asset, (0, {}))
        flow_at, flow = self.flow.get(asset, (0, {}))
        return {**(features if 0 <= cutoff - stamp <= 15 else {}),
                **(flow if 0 <= cutoff - flow_at <= 15 else {})}

    def close(self):
        self.stop.set()

    def _run_depth(self):
        while not self.stop.is_set():
            for asset in self.assets:
                if self.stop.is_set():
                    return
                try:
                    symbol = asset.replace("/", "")
                    book = self.exchange.public_get_depth({"symbol": symbol, "limit": 10})
                    features = depth_features(book)
                    stamp = time.time()
                    self.cache[asset] = (stamp, {**features, "depth_at": stamp})
                except Exception as exc:
                    log.debug("Binance measurement unavailable (%s)", type(exc).__name__)
            self.stop.wait(3)

    def _run_trades(self):
        asyncio.run(self._watch_trades())

    async def _watch_trades(self):
        assets = {asset.replace("/", ""): asset for asset in self.assets}
        subscription = {"method": "SUBSCRIBE", "params": [f"{s.lower()}@aggTrade" for s in assets], "id": 1}
        while not self.stop.is_set():
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(connect=5)) as session, \
                        session.ws_connect(self.stream_url, heartbeat=20) as socket:
                    await socket.send_json(subscription)
                    windows = defaultdict(lambda: deque(maxlen=100000))
                    last_id = {}
                    started = int(time.time() * 1000)
                    while not self.stop.is_set():
                        try:
                            trade = await socket.receive_json(timeout=2)
                        except TimeoutError:
                            continue
                        if trade.get("e") != "aggTrade" or trade.get("s") not in assets:
                            continue
                        asset = assets[trade["s"]]
                        now = time.time()
                        end = int(now * 1000)
                        if int(trade["T"]) > end or int(trade["a"]) <= last_id.get(asset, -1):
                            continue
                        last_id[asset] = int(trade["a"])
                        window = windows[asset]
                        window.append(trade)
                        while window and int(window[0]["T"]) < end - 60_000:
                            window.popleft()
                        if end - started >= 60_000 and len(window) < window.maxlen and now - self.flow.get(asset, (0, {}))[0] >= 0.5:
                            self.flow[asset] = (now, {"taker_imbalance": taker_imbalance(window, end - 60_000, end),
                                                      "tick_count": len(window), "agg_trades_at": now})
            except Exception as exc:
                log.debug("Binance trade stream unavailable (%s)", type(exc).__name__)
            finally:
                self.flow.clear()
            await asyncio.sleep(3)
