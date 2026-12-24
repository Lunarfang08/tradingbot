from unittest.mock import patch

import pandas as pd

from agents.signal_council import SignalCouncil
from agents.llm_predictor import LlmCall
from agents.types import Side, Vote
from shared.config_loader import load_yaml


def council():
    return SignalCouncil({'voters':{'mtf_alignment':{'weight':.3,'confirm_only':True}},
        'llm_predictor':{'enabled':True,'mode':'primary','only_on_rule_setup':True}}, {})


def test_confirm_only_vote_does_not_spend_predictor_tokens():
    c=council()
    with patch.object(c.llm,'predict') as predict:
        result=c._llm_vote(pd.DataFrame(),[Vote('mtf_alignment',Side.CALL,.85)],'EURUSD',85)
    predict.assert_not_called()
    assert result.side==Side.FLAT and result.detail['reason']=='no_rule_setup (no LLM call)'


def test_rule_trigger_can_reach_llm_and_none_is_respected():
    c=council()
    frame=pd.DataFrame({'close':[1.1]*250})
    with patch.object(c.llm,'snapshot',return_value={}), patch.object(c.llm,'predict',return_value=LlmCall('NONE',.95)) as predict:
        result=c._llm_vote(frame,[Vote('rsi_ema_bb',Side.CALL,.75)],'EURUSD',85)
    predict.assert_called_once()
    assert result.side==Side.FLAT  # confidence in abstention never becomes a trade


def test_profile_is_small_demo_only_with_exit_protection():
    cfg=load_yaml('config/agents.yaml'); shared=load_yaml('config/shared.yaml')
    assert shared['allow_live_trading'] is False
    assert cfg['platforms']['quotex']['stake']==1
    bn=cfg['platforms']['binance']
    assert bn['min_notional_usdt']==bn['max_notional_usdt']==12 and bn['hold_minutes']==180
    assert cfg['llm']['enabled'] and cfg['llm']['veto_enabled'] and cfg['llm']['require_review']
    assert cfg['llm_predictor']['mode']=='advisor' and cfg['llm_predictor']['only_on_rule_setup']
    exits=load_yaml('config/binance.yaml')['exits']
    assert exits['stop_loss_percent']>0 and exits['take_profit_percent']>0
