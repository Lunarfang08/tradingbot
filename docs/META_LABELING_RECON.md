# Meta-labeling recon

## Phase 0 findings

The ledger can link recorded decisions to trade outcomes. In the local SQLite snapshot inspected on 5 December 2026, every trade row had a matching decision. Phase 1 needs to capture primary-signal candidates that never reach a saved decision, and to record the prices and timestamps needed to label those candidates. The available trade counts alone cannot establish out-of-sample expectancy.

The current continuous desk runs the price-move strategy on both platforms. The shared safety key is `allow_live_trading: false`. Quotex is configured for a demo account and Binance for its demo API. The recon covers those two Python desks. See [shared controls](../config/shared.yaml), [Quotex config](../config/quotex.yaml), and [Binance config](../config/binance.yaml).

## SQLite ledger

The application tables below match the inspected `logs/ledger.db` schema. SQLite also maintains `sqlite_sequence` for autoincrement IDs. The application schema declares no foreign keys. See [ledger initialization](../shared/ledger.py#L30).

| Table | Columns | Keys and role |
| --- | --- | --- |
| `decisions` | `id, ts, platform, asset, bar_time, side, confidence, gate_action, gate_reason, regime, llm_veto, llm_reason, context_json` | Primary key `id`. Saved decisions and review context. |
| `agent_votes` | `id, ts, decision_id, platform, asset, agent, side, confidence, detail_json` | Primary key `id`. Council votes link to `decisions.id`. |
| `order_attempts` | `idempotency_key, platform, asset, bar_time, state` | Primary key `idempotency_key`. Unique on `(platform, asset, bar_time)`. State defaults to `pending`. |
| `trades` | `id, ts, platform, asset, direction, expiry, stake, payout, entry_price, result, pnl, reason, bar_time, decision_id, idempotency_key, extra_json` | Primary key `id`. Unique `idempotency_key`. `decision_id` links to `decisions.id`. Includes demo executions and dry-run records. |
| `open_trades` | `idempotency_key, platform, asset, direction, opened_at, expiry_at, stake, meta_json` | Primary key `idempotency_key`. Holds active positions and metadata used by the watcher. |
| `settlement_receipts` | `platform, receipt_id, trade_key` | Primary key `(platform, receipt_id)`. Unique `trade_key` links to the trade's idempotency key. Used for Quotex receipt deduplication. |
| `quotex_uncertain_orders` | `trade_key, context_json` | Primary key `trade_key`. Stores context for a dispatched order with an uncertain result. Pending attempts are reconciled by this key. |
| `demo_opportunities` | `setup_key, platform, asset, side, ts, evidence_json` | Primary key `setup_key`. Partial paper evidence. Some rows carry a decision ID in JSON. |
| `demo_paper` | `id, platform, asset, side, arm, opened, entry, stake, payout, setup_key, closed, result, pnl` | Primary key `id`. Unique on `(platform, arm, setup_key)`. Paper outcomes by comparison arm. |

Additional indexes cover `trades(platform, ts)`, `decisions(platform, ts)`, `demo_opportunities(ts)`, and `demo_paper(platform, arm, closed)`. The paper tables use Unix seconds for their time columns. Decision and trade timestamps are stored as text. Neither `candidate_setups` nor `candidate_labels` exists in this snapshot.

### Join coverage

| Platform | Trade rows | Matched decision | Matched persisted attempt | Matched settlement receipt |
| --- | ---: | ---: | ---: | ---: |
| Binance | 103 | 103 | 92 | 0 |
| Quotex | 164 | 164 | 63 | 63 |

- A matched decision identifies the source decision for a recorded trade. The `trades` table also contains pending, invalid, and dry-run records. The table above counts all rows and makes no claim about settlement quality or performance.
- The stable join for recorded trades is `trades.decision_id = decisions.id`. Join attempts using `trades.idempotency_key`. The continuous path can save the LLM decision with a review timestamp while building the attempt key from the earlier observed timestamp. An attempt can also fail before a trade row exists, and `order_attempts` has no explicit decision ID.
- Historical coverage varies. At inspection, only 4 of 314 Binance opportunity rows and 8 of 38 Quotex opportunity rows had a non-null decision ID in their evidence. The paper code also uses different keys for reversal and paired review arms. Preserve those keys when interpreting historical data and record explicit links for new candidates.

## Decision, execution, and reporting flow

1. **Price and primary signal.** `Desk._step_price_move` verifies the active Quotex chart, reads its WebSocket quote with a DOM fallback, or polls the Binance ticker and checks its timestamp when provided. `DemoTradeAgent.observe` computes `10,000 × (price / anchor − 1)` using the newest sample at or before the 60-second cutoff. It clears the sample history after a source change or a gap over 15 seconds. The checked-in profile warms up for 300 seconds and polls every two seconds. Quotex uses CALL on a drop and PUT on a rise, subject to the signed rolling move clearing its threshold. Binance opens only BUY entries on dips. Its SELL branch requests an exit on an existing position. [Orchestrator](../agents/orchestrator.py#L491), [move calculation](../agents/demo_trade_agent.py#L28), [desk config](../config/agents.yaml#L10)
2. **Threshold and early skips.** The move floors are 4 bps for Binance and 1 bp for Quotex, with 0.15 bps overrides for the configured GBPUSD and EURUSD OTC assets. The entry assessment raises the floor by up to 50% using up to 30 recent eligible results in the same asset and direction, with a neutral prior and estimated costs when fee information is incomplete. The paper baseline can read a cached threshold earlier in the step. Held positions, retry cooldowns, unverified payout, and risk checks can stop the entry before assessment. Assessment can also return a rejected decision without an ID, for example for the daily loss limit or an insufficient move. These skips can appear in runtime status while missing from `decisions`. [Entry checks](../agents/orchestrator.py#L541), [threshold and assessment](../agents/demo_trade_agent.py#L45), [ledger state query](../shared/ledger.py#L245)
3. **LLM review.** The continuous agent can reuse an excursion's review, skip a new review when the budget, cooldown, or provider availability prevents it, or save a pending decision and call `LLMOracle.review_setup`. It updates that decision with the verdict and confidence. A veto with confidence of at least 0.8 blocks eligible entries where the veto is binding. The configured OTC assets treat it as advisory. A freshly reviewed approval can be revoked if controls change or the review becomes stale. The candle/council path has a separate review flow. The default price-move path bypasses the council and candle-based MarketSentinel assessment. [Continuous review](../agents/demo_trade_agent.py#L77), [review expiry](../agents/orchestrator.py#L637), [candle path](../agents/orchestrator.py#L668)
4. **Order attempt and settlement.** `_submit_entry` claims a non-dry-run attempt before calling the demo executor. The claim key is built from platform, asset, and submission bar time. A registered fill carries the decision ID into `trades` and uses the idempotency key for the open position. An uncertain Quotex click stores reconciliation context. A matched Quotex settlement writes the receipt and updates the trade in one transaction. After the expiry grace period, an unmatched open can be marked invalid. Binance settles from confirmed exit fills and stores commission completeness, gross P/L, and available net P/L in `extra_json`. It can reconcile missing fees later. Its settlement path updates `trades` without inserting a Quotex-style receipt row. [Submission](../agents/orchestrator.py#L857), [executor](../agents/executor_agent.py#L57), [watcher](../agents/trade_watcher.py#L111), [settlement writes](../shared/ledger.py#L289)
5. **Paper comparisons and dashboard.** `PaperComparison` records selected arms for fixed and adaptive entries, reversal and cost variants, and before/after-review comparisons. Most arms enforce open-position and daily loss limits. Quote gaps can close a row as `missing_quotes` with null P/L. A paired model skip can carry zero simulated P/L. The CLI report reads paper tables directly in read-only mode. Dashboard `/api/status` uses platform trade summaries, with a CSV fallback when a platform has no ledger rows. `/api/agents` reads saved decisions, votes, open positions, and trade results. Neither endpoint displays candidate-level gated versus ungated paper performance today. [Paper implementation](../agents/demo_comparison.py#L73), [paper report](../scripts/demo_comparison_report.py), [dashboard endpoints](../dashboard/app.py#L30), [dashboard data](../shared/stats.py#L360)

## Phase 1 requirements

- **Capture at primary qualification.** Evaluate the existing entry rule and effective threshold once on the same observation for capture and entry. Allocate a stable candidate ID at qualification, before downstream skip checks, with a snapshot of the price, threshold, source, and feature version. Finalize the same ID with its disposition, skip reason, optional decision ID, and attempt key when available. Keep review approval, submission, and confirmed execution distinguishable. Capture and background persistence must leave trading behavior unchanged when the flag is off. Track dropped writes so collection loss is visible.
- **Record feature availability.** Capture event time and when the desk could first use the data. Record the completion time and provenance of fresh or cached LLM output. The pre-review candidate can support a standalone rules score or veto audit. A policy using fresh review output needs its own post-review decision timestamp and a fresh executable entry quote. Use closed one-minute bars and outcomes already available at the scoring cutoff for indicators and trade-history features. The continuous route does not produce the council-era regime or indicator snapshot. Binance's ticker polling also lacks depth and taker-volume inputs. Start from available observations and mark missing features explicitly until their feeds are instrumented.
- **Define Quotex hypothetical outcomes.** Use the observed entry quote and payout available for the policy under evaluation, then seek a fresh same-asset quote at the configured expiry, currently 60 seconds. Reuse the existing paper convention of the first valid quote at or after expiry within three seconds, subject to the existing quote-gap and source checks. Pay the observed payout on a directional win, lose the stake on a loss, and record a tie as zero P/L. Preserve missing or invalid quote outcomes with null P/L and report their count. Verify the convention against matched broker receipts before relying on the hypothetical labels.
- **Define Binance hypothetical outcomes.** Use an executable ask at entry and bid at exit. Simulate the current price-rise exit, protective take-profit and stop-loss, and configured 10-minute maximum hold from the observed path. Apply estimated fees and any additional slippage explicitly. Bid/ask already reflects spread, so charge it once. Record the label end time, exit reason, and cost estimate. A fixed-horizon return can be a distinct research label, with policy evaluation based on the simulated exit rules. Treat missing quotes and unknown execution prices as missing data.
- **Validate before gating.** Keep hypothetical labels, paper policy outcomes, and receipt-backed demo results distinct in reports. Compare the policy with the ungated baseline under the same position, risk, and sizing rules. Choose thresholds before testing, purge overlapping labels at temporal boundaries, and use time-block resampling for the paired expectancy comparison. Measure both net P/L per eligible opportunity and expectancy per executed trade. Count qualifying out-of-sample trades per platform and report coverage by regime. Analyze the LLM on paired reviewed opportunities, with unreviewed rows providing context. The existing paper cost and rebound variants can inform Binance cost evaluation. The council stacker applies to the separate candle path.

The decision-to-outcome link is sufficient to proceed with candidate instrumentation after review. A representative candidate stream, quote history aligned to decisions and exits, and reliable cost coverage are prerequisites for training and deployment. The existing ledger cannot reconstruct all of those inputs retrospectively.

## Reproduce the checks

Run these commands from the repository root. The row counts can change as the demo desks write new records.

```sh
sqlite3 -readonly logs/ledger.db '.schema'
sqlite3 -readonly -header -column logs/ledger.db <<'SQL'
SELECT t.platform, COUNT(*) AS trade_rows,
       SUM(d.id IS NOT NULL) AS matched_decision,
       SUM(a.idempotency_key IS NOT NULL) AS matched_attempt,
       SUM(r.trade_key IS NOT NULL) AS matched_receipt
FROM trades AS t
LEFT JOIN decisions AS d ON d.id = t.decision_id
LEFT JOIN order_attempts AS a ON a.idempotency_key = t.idempotency_key
LEFT JOIN settlement_receipts AS r
  ON r.trade_key = t.idempotency_key AND r.platform = t.platform
GROUP BY t.platform;

SELECT platform, COUNT(*) AS opportunities,
       SUM(json_extract(evidence_json, '$.decision_id') IS NOT NULL) AS with_decision
FROM demo_opportunities
GROUP BY platform;

SELECT platform, result, COUNT(*) AS trade_rows
FROM trades
GROUP BY platform, result;
SQL
```

Phase 0 ends with this document for review.
