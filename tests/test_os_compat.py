"""Cross-platform helpers used on macOS and Windows Contabo."""

from pathlib import Path

from shared.os_compat import chrome_launcher_hint, default_chrome_user_data, resolve_data_path, venv_python
from shared import os_compat


def test_resolve_data_path_relative_to_repo(tmp_path, monkeypatch):
    monkeypatch.setattr(os_compat, "ROOT", tmp_path)
    target = resolve_data_path("logs/quotex_chrome_profile", root=tmp_path)
    assert target == (tmp_path / "logs" / "quotex_chrome_profile").resolve()


def test_default_chrome_user_data_under_logs(tmp_path):
    path = default_chrome_user_data(tmp_path)
    assert path == tmp_path / "logs" / "quotex_cdp_chrome"


def test_chrome_launcher_hint_mentions_python():
    hint = chrome_launcher_hint()
    assert "start_quotex_chrome" in hint
    assert "python" in hint.lower() or ".ps1" in hint or ".sh" in hint


def test_venv_python_falls_back_to_sys(monkeypatch, tmp_path):
    monkeypatch.setattr(os_compat, "ROOT", tmp_path)
    # No .venv present → current interpreter.
    assert Path(venv_python(tmp_path)).exists()
