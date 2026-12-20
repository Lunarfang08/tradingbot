from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
import json

import ccxt
import numpy as np
import pandas as pd
import pytest

from agents.executor_agent import ExecutorAgent, entry_key, client_order_id
from agents.types import GateDecision, Side, CouncilResult, MarketContext, Regime
from agents.trade_watcher import TradeWatcher
from agents.llm_predictor import LLMPredictor
from agents.llm_oracle import LLMOracle
from shared.ledger import Ledger
from shared.market_checks import candle_problem
from shared.process_lock import platform_lock
from shared.safety import assert_demo_exchange, LiveTradingBlocked
from binance.exits import PlacedExits, _sellable_amount


def exchange():
    ex=MagicMock()
    ex.urls={'api': {'private':'https://demo-api.binance.com/api/v3'}}
    ex.fetch_balance.return_value={'USDT':{'free':5000},'BTC':{'free':1,'total':1}}
    ex.fetch_ticker.return_value={'last':100}
    ex.amount_to_precision.side_effect=lambda symbol, qty: str(qty)
    ex.create_market_buy_order.return_value={'id':'buy','status':'closed','filled':.25,'average':100}
    ex.create_market_sell_order.return_value={'id':'sell','status':'closed','filled':.25,'average':102}
    return ex


def executor(ex):
    return ExecutorAgent('binance',dry_run=False,binance_exchange=ex,
                         platform_cfg={'min_notional_usdt':12,'max_notional_usdt':30})


def approved():
    return GateDecision(True, Side.BUY, .9, 'approved')


def test_duplicate_process_is_blocked_and_lock_releases(tmp_path):
    with platform_lock('quotex', tmp_path):
        with pytest.raises(RuntimeError, match='already running'):
            with platform_lock('quotex', tmp_path):
                pass
        with platform_lock('binance', tmp_path):
            pass
    with platform_lock('quotex', tmp_path):
        pass


def test_persisted_attempt_survives_restart_and_blocks_conflicting_side(tmp_path):
    path=tmp_path/'ledger.db'
    first=Ledger(path)
    assert first.claim_order_attempt('key','binance','BTC/USDT','bar')
    second=Ledger(path)
    assert not second.claim_order_attempt('different-direction-key','binance','BTC/USDT','bar')
    assert second.pending_order_attempts('binance')[0]['idempotency_key']=='key'
    second.finish_order_attempt('key','recorded')
    assert not second.pending_order_attempts('binance')


@pytest.mark.parametrize('host',['https://api.binance.com/api/v3','https://demo-api.binance.com.attacker.example/v3',''])
def test_live_or_unknown_private_endpoint_refused(host):
    with pytest.raises(LiveTradingBlocked):
        assert_demo_exchange(SimpleNamespace(urls={'api':{'private':host}}))


def test_rejected_decision_never_reaches_exchange():
    ex=exchange()
    result=executor(ex).execute('BTC/USDT',GateDecision(False,Side.BUY,.99,'blocked'),'bar')
    assert not result.ok
    ex.create_market_buy_order.assert_not_called()


def test_zero_stake_multiplier_never_buys():
    ex=exchange()
    assert not executor(ex).execute('BTC/USDT',approved(),'bar',stake_multiplier=0).ok
    ex.create_market_buy_order.assert_not_called()


def test_buy_timeout_is_looked_up_without_resubmission():
    ex=exchange()
    ex.create_market_buy_order.side_effect=ccxt.RequestTimeout('unknown result')
    ex.fetch_order.return_value={'id':'buy','status':'closed','filled':.25,'average':100}
    with patch('binance.exits.place_protective_exits',return_value=PlacedExits(sl_id='sl',mode='sl_watcher_tp',amount=.25)):
        result=executor(ex).execute('BTC/USDT',approved(),'bar')
    assert result.ok and result.stake==25
    assert ex.create_market_buy_order.call_count==1
    assert ex.fetch_order.call_args.args[2]['origClientOrderId']==client_order_id(entry_key('binance','BTC/USDT','bar'))


def test_unknown_buy_has_no_invented_fill():
    ex=exchange()
    ex.create_market_buy_order.side_effect=ccxt.RequestTimeout('unknown result')
    ex.fetch_order.side_effect=ccxt.RequestTimeout('lookup unavailable')
    result=executor(ex).execute('BTC/USDT',approved(),'bar')
    assert not result.ok and result.message=='submission_uncertain' and result.entry_price is None
    assert ex.create_market_buy_order.call_count==1


def test_missing_fill_fields_do_not_default_to_requested_amount():
    ex=exchange()
    ex.create_market_buy_order.return_value={'id':'buy','status':'closed','filled':0,'average':0}
    with patch('binance.exits.place_protective_exits') as protect:
        result=executor(ex).execute('BTC/USDT',approved(),'bar')
    assert not result.ok and result.message=='submission_uncertain'
    protect.assert_not_called()


def test_protection_exception_preserves_confirmed_entry():
    ex=exchange()
    with patch('binance.exits.place_protective_exits',side_effect=RuntimeError('failure')):
        result=executor(ex).execute('BTC/USDT',approved(),'bar')
    assert not result.ok and result.message=='exits_failed'
    assert result.raw['amount']==.25 and result.entry_price==100


def test_sell_size_is_not_repeatedly_discounted():
    ex=exchange()
    assert _sellable_amount(ex,'BTC/USDT',.25)==.25


def _open_position(tmp_path):
    ex=exchange(); ledger=Ledger(tmp_path/'l.db')
    ledger.open_trade(idempotency_key='entry',platform='binance',asset='BTC/USDT',direction='BUY',stake=25,
                      meta={'amount':.25,'entry_price':100,'take':101,'dry_run':False})
    ledger.record_trade(platform='binance',asset='BTC/USDT',idempotency_key='entry',result='pending',extra={'dry_run':False})
    ex.fetch_ticker.return_value={'last':102}
    watcher=TradeWatcher(ledger,'binance',binance_exchange=ex)
    return ex,ledger,watcher


def test_uncertain_sell_is_reconciled_on_next_poll(tmp_path):
    ex,ledger,w=_open_position(tmp_path)
    ex.create_market_sell_order.side_effect=ccxt.RequestTimeout('unknown sell')
    assert w.poll()==[]
    meta=json.loads(ledger.list_open_trades('binance')[0]['meta_json'])
    assert meta['exit_client_id']
    ex.fetch_order.return_value={'id':'sell','status':'closed','filled':.25,'average':102}
    result=w.poll()
    assert result[0]['pnl']==pytest.approx(.5)
    assert ex.create_market_sell_order.call_count==1
    assert not ledger.list_open_trades('binance')


def test_cancellation_uncertainty_does_not_submit_another_sell(tmp_path):
    ex,ledger,w=_open_position(tmp_path)
    meta=json.loads(ledger.list_open_trades('binance')[0]['meta_json']);meta['sl_id']='sl'
    ledger.update_open_metadata('entry',meta)
    ex.fetch_order.return_value={'id':'sl','status':'open','filled':0}
    ex.cancel_order.side_effect=ccxt.RequestTimeout('cancel unknown')
    assert w.poll()==[]
    ex.create_market_sell_order.assert_not_called()


def test_terminal_partial_sell_tracks_remaining_quantity_once(tmp_path):
    ex,ledger,w=_open_position(tmp_path)
    meta=json.loads(ledger.list_open_trades('binance')[0]['meta_json']);meta['exit_order_id']='partial'
    ledger.update_open_metadata('entry',meta)
    ex.fetch_order.return_value={'id':'partial','status':'canceled','filled':.1,'average':102}
    assert w.poll()==[]
    meta=json.loads(ledger.list_open_trades('binance')[0]['meta_json'])
    assert meta['amount']==pytest.approx(.15) and meta['partial_exit_pnl']==pytest.approx(.2)
    ex.create_market_sell_order.return_value={'id':'rest','status':'closed','filled':.15,'average':102}
    result=w.poll()
    assert result[0]['pnl']==pytest.approx(.5)
    assert ex.create_market_sell_order.call_args.args[1]==pytest.approx(.15)


def test_restart_recovers_confirmed_buy_into_watcher(tmp_path):
    from agents.orchestrator import Desk
    desk=Desk.__new__(Desk);desk.platform='binance';desk.ledger=Ledger(tmp_path/'l.db')
    desk.risk=MagicMock();desk.binance_exchange=exchange()
    key=entry_key('binance','BTC/USDT','bar')
    desk.ledger.claim_order_attempt(key,'binance','BTC/USDT','bar')
    desk.binance_exchange.fetch_order.return_value={'id':'buy','status':'closed','filled':.25,'average':100}
    desk.watcher=TradeWatcher(desk.ledger,'binance',binance_exchange=desk.binance_exchange)
    desk._recover_pending_entries()
    assert not desk.ledger.pending_order_attempts('binance')
    assert len(desk.ledger.list_open_trades('binance'))==1
    desk.risk.rm.set_halt.assert_called_with('recovered_entry_pending_flatten', platform='binance')


@pytest.mark.parametrize('value',[float('nan'),float('inf'),-.1,1.1,True,'0.99'])
def test_invalid_model_confidence_is_rejected(value,tmp_path):
    raw=json.dumps({'direction':'CALL','confidence':value})
    assert LLMPredictor(log_path=tmp_path/'p')._parse(raw).direction=='NONE'
    raw=json.dumps({'veto':False,'confidence':value})
    assert LLMOracle({})._parse(raw).abstained


def test_string_false_veto_cannot_become_a_valid_review():
    assert LLMOracle({})._parse('{"veto":"false","confidence":0.9}').abstained


def _frame(now):
    return pd.DataFrame({'open':[100]*3,'high':[101]*3,'low':[99]*3,'close':[100]*3},
                        index=pd.date_range(end=now,periods=3,freq='min'))


def test_market_candles_must_be_fresh_and_valid():
    now=pd.Timestamp('2026-11-27T06:30:00Z');df=_frame(now)
    assert candle_problem(df,'1m',now=now) is None
    assert candle_problem(df,'1m',now=now+pd.Timedelta(minutes=5))=='stale_candles'
    assert candle_problem(df,'1m',now=now-pd.Timedelta(minutes=5))=='future_candles'
    df.iloc[1,0]=np.nan
    assert candle_problem(df,'1m',now=now)=='invalid_ohlc'


def test_daily_limits_survive_a_desk_restart(tmp_path):
    from agents.orchestrator import Desk
    from agents.risk_warden import RiskWarden
    desk=Desk.__new__(Desk);desk.platform='binance';desk.ledger=Ledger(tmp_path/'l.db')
    desk.risk=RiskWarden({'risk':{'daily_trade_limit':2}}, {'trading_enabled':True},dry_run=False)
    for i in range(2):
        desk.ledger.record_trade(platform='binance',result='loss',pnl=-1,extra={'dry_run':False},idempotency_key=str(i))
    desk._sync_daily_risk()
    assert desk.risk.rm.state.trades_today==2 and desk.risk.rm.state.realized_pnl_today==-2
    assert not desk.risk.rm.allow_trade().allowed


def test_quoter_live_trade_url_with_live_badge_is_rejected():
    from quotex.browser_session import QuotexSession
    s=QuotexSession.__new__(QuotexSession)
    s.page=SimpleNamespace(url='https://quotex.com/en/trade', title=lambda: 'Trading | Quotex',
                           evaluate=lambda *args:'LIVE ACCOUNT')
    assert s.is_live_account_ui()


def test_quoter_demo_trade_path_is_accepted_even_if_switcher_lists_live():
    from quotex.browser_session import QuotexSession
    s=QuotexSession.__new__(QuotexSession)
    s.page=SimpleNamespace(url='https://quotex.com/en/demo-trade', title=lambda: 'Demo trading | Quotex',
                           evaluate=lambda *args:'LIVE ACCOUNT DEMO ACCOUNT')
    assert not s.is_live_account_ui()


def test_quotex_timer_alone_does_not_confirm_a_trade():
    from quotex.executor import QuotexExecutor
    q=QuotexExecutor(MagicMock(),{'dry_run':False})
    q._history_fingerprint=lambda:'unchanged'
    assert not q._confirm_click('unchanged')


@pytest.mark.parametrize('platform',['quotex','binance'])
def test_twenty_demo_roundtrips_through_gate_executor_and_settlement(tmp_path,platform):
    from agents.confidence_gate import ConfidenceGate
    from agents.risk_warden import RiskWarden
    from quotex.executor import QuotexExecutor
    from quotex.feed import SettlementEvent
    ledger=Ledger(tmp_path/'roundtrip.db'); ex=exchange()
    feed=MagicMock();feed.pop_settlements.return_value=[];feed.scrape_deals_history.return_value=[]
    page=SimpleNamespace(url='https://quotex.com/en/demo-trade',evaluate=lambda *args:'DEMO ACCOUNT',wait_for_timeout=lambda *a:None)
    market_data=SimpleNamespace(select_asset=lambda a:True,set_expiry=lambda e:True,read_payout_percent=lambda:85)
    qx=QuotexExecutor(page,{'dry_run':False},market_data=market_data)
    qx._read_entry_price=lambda a:100
    qx._assert_active_asset=lambda a:True
    qx.set_stake=lambda stake:True
    qx._chart_unavailable=lambda:False
    counter=[0]
    qx._trades_badge=lambda:counter[0]
    qx._history_fingerprint=lambda:str(counter[0])
    def click(direction, verify_order):
        counter[0]+=1
        return True
    qx._click_deal_button=click
    runner=ExecutorAgent(platform,dry_run=False,quotex_executor=qx,binance_exchange=ex)
    watcher=TradeWatcher(ledger,platform,quotex_feed=feed if platform=='quotex' else None,binance_exchange=ex)
    risk=RiskWarden({'risk':{'daily_trade_limit':30},'asset_cooldown_seconds':0},{'trading_enabled':True},dry_run=False)
    risk.edge_block=0
    oracle=LLMOracle({'enabled':True,'provider':'openai'})
    asset='EURUSD' if platform=='quotex' else 'BTC/USDT'
    for i in range(20):
        side=(Side.CALL if i%2==0 else Side.PUT) if platform=='quotex' else Side.BUY
        council=CouncilResult(side,.9,[],str(i))
        market=MarketContext(asset,Regime.RANGE,True,.001,40,15,payout_percent=85)
        with patch.object(oracle,'_call',return_value='{"veto":false,"confidence":0.9,"reason":"test"}'):
            review=oracle.review(market,council)
        assert not review.abstained
        decision=ConfidenceGate(.85).decide(market,council,risk,llm_veto=review.veto)
        assert decision.approved
        key=entry_key(platform,asset,council.bar_time)
        assert ledger.claim_order_attempt(key,platform,asset,council.bar_time)
        did=ledger.record_decision(platform=platform,asset=asset,side=side.value,confidence=.9,gate_action='approved')
        with patch('binance.exits.place_protective_exits',return_value=PlacedExits(tp_id=f'tp{i}',mode='oco',amount=.25)):
            order=runner.execute(asset,decision,council.bar_time)
        assert order.ok and not order.dry_run
        watcher.register_open(order,asset,decision_id=did)
        ledger.finish_order_attempt(key,'recorded')
        if platform=='quotex':
            row=ledger.list_open_trades(platform)[0]
            opened=datetime.fromisoformat(row['opened_at']).timestamp()
            feed.pop_settlements.return_value=[SettlementEvent(f'broker-{i}',asset,'win',1.7,
                raw={'openTimestamp':opened,'amount':order.stake},direction=side.value)]
        else:
            ex.fetch_order.return_value={'id':f'tp{i}','status':'closed','filled':.25,'average':103}
        settled=watcher.poll()
        assert len(settled)==1 and settled[0]['result']=='win'
        assert not ledger.list_open_trades(platform)
    rows=ledger.trades_df_rows(platform)
    assert len(rows)==20 and all(row['result']=='win' for row in rows)
    if platform=='quotex':
        assert counter[0]==20
    else:
        assert ex.create_market_buy_order.call_count==20


@pytest.mark.parametrize('change',[{'direction':'PUT'},{'openTimestamp':0},{'amount':200}])
def test_quotex_history_must_match_direction_time_and_stake(change):
    from agents.trade_watcher import matches_quotex_trade
    from quotex.feed import SettlementEvent
    now=datetime.now(timezone.utc)
    row={'asset':'EURUSD','direction':'CALL','stake':2,'opened_at':now.isoformat()}
    raw={'openTimestamp':now.timestamp(),'amount':2}
    direction=change.get('direction','CALL')
    raw.update({k:v for k,v in change.items() if k!='direction'})
    event=SettlementEvent('broker-id','EURUSD','win',1.7,raw=raw,direction=direction)
    assert not matches_quotex_trade(row,{},event)


def test_a_settlement_receipt_cannot_settle_two_trades(tmp_path):
    ledger=Ledger(tmp_path/'l.db')
    for key in ['one','two']:
        ledger.record_trade(platform='quotex',idempotency_key=key,result='pending')
    assert ledger.settle_trade_once('one','quotex','broker-event','win',1.7)
    assert not ledger.settle_trade_once('two','quotex','broker-event','win',1.7)
    assert ledger.trades_df_rows('quotex')[1]['result']=='pending'


def test_quotex_command_zero_means_call():
    from quotex.feed import parse_settlement_dict
    event=parse_settlement_dict({'id':'broker','asset':'EURUSD','status':'win','profit':1.7,'command':0})
    assert event.direction=='CALL'


def test_status_heartbeat_preserves_last_signal_and_writes_valid_json(tmp_path,monkeypatch):
    from shared import runtime_status
    monkeypatch.setattr(runtime_status,'STATUS_DIR',tmp_path)
    runtime_status.write_status('quotex',state='starting')
    runtime_status.write_status('quotex',last_signal={'confidence':.9})
    runtime_status.write_status('quotex',state='running')
    assert runtime_status.read_status('quotex')['last_signal']['confidence']==.9


def test_status_write_retries_windows_file_lock(tmp_path, monkeypatch):
    from shared import runtime_status

    monkeypatch.setattr(runtime_status, "STATUS_DIR", tmp_path)
    monkeypatch.setattr(runtime_status, "_REPLACE_DELAY_S", 0)
    calls = {"n": 0}
    real_replace = runtime_status.os.replace

    def flaky_replace(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            err = PermissionError("locked")
            err.winerror = 32
            raise err
        return real_replace(src, dst)

    monkeypatch.setattr(runtime_status.os, "replace", flaky_replace)
    runtime_status.write_status("exness", state="running")
    assert runtime_status.read_status("exness")["state"] == "running"
    assert calls["n"] == 3


def test_status_write_lock_does_not_raise(tmp_path, monkeypatch):
    from shared import runtime_status

    monkeypatch.setattr(runtime_status, "STATUS_DIR", tmp_path)
    monkeypatch.setattr(runtime_status, "_REPLACE_DELAY_S", 0)
    monkeypatch.setattr(runtime_status, "_REPLACE_ATTEMPTS", 2)

    def always_locked(src, dst):
        err = PermissionError("locked")
        err.winerror = 32
        raise err

    monkeypatch.setattr(runtime_status.os, "replace", always_locked)
    runtime_status.write_status("exness", state="running")
    assert runtime_status.read_status("exness") is None


def test_startup_requires_key_for_mandatory_review(monkeypatch):
    from agents.orchestrator import validate_llm_environment
    monkeypatch.setenv('LLM_PROVIDER','openai')
    monkeypatch.delenv('OPENAI_API_KEY',raising=False)
    with pytest.raises(ValueError, match='API key'):
        validate_llm_environment({'llm':{'enabled':True,'require_review':True}},'binance')


def test_startup_cannot_disable_a_required_reviewer():
    from agents.orchestrator import validate_llm_environment
    with pytest.raises(ValueError, match='disabled'):
        validate_llm_environment({'llm':{'enabled':False,'require_review':True}},'binance')


def test_restart_preserves_registered_protection_if_trade_insert_was_interrupted(tmp_path):
    from agents.orchestrator import Desk
    desk=Desk.__new__(Desk);desk.platform='binance';desk.ledger=Ledger(tmp_path/'l.db')
    desk.risk=MagicMock();desk.binance_exchange=exchange()
    key=entry_key('binance','BTC/USDT','bar')
    desk.ledger.claim_order_attempt(key,'binance','BTC/USDT','bar')
    desk.ledger.open_trade(idempotency_key=key,platform='binance',asset='BTC/USDT',direction='BUY',
        opened_at='2026-11-27T06:00:00+00:00',stake=25,meta={'dry_run':False,'sl_id':'protected','amount':.25,'entry_price':100})
    desk._recover_pending_entries()
    row=desk.ledger.list_open_trades('binance')[0]
    assert json.loads(row['meta_json'])['sl_id']=='protected'
    assert row['opened_at']=='2026-11-27T06:00:00+00:00'
    assert desk.ledger.trades_df_rows('binance')[0]['result']=='pending'
    desk.binance_exchange.fetch_order.assert_not_called()


def test_cdp_attachment_does_not_change_browser_defaults(monkeypatch):
    from quotex.browser_session import QuotexSession
    page=SimpleNamespace(url='https://quotex.com/en/demo-trade')
    context=MagicMock();context.pages=[page]
    browser=MagicMock();browser.contexts=[context]
    pw=MagicMock();pw.chromium.connect_over_cdp.return_value=browser
    monkeypatch.setattr('quotex.browser_session.sync_playwright',lambda:SimpleNamespace(start=lambda:pw))
    session=QuotexSession({'session':{'connect_cdp':True,'cdp_url':'http://127.0.0.1:9222'}},'unused','unused')
    monkeypatch.setattr(session,'login',lambda:None)
    session.start()
    pw.chromium.connect_over_cdp.assert_called_once_with('http://127.0.0.1:9222',no_defaults=True)


def test_demo_url_without_trade_controls_does_not_pass_startup(monkeypatch):
    from quotex.browser_session import QuotexSession
    session=QuotexSession({},'unused','unused')
    session.page=MagicMock()
    session.page.get_by_text.return_value.first.wait_for.side_effect=RuntimeError('not visible')
    monkeypatch.setattr(session,'_ensure_demo_mode',lambda:None)
    with pytest.raises(RuntimeError,match='panel is not ready'):
        session._after_login()


def test_live_demo_cannot_disable_exit_monitoring_with_once(monkeypatch):
    from agents import orchestrator
    monkeypatch.setattr('sys.argv',['orchestrator','--platform','binance','--live-demo','--once'])
    monkeypatch.setattr(orchestrator,'load_env',lambda:None)
    monkeypatch.setattr(orchestrator,'load_shared',lambda:{'trading_enabled':True,'allow_live_trading':False})
    with pytest.raises(SystemExit) as error:
        orchestrator.main()
    assert error.value.code==2
