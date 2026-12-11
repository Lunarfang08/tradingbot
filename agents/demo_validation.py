"""Bounded forward-demo validation; historical and dry trades never count."""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class DemoValidation:
    def __init__(self, ledger, platform: str, target: int, *, entry_minutes: float = 360, max_llm_calls: int = 200, report_path: Path | None = None):
        if target <= 0 or entry_minutes <= 0 or max_llm_calls <= 0:
            raise ValueError('Validation limits must be positive')
        self.ledger, self.platform, self.target = ledger, platform, target
        self.baseline_id = max((r['id'] for r in ledger.trades_df_rows(platform)), default=0)
        self.started = datetime.now(timezone.utc).isoformat()
        self.deadline = time.time() + entry_minutes * 60
        self.max_llm_calls = max_llm_calls
        self.usage_path = ROOT/'logs'/'llm_usage.jsonl'
        self.usage_start = self.usage_path.stat().st_size if self.usage_path.exists() else 0
        self.report_path = report_path or ROOT/'reports'/'demo_validation'/f'{platform}.json'

    def snapshot(self) -> dict:
        rows = []
        for row in self.ledger.trades_df_rows(self.platform):
            if row['id'] <= self.baseline_id:
                continue
            meta = json.loads(row.get('extra_json') or '{}')
            if meta.get('dry_run') is False and row.get('decision_id'):
                rows.append(row)
        usage = []
        if self.usage_path.exists():
            with self.usage_path.open('rb') as f:
                f.seek(self.usage_start)
                for line in f:
                    try:
                        usage.append(json.loads(line))
                    except (ValueError, UnicodeDecodeError):
                        pass
        settled = [r for r in rows if r.get('result') in {'win', 'loss'}]
        opens = self.ledger.list_open_trades(self.platform, exclude_dry_run=True)
        reason = ('target_entries_reached' if len(rows) >= self.target else
                  'entry_window_elapsed' if time.time() >= self.deadline else
                  'llm_call_limit' if len(usage) >= self.max_llm_calls else '')
        result = {
            'platform': self.platform, 'mode': 'demo', 'started_at': self.started,
            'updated_at': datetime.now(timezone.utc).isoformat(), 'baseline_trade_id': self.baseline_id,
            'target': self.target, 'entered': len(rows), 'completed': len(settled),
            'wins': sum(r['result'] == 'win' for r in settled),
            'losses': sum(r['result'] == 'loss' for r in settled),
            'invalid': sum(r.get('result') == 'invalid' for r in rows),
            'open_positions': len(opens),
            'realized_gross_pnl': round(sum(float(r.get('pnl') or 0) for r in settled), 6),
            'target_met': len(settled) >= self.target,
            'accept_entries': not reason, 'stop_entry_reason': reason,
            'done': bool(reason) and not opens,
            'shared_llm_calls_since_start': len(usage),
            'input_tokens': sum(r.get('input_tokens', 0) for r in usage),
            'output_tokens': sum(r.get('output_tokens', 0) for r in usage),
            'trades': [{k: r.get(k) for k in ('id', 'ts', 'asset', 'direction', 'entry_price', 'stake', 'result', 'pnl', 'decision_id')} for r in rows],
        }
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.report_path.with_suffix('.tmp')
        temp.write_text(json.dumps(result, indent=2))
        temp.replace(self.report_path)
        return result
