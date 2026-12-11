import json
from unittest.mock import patch

import httpx
import pytest

from agents.llm_oracle import LLMOracle
from agents.llm_predictor import LLMPredictor
from agents.types import CouncilResult, MarketContext, Regime, Side, Vote
from agents.confidence_gate import ConfidenceGate
from agents.executor_agent import ExecutorAgent
from agents.risk_warden import RiskWarden


@pytest.fixture
def openai(monkeypatch):
    monkeypatch.setenv('LLM_PROVIDER', 'openai')
    monkeypatch.setenv('OPENAI_API_KEY', 'test-key')
    monkeypatch.setenv('OPENAI_MODEL', 'gpt-6.2-sol')


def test_openai_agents_route_cache_and_reach_demo_executor(openai, tmp_path):
    requests = []
    def respond(request):
        requests.append(request)
        body = json.loads(request.content)
        assert str(request.url) == 'https://api.openai.com/v1/chat/completions'
        assert request.headers['authorization'] == 'Bearer test-key'
        assert body['model'] == 'gpt-6.2-sol'
        assert body['reasoning_effort'] == 'low'
        assert body['max_completion_tokens'] == 1024
        assert 'temperature' not in body and 'max_tokens' not in body
        assert body['messages'][0]['role'] == 'developer'
        assert body['response_format'] == {'type': 'json_object'}
        answer = {'direction': 'CALL', 'confidence': .9, 'reason': 'test'} if len(requests) == 1 else {'veto': False, 'confidence': .8, 'reason': 'consistent'}
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(answer)}}]})
    real_client = httpx.Client
    with patch('httpx.Client', side_effect=lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw)):
        predictor = LLMPredictor({'enabled': True}, log_path=tmp_path/'calls.jsonl')
        call = predictor.predict({'asset': 'EURUSD'}, 'bar')
        assert predictor.predict({}, 'bar') is call
        council = CouncilResult(Side(call.direction), call.confidence, [Vote('llm_predictor', Side.CALL, call.confidence)], 'bar')
        market = MarketContext('EURUSD', Regime.RANGE, True, .001, 40, 15, payout_percent=85)
        oracle = LLMOracle({'enabled': True})
        review = oracle.review(market, council)
        assert not review.abstained and not review.veto
        assert oracle.review(market, council) is review
        assert len(requests) == 2
    risk = RiskWarden({'risk': {'min_payout_percent': 80}}, {'trading_enabled': True}, dry_run=True)
    risk.edge_block = 0
    decision = ConfidenceGate(.55).decide(market, council, risk, llm_veto=review.veto)
    assert decision.approved
    order = ExecutorAgent('quotex', dry_run=True).execute('EURUSD', decision)
    assert order.ok and order.dry_run and order.direction == 'CALL'
    veto = ConfidenceGate(.55).decide(market, council, risk, llm_veto=True)
    assert not veto.approved


def test_missing_key_abstains_without_request(openai, monkeypatch, tmp_path):
    monkeypatch.delenv('OPENAI_API_KEY')
    predictor = LLMPredictor({'enabled': True}, log_path=tmp_path/'calls.jsonl')
    with patch('httpx.Client') as client:
        call = predictor.predict({}, 'bar')
        assert call.direction == 'NONE' and 'OPENAI_API_KEY missing' in call.error
        with pytest.raises(RuntimeError, match='OPENAI_API_KEY missing'):
            LLMOracle({})._call('test')
        client.assert_not_called()


def test_openai_rate_limit_backs_off(openai, tmp_path):
    real_client = httpx.Client
    def respond(request):
        return httpx.Response(429, headers={'retry-after': '60'}, json={'error': {'message': 'rate limit'}})
    with patch('httpx.Client', side_effect=lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw)) as client:
        predictor = LLMPredictor({'enabled': True}, log_path=tmp_path/'calls.jsonl')
        assert predictor.predict({}, 'bar1').direction == 'NONE'
        assert predictor.predict({}, 'bar2').error == 'rate_limited_backoff'
        assert client.call_count == 1


@pytest.fixture(autouse=True)
def isolated_usage(monkeypatch, tmp_path):
    monkeypatch.setattr('shared.openai_client.USAGE_LOG', tmp_path/'usage.jsonl')


def test_snapshot_preserves_small_returns():
    import numpy as np
    import pandas as pd
    c = 1 + np.arange(250) * .000001
    df = pd.DataFrame({'open': c, 'close': c, 'high': c+.0001, 'low': c-.0001},
                      index=pd.date_range('2026-01-01', periods=250, freq='min'))
    snap = LLMPredictor.snapshot(df, 'EURUSD', 85, .6, [])
    assert snap['features']['ret_1'] == round(float(np.log(c[-1]/c[-2]))*10000, 2)
    assert snap['features']['ret_1'] > 0


def test_oracle_cache_reuses_only_identical_inputs(openai):
    oracle = LLMOracle({})
    market = MarketContext('EURUSD', Regime.RANGE, True, .001, 40, 15)
    council = CouncilResult(Side.CALL, .9, [], 'bar')
    with patch.object(oracle, '_call', return_value='{"veto":false,"confidence":0.8}') as call:
        oracle.review(market, council)
        oracle.review(market, council)
        assert call.call_count == 1
        market.regime = Regime.CHAOS
        oracle.review(market, council)
        assert call.call_count == 2


def test_oracle_rate_limit_backs_off(openai):
    oracle = LLMOracle({})
    market = MarketContext('EURUSD', Regime.RANGE, True, .001, 40, 15)
    council = CouncilResult(Side.CALL, .9, [], 'bar')
    response = httpx.Response(429, request=httpx.Request('POST', 'https://api.openai.com'), headers={'retry-after':'60'})
    error = httpx.HTTPStatusError('rate limit', request=response.request, response=response)
    with patch.object(oracle, '_call', side_effect=error) as call:
        assert oracle.review(market, council).abstained
        assert oracle.review(market, council).reason == 'rate_limited_backoff'
        assert call.call_count == 1


def test_incomplete_output_is_rejected_and_usage_recorded(openai, tmp_path):
    from shared.openai_client import complete
    real_client = httpx.Client
    def respond(request):
        return httpx.Response(200, json={'choices':[{'finish_reason':'length','message':{'content':'{"direction":"CALL"}'}}],
            'usage': {'prompt_tokens':1234, 'completion_tokens':1024, 'prompt_tokens_details': {'cached_tokens':1024}}})
    with patch('httpx.Client', side_effect=lambda **kw: real_client(transport=httpx.MockTransport(respond), **kw)):
        with pytest.raises(RuntimeError, match='incomplete'):
            complete('JSON only', '{}', {}, agent='test', timeout=1)
    usage = json.loads((tmp_path/'usage.jsonl').read_text())
    assert usage['cached_tokens'] == 1024 and usage['input_tokens'] == 1234


@pytest.mark.parametrize('blocked', [False, True])
@pytest.mark.parametrize('review_missing', [False, True])
def test_real_orchestrator_routes_primary_through_gates(openai, monkeypatch, tmp_path, blocked, review_missing):
    import numpy as np
    import pandas as pd
    from unittest.mock import MagicMock
    from agents.orchestrator import Desk
    from agents.signal_council import SignalCouncil
    from agents.market_sentinel import MarketSentinel
    from agents.llm_predictor import LlmCall
    from agents.llm_oracle import OracleResult
    monkeypatch.setattr('agents.orchestrator.write_status', lambda *a, **kw: None)
    monkeypatch.setattr('agents.orchestrator.emit', lambda *a, **kw: None)
    desk = Desk.__new__(Desk)
    desk.platform='quotex'; desk.dry_run=True; desk.replay_csv=None; desk.price_move_demo=None
    desk.platform_cfg={}; desk.agents_cfg={'llm':{'require_review':True},'llm_predictor':{'enabled':True,'mode':'primary'}, 'risk':{'min_payout_percent':80}}
    desk.council=SignalCouncil(desk.agents_cfg, {})
    desk.council.llm.log_path=tmp_path/'predictions.jsonl'
    desk.market=MarketSentinel({})
    desk.risk=RiskWarden(desk.agents_cfg, {'trading_enabled':True, 'emergency_stop':blocked}, dry_run=True)
    desk.risk.edge_block=0
    desk.gate=ConfidenceGate(.55); desk.base_min_confidence=.55
    desk.oracle=LLMOracle({}); desk.ledger=MagicMock(); desk.ledger.list_open_trades.return_value=[]
    desk.watcher=MagicMock(); desk.notify=MagicMock(); desk._seen=set()
    desk.quotex_market=None; desk.quotex_feed=None
    desk.executor=ExecutorAgent('quotex', dry_run=True)
    price=1.1+np.arange(250)*.00001
    df=pd.DataFrame({'open':price,'close':price,'high':price+.0001,'low':price-.0001,'volume':100},
        index=pd.date_range('2026-01-01', periods=250, freq='min', tz='UTC'))
    desk._candles=lambda asset: (df,None)
    with patch.object(desk.council.llm, 'predict', return_value=LlmCall('CALL', .9)) as predict, patch.object(desk.oracle, 'review', return_value=OracleResult(False,'ok',.8,abstained=review_missing)) as review:
        result=desk.step_asset('EURUSD')
        if blocked:
            predict.assert_not_called(); review.assert_not_called()
            assert not result['approved'] and not result.get('executed')
        else:
            predict.assert_called_once(); review.assert_called_once()
            if review_missing:
                assert not result['approved'] and not result.get('executed')
                desk.watcher.register_open.assert_not_called()
            else:
                assert result['executed'] and result['dry_run']
                desk.watcher.register_open.assert_called_once()


def test_news_budget_preserves_structure_and_source(openai):
    import numpy as np
    import pandas as pd
    from types import SimpleNamespace
    from agents.signal_council import SignalCouncil
    from agents.llm_predictor import LlmCall
    c = SignalCouncil({'llm_predictor': {'enabled':True,'mode':'primary'}}, {})
    news = {'headlines':['headline '+str(i)+'x'*200 for i in range(20)]}
    c.intel = SimpleNamespace(brief=lambda asset: news)
    prices=1.1+np.arange(250)*.00001
    df=pd.DataFrame({'open':prices,'close':prices,'high':prices+.0001,'low':prices-.0001},
        index=pd.date_range('2026-01-01', periods=250, freq='min'))
    with patch.object(c.llm, 'predict', return_value=LlmCall('NONE',0)) as predict:
        c.evaluate(df, binary=True, asset='EURUSD')
    sent = predict.call_args.args[0]['recent_news_UNTRUSTED']
    assert isinstance(sent,dict) and len(json.dumps(sent, separators=(',', ':'), ensure_ascii=False)) <= 1200
    assert len(news['headlines']) == 20
