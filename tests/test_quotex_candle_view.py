from unittest.mock import patch

import pandas as pd
import pytest

from agents.orchestrator import Desk
from agents.signal_council import SignalCouncil
from quotex.feed import QuotexFeed
from shared.market_checks import candle_problem

NOW = pd.Timestamp('2026-11-27T07:10:40Z')
MINUTE = NOW.floor('min')


@pytest.fixture(autouse=True)
def isolate_archive(tmp_path, monkeypatch):
    monkeypatch.setenv("QUOTEX_ARCHIVE_DIR", str(tmp_path / "archive"))


def seeded_feed():
    feed = QuotexFeed(page=None)
    index = pd.date_range(end=MINUTE-pd.Timedelta(minutes=1), periods=250, freq='min')
    bars = [{'timestamp': t, 'open': 1.1, 'high': 1.1002, 'low': 1.0998,
             'close': 1.1, 'volume': 10.0} for t in index]
    feed.seed_history('GBPUSD', bars)
    feed._apply_tick('GBPUSD', MINUTE.timestamp()+10, 1.1001)
    return feed


def desk_for(feed):
    desk = Desk.__new__(Desk)
    desk.platform = 'quotex'
    desk.replay_csv = None
    desk.platform_cfg = {'loop': {'min_candles': 60}}
    desk._store = feed.store
    desk.quotex_feed = feed
    return desk


@pytest.mark.parametrize("second", [5, 15, 40, 55])
def test_desk_keeps_latest_closed_candle_and_stops_false_stale_rejections(tmp_path, second):
    feed = seeded_feed()
    view, higher = desk_for(feed)._candles('GBPUSD')
    assert candle_problem(view, '1m', now=MINUTE+pd.Timedelta(seconds=second)) is None
    assert view.index[-1] == MINUTE
    assert view.index[-2] == MINUTE-pd.Timedelta(minutes=1)
    council = SignalCouncil({'llm_predictor': {'enabled': True, 'mode': 'primary', 'min_confidence': .85}}, {})
    council.llm.log_path = tmp_path/'llm.jsonl'
    with patch.object(council.llm, '_call', return_value='{"direction":"CALL","confidence":0.9}') as call, patch.object(council.llm, 'snapshot', wraps=council.llm.snapshot) as snapshot:
        result = council.evaluate(view, df_higher=higher, binary=True, asset='GBPUSD', payout=85)
        assert result.bar_time == MINUTE-pd.Timedelta(minutes=1)
        assert MINUTE+pd.Timedelta(seconds=second) < result.bar_time+pd.Timedelta(minutes=2)
        closed = snapshot.call_args.args[0]
        assert closed.index[-1] == result.bar_time and len(closed) == 250
        assert call.call_count == 1


def test_forming_updates_do_not_change_closed_signal_input():
    feed = seeded_feed()
    before, _ = desk_for(feed)._candles('GBPUSD')
    feed._apply_tick('GBPUSD', MINUTE.timestamp()+35, 1.101)
    after, _ = desk_for(feed)._candles('GBPUSD')
    pd.testing.assert_frame_equal(before.iloc[:-1], after.iloc[:-1])
    assert after.iloc[-1]['close'] == 1.101
    assert len(feed.store.get('GBPUSD', min_bars=1)) == 250


def test_rollover_includes_newly_closed_candle_once():
    feed = seeded_feed()
    feed._apply_tick('GBPUSD', MINUTE.timestamp()+61, 1.1005)
    view, _ = desk_for(feed)._candles('GBPUSD')
    assert view.index.is_unique
    assert view.index[-2] == MINUTE
    assert view.index[-1] == MINUTE+pd.Timedelta(minutes=1)
    assert view.iloc[-2]['close'] == 1.1001


def test_real_feed_outage_still_blocks_trading():
    view, _ = desk_for(seeded_feed())._candles('GBPUSD')
    assert candle_problem(view, '1m', now=NOW+pd.Timedelta(minutes=4)) == 'stale_candles'


def test_history_refresh_does_not_remove_forming_candle():
    feed = seeded_feed()
    bars = list(feed._bars['GBPUSD'])
    feed.seed_history('GBPUSD', bars)
    view, _ = desk_for(feed)._candles('GBPUSD')
    assert view.index[-1] == MINUTE and view.index[-2] == MINUTE-pd.Timedelta(minutes=1)


def test_analysis_view_does_not_mutate_feed_state():
    feed = seeded_feed()
    view, _ = desk_for(feed)._candles('GBPUSD')
    view.iloc[-1, view.columns.get_loc('close')] = 999
    again, _ = desk_for(feed)._candles('GBPUSD')
    assert again.iloc[-1]['close'] == 1.1001
