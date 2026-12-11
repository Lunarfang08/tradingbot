"""Agent 4 — LLM Oracle: veto-only (OpenAI / Groq / OpenRouter). Never forces a trade."""

from __future__ import annotations

import json
import math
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
    regime_tag: str | None = None


class LLMOracle:
    def __init__(self, llm_cfg: dict):
        self.cfg = llm_cfg or {}
        self.enabled = bool(self.cfg.get("enabled", True))
        self.provider = (os.getenv("LLM_PROVIDER") or self.cfg.get("provider") or "none").lower()
        self.timeout = float(self.cfg.get("timeout_seconds", 4))
        self.veto_enabled = bool(self.cfg.get("veto_enabled", True))
        self._cache: dict[str, tuple[float, OracleResult]] = {}
        self._cache_ttl = 900.0
        self._blocked_until = 0.0

    def review(self, market: MarketContext, council: CouncilResult) -> OracleResult:
        if not self.enabled or self.provider in {"", "none"}:
            return OracleResult(False, "llm_disabled", 0.0, abstained=True)
        if council.side.value == "FLAT":
            return OracleResult(False, "no_setup", 0.0, abstained=True)

        if time.time() < self._blocked_until:
            return OracleResult(False, "rate_limited_backoff", 0.0, abstained=True)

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
        if market.extras:
            payload["market_evidence"] = market.extras
        return self._review_payload(payload, council.bar_time)

    def review_setup(self, asset, side, evidence, setup_key):
        if not self.enabled or self.provider in {"", "none"}:
            return OracleResult(False, "llm_disabled", 0.0, abstained=True)
        if time.time() < self._blocked_until:
            return OracleResult(False, "rate_limited_backoff", 0.0, abstained=True)
        return self._review_payload({"asset": asset, "proposed_side": side.value,
                                     "market_evidence": evidence}, setup_key)

    def _review_payload(self, payload, bar_time):
        # Match all model inputs so changed market context cannot reuse an old veto.
        key = json.dumps([str(bar_time), payload], sort_keys=True, separators=(",", ":"))
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < self._cache_ttl:
            return hit[1]
        prompt = (
            "You are a risk veto oracle for a binary/spot trading desk. "
            "You may ONLY veto unsafe setups. You must NEVER invent a trade direction. "
            "Reply with JSON only: {\"veto\": true|false, \"reason\": \"short\", \"confidence\": 0-1}. "
            "Veto only if the setup looks contradictory, chaotic, or low quality.\n\n"
            f"SETUP:\n{json.dumps(payload, separators=(',', ':'))}"
        )
        if self.cfg.get("tag_regime"):
            prompt += '\nInclude "regime_tag" with one value from trend, range, chaos, or unknown.'
        try:
            raw = self._call(prompt)
            parsed = self._parse(raw)
            if not self.veto_enabled:
                parsed = OracleResult(False, parsed.reason or "annotate_only", parsed.confidence, parsed.abstained, raw,
                                      parsed.regime_tag)
            self._cache[key] = (time.time(), parsed)
            if len(self._cache) > 200:
                self._cache.pop(next(iter(self._cache)))
            return parsed
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
                try:
                    wait = float(exc.response.headers.get("retry-after", 60))
                except ValueError:
                    wait = 60.0
                self._blocked_until = time.time() + max(30.0, min(wait, 900.0))
            error = str(exc.response.status_code) if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            logger.warning("LLM Oracle abstain: %s", error)
            return OracleResult(False, f"abstain:{error}", 0.0, abstained=True)

    def _call(self, prompt: str) -> str:
        if self.provider == "openai":
            return self._openai(prompt)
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

    def _openai(self, prompt: str) -> str:
        from shared.openai_client import complete
        return complete(
            'Review binary/spot setups. Veto only contradictory, chaotic or low-quality setups. '
            'Never propose trades. Return JSON only: '
            '{"veto":false,"confidence":0.0,"reason":"at most 12 words"}.',
            prompt.split("SETUP:\n", 1)[-1], self.cfg, agent="oracle", timeout=self.timeout,
        )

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
        if not isinstance(data, dict) or type(data.get("veto")) is not bool:
            return OracleResult(False, "invalid_schema", 0.0, abstained=True, raw=raw)
        confidence = data.get("confidence")
        if type(confidence) not in {int, float} or not math.isfinite(confidence) or not 0 <= confidence <= 1:
            return OracleResult(False, "invalid_schema", 0.0, abstained=True, raw=raw)
        veto = data["veto"]
        reason = str(data.get("reason") or "")[:200]
        conf = float(confidence)
        tag = data.get("regime_tag") if self.cfg.get("tag_regime") else None
        if tag not in ("trend", "range", "chaos", "unknown"):
            tag = None
        return OracleResult(veto=veto, reason=reason, confidence=max(0.0, min(1.0, conf)), raw=raw,
                            regime_tag=tag)
