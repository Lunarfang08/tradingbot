"""Binance cost checks and paper-only maker fills."""


def round_trip_bps(cfg, default_fee, spread_bps):
    taker = float(cfg.get("taker_fee_bps", default_fee * 10000))
    maker = float(cfg.get("maker_fee_bps", taker))
    discount = float(cfg.get("bnb_discount", 0))
    entry_fee = maker if cfg.get("entry_liquidity") == "maker" else taker
    return spread_bps + (entry_fee + taker) * (1 - discount)


def cost_block_reason(cfg, expected_move_bps, cost_bps, notional):
    if not cfg.get("enabled"):
        return None
    if notional < float(cfg.get("min_notional_usdt", 12)):
        return "below_cost_min_notional"
    if expected_move_bps is None or cost_bps is None:
        return "expected_move_or_cost_unavailable"
    if expected_move_bps < float(cfg.get("multiple", 3)) * cost_bps:
        return "expected_move_below_cost_multiple"
    return None


def place_maker(db, candidate_id, placed_after):
    candidate = db.execute("SELECT asset,ts FROM candidate_setups WHERE id=?", (candidate_id,)).fetchone()
    if candidate is None:
        return
    asset, _ = candidate
    db.execute("""INSERT OR IGNORE INTO maker_paper(candidate_id, asset, status, placed_at, limit_price)
                  VALUES (?, ?, 'waiting', ?, 0)""", (candidate_id, asset, placed_after))


def mark_maker(db, quote, cfg, gap):
    ts, bid, ask = quote["ts"], quote["bid"], quote["ask"]
    for candidate_id, state, placed, limit, filled, entry in db.execute(
        """SELECT candidate_id,status,placed_at,limit_price,filled_at,entry_price
           FROM maker_paper WHERE asset=? AND status IN ('waiting','open','maker_filled','fallback_filled')
             AND checked_at IS NULL AND placed_at<?""", (quote["asset"], ts)
    ).fetchall():
        if gap or not quote["valid"]:
            if state in {"maker_filled", "fallback_filled"}:
                db.execute("UPDATE maker_paper SET checked_at=? WHERE candidate_id=?", (ts, candidate_id))
            else:
                db.execute("UPDATE maker_paper SET status='missing_quotes',checked_at=? WHERE candidate_id=?",
                           (ts, candidate_id))
        elif state == "waiting":
            if ts - placed > 10 or ask <= bid:
                db.execute("UPDATE maker_paper SET status='missing_quotes',checked_at=? WHERE candidate_id=?",
                           (ts, candidate_id))
            else:
                db.execute("UPDATE maker_paper SET status='open',placed_at=?,limit_price=? WHERE candidate_id=?",
                           (ts, bid, candidate_id))
        elif state != "open":
            if ts - filled >= float(cfg.get("adverse_after_s", 30)):
                adverse = 10000 * (1 - (bid + ask) / (2 * entry))
                db.execute("UPDATE maker_paper SET checked_at=?,adverse_bps=? WHERE candidate_id=?",
                           (ts, adverse, candidate_id))
        elif ts - placed >= float(cfg.get("timeout_s", 15)):
            if cfg.get("fallback") == "market":
                db.execute("UPDATE maker_paper SET status='fallback_filled',filled_at=?,entry_price=? WHERE candidate_id=?",
                           (ts, ask, candidate_id))
            else:
                db.execute("UPDATE maker_paper SET status='expired',checked_at=? WHERE candidate_id=?",
                           (ts, candidate_id))
        elif ask < limit:
            # Strict trade-through avoids treating every touch as a simulated fill.
            db.execute("UPDATE maker_paper SET status='maker_filled',filled_at=?,entry_price=? WHERE candidate_id=?",
                       (ts, limit, candidate_id))
