# Qualification evidence: proposals for review

**NOT APPROVED. Nothing here changes a criterion, a threshold or the running qualification.** The criteria in PHASE5_STATUS.md stay as
approved. None of this may be applied retroactively to the window that opened on 23 December 2026.

## What follows from the current rules
The running window cannot get an automatic clean result: no timing limit is approved, so `verify_decisions.py` never exits 0, and
`verify_risk.py` never returns a pass. Any INDETERMINATE or UNRESOLVED item stays blocking. Better evidence needs records the bot does
not write today.

## Latency: three separate measures, no numbers proposed
| Measure | From, to | Evidence available | What it cannot show |
|---|---|---|---|
| Decision | candle close to the first logged decision | engine log, local time, 1 s | ticks that repeat a decision are not logged |
| Submission | that decision to `orders.created_at` | log and database, two time formats | when the quote was taken |
| Fill | `orders.created_at` to `trades.created_at` | database | anything about a real venue: the paper exchange fills in-process |

Existing timing settings (tick 30 s, price refresh and exit monitor 5 s, quote age 120 s, candle freshness two intervals) are operating
gates, not acceptance limits, and none should be reused as one by default. The backtest fills at the next bar's open and states no
tolerance.

Proposed procedure, per measure:
1. Report the measured values for a period that is not judged by the resulting limit.
2. Choose the limit from what the strategy can tolerate (price drift after the close), not only from what the bot achieved. A limit taken
   from observed values passes those values by construction.
3. Approve and freeze it before the run it applies to.
4. State fill latency as paper-only until a venue exists. Do not carry it into any later stage.

## Proposed amendments, each needing a decision
| # | Proposal | Why | Cost or risk |
|---|---|---|---|
| A1 | Define a decision for the 255-minute rule as NO_SIGNAL (clean), EXECUTED, DUPLICATE or RISK_REJECTED | the approved text does not define it; `verify_gaps.py` uses this | also excludes HALTED, REJECTED, FAILED and UNRESOLVED, beyond ERROR and BLOCKED |
| A2 | State how an INDETERMINATE gap or size is judged at acceptance | the approved text has no such state | until decided it blocks |
| A3 | In a later run, record the pre-scaling quantity, equity, quote (bid, ask, time, provider) per order, and the exit monitor's observations per candle | the only route to independent sizing and stop evidence | engine change; not during this window |
| A4 | Adopt a heartbeat line per candle and worker liveness record | makes the gap rule decidable | engine change; not during this window |
| A5 | Keep risk refusals classified apart from execution failures, with no waiver | a reproduced refusal shows the rule fired, not that the run met its criteria | a correct refusal still blocks `verify_decisions.py` |
| A6 | Say whether a gap that starts before the window counts from its own start | the approved text does not say; `verify_gaps.py` counts from the window start | counting the earlier part is stricter and uses pre-window logs |
| A7 | Define window membership as "the candle closes after the start and not after the end" for every candle event | one rule for all tools | includes 3 h 46 min before the start and leaves the last 3 h 46 min to the gap check only |

## Gap check: open policy questions (the code keeps the behaviour in the middle column until decided)
| # | Question | Behaviour now | If changed |
|---|---|---|---|
| B1 | May an exit with no restart record FAIL the window when nothing is logged for over 255 minutes after it? | yes, counted to the first later line, the next `start` or the window's end | INDETERMINATE, still blocking |
| B2 | Should a stop that the log contradicts be INDETERMINATE whatever its length? | counted up to the first line, so it can still FAIL | fewer FAILED, more INDETERMINATE |
| B3 | Should a contradiction entirely before the window block a window with complete decisions? | no; a note is printed for a stop a pre-window line ends | stricter; old record faults would block the run |
| B4 | A missing restart before the window, with no later `exit` in `runs.log`, leaves every in-window line "contradicting", so the window cannot be VERIFIED. Accept that? | blocks | a rule for when earlier evidence closes the record |
| B5 | Should entries out of order in `runs.log` also withdraw a FAILED, and should old ones count? | block VERIFIED anywhere in the file; FAILED still wins | narrower or wider blocking |

Proposed evidence classes for B1, B2 and B5: [DOWNTIME_EVIDENCE_CLASSES.md](DOWNTIME_EVIDENCE_CLASSES.md).

Related: [INSTRUMENTATION_PROPOSALS.md](INSTRUMENTATION_PROPOSALS.md) (A3, A4) and [LATENCY_SENSITIVITY_STUDY.md](LATENCY_SENSITIVITY_STUDY.md).
