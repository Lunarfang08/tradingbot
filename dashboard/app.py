"""Local monitoring dashboard (demo/testnet stats only)."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from shared.config_loader import load_env, load_shared
from shared.stats import agent_desk_payload, dashboard_payload

load_env()
SESSION_STARTED_AT = datetime.now(timezone.utc)
app = FastAPI(title="RAFLAY Trading Dashboard", version="0.1.0")
STATIC = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/status")
def status():
    return dashboard_payload(since=SESSION_STARTED_AT)


@app.get("/api/agents")
def agents():
    return agent_desk_payload(since=SESSION_STARTED_AT)


@app.get("/api/health")
def health():
    """One-command desk health: feed, dry vs live, invalid rate, settled accuracy, alerts."""
    from shared.stats import desk_health_strip

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "platforms": desk_health_strip(since=SESSION_STARTED_AT),
    }


@app.post("/api/emergency-stop")
def emergency_stop():
    """Flip shared kill switch, publish Exness flag, and attempt Binance flatten.

    Quotex: desks block new clicks and mark emergency (no invented settlements).
    Binance: cancels resting sells and market-sells open spot from ledger/config.
    Exness: raflay_emergency.stop is published for the EA (via bridge / MQL5 Files).
    """
    from shared.emergency import set_emergency_stop

    data = set_emergency_stop(stop=True, disable_trading=True, flatten_binance=True)
    return {
        "ok": True,
        "emergency_stop": True,
        "trading_enabled": data.get("trading_enabled"),
        "emergency_flag": data.get("emergency_flag"),
        "binance_flatten": data.get("binance_flatten"),
    }


def main() -> None:
    import uvicorn

    shared = load_shared()
    dash = shared.get("dashboard", {})
    host = dash.get("host", "127.0.0.1")
    port = int(dash.get("port", 8787))
    uvicorn.run("dashboard.app:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
