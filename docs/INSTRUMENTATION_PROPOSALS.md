# Instrumentation for a later run: proposals

**NOT APPROVED. NOT IMPLEMENTED. Not to be deployed during the window that opened on 23 December 2026.** It changes the engine and the
database, and records added later cannot supply evidence for the past.

All records are additive, append-only (enforced by database triggers on SQLite and PostgreSQL) and written by a new migration.

| Record | When written | Fields | Lets a checker | Still cannot show |
|---|---|---|---|---|
| Approval | every entry evaluation, approved or refused | signal, candle, reference price, stop, **quantity before any scaling**, final quantity, reasons, limits version, price-deviation, spread and quote-age settings | recompute sizing and each refusal without rebuilding history | that the inputs were right |
| Equity | inside the approval record, same transaction | equity, peak, day-start equity, daily realised P&L, loss streak, last loss, open positions, exposure | rebuild drawdown and daily-loss refusals; check equity while other positions are open | marks between snapshots |
| Quote | every pre-trade check | bid, ask, last, **provider**, quote time, fetch time | replace the self-reported reservation price; measure submission delay | that the provider's quote was true |
| Exit-monitor observation | on each new lowest (and highest) bid in a candle, on each trigger, and at candle rollover | position, candle, poll count, first and last poll, longest interval between polls, lowest and highest bid seen, provider | say whether the monitor saw a crossing | prices between polls |
| Candle heartbeat | one per bot per 4h candle, and again if the outcome changes | candle, first evaluation time, outcome, detail | decide the 255-minute rule from a record rather than from change-only log lines | that an idle worker was healthy between candles |

## Failure behaviour (to be decided before implementation)
- A failed evidence write never delays or blocks an exit.
- A missing record makes the matching check INDETERMINATE, never a pass.
- Open question: should a failed approval or quote record block a new entry? Recommended: yes, as the audit log already does when degraded.
- A crash can lose the last monitor observation of a candle; that candle stays INDETERMINATE.

## Independence
Every record above is written by the process being judged. For independent stop and quote evidence, a separate recorder would have to
poll the same public feed into its own file. It would see its own samples, not the bot's, so it can corroborate and cannot clear.

## Windows event records (separate, future)
Shutdown and boot events might show that the machine was off. They are not read by any tool and are not part of any verdict. Before
use they need independent validation: which event ids appear after a clean shutdown, a power cut, a crash, sleep and hibernate on this
laptop; how clock changes affect their times; how long the log is kept; and how a missing event is told apart from no event. Exporting
them would touch the laptop and needs the owner's approval. A run id and process creation time in `runs.log` would also fix the pid
reuse limit (DOWNTIME_EVIDENCE_CLASSES.md).

## Before any deployment
Failing tests first on both databases; crash and restart tests; a measured size estimate on a test run (the heartbeat alone is 180 rows
per bot in 30 days); a secret scan of stored fields; owner approval; start of a new qualification run.
