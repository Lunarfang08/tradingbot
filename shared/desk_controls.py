"""Start/stop desks from the dashboard and edit operator-facing thresholds.

Keeps process PIDs under logs/runtime/processes.json so a non-technical
operator can drive Quotex Chrome, Quotex/Binance desks, and the Exness
bridge from the UI without opening terminals.

Threshold edits are stored in logs/runtime/operator_controls.json so we do
not rewrite commented YAML configs. Running desks pick these up each loop.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from shared.config_loader import ROOT, load_shared, load_yaml
from shared.os_compat import (
    IS_WINDOWS,
    chrome_launcher_hint,
    find_pids_listening_on_port,
    find_pids_matching,
    kill_process_tree,
    pid_alive,
    venv_python,
)

RUNTIME = ROOT / "logs" / "runtime"
PROCESSES_PATH = RUNTIME / "processes.json"
OPERATOR_PATH = RUNTIME / "operator_controls.json"
SHARED_PATH = ROOT / "config" / "shared.yaml"

SERVICES = ("chrome", "quotex", "binance", "exness")

SERVICE_LABELS = {
    "chrome": "Quotex Chrome",
    "quotex": "Quotex bot",
    "binance": "Binance bot",
    "exness": "Exness bridge",
}

# Keep Popen handles so exited children are reaped (avoids zombie "still running" UI).
_POPENS: dict[str, subprocess.Popen] = {}

# Operator-facing catalogs (dropdown options). Selected subset is stored in operator_controls.json.
QUOTEX_ASSET_OPTIONS = [
    "EURUSD",
    "GBPUSD",
    "USDJPY",
    "AUDUSD",
    "USDCAD",
    "USDCHF",
    "NZDUSD",
    "EURGBP",
    "EURJPY",
    "GBPJPY",
    "EURUSD_OTC",
    "GBPUSD_OTC",
    "USDJPY_OTC",
    "AUDUSD_OTC",
    "USDCAD_OTC",
    "USDCHF_OTC",
    "NZDUSD_OTC",
    "EURGBP_OTC",
    "EURJPY_OTC",
    "GBPJPY_OTC",
]

BINANCE_PAIR_OPTIONS = [
    "BTC/USDT",
    "ETH/USDT",
    "BNB/USDT",
    "SOL/USDT",
    "XRP/USDT",
    "ADA/USDT",
    "DOGE/USDT",
    "AVAX/USDT",
    "LINK/USDT",
    "DOT/USDT",
    "MATIC/USDT",
    "LTC/USDT",
]

# Exness MT5 symbols (cent/standard "m" suffix as used on Exness demo).
EXNESS_ASSET_OPTIONS = [
    "BTCUSDm",
    "ETHUSDm",
    "EURUSDm",
    "GBPUSDm",
    "USDJPYm",
    "XAUUSDm",
    "EURUSD",
    "GBPUSD",
    "USDJPY",
    "XAUUSD",
    "BTCUSD",
    "ETHUSD",
]

EXNESS_CONTROLS_NAME = "raflay_desk_controls.ini"
EXNESS_DROP_DIR = ROOT / "logs" / "exness_mt5_files"
DEFAULT_EXNESS_MOVE_BPS = 5.0
DEFAULT_EXNESS_ASSETS = ["BTCUSDm", "EURUSDm", "GBPUSDm", "USDJPYm"]

STRATEGY_MODE_OPTIONS = ("price_move", "trend_breakout")

# Research-backed optimal defaults (data/binance_long 1h backtest + Exness spread realities).
BEST_DEFAULTS: dict[str, Any] = {
    "min_confidence": 0.60,
    "min_move_bps": {
        "quotex": 3.0,
        "binance": 28.0,  # > ~20 bps round-trip Binance spot taker fees
        "exness": 5.0,
    },
    "strategy_mode": {
        "quotex": "price_move",
        "binance": "trend_breakout",
        "exness": "trend_breakout",
    },
    "assets": {
        "quotex": ["EURUSD", "GBPUSD", "EURUSD_OTC", "GBPUSD_OTC"],
        "binance": ["BTC/USDT", "ETH/USDT"],
        "exness": ["BTCUSDm", "EURUSDm", "GBPUSDm", "USDJPYm"],
    },
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return dict(default)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return dict(default)
    return data if isinstance(data, dict) else dict(default)


def _write_json(path: Path, data: dict[str, Any]) -> None:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temp.replace(path)


def read_operator_controls() -> dict[str, Any]:
    return _read_json(OPERATOR_PATH, {})


def _read_registry() -> dict[str, Any]:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    data = _read_json(PROCESSES_PATH, {"services": {}})
    data.setdefault("services", {})
    return data


def _write_registry(data: dict[str, Any]) -> None:
    data["updated_at"] = _now()
    _write_json(PROCESSES_PATH, data)


def _pid_alive(pid: int | None) -> bool:
    """True only for a live (non-zombie) process. Safe on Windows."""
    return pid_alive(pid)


def _reap_children() -> None:
    """Poll tracked Popen objects so dead desks don't linger as zombies."""
    dead: list[str] = []
    for name, proc in list(_POPENS.items()):
        try:
            code = proc.poll()
        except Exception:  # noqa: BLE001
            dead.append(name)
            continue
        if code is not None:
            dead.append(name)
    for name in dead:
        _POPENS.pop(name, None)
        registry = _read_registry()
        entry = registry.get("services", {}).get(name)
        if entry and not _pid_alive(entry.get("pid")):
            registry["services"].pop(name, None)
            _write_registry(registry)
        if name in {"quotex", "binance"}:
            _clear_stale_lock(name)


def _chrome_port_open(port: int = 9222) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def _lock_path(platform: str) -> Path:
    return RUNTIME / f"{platform}.lock"


def _lock_pid(platform: str) -> int | None:
    path = _lock_path(platform)
    if not path.exists():
        return None
    try:
        raw = path.read_text(encoding="utf-8").strip()
        return int(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None


def _clear_stale_lock(platform: str) -> None:
    """Remove desk lock when its PID is gone/zombie so Stop + Start work again."""
    path = _lock_path(platform)
    pid = _lock_pid(platform)
    if not path.exists():
        return
    if pid is None or not _pid_alive(pid):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _python() -> str:
    return venv_python(ROOT)


def _log_path(service: str) -> Path:
    return ROOT / "logs" / f"control_{service}.log"


def _spawn(service: str, cmd: list[str], *, env: dict[str, str] | None = None) -> dict[str, Any]:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    log_path = _log_path(service)
    log_fh = log_path.open("a", encoding="utf-8")
    log_fh.write(f"\n===== start {_now()} =====\n$ {' '.join(cmd)}\n")
    log_fh.flush()
    full_env = os.environ.copy()
    if env:
        full_env.update(env)
    full_env.setdefault("TELEGRAM_ENABLED", "false")
    popen_kwargs: dict[str, Any] = {
        "cwd": str(ROOT),
        "env": full_env,
        "stdout": log_fh,
        "stderr": subprocess.STDOUT,
    }
    if IS_WINDOWS:
        # New process group so dashboard stop can taskkill the tree.
        if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    else:
        popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **popen_kwargs)
    log_fh.close()
    _POPENS[service] = proc
    registry = _read_registry()
    registry["services"][service] = {
        "pid": proc.pid,
        "cmd": cmd,
        "started_at": _now(),
        "log": str(log_path),
        "label": SERVICE_LABELS.get(service, service),
    }
    _write_registry(registry)
    return {"ok": True, "service": service, "pid": proc.pid, "log": str(log_path)}


def service_status(service: str) -> dict[str, Any]:
    if service not in SERVICES:
        return {"ok": False, "error": f"unknown service: {service}"}
    _reap_children()
    if service in {"quotex", "binance"}:
        _clear_stale_lock(service)
    registry = _read_registry().get("services", {}).get(service) or {}
    pid = registry.get("pid")
    owned = _pid_alive(int(pid)) if pid else False
    if not owned and pid:
        # Drop registry entry for dead/zombie PIDs.
        reg = _read_registry()
        if reg.get("services", {}).get(service, {}).get("pid") == pid:
            reg["services"].pop(service, None)
            _write_registry(reg)
        registry = {}
        pid = None
    running = owned
    detail = ""
    if service == "chrome":
        port_open = _chrome_port_open()
        running = owned or port_open
        detail = "Chrome debugging port 9222 is open" if port_open else "Chrome debugging port closed"
        if port_open and not owned:
            detail += " (started outside dashboard)"
    elif service in {"quotex", "binance"}:
        lock = _lock_pid(service)
        lock_alive = _pid_alive(lock)
        if lock is not None and not lock_alive:
            _clear_stale_lock(service)
            lock = None
        running = owned or lock_alive
        if lock_alive and not owned:
            detail = f"Desk lock held by pid {lock} (started outside dashboard)"
            pid = lock
        elif owned:
            detail = "Running from dashboard"
        else:
            detail = "Not running"
    else:
        detail = "Agent + bridge running" if owned else "Not running"

    op_durations = read_operator_controls().get("run_duration_minutes") or {}
    saved_duration = op_durations.get(service)
    duration_minutes = registry.get("duration_minutes", saved_duration)
    try:
        duration_minutes = int(duration_minutes) if duration_minutes not in (None, "", 0) else None
    except (TypeError, ValueError):
        duration_minutes = None
    stop_at = registry.get("stop_at") if running else None
    remaining_seconds: int | None = None
    if running and stop_at:
        try:
            stop_dt = datetime.fromisoformat(str(stop_at).replace("Z", "+00:00"))
            if stop_dt.tzinfo is None:
                stop_dt = stop_dt.replace(tzinfo=timezone.utc)
            remaining_seconds = max(0, int((stop_dt - datetime.now(timezone.utc)).total_seconds()))
        except ValueError:
            remaining_seconds = None

    return {
        "ok": True,
        "service": service,
        "label": SERVICE_LABELS.get(service, service),
        "running": bool(running),
        "owned": bool(owned),
        "pid": int(pid) if pid and running else None,
        "started_at": registry.get("started_at"),
        "duration_minutes": duration_minutes,
        "stop_at": stop_at,
        "remaining_seconds": remaining_seconds,
        "log": registry.get("log") or str(_log_path(service)),
        "detail": detail,
    }


def _config_floors() -> dict[str, float]:
    agents = load_yaml("config/agents.yaml")
    weights: dict[str, Any] = {}
    weights_path = ROOT / "config" / "weights.yaml"
    if weights_path.exists():
        try:
            weights = load_yaml("config/weights.yaml")
        except Exception:  # noqa: BLE001
            weights = {}
    return {
        "agents": float(agents.get("min_confidence") or 0.45),
        "weights": float(weights.get("min_confidence") or 0),
        "quotex": float((agents.get("platforms") or {}).get("quotex", {}).get("min_confidence") or 0),
        "binance": float((agents.get("platforms") or {}).get("binance", {}).get("min_confidence") or 0),
    }


def effective_min_confidence() -> float:
    """Operator override wins; otherwise max of configured floors (desk behavior)."""
    op = read_operator_controls()
    if op.get("min_confidence") is not None:
        return float(op["min_confidence"])
    floors = _config_floors()
    return max(floors["agents"], floors["weights"], floors["quotex"], floors["binance"])


def _asset_options(platform: str) -> list[str]:
    if platform == "quotex":
        return list(QUOTEX_ASSET_OPTIONS)
    if platform == "binance":
        return list(BINANCE_PAIR_OPTIONS)
    if platform == "exness":
        return list(EXNESS_ASSET_OPTIONS)
    return []


def effective_move_threshold_bps() -> dict[str, float]:
    agents = load_yaml("config/agents.yaml")
    move = ((agents.get("price_move_demo") or {}).get("agent") or {}).get("min_move_bps") or {}
    base = {
        "quotex": float(move.get("quotex") or 3),
        "binance": float(move.get("binance") or 8),
        "exness": float(move.get("exness") or DEFAULT_EXNESS_MOVE_BPS),
    }
    op = read_operator_controls().get("min_move_bps") or {}
    for key in ("quotex", "binance", "exness"):
        if op.get(key) is not None:
            base[key] = float(op[key])
    return base


def _default_assets(platform: str) -> list[str]:
    agents = load_yaml("config/agents.yaml")
    if platform == "quotex":
        plat = (agents.get("platforms") or {}).get("quotex") or {}
        base = list(plat.get("assets") or load_yaml("config/quotex.yaml").get("assets") or ["EURUSD", "GBPUSD"])
        otc = list((agents.get("price_move_demo") or {}).get("quotex_otc_assets") or [])
        # Keep order, unique.
        seen: set[str] = set()
        out: list[str] = []
        for a in [*base, *otc]:
            if a and a not in seen:
                seen.add(a)
                out.append(a)
        return out
    if platform == "exness":
        return list(DEFAULT_EXNESS_ASSETS)
    plat = (agents.get("platforms") or {}).get("binance") or {}
    return list(plat.get("pairs") or load_yaml("config/binance.yaml").get("pairs") or ["BTC/USDT", "ETH/USDT"])


def asset_catalog() -> dict[str, Any]:
    return {
        "quotex": {
            "options": list(QUOTEX_ASSET_OPTIONS),
            "selected": effective_assets("quotex"),
            "hint": "Pick one or more Quotex pairs. OTC works on weekends.",
        },
        "binance": {
            "options": list(BINANCE_PAIR_OPTIONS),
            "selected": effective_assets("binance"),
            "hint": "Pick one or more Binance spot pairs (demo).",
        },
        "exness": {
            "options": list(EXNESS_ASSET_OPTIONS),
            "selected": effective_assets("exness"),
            "hint": "MT5 chart symbols the EA may trade. Attach EA only on selected symbols.",
        },
    }


def effective_assets(platform: str) -> list[str]:
    """Operator selection wins; otherwise config defaults."""
    op = read_operator_controls().get("assets") or {}
    selected = op.get(platform)
    if isinstance(selected, list) and selected:
        allowed = set(_asset_options(platform))
        cleaned = [str(a).strip() for a in selected if str(a).strip() in allowed]
        if cleaned:
            return cleaned
    return _default_assets(platform)


def exness_desk_controls_payload() -> dict[str, Any]:
    """Flat payload the Exness EA reads via raflay_desk_controls.ini."""
    shared = load_shared()
    move = effective_move_threshold_bps()
    return {
        "min_confidence": round(effective_min_confidence(), 4),
        "min_move_bps": round(float(move.get("exness") or DEFAULT_EXNESS_MOVE_BPS), 4),
        "trading_enabled": bool(shared.get("trading_enabled", False)),
        "emergency_stop": bool(shared.get("emergency_stop", False)),
        "assets": effective_assets("exness"),
        "updated_at": _now(),
    }


def format_exness_desk_controls_ini(payload: dict[str, Any] | None = None) -> str:
    data = payload or exness_desk_controls_payload()
    assets = ",".join(str(a) for a in (data.get("assets") or []) if a)
    return (
        f"min_confidence={float(data.get('min_confidence') or 0.8):.4f}\n"
        f"min_move_bps={float(data.get('min_move_bps') or DEFAULT_EXNESS_MOVE_BPS):.4f}\n"
        f"trading_enabled={1 if data.get('trading_enabled') else 0}\n"
        f"emergency_stop={1 if data.get('emergency_stop') else 0}\n"
        f"entry_mode=agent\n"
        f"assets={assets}\n"
        f"updated_at={data.get('updated_at') or _now()}\n"
    )


def publish_exness_desk_controls(files_dirs: list[Path] | None = None) -> dict[str, Any]:
    """Write desk filters for the MT5 EA (drop folder + optional MQL5/Files dirs)."""
    payload = exness_desk_controls_payload()
    text = format_exness_desk_controls_ini(payload)
    EXNESS_DROP_DIR.mkdir(parents=True, exist_ok=True)
    targets = [EXNESS_DROP_DIR, *(files_dirs or [])]
    written: list[str] = []
    for folder in targets:
        try:
            path = Path(folder)
            path.mkdir(parents=True, exist_ok=True)
            out = path / EXNESS_CONTROLS_NAME
            out.write_text(text, encoding="utf-8")
            written.append(str(out))
        except OSError:
            continue
    # Keep a JSON mirror for the dashboard/debug.
    _write_json(RUNTIME / "exness_desk_controls.json", payload)
    return {"ok": True, "written": written, **payload}


def set_assets(
    *,
    quotex: list[str] | None = None,
    binance: list[str] | None = None,
    exness: list[str] | None = None,
) -> dict[str, Any]:
    data = read_operator_controls()
    assets = dict(data.get("assets") or {})
    if quotex is not None:
        cleaned = [a for a in quotex if a in QUOTEX_ASSET_OPTIONS]
        if not cleaned:
            return {"ok": False, "error": "Select at least one Quotex currency from the list"}
        assets["quotex"] = cleaned
    if binance is not None:
        cleaned = [a for a in binance if a in BINANCE_PAIR_OPTIONS]
        if not cleaned:
            return {"ok": False, "error": "Select at least one Binance pair from the list"}
        assets["binance"] = cleaned
    if exness is not None:
        cleaned = [a for a in exness if a in EXNESS_ASSET_OPTIONS]
        if not cleaned:
            return {"ok": False, "error": "Select at least one Exness symbol from the list"}
        assets["exness"] = cleaned
    data["assets"] = assets
    data["updated_at"] = _now()
    _write_json(OPERATOR_PATH, data)
    publish_exness_desk_controls()
    return {"ok": True, **asset_catalog()}


def effective_strategy_modes() -> dict[str, str]:
    agents = load_yaml("config/agents.yaml")
    plats = agents.get("platforms") or {}
    base = {
        "quotex": str((plats.get("quotex") or {}).get("strategy_mode") or "price_move"),
        "binance": str((plats.get("binance") or {}).get("strategy_mode") or "trend_breakout"),
        "exness": str((plats.get("exness") or {}).get("strategy_mode") or "trend_breakout"),
    }
    op = read_operator_controls().get("strategy_mode") or {}
    for key in ("quotex", "binance", "exness"):
        val = str(op.get(key) or "").strip().lower()
        if val in STRATEGY_MODE_OPTIONS:
            base[key] = val
    return base


def set_strategy_mode(
    *,
    quotex: str | None = None,
    binance: str | None = None,
    exness: str | None = None,
) -> dict[str, Any]:
    data = read_operator_controls()
    modes = dict(data.get("strategy_mode") or {})
    for key, val in (("quotex", quotex), ("binance", binance), ("exness", exness)):
        if val is None:
            continue
        cleaned = str(val).strip().lower()
        if cleaned not in STRATEGY_MODE_OPTIONS:
            return {"ok": False, "error": f"Invalid strategy mode for {key}: {val}"}
        if key == "quotex" and cleaned != "price_move":
            return {"ok": False, "error": "Quotex binary desk supports price_move mode only"}
        modes[key] = cleaned
    data["strategy_mode"] = modes
    data["updated_at"] = _now()
    _write_json(OPERATOR_PATH, data)
    publish_exness_desk_controls()
    return {"ok": True, "strategy_mode": effective_strategy_modes()}


def set_service_duration(service: str, duration_minutes: int | None) -> dict[str, Any]:
    """Set per-bot run duration (minutes). None or 0 = unlimited. Updates live stop_at if running."""
    if service not in SERVICES:
        return {"ok": False, "error": f"unknown service: {service}"}
    mins: int | None
    if duration_minutes is None or int(duration_minutes) <= 0:
        mins = None
    else:
        mins = int(duration_minutes)
        if mins > 7 * 24 * 60:
            return {"ok": False, "error": "duration must be at most 168 hours (10080 minutes)"}
    op = read_operator_controls()
    durs = dict(op.get("run_duration_minutes") or {})
    durs[service] = mins
    op["run_duration_minutes"] = durs
    op["updated_at"] = _now()
    _write_json(OPERATOR_PATH, op)

    registry = _read_registry()
    entry = registry.get("services", {}).get(service)
    if entry:
        entry["duration_minutes"] = mins
        if mins is not None:
            entry["stop_at"] = (datetime.now(timezone.utc) + timedelta(minutes=mins)).isoformat()
        else:
            entry["stop_at"] = None
        _write_registry(registry)
    return {"ok": True, **service_status(service)}


def enforce_service_timers() -> list[str]:
    """Stop any running service whose individual stop_at timer has elapsed."""
    stopped: list[str] = []
    registry = _read_registry()
    services = dict(registry.get("services") or {})
    now = datetime.now(timezone.utc)
    for name, entry in services.items():
        if name not in SERVICES or not isinstance(entry, dict):
            continue
        stop_at = entry.get("stop_at")
        if not stop_at:
            continue
        try:
            stop_dt = datetime.fromisoformat(str(stop_at).replace("Z", "+00:00"))
            if stop_dt.tzinfo is None:
                stop_dt = stop_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if now >= stop_dt:
            res = stop_service(name)
            if res.get("stopped") or not res.get("running"):
                stopped.append(name)
    return stopped


def apply_best_defaults() -> dict[str, Any]:
    """Reset operator controls to researched best settings (no loss lockouts, fee-aware thresholds)."""
    op = read_operator_controls()
    op["min_confidence"] = float(BEST_DEFAULTS["min_confidence"])
    op["min_move_bps"] = dict(BEST_DEFAULTS["min_move_bps"])
    op["strategy_mode"] = dict(BEST_DEFAULTS["strategy_mode"])
    op["assets"] = {k: list(v) for k, v in BEST_DEFAULTS["assets"].items()}
    op["updated_at"] = _now()
    _write_json(OPERATOR_PATH, op)
    publish_exness_desk_controls()
    return {"ok": True, "applied": BEST_DEFAULTS, **controls_snapshot()}


def controls_snapshot() -> dict[str, Any]:
    enforce_service_timers()
    shared = load_shared()
    floors = _config_floors()
    move = effective_move_threshold_bps()
    return {
        "generated_at": _now(),
        "services": {name: service_status(name) for name in SERVICES},
        "threshold": {
            "min_confidence": round(effective_min_confidence(), 4),
            "config_floors": {k: round(v, 4) for k, v in floors.items()},
            "operator_override": read_operator_controls().get("min_confidence"),
            "hint": "Best default: 0.60. Higher = fewer trades; lower = more entries.",
        },
        "move_threshold_bps": {
            **{k: round(v, 4) for k, v in move.items()},
            "hint": "Best defaults: Quotex 3, Binance 28 (above 20bps fees), Exness 5.",
        },
        "strategy_mode": effective_strategy_modes(),
        "best_defaults": BEST_DEFAULTS,
        "assets": asset_catalog(),
        "safety": {
            "trading_enabled": bool(shared.get("trading_enabled", False)),
            "emergency_stop": bool(shared.get("emergency_stop", False)),
            "allow_live_trading": bool(shared.get("allow_live_trading", False)),
        },
        "exness_sync": {
            "file": EXNESS_CONTROLS_NAME,
            "drop_dir": str(EXNESS_DROP_DIR),
            **{k: v for k, v in exness_desk_controls_payload().items() if k != "assets"},
            "assets": effective_assets("exness"),
        },
    }


def start_service(service: str, *, duration_minutes: int | None = None) -> dict[str, Any]:
    if service not in SERVICES:
        return {"ok": False, "error": f"unknown service: {service}"}
    if duration_minutes is not None:
        set_service_duration(service, duration_minutes)
    current = service_status(service)
    if current.get("running"):
        if duration_minutes is not None:
            return {"ok": True, "already_running": True, **service_status(service)}
        return {"ok": True, "already_running": True, **current}

    def _finalize_timer(res: dict[str, Any]) -> dict[str, Any]:
        if not res.get("ok"):
            return res
        op_durs = read_operator_controls().get("run_duration_minutes") or {}
        mins = duration_minutes if duration_minutes is not None else op_durs.get(service)
        try:
            mins_i = int(mins) if mins not in (None, "", 0) else None
        except (TypeError, ValueError):
            mins_i = None
        if mins_i and mins_i > 0:
            reg = _read_registry()
            entry = reg.get("services", {}).get(service)
            if entry:
                entry["duration_minutes"] = mins_i
                entry["stop_at"] = (datetime.now(timezone.utc) + timedelta(minutes=mins_i)).isoformat()
                _write_registry(reg)
        return {**res, **service_status(service)}

    if service == "chrome":
        launcher = ROOT / "scripts" / "start_quotex_chrome.py"
        if not launcher.exists():
            return {
                "ok": False,
                "error": f"Chrome launcher missing. Expected {launcher.name} ({chrome_launcher_hint()})",
            }
        return _finalize_timer(_spawn(service, [_python(), str(launcher)]))

    if service == "exness":
        # Bridge + Python agent desk (EA is executor-only; same careful path as Quotex/Binance).
        launcher = ROOT / "scripts" / "run_exness_agent_desk.py"
        if not launcher.exists():
            return _finalize_timer(_spawn(service, [_python(), str(ROOT / "scripts" / "exness_status_bridge.py")]))
        return _finalize_timer(_spawn(service, [_python(), str(launcher)], env={"TELEGRAM_ENABLED": "false"}))

    if service == "quotex" and not _chrome_port_open():
        return {
            "ok": False,
            "error": "Quotex Chrome is not open yet. Click Start on Quotex Chrome, log in to DEMO, then start the Quotex bot.",
        }

    result = _spawn(
        service,
        [_python(), "-m", "agents.orchestrator", "--platform", service, "--live-demo"],
        env={"TELEGRAM_ENABLED": "false"},
    )
    time.sleep(1.5)
    pid = result.get("pid")
    if pid and not _pid_alive(int(pid)):
        log_path = Path(result.get("log") or _log_path(service))
        tail = ""
        if log_path.exists():
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = "\n".join(lines[-8:])
        return {
            "ok": False,
            "error": f"{SERVICE_LABELS.get(service, service)} exited immediately. Check the last log lines:\n{tail}".strip(),
            "log": str(log_path),
        }
    return _finalize_timer(result)


def _collect_service_pids(service: str) -> list[int]:
    """Every PID that might own this service (registry, lock, process search)."""
    targets: list[int] = []

    def _add(pid: int | None) -> None:
        if not pid:
            return
        pid = int(pid)
        if pid > 0 and pid not in targets:
            targets.append(pid)

    registry = _read_registry().get("services", {}).get(service) or {}
    _add(registry.get("pid"))
    if service in {"quotex", "binance"}:
        _add(_lock_pid(service))
        patterns = [
            f"agents.orchestrator.*--platform {service}",
            f"agents.orchestrator --platform {service}",
            f"-m agents.orchestrator --platform {service}",
        ]
        for pat in patterns:
            for found in find_pids_matching(pat):
                _add(found)
    elif service == "exness":
        for found in find_pids_matching("exness_status_bridge"):
            _add(found)
        for found in find_pids_matching("run_exness_agent_desk"):
            _add(found)
        for found in find_pids_matching("agents.orchestrator.*--platform exness"):
            _add(found)
    elif service == "chrome":
        for found in find_pids_listening_on_port(9222):
            _add(found)
    return targets


def stop_service(service: str) -> dict[str, Any]:
    """Hard-stop: soft terminate briefly, then force-kill. Always clear locks/registry."""
    if service not in SERVICES:
        return {"ok": False, "error": f"unknown service: {service}"}
    errors: list[str] = []
    targets = _collect_service_pids(service)
    stopped = False

    # Soft ask first (orchestrator handles SIGTERM on Unix; taskkill without /F on Windows).
    for target in list(targets):
        try:
            if kill_process_tree(target, force=False):
                stopped = True
        except PermissionError as exc:
            errors.append(f"pid {target}: {exc}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"pid {target}: {exc}")

    deadline = time.time() + 1.5
    while time.time() < deadline:
        proc = _POPENS.get(service)
        if proc is not None:
            proc.poll()
        if not any(_pid_alive(t) for t in targets):
            break
        time.sleep(0.15)

    # Force kill anything still alive (and refresh target list in case of children).
    targets = list(dict.fromkeys(targets + _collect_service_pids(service)))
    for target in targets:
        if not _pid_alive(target):
            try:
                kill_process_tree(target, force=True)
            except Exception:  # noqa: BLE001
                pass
            continue
        try:
            if kill_process_tree(target, force=True):
                stopped = True
        except Exception as exc:  # noqa: BLE001
            errors.append(f"force kill {target}: {exc}")

    # Belt-and-suspenders: match by command line again and force-kill.
    if service in {"quotex", "binance"}:
        for found in find_pids_matching(f"agents.orchestrator.*--platform {service}"):
            try:
                kill_process_tree(found, force=True)
                stopped = True
            except Exception:  # noqa: BLE001
                pass
    elif service == "exness":
        for pat in ("exness_status_bridge", "run_exness_agent_desk", "agents.orchestrator.*--platform exness"):
            for found in find_pids_matching(pat):
                try:
                    kill_process_tree(found, force=True)
                    stopped = True
                except Exception:  # noqa: BLE001
                    pass

    proc = _POPENS.pop(service, None)
    if proc is not None:
        try:
            proc.poll()
            if proc.returncode is None:
                proc.kill()
            proc.wait(timeout=1)
        except Exception:  # noqa: BLE001
            pass

    if service in {"quotex", "binance"}:
        try:
            _lock_path(service).unlink(missing_ok=True)
        except OSError:
            pass

    registry = _read_registry()
    registry.setdefault("services", {}).pop(service, None)
    _write_registry(registry)

    # Brief settle so status reflects kills.
    time.sleep(0.2)
    status = service_status(service)
    if not status.get("running"):
        stopped = True
    return {
        "ok": not status.get("running"),
        "stopped": stopped,
        "killed_pids": targets,
        "errors": errors,
        **status,
    }


def set_min_confidence(value: float) -> dict[str, Any]:
    v = float(value)
    if not 0.20 <= v <= 0.95:
        return {"ok": False, "error": "min_confidence must be between 0.20 and 0.95"}
    data = read_operator_controls()
    data["min_confidence"] = round(v, 4)
    data["updated_at"] = _now()
    _write_json(OPERATOR_PATH, data)
    publish_exness_desk_controls()
    return {"ok": True, **controls_snapshot()["threshold"]}


def set_move_threshold_bps(
    *,
    quotex: float | None = None,
    binance: float | None = None,
    exness: float | None = None,
) -> dict[str, Any]:
    data = read_operator_controls()
    move = dict(data.get("min_move_bps") or {})
    if quotex is not None:
        q = float(quotex)
        if not 0.05 <= q <= 50:
            return {"ok": False, "error": "quotex move threshold must be between 0.05 and 50 bps"}
        move["quotex"] = round(q, 4)
    if binance is not None:
        b = float(binance)
        if not 0.05 <= b <= 50:
            return {"ok": False, "error": "binance move threshold must be between 0.05 and 50 bps"}
        move["binance"] = round(b, 4)
    if exness is not None:
        e = float(exness)
        if not 0.05 <= e <= 50:
            return {"ok": False, "error": "exness move threshold must be between 0.05 and 50 bps"}
        move["exness"] = round(e, 4)
    data["min_move_bps"] = move
    data["updated_at"] = _now()
    _write_json(OPERATOR_PATH, data)
    publish_exness_desk_controls()
    snap = controls_snapshot()["move_threshold_bps"]
    return {"ok": True, **snap}


def set_trading_enabled(enabled: bool) -> dict[str, Any]:
    data = load_shared()
    if enabled and data.get("emergency_stop"):
        return {
            "ok": False,
            "error": "Emergency stop is still on. Clear emergency stop first, then enable trading.",
            "emergency_stop": True,
            "trading_enabled": False,
        }
    if enabled and data.get("allow_live_trading"):
        return {
            "ok": False,
            "error": "Real-money lock is lifted (allow_live_trading=true). Refusing to enable from the dashboard.",
            "allow_live_trading": True,
        }
    data["trading_enabled"] = bool(enabled)
    SHARED_PATH.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    publish_exness_desk_controls()
    return {"ok": True, "trading_enabled": bool(enabled), "emergency_stop": bool(data.get("emergency_stop"))}


def clear_emergency_stop() -> dict[str, Any]:
    from shared.emergency import set_emergency_stop

    data = set_emergency_stop(stop=False, disable_trading=False, flatten_binance=False)
    return {
        "ok": True,
        "emergency_stop": bool(data.get("emergency_stop")),
        "trading_enabled": bool(data.get("trading_enabled")),
        "note": "Emergency cleared. Turn trading back on with the Trading switch if you want new demo entries.",
    }
