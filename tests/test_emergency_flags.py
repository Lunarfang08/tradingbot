from pathlib import Path

from shared.emergency import EMERGENCY_FLAG, set_emergency_stop, write_emergency_flags


def test_emergency_flag_roundtrip(tmp_path, monkeypatch):
    flag = tmp_path / "emergency.flag"
    monkeypatch.setattr("shared.emergency.EMERGENCY_FLAG", flag)
    monkeypatch.setattr("shared.emergency.RUNTIME_DIR", tmp_path)
    write_emergency_flags(active=True)
    assert flag.exists()
    write_emergency_flags(active=False)
    assert not flag.exists()


def test_set_emergency_stop_writes_yaml_and_flag(tmp_path, monkeypatch):
    shared = tmp_path / "shared.yaml"
    shared.write_text("allow_live_trading: false\ntrading_enabled: true\nemergency_stop: false\n")
    flag = tmp_path / "emergency.flag"
    monkeypatch.setattr("shared.emergency.SHARED_PATH", shared)
    monkeypatch.setattr("shared.emergency.EMERGENCY_FLAG", flag)
    monkeypatch.setattr("shared.emergency.RUNTIME_DIR", tmp_path)
    monkeypatch.setattr("shared.emergency.load_shared", lambda: {
        "allow_live_trading": False,
        "trading_enabled": True,
        "emergency_stop": False,
    })
    data = set_emergency_stop(stop=True, disable_trading=True, flatten_binance=False)
    assert data["emergency_stop"] is True
    assert data["trading_enabled"] is False
    assert flag.exists()
