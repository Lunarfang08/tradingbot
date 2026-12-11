from types import SimpleNamespace

from agents.orchestrator import guard_quotex_account
from quotex.browser_session import QuotexSession


class FakePage:
    def __init__(self, url, text="", title=""):
        self.url, self._text, self._title = url, text, title

    def evaluate(self, *_a, **_k):
        return self._text

    def title(self):
        return self._title


def _s(page):
    s = QuotexSession.__new__(QuotexSession)
    s.page = page
    return s


def test_unknown_account_on_live_trade_path_is_live():
    assert _s(FakePage("https://quotex.com/en/trade", "TRADE SUPPORT Deposit")).is_live_account_ui()


def test_live_text_on_trade_path_is_live():
    assert _s(FakePage("https://quotex.com/en/trade", "LIVE ACCOUNT $0.10")).is_live_account_ui()


def test_demo_badge_is_demo_even_on_trade_url():
    assert not _s(FakePage("https://quotex.com/en/trade", "DEMO ACCOUNT $10000")).is_live_account_ui()


def test_demo_trade_path_without_badge_text_is_demo():
    """Current Quotex UI: /en/demo-trade + title Demo trading, no DEMO ACCOUNT string."""
    page = FakePage(
        "https://quotex.com/en/demo-trade",
        "TRADE SUPPORT ACCOUNT Deposit Withdrawal Buy Sell",
        title="Demo trading | Quotex",
    )
    assert not _s(page).is_live_account_ui()


def test_demo_trade_path_alone_is_demo():
    assert not _s(FakePage("https://quotex.com/en/demo-trade", "Buy Sell")).is_live_account_ui()


def test_demo_trade_url_with_both_badges_in_switcher_is_demo():
    text = "DEMO ACCOUNT $1945 LIVE ACCOUNT $0.10 Deposit Withdrawal"
    assert not _s(FakePage("https://quotex.com/en/demo-trade", text)).is_live_account_ui()


def test_eval_error_is_live_fail_closed():
    page = FakePage("https://quotex.com/en/demo-trade", "DEMO ACCOUNT")

    def boom(*_a, **_k):
        raise RuntimeError("page closed")

    page.evaluate = boom
    assert _s(page).is_live_account_ui()


def test_guard_exception_refuses_not_ok():
    session = SimpleNamespace(is_live_account_ui=lambda: (_ for _ in ()).throw(RuntimeError("dom")))
    state, attempted = guard_quotex_account(session, False)
    assert state == "refusing_live_account"
    assert attempted is False


def test_closed_demo_tab_is_disconnected_even_with_demo_url():
    page = FakePage("https://quotex.com/en/demo-trade", "DEMO ACCOUNT")
    page.is_closed = lambda: True
    assert not _s(page)._looks_logged_in()
