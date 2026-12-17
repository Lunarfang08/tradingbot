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
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from shared.config_loader import ROOT, load_shared, load_yaml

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


def _pid_stat(pid: int) -> str | None:
    """Return ps state letter(s), e.g. 'S', 'R', 'Z', or None if missing."""
    try:
        out = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "stat="],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return out or None
    except Exception:  # noqa: BLE001
        return None


def _pid_alive(pid: int | None) -> bool:
    """True only for a live (non-zombie) process."""
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    stat = _pid_stat(int(pid))
    if stat is None:
        return False
    # Zombies still accept signal 0 but are already dead.
    if stat.startswith("Z") or "Z" in stat:
        return False
    return True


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
    candidate = ROOT / ".venv" / "bin" / "python"
    if candidate.exists():
        return str(candidate)
    return sys.executable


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
    proc = subprocess.Popen(
        cmd,
        cwd=str(ROOT),
        env=full_env,
        stdout=log_fh,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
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
        detail = "Bridge running" if owned else "Not running"

    return {
        "ok": True,
        "service": service,
        "label": SERVICE_LABELS.get(service, service),
        "running": bool(running),
        "owned": bool(owned),
        "pid": int(pid) if pid and running else None,
        "started_at": registry.get("started_at"),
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


def effective_move_threshold_bps() -> dict[str, float]:
    agents = load_yaml("config/agents.yaml")
    move = ((agents.get("price_move_demo") or {}).get("agent") or {}).get("min_move_bps") or {}
    base = {
        "quotex": float(move.get("quotex") or 1),
        "binance": float(move.get("binance") or 4),
    }
    op = read_operator_controls().get("min_move_bps") or {}
    if op.get("quotex") is not None:
        base["quotex"] = float(op["quotex"])
    if op.get("binance") is not None:
        base["binance"] = float(op["binance"])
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
    }


def effective_assets(platform: str) -> list[str]:
    """Operator selection wins; otherwise config defaults."""
    op = read_operator_controls().get("assets") or {}
    selected = op.get(platform)
    if isinstance(selected, list) and selected:
        allowed = set(QUOTEX_ASSET_OPTIONS if platform == "quotex" else BINANCE_PAIR_OPTIONS)
        cleaned = [str(a).strip() for a in selected if str(a).strip() in allowed]
        if cleaned:
            return cleaned
    return _default_assets(platform)


def set_assets(*, quotex: list[str] | None = None, binance: list[str] | None = None) -> dict[str, Any]:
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
    data["assets"] = assets
    data["updated_at"] = _now()
    _write_json(OPERATOR_PATH, data)
    return {"ok": True, **asset_catalog()}


def controls_snapshot() -> dict[str, Any]:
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
            "hint": "Higher = pickier (fewer trades). Lower = more trades. Typical demo range 0.35–0.70.",
        },
        "move_threshold_bps": {
            **{k: round(v, 4) for k, v in move.items()},
            "hint": "Minimum price move (basis points) before the demo agent considers an entry.",
        },
        "assets": asset_catalog(),
        "safety": {
            "trading_enabled": bool(shared.get("trading_enabled", False)),
            "emergency_stop": bool(shared.get("emergency_stop", False)),
            "allow_live_trading": bool(shared.get("allow_live_trading", False)),
        },
    }


def start_service(service: str) -> dict[str, Any]:
    if service not in SERVICES:
        return {"ok": False, "error": f"unknown service: {service}"}
    current = service_status(service)
    if current.get("running"):
        return {"ok": True, "already_running": True, **current}

    if service == "chrome":
        script = ROOT / "scripts" / "start_quotex_chrome.sh"
        if not script.exists():
            return {"ok": False, "error": "scripts/start_quotex_chrome.sh missing"}
        return _spawn(service, ["bash", str(script)])

    if service == "exness":
        return _spawn(service, [_python(), str(ROOT / "scripts" / "exness_status_bridge.py")])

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
    return result


def _kill_pid(target: int, sig: int) -> bool:
    """Kill process group first, then the PID itself. Always try both."""
    killed = False
    for fn in (os.killpg, os.kill):
        try:
            fn(target, sig)
            killed = True
        except ProcessLookupError:
            pass
        except PermissionError:
            raise
        except OSError:
            pass
    # Child workers (Playwright / Chrome helpers attached to the desk).
    try:
        subprocess.run(["pkill", f"-{int(sig)}", "-P", str(target)], check=False, capture_output=True)
    except Exception:  # noqa: BLE001
        pass
    return killed


def _collect_service_pids(service: str) -> list[int]:
    """Every PID that might own this service (registry, lock, pgrep)."""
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
            try:
                out = subprocess.check_output(["pgrep", "-f", pat], text=True, stderr=subprocess.DEVNULL)
                for line in out.splitlines():
                    _add(int(line.strip()))
            except Exception:  # noqa: BLE001
                pass
    elif service == "exness":
        try:
            out = subprocess.check_output(
                ["pgrep", "-f", "exness_status_bridge"],
                text=True,
                stderr=subprocess.DEVNULL,
            )
            for line in out.splitlines():
                _add(int(line.strip()))
        except Exception:  # noqa: BLE001
            pass
    elif service == "chrome":
        try:
            out = subprocess.check_output(["lsof", "-ti", "tcp:9222"], text=True, stderr=subprocess.DEVNULL)
            for line in out.splitlines():
                _add(int(line.strip()))
        except Exception:  # noqa: BLE001
            pass
    return targets


def stop_service(service: str) -> dict[str, Any]:
    """Hard-stop: SIGTERM briefly, then SIGKILL. Always clear locks/registry."""
    if service not in SERVICES:
        return {"ok": False, "error": f"unknown service: {service}"}
    errors: list[str] = []
    targets = _collect_service_pids(service)
    stopped = False

    # Soft ask first (orchestrator handles SIGTERM), then force-kill quickly.
    for target in list(targets):
        try:
            if _kill_pid(target, int(signal.SIGTERM)):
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
            # Still try SIGKILL once — clears stubborn zombies' parents sometimes.
            try:
                _kill_pid(target, int(signal.SIGKILL))
            except Exception:  # noqa: BLE001
                pass
            continue
        try:
            if _kill_pid(target, int(signal.SIGKILL)):
                stopped = True
        except Exception as exc:  # noqa: BLE001
            errors.append(f"force kill {target}: {exc}")

    # Belt-and-suspenders: pkill by command line.
    if service in {"quotex", "binance"}:
        try:
            subprocess.run(
                ["pkill", "-9", "-f", f"agents.orchestrator.*--platform {service}"],
                check=False,
                capture_output=True,
            )
            stopped = True
        except Exception:  # noqa: BLE001
            pass
    elif service == "exness":
        try:
            subprocess.run(["pkill", "-9", "-f", "exness_status_bridge"], check=False, capture_output=True)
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
    return {"ok": True, **controls_snapshot()["threshold"]}


def set_move_threshold_bps(*, quotex: float | None = None, binance: float | None = None) -> dict[str, Any]:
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
    data["min_move_bps"] = move
    data["updated_at"] = _now()
    _write_json(OPERATOR_PATH, data)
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
