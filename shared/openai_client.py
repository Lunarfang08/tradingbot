"""One compact, stateless OpenAI request for either desk agent."""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)
USAGE_LOG = Path(__file__).resolve().parents[1] / 'logs' / 'llm_usage.jsonl'


def complete(system: str, user: str, cfg: dict, *, agent: str, timeout: float) -> str:
    key = os.getenv('OPENAI_API_KEY', '')
    if not key:
        raise RuntimeError('OPENAI_API_KEY missing')
    model = os.getenv('OPENAI_MODEL') or cfg.get('model_openai', 'gpt-6.2-sol')
    body = {
        'model': model,
        # Stable instructions first allow automatic prefix caching when eligible.
        'messages': [{'role': 'developer', 'content': system}, {'role': 'user', 'content': user}],
        'response_format': {'type': 'json_object'},
        'max_completion_tokens': int(cfg.get('max_completion_tokens', 1024)),
        'store': False,
    }
    if model.startswith(('gpt-5', 'gpt-6', 'o1', 'o3', 'o4')):
        body['reasoning_effort'] = cfg.get('reasoning_effort', 'low')
    started = time.monotonic()
    with httpx.Client(timeout=timeout) as client:
        response = client.post('https://api.openai.com/v1/chat/completions',
                               headers={'Authorization': f'Bearer {key}'}, json=body)
        response.raise_for_status()
        data = response.json()
    usage = data.get('usage') or {}
    choice = data['choices'][0]
    record = {
        'ts': time.time(), 'agent': agent, 'model': data.get('model', model),
        'input_tokens': usage.get('prompt_tokens', 0),
        'cached_tokens': (usage.get('prompt_tokens_details') or {}).get('cached_tokens', 0),
        'output_tokens': usage.get('completion_tokens', 0),
        'reasoning_tokens': (usage.get('completion_tokens_details') or {}).get('reasoning_tokens', 0),
        'finish_reason': choice.get('finish_reason'),
        'elapsed_seconds': round(time.monotonic() - started, 3),
    }
    try:
        USAGE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with USAGE_LOG.open('a') as fh:
            fh.write(json.dumps(record, separators=(',', ':')) + '\n')
    except OSError:
        logger.warning('Could not write LLM usage counters')
    if choice.get('finish_reason') != 'stop' or not choice['message'].get('content'):
        raise RuntimeError('OpenAI incomplete or refused response; no usable decision')
    return choice['message']['content']
