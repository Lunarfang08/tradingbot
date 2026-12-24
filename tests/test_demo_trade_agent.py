from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from agents.demo_trade_agent import DemoTradeAgent
from agents.llm_oracle import OracleResult
from agents.types import Side
from quotex.feed import QuotexFeed
from shared.config_loader import load_yaml
from shared.ledger import Ledger


NOW = datetime(2026, 12, 4, 1, tzinfo=timezone.utc)
ASSET = "BTC/USDT"


def make_agent(tmp_path, **overrides):
    cfg = load_yaml("config/agents.yaml")
    policy = {
        **cfg["price_move_demo"]["agent"],
        "min_profit_probability": 0,
        "min_move_bps": {**cfg["price_move_demo"]["agent"]["min_move_bps"], "binance": 4},
        **overrides,
    }
    ledger = Ledger(tmp_path / "demo.db")
    agent = DemoTradeAgent("binance", policy, cfg["llm"], ledger, cost_rate=0.003)
    agent.review_available = MagicMock(return_value=True)
    agent.oracle.review_setup = MagicMock(return_value=OracleResult(False, "coherent", 0.8))
    return agent


def assess(agent, asset=ASSET, now=NOW, move=-8):
    return agent.assess(asset, Side.BUY, {"payout": None, "move_bps": move}, now=now)[0]


def test_one_billable_review_then_deterministic_fallback_and_restart_budget(tmp_path):
    agent = make_agent(tmp_path, review_limit=1)
    assert assess(agent, move=-1).reason == "below_move_threshold"
    agent.oracle.review_setup.assert_not_called()
    assert assess(agent).context["review"] == "accepted"
    agent.oracle.review_setup.assert_called_once()
    restarted = make_agent(tmp_path, review_limit=1)
    decision = assess(restarted, now=NOW + timedelta(minutes=30))
    assert decision.approved and decision.context["review"] == "budget_exhausted"
    restarted.oracle.review_setup.assert_not_called()


@pytest.mark.parametrize(("wins", "loss_pnl", "approved"), [(27, -0.1, True), (26, -0.1, False), (27, -2, False)])
def test_profit_gate_uses_recent_net_results(tmp_path, wins, loss_pnl, approved):
    agent = make_agent(tmp_path, min_profit_probability=0.75)
    assert assess(agent).reason == "below_profit_probability"
    assert not agent.oracle.review_setup.called

    for index in range(30):
        pnl = 0.1 if index < wins else (0 if index == 29 else loss_pnl)
        agent.ledger.record_trade(platform="binance", asset=ASSET, direction="BUY", stake=12,
            ts=(NOW - timedelta(days=1)).isoformat(), result="win" if pnl > 0 else "loss" if pnl < 0 else "flat",
            pnl=pnl, idempotency_key=f"settled{index}", reason="agent_entry", extra={"fees_complete": True})
    agent.ledger.record_trade(platform="binance", asset=ASSET, direction="BUY", stake=12,
        ts=(NOW - timedelta(days=1)).isoformat(), result="loss", pnl=-99,
        idempotency_key="missing-fees", reason="agent_entry")
    decision = assess(agent)
    assert decision.approved is approved
    assert decision.context["profit_samples"] == 30


def test_strong_veto_survives_restart_but_provider_abstention_can_trade(tmp_path):
    agent = make_agent(tmp_path)
    agent.oracle.review_setup.return_value = OracleResult(True, "unstable", 0.9)
    assert assess(agent).reason == "llm_veto"
    restarted = make_agent(tmp_path)
    assert assess(restarted, now=NOW + timedelta(seconds=1)).reason == "llm_veto_cooldown"
    restarted.oracle.review_setup.assert_not_called()
    restarted.oracle.review_setup.return_value = OracleResult(False, "timeout", 0, abstained=True)
    decision = assess(restarted, now=NOW + timedelta(minutes=16))
    assert decision.approved and decision.context["review"] == "abstained"


def test_learning_uses_settled_net_outcomes_and_stays_local(tmp_path):
    agent = make_agent(tmp_path)
    agent.review_available.return_value = False
    assert assess(agent, move=-4.1).approved
    before = NOW - timedelta(days=1)
    for index, (result, pnl, dry_run, reason) in enumerate([
        ("win", 0.01, False, "agent_entry"),
        ("loss", -1, True, "agent_entry"),
        ("loss", -1, False, "execution_test"),
        ("pending", -1, False, "agent_entry"),
    ]):
        agent.ledger.record_trade(platform="binance", asset=ASSET, direction="BUY", stake=12,
            ts=before.isoformat(), idempotency_key=str(index), result=result, pnl=pnl,
            reason=reason, extra={"dry_run": dry_run})
    decision = assess(agent, move=-4.1)
    assert decision.reason == "below_move_threshold"
    assert decision.context["learned_samples"] == decision.context["learned_losses_after_costs"] == 1
    assert assess(agent, asset="ETH/USDT", move=-4.1).approved
    assert assess(agent, move=-8).approved


def test_daily_entry_count_does_not_block_an_eligible_trade(tmp_path):
    agent = make_agent(tmp_path)
    for i in range(12):
        agent.ledger.record_trade(platform="binance", asset=ASSET, ts=NOW.isoformat(),
                                  idempotency_key=f"trade{i}", result="win", stake=12, pnl=0.1)
    decision = assess(agent, now=NOW + timedelta(seconds=2))
    assert decision.approved and decision.context["entries_today"] == 12
    agent.oracle.review_setup.assert_called_once()


def test_history_poll_has_no_navigation_click():
    page = MagicMock()
    page.locator.return_value.count.return_value = 0
    assert QuotexFeed(page).scrape_deals_history() == []
    page.locator.assert_called_once()
    page.locator.return_value.first.click.assert_not_called()
    page.goto.assert_not_called()
