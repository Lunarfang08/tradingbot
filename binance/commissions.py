"""Spot commissions from order fills, valued in the pair's quote currency."""
import math


def fill_commissions(exchange, symbol, order):
    """Return receipt details, or None when the complete fee is unavailable."""
    try:
        base, quote = symbol.split("/")
        fills = (order.get("info") or {}).get("fills")
        if not fills:
            if not order.get("id"):
                return None
            trades = exchange.fetch_my_trades(symbol, params={"orderId": order["id"]})
            fills = [t["info"] for t in trades if str(t.get("order")) == str(order["id"])]
        if not fills or not math.isclose(sum(float(f["qty"]) for f in fills),
                                          float(order["filled"]), rel_tol=1e-8):
            return None
        details = []
        for f in fills:
            currency = f["commissionAsset"]
            fee = float(f["commission"])
            if not math.isfinite(fee) or fee < 0:
                return None
            rate = 1.0
            valuation = "quote"
            if fee and currency == base:
                rate, valuation = float(f["price"]), "fill_price"
            elif fee and currency != quote:
                stamp = int(f.get("time") or order["timestamp"])
                minute = stamp // 60000 * 60000
                bar = exchange.fetch_ohlcv(f"{currency}/{quote}", "1m", since=minute, limit=1)[0]
                if bar[0] != minute:
                    return None
                rate, valuation = float(bar[1]), "fill_minute_open"
            if not math.isfinite(rate) or rate <= 0:
                return None
            details.append({"asset": currency, "amount": fee, "quote_value": fee * rate,
                            "valuation": valuation})
        return details
    except Exception:
        # A missing fee receipt must never interrupt protection or provoke another sell.
        return None
