import json
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from agents.trade_watcher import TradeWatcher
from agents.demo_validation import DemoValidation
from shared.ledger import Ledger


def _watcher(tmp_path, price=102, fail=False, balance=1):
    ledger=Ledger(tmp_path/'ledger.db')
    ledger.open_trade(idempotency_key='trade',platform='binance',asset='BTC/USDT',direction='BUY',opened_at=datetime.now(timezone.utc).isoformat(),expiry_at='',stake=100,meta={})
    ledger.record_trade(platform='binance',asset='BTC/USDT',result='pending',idempotency_key='trade')
    ex=MagicMock()
    ex.fetch_ticker.return_value={'last':price}
    ex.fetch_balance.return_value={'BTC':{'free':balance,'total':1}}
    ex.amount_to_precision.side_effect=lambda asset, amount: str(amount)
    ex.create_market_sell_order.return_value={'status':'closed','filled':1,'average':price-.1}
    if fail:
        ex.create_market_sell_order.side_effect=RuntimeError('sell failed')
    watcher=TradeWatcher(ledger,'binance',binance_exchange=ex)
    row={'idempotency_key':'trade','asset':'BTC/USDT','stake':100,'expiry_at':''}
    meta={'entry_price':100,'amount':1,'stop':99,'take':101}
    return watcher,ex,row,meta


@pytest.mark.parametrize('price',[98,102])
def test_failed_exit_never_books_result(tmp_path, price):
    w,ex,row,meta=_watcher(tmp_path,price=price,fail=True)
    assert w._settle_binance(row,meta,datetime.now(timezone.utc)) is None
    assert len(w.ledger.list_open_trades('binance')) == 1
    assert w.ledger.trades_df_rows('binance')[0]['result'] == 'pending'


def test_locked_balance_does_not_invent_take_profit(tmp_path):
    w,ex,row,meta=_watcher(tmp_path,balance=0)
    assert w._settle_binance(row,meta,datetime.now(timezone.utc)) is None
    ex.create_market_sell_order.assert_not_called()


def test_exit_uses_actual_fill_price(tmp_path):
    w,ex,row,meta=_watcher(tmp_path)
    result=w._settle_binance(row,meta,datetime.now(timezone.utc))
    assert result['result']=='win' and result['pnl']==pytest.approx(1.9)
    assert not w.ledger.list_open_trades('binance')


def test_campaign_ignores_history_dry_runs_and_stops_at_target(tmp_path):
    ledger=Ledger(tmp_path/'ledger.db')
    ledger.record_trade(platform='binance',result='win',pnl=10,decision_id=1,extra={'dry_run':False})
    campaign=DemoValidation(ledger,'binance',2,report_path=tmp_path/'report.json')
    campaign.usage_path=tmp_path/'usage.jsonl'; campaign.usage_start=0
    ledger.record_trade(platform='binance',result='win',pnl=100,decision_id=1,extra={'dry_run':True})
    for result,pnl in [('win',1),('loss',-.5)]:
        ledger.record_trade(platform='binance',result=result,pnl=pnl,decision_id=2,extra={'dry_run':False})
    report=campaign.snapshot()
    assert report['entered']==report['completed']==2
    assert report['realized_gross_pnl']==.5
    assert report['target_met'] and report['done'] and not report['accept_entries']


def test_campaign_drains_pending_positions_after_entry_limit(tmp_path):
    ledger=Ledger(tmp_path/'ledger.db')
    campaign=DemoValidation(ledger,'binance',1,report_path=tmp_path/'report.json')
    campaign.usage_path=tmp_path/'usage.jsonl'; campaign.usage_start=0
    ledger.record_trade(platform='binance',result='pending',decision_id=2,extra={'dry_run':False})
    ledger.open_trade(idempotency_key='pending',platform='binance',asset='BTC/USDT',direction='BUY',opened_at='now',expiry_at='',stake=20,meta={'dry_run':False})
    report=campaign.snapshot()
    assert not report['accept_entries'] and not report['done'] and report['completed']==0


def test_configured_confidence_floors_are_consistent():
    from shared.config_loader import load_yaml
    from agents.llm_predictor import LLMPredictor
    cfg=load_yaml('config/agents.yaml')
    floor=cfg['min_confidence']
    assert 0 < floor <= 1
    assert floor==cfg['platforms']['quotex']['min_confidence']==cfg['platforms']['binance']['min_confidence']
    assert floor==load_yaml('config/weights.yaml')['min_confidence']==cfg['llm_predictor']['min_confidence']
    assert cfg['llm']['require_review']
    predictor=LLMPredictor(cfg['llm_predictor'])
    assert predictor._parse(json.dumps({'direction':'CALL','confidence':floor-.01})).direction=='NONE'
    assert predictor._parse(json.dumps({'direction':'CALL','confidence':floor})).direction=='CALL'
