"""Record decoded OTC price ticks from an existing Quotex demo browser."""
import argparse
from collections import deque
import csv
from pathlib import Path
import time
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

from quotex.feed import QuotexFeed
from shared.config_loader import load_quotex, load_shared
from shared.safety import assert_demo_only


def record_ticks(page, output, seconds):
    seen, order = set(), deque(maxlen=10_000)

    def record(asset, ts, price):
        key = asset, ts, price
        if not asset.endswith("_OTC") or key in seen:
            return
        if len(order) == order.maxlen:
            seen.remove(order[0])
        order.append(key)
        seen.add(key)
        output.writerow((asset, ts, time.time(), price))

    feed = QuotexFeed(page, tick_sink=record)
    feed.attach()
    deadline = time.monotonic() + seconds
    while (remaining := deadline - time.monotonic()) > 0:
        page.wait_for_timeout(min(1000, remaining * 1000))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cdp", default="http://127.0.0.1:9222")
    parser.add_argument("--seconds", type=int, default=3600)
    parser.add_argument("--output", type=Path, default=Path("logs/otc_ticks.csv"))
    args = parser.parse_args()
    if args.seconds < 1:
        parser.error("--seconds must be positive")
    assert_demo_only(load_shared(), load_quotex(), "quotex")
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(args.cdp)
        page = next((p for context in browser.contexts for p in context.pages
                     if urlparse(p.url).hostname in {"quotex.com", "www.quotex.com", "qxbroker.com", "www.qxbroker.com"}
                     and "/demo-trade" in urlparse(p.url).path), None)
        if page is None:
            parser.error("Open the Quotex demo trading page in the dedicated Chrome window first")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("a+", newline="", buffering=1) as stream:
            writer = csv.writer(stream)
            if stream.tell() == 0:
                writer.writerow(("asset", "event_ts", "received_ts", "price"))
            record_ticks(page, writer, args.seconds)


if __name__ == "__main__":
    main()
