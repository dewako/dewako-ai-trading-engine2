# Downtime evidence: proposed classes

**PROPOSAL. NOT APPROVED. NOT IMPLEMENTED.** `verify_gaps.py` behaves as before. Counterexamples:
`backend/tests/test_verify_gaps_evidence.py`.

## Why silence after an exit proves little
An `exit` line proves that one process ended at that moment. It does not show that nothing ran afterwards: only `-Action run` writes
`runs.log`, and an engine started another way writes neither `runs.log` nor `engine*.log`. A power cut or a killed task can skip the
`exit` line, and a failed write can skip either line. A later `start` shows when the runner started again, not that no other engine ran.

## Proposed classes
| Class | All of | Proposed verdict |
|---|---|---|
| CONFIRMED DOWNTIME | an `exit` paired with the next `start`, same runner sequence: the exit's pid is the last started pid and every earlier start has its exit; records in time order and readable; no bot line in between; more than 255 minutes of it inside the window | FAILED |
| SUSPECTED, RECORDS INCOMPLETE | over 255 minutes of silence with an `exit` and no `start`, a `start` and no `exit`, or no record | INDETERMINATE, labelled "suspected downtime" |
| CONTRADICTORY EVIDENCE | a bot line during a recorded stop; an exit for a process never started or a second exit in a row; a process that never exited; records out of order or unreadable | INDETERMINATE, labelled with the contradiction |

- Precedence: one CONFIRMED interval fails the window whatever else is wrong elsewhere. Entries out of order make every pairing doubtful,
  so no interval from that file is CONFIRMED.
- INDETERMINATE stays blocking. No class adds a way to pass and there is no waiver.
- CONFIRMED is "confirmed by the runner's records". It still does not exclude a second engine.

## What adopting it would change (stress test)
- **The verdict gets weaker in wording.** A machine that was really off for a day after a power cut would be INDETERMINATE, not FAILED.
  These are probably the most likely real outages.
- **A missing or edited record can turn FAILED into INDETERMINATE.** Blocking is unchanged, but the report no longer says "failed".
- The approved text also says "no unexplained stop". No tool judges that. An exit followed by silence may breach it at any length.
- Recovering proof needs a second source that is not read today: Windows shutdown and boot events for a powered-off machine, or a
  heartbeat record in a later run (INSTRUMENTATION_PROPOSALS.md). Database silence alone is not proof.

## Review of the tests that expect FAILED
| Test in `test_verify_gaps.py` | Evidence in it | Class under the proposal |
|---|---|---|
| an_engine_recorded_as_stopped_for_over_255_minutes_fails | paired exit and start | CONFIRMED |
| an_engine_down_for_the_whole_window_fails... | paired exit and start | CONFIRMED |
| a_genuine_stop_spanning_the_window_start... | paired exit and start | CONFIRMED |
| 255_minutes_inside_the_window_pass_and_256_fail... (256 case) | paired exit and start | CONFIRMED |
| a_stop_longer_than_255_minutes_before_the_first_line_in_it_still_fails | exit, no start, later line | SUSPECTED |
| an_engine_that_never_came_back_fails | exit, then silence | SUSPECTED |
| current_rule_a_pre_window_stop_with_nothing_until_300_minutes... | exit, no start, later line | SUSPECTED |
| a_missing_restart_with_no_later_line_is_still_a_failure | exit, then silence | SUSPECTED |
| a_second_exit_without_a_restart_between... | second process exits with no start | CONTRADICTORY |
| a_second_exit_is_kept_when_the_first_restart_record_is_missing... | second process exits with no start | CONTRADICTORY |

The names of the SUSPECTED and CONTRADICTORY tests describe today's behaviour, not an approved rule. If the proposal is approved, their
expected verdicts change to INDETERMINATE; until then they are left as they are.

## Decisions needed
1. Adopt the three classes and their verdicts?
2. If yes, is pid pairing part of CONFIRMED? Today the checker ignores pids.
3. May an outside source (Windows events) promote SUSPECTED to CONFIRMED?

This replaces questions B1, B2 and B5 in QUALIFICATION_EVIDENCE_PROPOSALS.md if adopted. B3 and B4 stay open.
