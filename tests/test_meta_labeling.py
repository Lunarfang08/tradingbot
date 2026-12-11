import csv
from datetime import datetime, timezone
from io import StringIO
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from threadpoolctl import threadpool_limits

from agents.market_sentinel import MarketSentinel
from agents.meta.costs import cost_block_reason, mark_maker, round_trip_bps
from agents.meta.dashboard import gate_comparison
from agents.meta.evaluation import dataset, select_policy, walk_forward
from agents.meta.features import NUMERIC, snapshot
from agents.meta.gate import MetaGate
from agents.meta.labels import outcome
from agents.meta.market_data import depth_features, taker_imbalance
from agents.meta.model import fit_logistic, score_frame, score_one
from agents.meta.recorder import CandidateRecorder, SCHEMA
from quotex.feed import QuotexFeed
from scripts.llm_veto_audit import report as veto_report
from scripts.maker_paper_report import report as maker_report
from scripts.otc_edge_study import adjust_bh, report as otc_report, study
from scripts.record_otc_ticks import record_ticks
from scripts.train_meta_model import train_platform
from scripts.train_voter_stack import stack, voter_dataset
from shared.ledger import Ledger


def test_future_ticks_and_forming_minute_cannot_change_features():
    ts = 1800.0
    quotes = [(float(t), 100 + t / 10_000, "ticker") for t in range(0, 1801, 5)]
    params = dict(sentinel=MarketSentinel({}), asset="EURUSD", prior=[False, False, True], inputs={"move_bps": 9})
    current = snapshot(quotes, ts, quotes[-1][1], **params)
    future = snapshot(quotes + [(ts + 0.01, 999, "ticker"), (ts + 65, 0.01, "ticker")],
                      ts, quotes[-1][1], **params)
    assert current == future
    assert current["tick_count"] == 12
    assert current["loss_streak"] == 2
    assert current["atr_bps"] > 0


def test_labels_expiry_tie_and_binance_after_costs():
    args = dict(binary=True, age=60, hold=60, direction="PUT", entry=10, stake=1, payout=80, price=9,
                bid=9, previous_price=10, gap=False, stop=.01, take=.03, fee=.001, slip=0)
    assert outcome(**args) == ("expiry", .8)
    assert outcome(**{**args, "price": 10}) == ("expiry", 0)
    assert outcome(**{**args, "age": 59.9}) is None
    assert outcome(**{**args, "age": 63.1}) == ("missing_quotes", None)
    result, pnl = outcome(**{**args, "binary": False, "age": 3, "hold": 600, "stake": 12,
                             "price": 10.4, "bid": 10.3})
    assert result == "take_profit"
    assert pnl == pytest.approx(12 * 1.03 * .999 - 12 * 1.001)


def test_queue_logs_skipped_candidate_and_labels_on_later_quotes(tmp_path):
    ledger = Ledger(tmp_path / "meta.db")
    paper = SimpleNamespace(binary=True, hold=60, stop=.01, take=.02, stake=1, fee=0, slip=0)
    recorder = CandidateRecorder(ledger, "quotex", paper, MarketSentinel({}), {})
    recorder.quote(asset="EURUSD_OTC", ts=1000, price=10, bid=10, ask=10, source="websocket", valid=True)
    candidate_id, score = recorder.candidate(asset="EURUSD_OTC", ts=1000, price=10, bid=10, ask=10,
                                            source="websocket", valid=True, direction="PUT", payout=80,
                                            inputs={"payout": 80})
    recorder.finish(candidate_id, decision_taken=0, skip_reason="already_open", decision_id=None,
                    attempt_key=None, review="advisory_veto", review_confidence=.85, review_at=1001,
                    execution=None, eligible=0, gated=0, cost_blocked=0, p_win=None, review_reused=0,
                    maker_eligible=0, llm_regime="range", would_gate=None)
    for ts in range(1005, 1066, 5):
        recorder.quote(asset="EURUSD_OTC", ts=ts, price=9, bid=9, ask=9, source="websocket", valid=True)
    recorder.close()
    assert score is None and recorder.dropped == 0
    assert dataset(ledger.path, "quotex").iloc[0].skip_reason == "already_open"
    with ledger._connect() as db:
        row = db.execute("SELECT label_source,entry_at,end_at,pnl FROM candidate_labels").fetchone()
        reviewed = db.execute("SELECT entry_at,end_at,pnl FROM candidate_review_labels").fetchone()
    assert tuple(row) == ("hypothetical", 1000, 1060, .8)
    assert tuple(reviewed) == (1005, 1065, 0)
    assert "Advisory veto" in veto_report(ledger.path)


def test_walk_forward_purges_label_time_and_keeps_timestamp_groups():
    ts = np.repeat(np.arange(100) * 120., 2)
    frame = pd.DataFrame({"ts": ts, "end_at": ts + 70})
    frame.loc[15, "end_at"] = ts[-1] + 1
    folds = list(walk_forward(frame, 60))
    assert folds and all(15 not in fold.train.index for fold in folds)
    for fold in folds:
        for earlier, later in ((fold.train, fold.calibration), (fold.calibration, fold.test)):
            assert earlier.end_at.max() < later.ts.min()
            assert earlier.ts.max() < later.ts.min() - 60
        assert fold.test.groupby("ts").size().eq(2).all()


def synthetic_frame():
    n = 640
    ts = 1_760_000_000.0 + np.arange(n) * 7200
    direction = np.arange(n) % 4
    columns = {name: np.full(n, np.nan) for name in NUMERIC}
    columns.update(move_bps=direction * 3., payout=np.full(n, 80.))
    return pd.DataFrame({**columns, "ts": ts, "end_at": ts + 60, "win": (direction > 1).astype(int),
                         "pnl": np.where(direction > 1, .8, -1.), "net_return": np.where(direction > 1, .8, -1.),
                         "asset": "EURUSD_OTC", "direction": "PUT", "eligible": 1, "cost_blocked": 0,
                         "regime": np.where(np.arange(n) % 2, "range", "trend")})


def test_model_end_to_end_scores_and_png(tmp_path):
    pytest.importorskip("matplotlib")
    frame = synthetic_frame()
    fold = next(iter(walk_forward(frame, 60)))
    artifact = fit_logistic(fold.train, fold.calibration)
    first = score_frame(artifact, fold.test.iloc[:1])[0]
    assert first == pytest.approx(score_one(artifact, fold.test.iloc[0]))
    with threadpool_limits(limits=1):
        report, artifact = train_platform(frame, "quotex", 60, .6, tmp_path)
    assert artifact and not artifact["approved"]  # fewer than 300 selected OOS trades
    assert (tmp_path / "calibration_quotex.png").read_bytes().startswith(b"\x89PNG")
    assert any("Shuffled-label control" in line for line in report)


def test_gate_only_blocks_approved_orders_and_keeps_stake(tmp_path):
    artifact = {"platform": "binance", "feature_version": 1, "features": ["move_bps"], "model_id": "test",
                "impute": [0], "mean": [0], "scale": [1], "coef": [1], "intercept": 0,
                "validated_through": 10, "approved": True, "threshold": .6}
    path = tmp_path / "artifact.json"
    path.write_text(json.dumps(artifact))
    gate = MetaGate("binance", {"enabled": True, "model_path": str(path)})
    gate.calibration_checked = True
    orders = [(False, .9, 1), (True, .7, 2), (True, .3, 3)]
    scaled = [stake for eligible, p, stake in orders if eligible and not gate.blocks(p, None)]
    assert scaled == [2]
    assert not gate.blocks(None, None)
    gate.drifted = True
    assert not gate.blocks(.3, None)
    frame = synthetic_frame().iloc[:3]
    assert select_policy(frame, [False, True, False], "quotex").sum() == 1


def test_dashboard_comparison_separates_hypothetical_and_broker(tmp_path):
    ledger = Ledger(tmp_path / "desk.db")
    with ledger._connect() as db:
        db.executescript(SCHEMA)
        for candidate_id, blocked in (("a", 0), ("b", 1)):
            db.execute("""INSERT INTO candidate_setups
                (id,ts,platform,asset,direction,feature_version,features_json,eligible,p_win,would_gate)
                VALUES (?,100,'binance','BTC/USDT','BUY',1,'{}',1,0.7,?)""", (candidate_id, blocked))
            db.execute("INSERT INTO candidate_labels VALUES (?,'hypothetical',100,110,'timeout',0.1,1)", (candidate_id,))
    comparison = gate_comparison(ledger.path)["binance"]
    assert [arm["n"] for arm in comparison.values()] == [2, 1, 0]
    assert not gate_comparison(ledger.path, datetime.fromtimestamp(101, timezone.utc))


def test_binance_depth_cost_and_maker_paper(tmp_path):
    book = {"bids": [[99, 3]] * 10, "asks": [[101, 1]] * 10}
    assert depth_features(book) == pytest.approx({"book_5": .5, "book_10": .5, "microprice_bps": 50})
    trades = [{"T": 4, "q": 3, "m": False}, {"T": 5, "q": 1, "m": True}, {"T": 6, "q": 100, "m": True}]
    assert taker_imbalance(trades, 0, 5) == .5
    cfg = {"enabled": True, "maker_fee_bps": 8, "taker_fee_bps": 10, "entry_liquidity": "maker",
           "bnb_discount": .25, "multiple": 3, "min_notional_usdt": 12}
    cost = round_trip_bps(cfg, .001, 5)
    assert cost == 18.5
    assert cost_block_reason(cfg, 55, cost, 12) == "expected_move_below_cost_multiple"
    assert cost_block_reason(cfg, 56, cost, 12) is None
    assert cost_block_reason(cfg, 70, cost, 11) == "below_cost_min_notional"
    ledger = Ledger(tmp_path / "maker.db")
    with ledger._connect() as db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO maker_paper(candidate_id,asset,status,placed_at,limit_price) VALUES ('a','X','open',0,100)")
        def quote(ts, bid, ask):
            mark_maker(db, dict(asset="X", ts=ts, bid=bid, ask=ask, valid=True), {}, False)
        quote(3, 99, 100)  # A touch cannot establish a fill.
        assert db.execute("SELECT filled_at FROM maker_paper").fetchone()[0] is None
        quote(5, 98, 99)
        quote(35, 97, 99)
    assert "1/1 resolved" in maker_report(ledger.path)


def test_otc_feed_tick_only_and_study_does_not_bridge_gaps():
    collected = []
    feed = QuotexFeed(None, tick_sink=lambda *tick: collected.append(tick))
    feed._ingest_binary(b'[["EURUSD_otc",1794997752.263,1.0973,1]]')
    assert collected and collected[0][0] == "EURUSD_OTC"
    assert not feed._forming and not feed._open_receipts
    assert adjust_bh([0.01, 0.04, 0.03]).tolist() == pytest.approx([.03, .04, .04])
    base = 1760000400
    ticks = pd.DataFrame({"asset": "EURUSD_OTC", "event_ts": base + np.arange(90) * 120,
                          "received_ts": base + np.arange(90) * 120 + 1, "price": np.arange(90) + 100})
    assert study(ticks) == []
    assert "Insufficient" in otc_report(ticks)


def test_otc_recorder_only_writes_numeric_price_ticks(monkeypatch):
    class FakeFeed:
        def __init__(self, page, *, tick_sink):
            self.sink = tick_sink

        def attach(self):
            self.sink("EURUSD", 100, 2)
            self.sink("EURUSD_OTC", 100, 3)
            self.sink("EURUSD_OTC", 100, 3)

    monkeypatch.setattr("scripts.record_otc_ticks.QuotexFeed", FakeFeed)
    out = StringIO()
    record_ticks(None, csv.writer(out), 0)
    rows = list(csv.reader(StringIO(out.getvalue())))
    assert len(rows) == 1 and rows[0][0:2] == ["EURUSD_OTC", "100"] and rows[0][3] == "3"


def test_offline_stacker_reports_leave_one_voter_out(tmp_path):
    assert voter_dataset(tmp_path / "missing.db", "quotex").empty
    data = synthetic_frame()
    data = data[["ts", "end_at", "pnl", "win"]].assign(council_confidence=.5)
    data["first"] = np.where(data.win, .9, -.9)
    data["second"] = np.resize([.1, -.1, -.1, .1], len(data))
    result = stack(data, "quotex", {"first": .1, "second": .9})
    assert result["coefficients"]["first"] > 0
    assert result["ablation_log_loss_increase"]["first"] > 0
    assert result["out_of_sample"] > 0
