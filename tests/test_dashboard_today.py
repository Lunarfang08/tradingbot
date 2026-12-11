import json
from datetime import datetime

import pytest

from shared.ledger import Ledger
from shared import stats


@pytest.fixture
def daily_data(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path/'ledger.db')
    monkeypatch.setattr('shared.ledger.Ledger', lambda *a, **kw: ledger)
    monkeypatch.setattr(stats,'LOGS',tmp_path/'logs')
    monkeypatch.setattr(stats,'REPORTS',tmp_path/'reports')
    monkeypatch.setattr(stats,'_today',lambda:'2026-11-27')
    monkeypatch.setattr(stats,'read_all',lambda:{})
    return ledger


def test_date_boundary_uses_karachi_not_utc(daily_data):
    assert stats._is_today('2026-11-26T19:00:00+00:00')
    assert not stats._is_today('2026-11-26T18:59:59+00:00')
    assert not stats._is_today('2026-11-27T19:00:00+00:00')
    assert not stats._is_today('invalid')


def test_daily_metrics_exclude_old_trades_and_do_not_duplicate_csv_exports(daily_data):
    daily_data.record_trade(platform='quotex',ts='2026-11-26T18:00:00Z',result='loss',pnl=-50,idempotency_key='old')
    daily_data.record_trade(platform='quotex',ts='2026-11-26T19:15:00Z',result='win',pnl=1.7,idempotency_key='today')
    result=stats.platform_summary('quotex')
    assert result['trades']==1 and result['wins']==1 and result['losses']==0
    assert result['net_pnl']==1.7 and len(result['recent'])==1
    assert len(daily_data.trades_df_rows('quotex'))==2  # historical rows are retained
    assert stats._equity_series('quotex')[0]['equity']==1.7


def test_old_heartbeat_totals_cannot_leak_into_today_health(daily_data, monkeypatch):
    daily_data.record_trade(platform='quotex',ts='2026-11-25T12:00:00Z',result='win',pnl=100,idempotency_key='old')
    monkeypatch.setattr(stats,'read_all',lambda:{'quotex':{'state':'stopped','updated_at':'2026-11-27T06:00:00Z',
        'health':{'settled_accuracy':49.46,'settled_n':93,'invalid_rate':8,'last_20':[{'result':'win'}]}}})
    result=stats.desk_health_strip()['quotex']
    assert result['settled_n']==0 and result['settled_accuracy']==0
    assert result['invalid_rate']==0 and result['last_20']==[]


def test_prior_day_open_position_remains_visible_for_safety(daily_data):
    daily_data.open_trade(idempotency_key='open',platform='binance',asset='BTC/USDT',direction='BUY',
        opened_at='2026-11-25T06:00:00Z',stake=25,meta={'dry_run':False})
    assert stats.desk_health_strip()['binance']['open_count']==1
    assert stats.platform_summary('binance')['trades']==0


def test_old_decisions_and_equity_are_absent(daily_data):
    daily_data.record_decision(platform='quotex',ts='2026-11-25T06:00:00Z',side='CALL',confidence=.9)
    daily_data.record_decision(platform='quotex',ts='2026-11-27T06:00:00Z',side='PUT',confidence=.9)
    result=stats.agent_desk_payload()
    assert len(result['decisions'])==1 and result['decisions'][0]['side']=='PUT'
    assert result['ledger_accuracy']['all']['total_trades']==0
    assert result['equity_curve']==[]


def test_stale_heartbeat_is_not_shown_as_current_activity(daily_data,monkeypatch):
    monkeypatch.setattr(stats,'read_all',lambda:{'quotex':{'state':'running','updated_at':'2026-11-25T06:00:00Z','health':{'feed':{'ws_frames':999}}}})
    result=stats.desk_health_strip()['quotex']
    assert result['state']=='no_activity_today' and result['ws_frames'] is None


def test_dashboard_session_counts_new_demo_trades_across_midnight(daily_data, monkeypatch):
    since = datetime.fromisoformat("2026-11-27T18:00:00+00:00")
    daily_data.record_trade(platform="quotex", ts="2026-11-27T17:59:59Z",
                            result="loss", pnl=-1, idempotency_key="old-demo")
    daily_data.record_trade(platform="quotex", ts="2026-11-27T18:30:00Z",
                            result="win", pnl=1, idempotency_key="new-dry", extra={"dry_run": True})
    daily_data.record_trade(platform="quotex", ts="2026-11-27T19:15:00+00:00",
                            result="win", pnl=0.8, idempotency_key="new-demo")
    monkeypatch.setattr(stats, "scan_live_signals", lambda: [])

    dashboard = stats.dashboard_payload(since=since)
    quotex = dashboard["platforms"]["quotex"]
    assert dashboard["stats_since"] == since.isoformat()
    assert (quotex["wins"], quotex["losses"], quotex["net_pnl"]) == (1, 0, 0.8)
    assert [row["idempotency_key"] for row in quotex["recent"]] == ["new-demo"]
    assert dashboard["desk_health"]["quotex"]["settled_n"] == 1
    assert dashboard["agent_desk"]["ledger_accuracy"]["quotex"]["total_trades"] == 1
    assert stats._equity_series("quotex", since=since)[0]["equity"] == 0.8
    assert len(daily_data.trades_df_rows("quotex")) == 3
