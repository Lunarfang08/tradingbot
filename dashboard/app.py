"""Local monitoring dashboard (demo/testnet stats only)."""

from __future__ import annotations

import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.config_loader import load_env, load_shared
from shared.desk_controls import (
    apply_best_defaults,
    clear_emergency_stop,
    controls_snapshot,
    enforce_service_timers,
    set_assets,
    set_min_confidence,
    set_move_threshold_bps,
    set_service_duration,
    set_strategy_mode,
    set_trading_enabled,
    start_service,
    stop_service,
)
from shared.stats import agent_desk_payload, dashboard_payload, trade_history_payload

load_env()
SESSION_STARTED_AT = datetime.now(timezone.utc)
app = FastAPI(title="RAFLAY Trading Dashboard", version="0.1.0")
STATIC = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


def _timer_watcher_loop() -> None:
    while True:
        try:
            enforce_service_timers()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(5.0)


@app.on_event("startup")
def _start_timer_watcher() -> None:
    t = threading.Thread(target=_timer_watcher_loop, name="service-timer-watcher", daemon=True)
    t.start()


class StartServiceBody(BaseModel):
    duration_minutes: int | None = Field(default=None, ge=0, le=10080)


class StrategyModeBody(BaseModel):
    quotex: str | None = None
    binance: str | None = None
    exness: str | None = None


class ThresholdBody(BaseModel):
    min_confidence: float = Field(..., ge=0.20, le=0.95)


class MoveThresholdBody(BaseModel):
    quotex: float | None = Field(default=None, ge=0.05, le=50)
    binance: float | None = Field(default=None, ge=0.05, le=50)
    exness: float | None = Field(default=None, ge=0.05, le=50)


class TradingBody(BaseModel):
    enabled: bool


class AssetsBody(BaseModel):
    quotex: list[str] | None = None
    binance: list[str] | None = None
    exness: list[str] | None = None


class ChatTurn(BaseModel):
    role: str
    content: str

    @field_validator("role")
    @classmethod
    def _role_ok(cls, value: str) -> str:
        role = (value or "").strip().lower()
        if role not in {"user", "assistant"}:
            raise ValueError("role must be user or assistant")
        return role

    @field_validator("content")
    @classmethod
    def _content_ok(cls, value: str) -> str:
        text = (value or "").strip()
        if not text:
            raise ValueError("content required")
        return text[:800]


class ChatBody(BaseModel):
    message: str = Field(..., min_length=1, max_length=800)
    history: list[ChatTurn] = Field(default_factory=list)

    @field_validator("history")
    @classmethod
    def _history_cap(cls, value: list[ChatTurn]) -> list[ChatTurn]:
        return (value or [])[-6:]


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


@app.get("/api/history")
def history(
    platform: str | None = None,
    result: str | None = None,
    asset: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    include_dry_run: bool = True,
    limit: int = 500,
    offset: int = 0,
):
    """Full trade history from the ledger (all dates). Filters are optional."""
    return trade_history_payload(
        platform=platform or None,
        result=result or None,
        asset=asset or None,
        date_from=date_from or None,
        date_to=date_to or None,
        include_dry_run=include_dry_run,
        limit=limit,
        offset=offset,
    )


@app.post("/api/chat")
def chat(body: ChatBody):
    """Trade-history chatbot — answers only from the local ledger."""
    from dashboard.trade_chat import answer_trade_question

    try:
        result = answer_trade_question(
            body.message,
            history=[t.model_dump() for t in body.history],
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Chat failed: {exc}") from exc
    return {
        "ok": bool(result.get("ok")),
        "refused": bool(result.get("refused")),
        "reply": result.get("reply") or "",
        "today": result.get("today"),
    }


@app.get("/api/controls")
def controls():
    """Process + threshold snapshot for the operator control panel."""
    return controls_snapshot()


@app.post("/api/controls/start/{service}")
def controls_start(service: str, body: StartServiceBody | None = Body(default=None)):
    dur = body.duration_minutes if body is not None else None
    result = start_service(service, duration_minutes=dur)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "start failed")
    return result


@app.post("/api/controls/duration/{service}")
def controls_duration(service: str, body: StartServiceBody):
    result = set_service_duration(service, body.duration_minutes)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "duration update failed")
    return result


@app.post("/api/controls/strategy")
def controls_strategy(body: StrategyModeBody):
    if body.quotex is None and body.binance is None and body.exness is None:
        raise HTTPException(status_code=400, detail="Provide quotex, binance, and/or exness strategy mode")
    result = set_strategy_mode(quotex=body.quotex, binance=body.binance, exness=body.exness)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "strategy update failed")
    return result


@app.post("/api/controls/defaults")
def controls_defaults():
    result = apply_best_defaults()
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "defaults update failed")
    return result


@app.post("/api/controls/stop/{service}")
def controls_stop(service: str):
    result = stop_service(service)
    if not result.get("ok") and result.get("errors"):
        raise HTTPException(status_code=400, detail="; ".join(result["errors"]))
    return result


@app.post("/api/controls/threshold")
def controls_threshold(body: ThresholdBody):
    result = set_min_confidence(body.min_confidence)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "threshold update failed")
    return result


@app.post("/api/controls/move-threshold")
def controls_move_threshold(body: MoveThresholdBody):
    if body.quotex is None and body.binance is None and body.exness is None:
        raise HTTPException(status_code=400, detail="Provide quotex, binance, and/or exness move threshold")
    result = set_move_threshold_bps(quotex=body.quotex, binance=body.binance, exness=body.exness)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "move threshold update failed")
    return result


@app.post("/api/controls/trading")
def controls_trading(body: TradingBody):
    result = set_trading_enabled(body.enabled)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "trading update failed")
    return result


@app.post("/api/controls/assets")
def controls_assets(body: AssetsBody):
    if body.quotex is None and body.binance is None and body.exness is None:
        raise HTTPException(status_code=400, detail="Provide quotex, binance, and/or exness asset lists")
    result = set_assets(quotex=body.quotex, binance=body.binance, exness=body.exness)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "asset update failed")
    return result


@app.post("/api/controls/clear-emergency")
def controls_clear_emergency():
    return clear_emergency_stop()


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
