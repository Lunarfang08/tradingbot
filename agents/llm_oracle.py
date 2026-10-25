"""Agent 4 — LLM Oracle: veto-only (Groq / OpenRouter). Never forces a trade."""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any

import httpx

from agents.types import CouncilResult, MarketContext

logger = logging.getLogger(__name__)


@dataclass
class OracleResult:
    veto: bool
    reason: str
    confidence: float
    abstained: bool = False
    raw: str = ""


class LLMOracle:
    def __init__(self, llm_cfg: dict):
        self.cfg = llm_cfg or {}
        self.enabled = bool(self.cfg.get("enabled", True))
        self.provider = (os.getenv("LLM_PROVIDER") or self.cfg.get("provider") or "none").lower()
        self.timeout = float(self.cfg.get("timeout_seconds", 4))
        self.veto_enabled = bool(self.cfg.get("veto_enabled", True))
        self._cache: dict[str, tuple[float, OracleResult]] = {}
        self._cache_ttl = 55.0

    def _cache_key(self, market: MarketContext, council: CouncilResult) -> str:
        return f"{market.asset}:{council.bar_time}:{council.side.value}:{round(council.confidence, 2)}"

    def review(self, market: MarketContext, council: CouncilResult) -> OracleResult:
        if not self.enabled or self.provider in {"", "none"}:
            return OracleResult(False, "llm_disabled", 0.0, abstained=True)
        if council.side.value == "FLAT":
            return OracleResult(False, "no_setup", 0.0, abstained=True)

        key = self._cache_key(market, council)
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < self._cache_ttl:
            return hit[1]

        payload = {
            "asset": market.asset,
            "regime": market.regime.value,
            "adx": round(market.adx, 2),
            "atr_percentile": round(market.atr_percentile, 2),
            "proposed_side": council.side.value,
            "confidence": council.confidence,
            "votes": [
                {"agent": v.agent, "side": v.side.value, "confidence": v.confidence}
                for v in council.votes
            ],
        }
        prompt = (
            "You are a risk veto oracle for a binary/spot trading desk. "
            "You may ONLY veto unsafe setups. You must NEVER invent a trade direction. "
            "Reply with JSON only: {\"veto\": true|false, \"reason\": \"short\", \"confidence\": 0-1}. "
            "Veto only if the setup looks contradictory, chaotic, or low quality.\n\n"
            f"SETUP:\n{json.dumps(payload)}"
        )
        try:
            raw = self._call(prompt)
            parsed = self._parse(raw)
            if not self.veto_enabled:
                parsed = OracleResult(False, parsed.reason or "annotate_only", parsed.confidence, abstained=False, raw=raw)
            self._cache[key] = (time.time(), parsed)
            return parsed
        except Exception as exc:  # noqa: BLE001
            logger.warning("LLM Oracle abstain: %s", exc)
            return OracleResult(False, f"abstain:{exc}", 0.0, abstained=True)

    def _call(self, prompt: str) -> str:
        if self.provider == "groq":
            try:
                return self._groq(prompt)
            except httpx.HTTPStatusError as exc:
                # Free-tier rate limit / quota — fall back to OpenRouter if configured
                if exc.response is not None and exc.response.status_code in {429, 503}:
                    if os.getenv("OPENROUTER_API_KEY"):
                        logger.warning("Groq %s — falling back to OpenRouter", exc.response.status_code)
                        return self._openrouter(prompt)
                raise
        if self.provider == "openrouter":
            return self._openrouter(prompt)
        raise RuntimeError(f"unknown provider {self.provider}")

    def _groq(self, prompt: str) -> str:
        key = os.getenv("GROQ_API_KEY", "")
        if not key:
            raise RuntimeError("GROQ_API_KEY missing")
        model = self.cfg.get("model_groq", "llama-3.1-8b-instant")
        with httpx.Client(timeout=self.timeout) as client:
            r = client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": "Return valid JSON only."},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.1,
                    "max_tokens": 120,
                },
            )
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"]

    def _openrouter(self, prompt: str) -> str:
        key = os.getenv("OPENROUTER_API_KEY", "")
        if not key:
            raise RuntimeError("OPENROUTER_API_KEY missing")
        model = self.cfg.get("model_openrouter", "meta-llama/llama-3.1-8b-instruct:free")
        with httpx.Client(timeout=self.timeout) as client:
            r = client.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": "Return valid JSON only."},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.1,
                    "max_tokens": 120,
                },
            )
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"]

    def _parse(self, raw: str) -> OracleResult:
        text = raw.strip()
        # Extract JSON object if wrapped in markdown
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end < 0:
            return OracleResult(False, "parse_fail", 0.0, abstained=True, raw=raw)
        try:
            data = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return OracleResult(False, "parse_fail", 0.0, abstained=True, raw=raw)
        if not isinstance(data, dict) or "veto" not in data:
            return OracleResult(False, "invalid_schema", 0.0, abstained=True, raw=raw)
        veto = bool(data.get("veto"))
        reason = str(data.get("reason") or "")[:200]
        try:
            conf = float(data.get("confidence") or 0)
        except (TypeError, ValueError):
            conf = 0.0
        return OracleResult(veto=veto, reason=reason, confidence=max(0.0, min(1.0, conf)), raw=raw)
