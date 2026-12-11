import numpy as np
import pandas as pd

from agents.signal_council import SignalCouncil
from agents.trend_predictor import TrendPredictor
from agents.types import Side
from shared.trend_features import MAX_LOOKBACK, build


def _bars(n=400, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-01-01", periods=n, freq="min", tz="UTC")
    c = 1.1 + np.cumsum(rng.normal(0, 0.0001, n))
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + 0.00005, "low": np.minimum(o, c) - 0.00005, "close": c, "volume": 1.0}, index=idx)


def test_features_have_no_lookahead():
    df = _bars()
    full = build(df).iloc[250]
    cut = build(df.iloc[:251]).iloc[-1]
    pd.testing.assert_series_equal(full, cut, check_names=False)


class _Stub:
    def __init__(self, p): self.p = p
    def predict_proba(self, x): return np.array([[1 - self.p, self.p]] * len(x))


def _predictor(tmp_path, p, min_edge=0.05):
    tp = TrendPredictor({"min_edge": min_edge}, model_path=tmp_path / "none.joblib", shadow_log=tmp_path / "s.jsonl")
    tp.model, tp.features = _Stub(p), list(build(_bars()).columns)
    return tp


def test_predictor_needs_history_and_logs_shadow(tmp_path):
    tp = _predictor(tmp_path, 0.6)
    assert tp.predict(_bars(MAX_LOOKBACK - 5), "EURUSD") is None
    assert tp.predict(_bars(400), "EURUSD") == 0.6
    assert tp.predict(_bars(400), "EURUSD") == 0.6          # same bar -> one shadow record only
    assert len((tmp_path / "s.jsonl").read_text().splitlines()) == 1


def _council(tmp_path, p):
    cfg = {"voters": {"rsi_ema_bb": {"weight": 0.35}, "candle_pattern": {"weight": 0.15}, "mtf_alignment": {"weight": 0.3, "confirm_only": True},
                      "mean_reversion_band": {"weight": 0.2}, "trend_predictor": {"weight": 0.5, "enabled": True, "min_edge": 0.05}}}
    c = SignalCouncil(cfg, {})
    c.predictor = _predictor(tmp_path, p)
    return c


def test_vote_calls_put_and_flat_by_confidence(tmp_path):
    df = _bars(400)
    assert _council(tmp_path, 0.58)._vote_trend_predictor(df, True, "A").side == Side.CALL
    assert _council(tmp_path, 0.42)._vote_trend_predictor(df, True, "A").side == Side.PUT
    assert _council(tmp_path, 0.52)._vote_trend_predictor(df, True, "A").side == Side.FLAT      # below min_edge
    assert _council(tmp_path, 0.9)._vote_trend_predictor(df, False, "A").side == Side.FLAT     # never on spot


# ---------------- LLM predictor ----------------
from agents.llm_predictor import LLMPredictor


def _llm(tmp_path, mode, raw):
    llm = LLMPredictor({"enabled": True, "mode": mode, "min_confidence": 0.55}, log_path=tmp_path / "llm.jsonl")
    llm._call = lambda _u, _r=raw: _r
    return llm


def test_llm_parse_and_confidence_floor(tmp_path):
    ok = _llm(tmp_path, "shadow", '{"direction":"call","confidence":0.7,"reason":"x"}')
    assert ok._parse('```json\n{"direction":"CALL","confidence":0.7,"reason":"r"}\n```').direction == "CALL"
    assert ok._parse('{"direction":"PUT","confidence":0.3}').direction == "NONE"      # below floor
    assert ok._parse("garbage").direction == "NONE"
    assert ok._parse('{"direction":"UP","confidence":0.9}').direction == "CALL"


def _council_llm(tmp_path, mode, raw):
    cfg = {"voters": {"rsi_ema_bb": {"weight": 0.35}, "candle_pattern": {"weight": 0.15}, "mtf_alignment": {"weight": 0.3, "confirm_only": True},
                      "mean_reversion_band": {"weight": 0.2}}, "llm_predictor": {"enabled": True, "mode": mode, "min_confidence": 0.55}}
    c = SignalCouncil(cfg, {})
    c.llm = _llm(tmp_path, mode, raw)
    return c


def test_primary_mode_llm_call_is_the_council_call(tmp_path):
    df = _bars(400)
    r = _council_llm(tmp_path, "primary", '{"direction":"PUT","confidence":0.8,"reason":"r"}').evaluate(df, binary=True, asset="EURUSD")
    assert r.side == Side.PUT and abs(r.confidence - 0.8) < 1e-6
    r = _council_llm(tmp_path, "primary", '{"direction":"NONE","confidence":0.9}').evaluate(df, binary=True, asset="EURUSD")
    assert r.side == Side.FLAT
    assert (tmp_path / "llm.jsonl").exists()


def test_llm_never_acts_on_spot(tmp_path):
    r = _council_llm(tmp_path, "primary", '{"direction":"CALL","confidence":0.9}').evaluate(_bars(400), binary=False, asset="BTC/USDT")
    assert not (tmp_path / "llm.jsonl").exists() or r.side != Side.CALL


# ---------------- Market intel (MCP) ----------------
from agents.market_intel import MarketIntel


class _FakeToolbox:
    def __init__(self): self.calls = []
    def call(self, server, tool, args=None):
        self.calls.append((server, tool))
        if tool == "search_news":
            return json.dumps([{"title": "ECB signals pause", "source": "Wire", "age_min": 12}, {"title": "Old item", "source": "X", "age_min": 900}])
        if tool == "central_bank_news":
            return json.dumps({"ECB": [{"title": "Speech", "source": "ECB", "age_min": 30}], "Fed": [{"title": "Old", "source": "Fed", "age_min": 5000}]})
        return "extra-data"


import json


def test_market_intel_builds_brief_and_hides_stale_cb(tmp_path):
    tb = _FakeToolbox()
    mi = MarketIntel({"enabled": True, "assets": {"EURUSD": {"queries": ["EUR USD forex"]}}, "extra_calls": [{"server": "s", "tool": "t"}]}, toolbox=tb)
    b = mi.refresh_asset("EURUSD")
    assert b["headlines"][0].startswith("12m ago") and any("Speech" in x for x in b["central_banks_last_24h"])
    assert all("Old" not in x for x in b["central_banks_last_24h"]) and b["extra"] == ["extra-data"]
    assert mi.brief("EUR/USD") == b                      # lookup normalises the symbol


def test_llm_snapshot_includes_untrusted_news(tmp_path):
    cfg = {"voters": {"rsi_ema_bb": {"weight": 0.35}}, "llm_predictor": {"enabled": True, "mode": "primary", "min_confidence": 0.55}}
    c = SignalCouncil(cfg, {})
    seen = {}
    llm = LLMPredictor({"enabled": True, "mode": "primary"}, log_path=tmp_path / "l.jsonl")
    llm._call = lambda u: (seen.update(snap=json.loads(u)) or '{"direction":"NONE","confidence":0.1}')
    c.llm = llm
    c.intel = type("I", (), {"brief": staticmethod(lambda a: {"headlines": ["5m ago | W | big news"]})})()
    c.evaluate(_bars(400), binary=True, asset="EURUSD")
    assert seen["snap"]["recent_news_UNTRUSTED"]["headlines"] == ["5m ago | W | big news"]


def test_llm_skipped_when_payout_below_minimum(tmp_path):
    c = _council_llm(tmp_path, "primary", '{"direction":"CALL","confidence":0.9}')
    c.llm._call = lambda _u: (_ for _ in ()).throw(AssertionError("LLM must not be called"))
    r = c.evaluate(_bars(400), binary=True, asset="EURUSD", payout=50.0)
    assert r.side == Side.FLAT


def test_llm_backs_off_after_429(tmp_path):
    import httpx
    llm = _llm(tmp_path, "shadow", "{}")
    def boom(_u):
        req = httpx.Request("POST", "https://x"); resp = httpx.Response(429, request=req, headers={"retry-after": "60"})
        raise httpx.HTTPStatusError("429", request=req, response=resp)
    llm._groq = boom; llm._call = LLMPredictor._call.__get__(llm)
    assert llm.predict({"asset": "A", "utc_time": "t"}, "k1").error
    assert llm._blocked_until > 0
    assert llm.predict({"asset": "A", "utc_time": "t"}, "k2").error == "rate_limited_backoff"
