"""Dashboard summaries that keep hypothetical and broker rows distinct."""
from agents.meta.evaluation import read_frame, returns_summary


def _summary(frame):
    return returns_summary(frame.ts, frame.net_return)


def gate_comparison(path, since=None):
    cutoff = since.timestamp() if since is not None else 0
    paper = read_frame(path, """
        SELECT c.platform,c.ts,c.would_gate,l.pnl/l.stake AS net_return
        FROM candidate_setups c JOIN candidate_labels l ON l.candidate_id=c.id
        WHERE c.eligible=1 AND c.cost_blocked=0 AND c.p_win IS NOT NULL AND c.ts>=?
          AND l.label_source='hypothetical' AND l.pnl IS NOT NULL AND l.stake>0
        ORDER BY c.ts DESC LIMIT 1500
    """, (cutoff,), tables=("candidate_setups", "candidate_labels"))
    if paper.empty:
        return {}
    broker = read_frame(path, """
        SELECT c.platform,c.ts,t.pnl/t.stake AS net_return
        FROM candidate_setups c JOIN trades t ON t.idempotency_key=c.attempt_key
        LEFT JOIN settlement_receipts r ON r.trade_key=t.idempotency_key
        WHERE c.ts>=? AND c.p_win IS NOT NULL AND t.stake>0 AND t.result IN ('win','loss','flat')
          AND NOT COALESCE(json_extract(t.extra_json,'$.dry_run'),0)
          AND (r.trade_key IS NOT NULL OR json_extract(t.extra_json,'$.fees_complete')=1)
        ORDER BY c.ts DESC LIMIT 1500
    """, (cutoff,), tables=("candidate_setups", "trades", "settlement_receipts"))
    return {
        name: {"hypothetical_ungated": _summary(group),
               "hypothetical_gated": _summary(group[group.would_gate == 0]),
               "broker_settled": _summary(broker[broker.platform == name])}
        for name, group in paper.groupby("platform")
    }
