"""Cross-platform helpers for macOS, Linux, and Windows Contabo VPS."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"


def venv_python(root: Path | None = None) -> str:
    """Prefer project .venv interpreter (Scripts on Windows, bin elsewhere)."""
    base = root or ROOT
    if IS_WINDOWS:
        candidate = base / ".venv" / "Scripts" / "python.exe"
    else:
        candidate = base / ".venv" / "bin" / "python"
    if candidate.exists():
        return str(candidate)
    return sys.executable


def default_chrome_user_data(root: Path | None = None) -> Path:
    return (root or ROOT) / "logs" / "quotex_cdp_chrome"


def find_chrome_binary(explicit: str | None = None) -> Path | None:
    """Locate Google Chrome / Chromium for CDP launch."""
    if explicit:
        path = Path(explicit).expanduser()
        if path.exists():
            return path
    env = (os.environ.get("QUOTEX_CHROME_BIN") or "").strip()
    if env:
        path = Path(env).expanduser()
        if path.exists():
            return path

    if IS_MAC:
        candidates = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
            Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ]
        for c in candidates:
            if c.exists():
                return c
    elif IS_WINDOWS:
        local = os.environ.get("LOCALAPPDATA", "")
        program_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        program_files_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        candidates = [
            Path(program_files) / "Google/Chrome/Application/chrome.exe",
            Path(program_files_x86) / "Google/Chrome/Application/chrome.exe",
            Path(local) / "Google/Chrome/Application/chrome.exe",
            Path(program_files) / "Chromium/Application/chrome.exe",
        ]
        for c in candidates:
            if c.exists():
                return c
    else:
        for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
            found = shutil.which(name)
            if found:
                return Path(found)
    return None


def resolve_data_path(raw: str | Path, *, root: Path | None = None) -> Path:
    """Expand ~ and resolve relative paths against the project root."""
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = (root or ROOT) / path
    return path.resolve()


def pid_alive(pid: int | None) -> bool:
    """True if pid exists and is not a Unix zombie. Safe on Windows (no signal 0)."""
    if not pid or pid <= 0:
        return False
    pid = int(pid)
    if IS_WINDOWS:
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, wintypes.DWORD(pid))
            if not handle:
                return False
            try:
                exit_code = wintypes.DWORD()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return int(exit_code.value) == STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True

    # Zombies still accept signal 0.
    try:
        out = subprocess.check_output(
            ["ps", "-p", str(pid), "-o", "stat="],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:  # noqa: BLE001
        return True
    if not out:
        return False
    return not (out.startswith("Z") or "Z" in out)


def kill_process_tree(pid: int, *, force: bool = False) -> bool:
    """Terminate a process (and children when possible). Returns True if a kill was attempted."""
    if not pid or pid <= 0:
        return False
    pid = int(pid)
    if IS_WINDOWS:
        args = ["taskkill", "/PID", str(pid), "/T"]
        if force:
            args.append("/F")
        try:
            subprocess.run(args, check=False, capture_output=True, text=True)
            return True
        except Exception:  # noqa: BLE001
            return False

    sig = signal.SIGKILL if force else signal.SIGTERM
    killed = False
    for fn in (os.killpg, os.kill):
        try:
            fn(pid, sig)
            killed = True
        except ProcessLookupError:
            pass
        except PermissionError:
            raise
        except OSError:
            pass
    try:
        flag = f"-{int(sig)}"
        subprocess.run(["pkill", flag, "-P", str(pid)], check=False, capture_output=True)
    except Exception:  # noqa: BLE001
        pass
    return killed


def find_pids_listening_on_port(port: int) -> list[int]:
    """PIDs bound to TCP port (Chrome CDP). Empty if unknown."""
    pids: list[int] = []

    def _add(raw: str) -> None:
        raw = raw.strip()
        if not raw:
            return
        try:
            value = int(raw)
        except ValueError:
            return
        if value > 0 and value not in pids:
            pids.append(value)

    if IS_WINDOWS:
        try:
            out = subprocess.check_output(["netstat", "-ano"], text=True, stderr=subprocess.DEVNULL)
        except Exception:  # noqa: BLE001
            return []
        needle = f":{port} "
        for line in out.splitlines():
            if needle not in line or "LISTENING" not in line.upper():
                continue
            parts = line.split()
            if parts:
                _add(parts[-1])
        return pids

    try:
        out = subprocess.check_output(
            ["lsof", "-ti", f"tcp:{port}"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
        for line in out.splitlines():
            _add(line)
    except Exception:  # noqa: BLE001
        pass
    return pids


def find_pids_matching(pattern: str) -> list[int]:
    """Best-effort process search by command-line pattern."""
    pids: list[int] = []

    def _add(raw: str) -> None:
        raw = raw.strip()
        if not raw:
            return
        try:
            value = int(raw)
        except ValueError:
            return
        if value > 0 and value not in pids:
            pids.append(value)

    if IS_WINDOWS:
        # PowerShell is available on Contabo Windows Server.
        script = (
            f"Get-CimInstance Win32_Process | "
            f"Where-Object {{ $_.CommandLine -match '{pattern}' }} | "
            f"Select-Object -ExpandProperty ProcessId"
        )
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", script],
                text=True,
                stderr=subprocess.DEVNULL,
            )
            for line in out.splitlines():
                _add(line)
        except Exception:  # noqa: BLE001
            pass
        return pids

    try:
        out = subprocess.check_output(["pgrep", "-f", pattern], text=True, stderr=subprocess.DEVNULL)
        for line in out.splitlines():
            _add(line)
    except Exception:  # noqa: BLE001
        pass
    return pids


def chrome_launcher_hint() -> str:
    if IS_WINDOWS:
        return "scripts/start_quotex_chrome.ps1 (or: python scripts/start_quotex_chrome.py)"
    return "scripts/start_quotex_chrome.sh (or: python scripts/start_quotex_chrome.py)"
