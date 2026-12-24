"""Forward-only paper comparisons on the demo desk's own quotes (never submits orders)."""
from collections import deque
from dataclasses import dataclass
import json
import math
from datetime import datetime, timezone

from agents.meta.labels import outcome


@dataclass
class Excursion:
    key: str
    side: str
    move: float
    minute: int
    confirmed: bool = False
    previous_close: float | None = None
    confirming_close: float | None = None
    review: tuple | None = None


class ReversalSignal:
    """One setup per move outside the neutral band, confirmed by a completed minute."""
    def __init__(self):
        self.minute = None
        self.last = self.previous_close = None
        self.setups = {}
        self.armed = set()
        self.completed_bid_highs = deque(maxlen=15)
        self.bid_high = None

    def tick(self, asset, stamp, price, move, threshold, binary, *, bid=None):
        minute = int(stamp // 60)
        prior = self.previous_close
        completed = self.last
        closed_move = None
        if self.minute != minute:
            if self.previous_close is not None and self.minute == minute - 1:
                closed_move = self.last - self.previous_close
            self.previous_close = self.last
            if self.minute == minute - 1 and self.bid_high is not None:
                self.completed_bid_highs.append(self.bid_high)
            else:
                self.completed_bid_highs.clear()
            self.bid_high = None
        if bid is not None and math.isfinite(bid) and bid > 0:
            self.bid_high = max(self.bid_high or bid, bid)
        self.minute, self.last = minute, price
        triggered = None
        if closed_move:
            setup = self.setups.get(1 if closed_move < 0 else -1)
            if setup and not setup.confirmed and 0 < minute - setup.minute <= 2:
                setup.confirmed = True
                setup.review = None
                setup.previous_close, setup.confirming_close = prior, completed
                triggered = setup
        zone = 0 if move is None or abs(move) < threshold else (1 if move > 0 else -1)
        if zone == 0:
            self.armed.clear()
        if zone and zone not in self.armed and (binary or zone < 0):
            side = "PUT" if zone > 0 else ("CALL" if binary else "BUY")
            self.armed.add(zone)
            self.setups[zone] = Excursion(f"{asset}/{side}/{stamp:.6f}", side, move, minute)
        return triggered


    @property
    def reclaimable_bid(self):
        if len(self.completed_bid_highs) == self.completed_bid_highs.maxlen:
            return max(self.completed_bid_highs)
        return None


class PaperComparison:
    def __init__(self, ledger, platform, config, backtest, loss_limit):
        self.ledger = ledger
        self.platform = platform
        self.binary = platform == "quotex"
        self.stake = config["stake"] if self.binary else config["max_notional_usdt"]
        self.hold = (int(config.get("expiry", "1m").removesuffix("m")) if self.binary else config["hold_minutes"]) * 60
        self.stop = config.get("exits", {}).get("stop_loss_percent", 1) / 100
        self.take = config.get("exits", {}).get("take_profit_percent", 1.5) / 100
        self.fee = float(backtest.get("fee_rate", 0))
        self.slip = float(backtest.get("slippage_bps", 0)) / 10000
        self.loss_limit = loss_limit
        with ledger._connect() as db:
            self.opens = [dict(r) for r in db.execute(
                "SELECT * FROM demo_paper WHERE platform=? AND result='open'", (platform,))]
        self.last = {}

    def mark(self, asset, now, price, bid, source):
        previous = self.last.get(asset)
        self.last[asset] = (now, price, source)
        for row in self.opens.copy():
            if row["asset"] != asset:
                last_seen = self.last.get(row["asset"])
                if now - (last_seen[0] if last_seen else row["opened"]) <= 15:
                    continue
                with self.ledger._connect() as db:
                    db.execute("UPDATE demo_paper SET closed=?,result='missing_quotes' WHERE id=? AND result='open'",
                               (now, row["id"]))
                self.opens.remove(row)
                continue
            basis = row["entry"]
            age = now - row["opened"]
            gap = previous is None or now - previous[0] > 15 or source != previous[2]
            label = outcome(binary=self.binary, age=age, hold=self.hold, direction=row["side"],
                            entry=basis, stake=row["stake"], payout=row["payout"], price=price, bid=bid,
                            previous_price=previous[1] if previous else price, gap=gap, stop=self.stop,
                            take=self.take, fee=self.fee, slip=self.slip)
            if label is None:
                continue
            result, pnl = label
            with self.ledger._connect() as db:
                db.execute("UPDATE demo_paper SET closed=?,result=?,pnl=? WHERE id=? AND result='open'",
                           (now, result, pnl, row["id"]))
            self.opens.remove(row)

    def opportunity(self, asset, side, now, key, **evidence):
        with self.ledger._connect() as db:
            db.execute("""INSERT INTO demo_opportunities VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(setup_key) DO UPDATE SET evidence_json =
                           json_patch(demo_opportunities.evidence_json, excluded.evidence_json)""",
                       (key, self.platform, asset, side, now, json.dumps(evidence)))

    def enter(self, arm, asset, side, now, ask, payout, setup_key, *, skip=False):
        peers = [r for r in self.opens if r["arm"] == arm]
        if arm not in {"veto", "v2_llm_model", "v2_llm_rules"} and (len(peers) >= (2 if self.binary else 1)
                or any(r["asset"] == asset and r["side"] == side for r in peers)):
            return
        price = ask if self.binary else ask * (1 + self.slip)
        midnight = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        with self.ledger._connect() as db:
            if arm not in {"veto", "v2_llm_model", "v2_llm_rules"} and self.loss_limit > 0:
                daily = db.execute("SELECT coalesce(sum(pnl),0) FROM demo_paper WHERE platform=? AND arm=? AND closed>=?",
                                   (self.platform, arm, midnight.timestamp())).fetchone()[0]
                if daily <= -self.loss_limit:
                    return
            row = dict(platform=self.platform, asset=asset, side=side, arm=arm, opened=now, entry=price,
                       stake=self.stake, payout=payout, setup_key=setup_key)
            cur = db.execute("""INSERT OR IGNORE INTO demo_paper(platform,asset,side,arm,opened,entry,stake,payout,
                             setup_key,result,closed,pnl) VALUES(:platform,:asset,:side,:arm,:opened,:entry,:stake,
                             :payout,:setup_key,:result,:closed,:pnl)""",
                             {**row, "result": "skipped" if skip else "open",
                              "closed": now if skip else None, "pnl": 0 if skip else None})
            if cur.rowcount:
                if not skip:
                    self.opens.append({**row, "id": cur.lastrowid})
                return True
        return False
