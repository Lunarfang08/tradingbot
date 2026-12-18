import pytest

from shared.ledger import Ledger
from shared import stats


@pytest.fixture
def daily_data(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path / "ledger.db")
    monkeypatch.setattr("shared.ledger.Ledger", lambda *a, **kw: ledger)
    monkeypatch.setattr(stats, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(stats, "REPORTS", tmp_path / "reports")
    monkeypatch.setattr(stats, "_today", lambda: "2026-11-27")
    monkeypatch.setattr(stats, "read_all", lambda: {})
    return ledger


def test_trade_history_keeps_all_dates_and_filters(daily_data):
    daily_data.record_trade(
        platform="quotex",
        asset="EURUSD",
        direction="CALL",
        ts="2026-11-25T12:00:00Z",
        result="loss",
        pnl=-1,
        stake=1,
        idempotency_key="old-loss",
    )
    daily_data.record_trade(
        platform="quotex",
        asset="GBPUSD",
        direction="PUT",
        ts="2026-11-27T08:00:00Z",
        result="win",
        pnl=0.8,
        stake=1,
        idempotency_key="today-win",
    )
    daily_data.record_trade(
        platform="binance",
        asset="BTC/USDT",
        direction="BUY",
        ts="2026-11-27T09:00:00Z",
        result="win",
        pnl=2,
        stake=25,
        idempotency_key="bn-win",
        extra={"dry_run": True},
    )

    all_rows = stats.trade_history_payload()
    assert all_rows["persisted"] is True
    assert all_rows["all_time"]["total_trades"] == 3
    assert all_rows["total_matched"] == 3
    assert [t["date"] for t in all_rows["trades"]] == ["2026-11-27", "2026-11-27", "2026-11-25"]
    assert "2026-11-25" in all_rows["available"]["dates"]

    wins = stats.trade_history_payload(result="win", include_dry_run=False)
    assert wins["total_matched"] == 1
    assert wins["trades"][0]["asset"] == "GBPUSD"
    assert wins["summary"]["wins"] == 1
    assert wins["summary"]["net_pnl"] == 0.8

    by_day = stats.trade_history_payload(date_from="2026-11-25", date_to="2026-11-25")
    assert by_day["total_matched"] == 1
    assert by_day["by_date"][0]["date"] == "2026-11-25"
    assert by_day["by_date"][0]["losses"] == 1

    asset = stats.trade_history_payload(asset="btc")
    assert asset["total_matched"] == 1
    assert asset["trades"][0]["platform"] == "binance"
