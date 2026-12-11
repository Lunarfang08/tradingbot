#!/usr/bin/env python3
"""Explicit demo-only order plumbing test. No strategy signals or LLM calls."""
from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.executor_agent import ExecutorAgent, entry_key
from agents.risk_warden import RiskWarden
from agents.trade_watcher import TradeWatcher
from agents.types import GateDecision, Side
from shared.config_loader import load_env, load_shared, load_yaml
from shared.event_log import emit
from shared.ledger import Ledger
from shared.logging_utils import setup_logging
from shared.process_lock import platform_lock
from shared.runtime_status import write_status
from shared.safety import assert_demo_only


def submit_test(ledger, executor, watcher, asset, side, reference, payout=None, hold_seconds=None):
    """Record an operator-authorized test without inventing a model score."""
    platform = executor.platform
    key = entry_key(platform, asset, reference)
    if not ledger.claim_order_attempt(key, platform, asset, reference):
        raise RuntimeError('Duplicate test attempt refused')
    did = ledger.record_decision(platform=platform, asset=asset, side=side.value,
        confidence=0, gate_action='approved', gate_reason='operator_execution_test',
        regime='execution_test', bar_time=reference,
        llm_reason='not_used_execution_test',
        context={'mode':'execution_test','signal_selection_bypassed':True})
    decision = GateDecision(True, side, 0, 'operator_execution_test', context={'payout':payout})
    order = executor.execute(asset, decision, bar_time=reference)
    emit('execution_test_order', order.message, platform=platform, asset=asset,
         idempotency_key=key, ok=order.ok, dry_run=order.dry_run)
    if order.dry_run:
        ledger.finish_order_attempt(key,'rejected')
        raise RuntimeError('Execution test requires actual demo fills, not a dry run')
    if order.ok or (order.message=='exits_failed' and (order.raw or {}).get('amount')):
        if not order.ok:
            order.expiry_at=datetime.now(timezone.utc).isoformat()
        elif platform=='binance' and hold_seconds is not None:
            order.expiry_at=(datetime.now(timezone.utc)+timedelta(seconds=hold_seconds)).isoformat()
        watcher.register_open(order, asset, decision_reason='execution_test', decision_id=did)
        ledger.finish_order_attempt(key,'recorded')
        return order
    if 'submission_uncertain' not in order.message:
        ledger.finish_order_attempt(key,'rejected')
    raise RuntimeError(f'Demo order not confirmed: {order.message}; no further test orders will be sent')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--platform',required=True,choices=['quotex','binance'])
    parser.add_argument('--live-demo',action='store_true',help='Explicitly authorize the small demo orders')
    parser.add_argument('--hold-seconds',type=int,default=30)
    args=parser.parse_args(argv)
    if not args.live_demo or not 5 <= args.hold_seconds <= 120:
        parser.error('Use --live-demo and hold-seconds between 5 and 120')
    load_env()
    platform=args.platform
    shared=load_shared(); cfg=load_yaml(f'config/{platform}.yaml')
    if shared.get('allow_live_trading') or not shared.get('trading_enabled') or shared.get('emergency_stop'):
        parser.error('Test requires real trading locked, demo trading enabled and emergency stop cleared')
    assert_demo_only(shared,cfg,platform)
    session=None;page=None; feed=None; exchange=None
    stop=[False]
    for sig in (signal.SIGINT,signal.SIGTERM):
        signal.signal(sig,lambda *a:stop.__setitem__(0,True))
    report={'platform':platform,'mode':'execution_test','llm_calls':0,
            'started_at':datetime.now(timezone.utc).isoformat(),'orders':[],
            'note':'Operator-controlled test; not a strategy signal. P/L is gross of fees.'}
    report_path=ROOT/'reports'/'demo_execution'/f'{platform}.json'
    report_path.parent.mkdir(parents=True,exist_ok=True)
    def save():
        report['updated_at']=datetime.now(timezone.utc).isoformat()
        temp=report_path.with_suffix('.tmp');temp.write_text(json.dumps(report,indent=2,default=str));temp.replace(report_path)
    with platform_lock(platform):
        setup_logging(platform=platform)
        ledger=Ledger()
        if ledger.list_open_trades(platform,exclude_dry_run=True) or ledger.pending_order_attempts(platform):
            raise RuntimeError('Existing position/submission must be reconciled before testing')
        risk_cfg=load_yaml('config/agents.yaml')
        risk_cfg={**risk_cfg,'asset_cooldown_seconds':0,'candle_edge_block_seconds':0}
        risk=RiskWarden(risk_cfg,shared,dry_run=False)
        today=datetime.now(timezone.utc).date().isoformat()
        rows=[r for r in ledger.trades_df_rows(platform) if str(r.get('ts','')).startswith(today)
              and not json.loads(r.get('extra_json') or '{}').get('dry_run')]
        risk.rm.state.trades_today=len(rows)
        risk.rm.state.realized_pnl_today=sum(float(r.get('pnl') or 0) for r in rows)
        try:
            if platform=='quotex':
                from quotex.browser_session import QuotexSession,credentials_from_env
                from quotex.feed import QuotexFeed
                from quotex.market_data import QuotexMarketData
                from quotex.executor import QuotexExecutor
                session=QuotexSession(cfg,*credentials_from_env());page=session.start()
                feed=QuotexFeed(page);feed.attach(soft_refresh=True)
                market=QuotexMarketData(page,cfg,store=feed.store)
                page.wait_for_timeout(2000)
                asset=market.detect_active_asset()
                if asset not in {'EURUSD','GBPUSD'}:
                    raise RuntimeError('Leave a supported non-OTC EUR/USD or GBP/USD demo chart open')
                executor=ExecutorAgent(platform,dry_run=False,
                    quotex_executor=QuotexExecutor(page,cfg,market_data=market,feed=feed),
                    platform_cfg={'stake':1.0,'expiry':'1m'})
                sides=[Side.CALL,Side.PUT]
            else:
                from binance.exchange import make_exchange
                exchange=make_exchange(cfg);asset='BTC/USDT'
                executor=ExecutorAgent(platform,dry_run=False,binance_exchange=exchange,
                    platform_cfg={'risk_percent':.1,'min_notional_usdt':12,'max_notional_usdt':12,
                                  'hold_minutes':args.hold_seconds/60,'exits':cfg['exits'],'orders':cfg['orders']})
                sides=[Side.BUY]
            watcher=TradeWatcher(ledger,platform,quotex_feed=feed,binance_exchange=exchange,
                                 on_settled=lambda pnl,**kw:risk.on_trade_result(won=pnl>0,pnl=pnl))
            report['asset']=asset;report['state']='running';save()
            write_status(platform,state='running',desk='execution_test',mode='demo_execution_test',dry_run=False)
            for side in sides:
                if stop[0]:break
                risk.rm.shared_cfg=load_shared()
                payout=market.read_payout_percent() if platform=='quotex' else None
                verdict=risk.allow(asset,side,payout_percent=payout)
                if not verdict.allowed:raise RuntimeError('Test risk gate: '+verdict.reason)
                reference='execution-test:'+datetime.now(timezone.utc).isoformat()+':'+side.value
                order=submit_test(ledger,executor,watcher,asset,side,reference,payout,hold_seconds=args.hold_seconds)
                item={'side':side.value,'key':order.idempotency_key,'stake':order.stake,
                      'entry_price':order.entry_price,'entry_reference':(order.raw or {}).get('id') or (order.raw or {}).get('order_id'),
                      'protection_ok':order.ok,'result':'pending'}
                report['orders'].append(item);save()
                print('DEMO ENTRY CONFIRMED',platform,asset,side.value,'stake=',order.stake,flush=True)
                deadline=time.monotonic()+240
                while ledger.list_open_trades(platform,exclude_dry_run=True):
                    settled=watcher.poll()
                    for result in settled:emit('execution_test_settlement','Confirmed test outcome',platform=platform,**result)
                    write_status(platform,state='running',desk='execution_test',mode='demo_execution_test',dry_run=False,
                        last_signal={'asset':asset,'side':side.value,'gate':'operator_execution_test','confidence':0})
                    if time.monotonic()>deadline:
                        raise RuntimeError('Settlement unresolved; position remains tracked. No further orders will be placed')
                    page.wait_for_timeout(1000) if page is not None else time.sleep(1)
                row=next(r for r in ledger.trades_df_rows(platform) if r['idempotency_key']==order.idempotency_key)
                item.update(result=row['result'],pnl=row['pnl'])
                report['realized_gross_pnl']=sum(float(r.get('pnl') or 0) for r in report['orders'])
                save();print('DEMO SETTLEMENT',platform,side.value,row['result'],'gross P/L=',row['pnl'],flush=True)
                if row['result'] not in {'win','loss'} or not order.ok:
                    raise RuntimeError('Test did not complete cleanly; review recorded result before more orders')
            report['state']='completed' if len(report['orders'])==len(sides) else 'stopped'
            save();print('RESULT REPORT:',report_path,flush=True)
            return 0
        except Exception as exc:
            report['state']='blocked';report['error']=str(exc);save()
            print('EXECUTION TEST BLOCKED:',str(exc),flush=True)
            return 1
        finally:
            write_status(platform,state='stopped',desk='execution_test',mode='demo_execution_test')
            ledger.export_csv(platform)
            if session:session.close()


if __name__=='__main__':
    raise SystemExit(main())
