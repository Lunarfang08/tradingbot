"""Local monitoring dashboard (demo/testnet stats only)."""

from __future__ import annotations

import sys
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
app = FastAPI(title="RAFLAY Trading Dashboard", version="0.1.0")
STATIC = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/status")
def status():
    return dashboard_payload()


@app.get("/api/agents")
def agents():
    return agent_desk_payload()


@app.post("/api/emergency-stop")
def emergency_stop():
    """Flip emergency_stop in shared.yaml (does not place/cancel exchange orders)."""
    import yaml

    path = ROOT / "config" / "shared.yaml"
    data = load_shared()
    data["emergency_stop"] = True
    data["trading_enabled"] = False
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return {"ok": True, "emergency_stop": True}


def main() -> None:
    import uvicorn

    shared = load_shared()
    dash = shared.get("dashboard", {})
    host = dash.get("host", "127.0.0.1")
    port = int(dash.get("port", 8787))
    uvicorn.run("dashboard.app:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
