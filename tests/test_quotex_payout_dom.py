"""Regression for a deposit bonus being mistaken for the active pair payout."""
import shutil
from pathlib import Path

import pytest

from quotex.market_data import QuotexMarketData


def test_pair_payout_excludes_promotion():
    api = pytest.importorskip("playwright.sync_api")
    with api.sync_playwright() as p:
        executable = shutil.which("google-chrome")
        mac = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        if mac.exists():
            executable = str(mac)
        try:
            browser = p.chromium.launch(headless=True, **({"executable_path": executable} if executable else {}))
        except api.Error:
            pytest.skip("Chromium is unavailable")
        try:
            page = browser.new_page(viewport={"width": 1455, "height": 950})
            page.set_content('<div style="position:absolute;left:816px;top:21px">50%</div><div style="position:absolute;left:1250px;top:88px">EUR/USD<br>80%</div>')
            assert QuotexMarketData(page, {}).read_payout_percent() == 80
            page.set_content('<div style="position:absolute;left:816px;top:21px">50%</div>')
            assert QuotexMarketData(page, {}).read_payout_percent() is None
        finally:
            browser.close()


@pytest.mark.parametrize("layout", ["selected", "dashboard_same_window", "dashboard_other_window"])
def test_deal_button_targets_only_trade_panel(layout):
    from quotex.executor import QuotexExecutor

    api = pytest.importorskip("playwright.sync_api")
    chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    executable = str(chrome) if chrome.exists() else shutil.which("google-chrome")
    with api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True, **({"executable_path": executable} if executable else {}))
        except api.Error:
            pytest.skip("Chromium is unavailable")
        with browser:
            context = browser.new_context()
            page = context.new_page()
            page.set_content("""
                <button onclick="window.wrong = true">Buy</button>
                <div style="width:350px; margin-left:auto">
                  Investment <input value="1"> Time <input value="00:01:00">
                  <div><button onclick="window.clicked = 'Buy'">Buy</button></div>
                  <div><button onclick="window.clicked = 'Sell'">Sell</button></div>
                </div>
            """)
            if layout != "selected":
                dashboard = context.new_page() if layout == "dashboard_same_window" else browser.new_page()
                dashboard.set_content("<h1>Dashboard</h1>")
                dashboard.bring_to_front()
            executor = QuotexExecutor(page, {})
            for side, label in [("CALL", "Buy"), ("PUT", "Sell")]:
                assert executor._click_deal_button(side, lambda: None)
                assert page.evaluate("window.clicked") == label
                assert not page.evaluate("!!window.wrong")


def test_uncertain_click_is_not_retried():
    from unittest.mock import MagicMock

    from quotex.executor import QuotexExecutor

    page = MagicMock()
    handle = page.get_by_role.return_value.all.return_value = [MagicMock()]
    button = handle[0].element_handle.return_value
    button.click.side_effect = [None, TimeoutError("ambiguous dispatch")]
    with pytest.raises(RuntimeError, match="submission_uncertain"):
        QuotexExecutor(page, {})._click_deal_button("PUT", lambda: None)
    assert button.click.call_count == 2
    assert button.click.call_args_list[0].kwargs["trial"]
