import json
import logging

from shared.event_log import emit
from shared.logging_utils import RedactingFormatter, setup_logging


def test_order_audit_links_decision_and_broker_order(tmp_path):
    emit("order_result", "submitted", platform="binance", decision_id=23,
         idempotency_key="test-attempt", broker_order_id="demo-order", dry_run=False)
    row = json.loads((tmp_path / "events.jsonl").read_text())
    assert row["decision_id"] == 23 and row["broker_order_id"] == "demo-order"
    assert row["platform"] == "binance" and row["ts"]


def test_credentials_are_redacted_from_messages_and_tracebacks(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-private-key")
    formatter = RedactingFormatter("%(message)s")
    try:
        raise RuntimeError("failed test-private-key")
    except RuntimeError:
        import sys
        record = logging.LogRecord("test", logging.ERROR, "test", 1,
                                   "request %s", ("test-private-key",), sys.exc_info())
    text = formatter.format(record)
    assert "test-private-key" not in text and "[REDACTED]" in text


def test_separate_platform_log_names(tmp_path):
    before = list(logging.getLogger().handlers)
    try:
        q = setup_logging(log_dir=tmp_path, platform="quotex")
        b = setup_logging(log_dir=tmp_path, platform="binance")
        assert q != b and "bot_quotex_" in q.name and "bot_binance_" in b.name
    finally:
        for handler in list(logging.getLogger().handlers):
            if handler not in before:
                logging.getLogger().removeHandler(handler)
                handler.close()


def test_audit_write_failure_does_not_interrupt_exit_management(tmp_path,monkeypatch,caplog):
    monkeypatch.setattr("shared.event_log.EVENTS",tmp_path)
    emit("exit_receipt","confirmed",platform="binance")
    assert "Audit stream write failed" in caplog.text
