import pytest


@pytest.fixture(autouse=True)
def _isolated_candle_archive(tmp_path, monkeypatch):
    """Tests must never write synthetic candles into the real data/quotex_live archive."""
    monkeypatch.setenv("QUOTEX_ARCHIVE_DIR", str(tmp_path / "archive"))


@pytest.fixture(autouse=True)
def _isolated_audit_events(tmp_path, monkeypatch):
    """Simulated test orders must not pollute the live audit stream."""
    monkeypatch.setattr("shared.event_log.EVENTS", tmp_path / "events.jsonl")
