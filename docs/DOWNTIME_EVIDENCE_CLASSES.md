# Downtime evidence: revised policy for review

**PROPOSAL. NOT APPROVED. NOT IMPLEMENTED.** `verify_gaps.py` behaves as before. Counterexamples for today's behaviour:
`backend/tests/test_verify_gaps_evidence.py`.

## 1. Two separate questions
| Question | Reported as | Blocks qualification when |
|---|---|---|
| How long was there no proven decision? | `RESULT:` FAILED, INDETERMINATE, PENDING or VERIFIED | anything but VERIFIED |
| Was the run interrupted without an explanation? | `INTERRUPTIONS:` NONE RECORDED, or n UNEXPLAINED | any are listed |

A short restart can leave `RESULT: VERIFIED` and still block. The checker has no way to explain or waive an interruption; the owner
explains it in the acceptance report. "NONE RECORDED" does not show that none happened.

**Interruption:** each `exit` whose stop reaches into the window, and each `start` inside the window that directly follows another
`start` (the earlier process ended without a record). Any duration counts.

**Exit code:** 1 FAILED; 0 only for VERIFIED with no interruption; 3 otherwise; 2 nothing verified.

## 2. Evidence classes
### CONFIRMED RUNNER DOWNTIME (the only class that can give FAILED)
All of:
1. Three consecutive `runs.log` entries: `start` pid P, `exit` pid P, next `start`.
2. The entry before the first of them, if any, is an `exit`. So an earlier process that never exited prevents confirmation.
3. The whole of `runs.log` is readable and in time order.
4. Every bot line has a readable time and no log file runs backwards.
5. No bot line between the `exit` (plus 1 second) and the next `start`.
6. More than 255 minutes of that interval lie inside the window.

**It proves only that the recorded runner was down.** It does not show that no engine ran: an engine started another way writes neither
`runs.log` nor `engine*.log`. The report says "engine-wide downtime not established".

### SUSPECTED DOWNTIME, records incomplete
Over 255 minutes without a logged decision that conditions 1 to 6 do not confirm, whether or not any record mentions it. INDETERMINATE.
A missing `exit` or `start` is incomplete, not by itself contradictory.

### CONTRADICTORY EVIDENCE
A bot line while the runner is recorded as stopped (including when no later `start` exists); an `exit` that does not match the last
`start`; two exits in a row; `runs.log` unreadable or out of order; unreadable or backwards bot-line times. INDETERMINATE.

**Precedence:** FAILED, then INDETERMINATE, then PENDING, then VERIFIED. A confirmed stop wins over a contradiction elsewhere, except
where conditions 3 and 4 remove confirmation altogether.

## 3. PID pairing: limitations
- Windows can give a finished process's pid to a new one. Pairing is only between adjacent entries, so a false match needs lost
  lines *and* a reused pid. It cannot be ruled out.
- `runs.log` holds no boot id, process creation time or run id, so a pid does not identify a process.
- Engine log lines carry no pid, so a line cannot be attributed to a runner process.
- In a Windows virtual environment the recorded pid may belong to a launcher process rather than the interpreter. Not verified.
- After a missing `exit` (power cut, killed task), the next stop can never be confirmed (condition 2).

## 4. B3 and B4, proposed resolutions
**B3, a record fault that ended before the window:** does not block. A fault "ended" when the stretch it affects closes at or before the
window's start. A note is printed. The window's verdict rests on decisions logged inside it. Unchanged from today for the log
contradiction. Exceptions: conditions 3 and 4 apply to the whole file, as today's VERIFIED does.

**B4, engine logging in the window while the last record is an `exit`:** keeps blocking (CONTRADICTORY, INDETERMINATE). Unchanged from
today. The decisions in the window then come from a process the records say is not running, and nothing identifies it.
- Cost: one lost `start` line just before the window leaves that window unable to pass.
- Alternative, not recommended: let a bot line between the `exit` and the window close the record. It would turn INDETERMINATE into
  VERIFIED on the strength of an unattributed line.

## 5. Exact proposed test expectations
Window starts at minute 0. `S1@0` is `start pid 1` at minute 0, `X1@1` is `exit pid 1` at minute 1. Log lines are decision lines
unless marked. "Now" is 10 minutes after the window end. "Stop" is the confirmed duration in minutes; "Int." counts interruptions.
"Today" is `RESULT / exit code` from the current checker.

| # | Case | runs.log, in file order | Bot log lines at | End | RESULT | Stop | Int. | Exit | Today | Labels printed |
|---|---|---|---|---|---|---|---|---|---|---|
| C1 | paired_stop | S1@0, X1@1, S2@401 | 0, 401, 640 | 700 | FAILED | 400 | 1 | 1 | FAILED / 1 | CONFIRMED |
| C2 | paired_stop_spanning_window_start | S1@-900, X1@-200, S2@300 | -210, 301, 541 | 600 | FAILED | 300 | 1 | 1 | FAILED / 1 | CONFIRMED |
| C3 | paired_stop_spanning_window_end | S1@0, X1@100, S2@505 | 0, 99 | 500 | FAILED | 400 | 1 | 1 | FAILED / 1 | CONFIRMED |
| C4 | paired_stop_of_256_minutes | S1@0, X1@10, S2@266 | 0, 10, 266, 500 | 500 | FAILED | 256 | 1 | 1 | FAILED / 1 | CONFIRMED |
| C5 | confirmed_stop_wins_over_a_later_contradiction | S1@0, X1@1, S2@401, X2@500, S3@805 | 0, 401, 600 | 800 | FAILED | 400 | 2 | 1 | FAILED / 1 | CONFIRMED; CONTRADICTORY: line while stopped |
| N1 | clean_window | S1@-10 | 0, 240, 480 | 500 | VERIFIED | - | 0 | 0 | VERIFIED / 0 | - |
| N2 | short_restart_is_still_an_interruption | S1@0, X1@100, S2@105 | 0, 100, 105, 300, 500 | 500 | VERIFIED | - | 1 | 3 | VERIFIED / 0 | - |
| N3 | paired_stop_of_exactly_255_minutes | S1@0, X1@10, S2@265 | 0, 10, 265, 500 | 500 | VERIFIED | - | 1 | 3 | VERIFIED / 0 | - |
| B3 | contradiction_closed_before_the_window | S1@-900, X1@-500, S2@-10 | -400, 1, 241, 481 | 500 | VERIFIED | - | 0 | 0 | VERIFIED / 0 | note: closed record fault |
| B4 | no_start_record_for_the_engine_logging_in_the_window | S1@-900, X1@-500 | -400, 1, 241, 481 | 500 | INDETERMINATE | - | 1 | 3 | INDETERMINATE / 3 | CONTRADICTORY: line while stopped |
| S1 | exit_then_silence | S1@0, X1@2 | 0, 1 | 600 | INDETERMINATE | - | 1 | 3 | FAILED / 1 | SUSPECTED 599 |
| S2 | exit_then_line_without_start_record | S1@0, X1@2 | 1, 402, 640 | 700 | INDETERMINATE | - | 1 | 3 | FAILED / 1 | SUSPECTED 401; CONTRADICTORY: line while stopped |
| S3 | exit_before_window_then_late_first_line | S1@-900, X1@-500 | 300, 540 | 600 | INDETERMINATE | - | 1 | 3 | FAILED / 1 | SUSPECTED 300; CONTRADICTORY: line while stopped |
| S4 | start_without_exit | S1@0, S2@499 | 0, 500 | 500 | INDETERMINATE | - | 1 | 3 | INDETERMINATE / 3 | SUSPECTED 500 |
| S5 | silence_without_any_record | none | 0, 500 | 500 | INDETERMINATE | - | 0 | 3 | INDETERMINATE / 3 | SUSPECTED 500 |
| S6 | exit_with_no_opening_start | X1@1, S2@399 | 0, 400 | 400 | INDETERMINATE | - | 1 | 3 | FAILED / 1 | SUSPECTED 400; CONTRADICTORY: unmatched exit |
| S7 | first_cycle_after_a_missing_exit | S1@-900, S2@-600, X2@2, S3@400 | 0, 1, 401 | 600 | INDETERMINATE | - | 1 | 3 | FAILED / 1 | SUSPECTED 400 |
| X1 | exit_of_a_second_process_while_first_never_exited | S1@0, S2@1, X2@2 | 1 | 600 | INDETERMINATE | - | 2 | 3 | FAILED / 1 | SUSPECTED 599 |
| X2 | the_same_followed_by_a_restart | S1@0, S2@1, X2@2, S3@400 | 1, 401 | 600 | INDETERMINATE | - | 2 | 3 | FAILED / 1 | SUSPECTED 400 |
| X3 | exit_pid_does_not_match | S1@0, X7@2, S3@400 | 1, 401 | 600 | INDETERMINATE | - | 1 | 3 | FAILED / 1 | SUSPECTED 400; CONTRADICTORY: unmatched exit |
| X4 | two_exits_without_a_start_between | X1@10, X2@500, S3@900 | 0, 5, 901 | 1000 | INDETERMINATE | - | 2 | 3 | FAILED / 1 | SUSPECTED 896; CONTRADICTORY: unmatched exit, two exits |
| X5 | line_during_stop_early | S1@0, X1@1, S2@805 | 0, 60(ERROR) | 800 | INDETERMINATE | - | 1 | 3 | INDETERMINATE / 3 | SUSPECTED 800; CONTRADICTORY: line while stopped |
| X6 | line_during_stop_after_300_minutes | S1@0, X1@1, S2@805 | 0, 300 | 800 | INDETERMINATE | - | 1 | 3 | FAILED / 1 | SUSPECTED 300, 500; CONTRADICTORY: line while stopped |
| X7 | out_of_order_making_a_long_stop | S1@0, X1@100, S3@510, X3@500, S2@110 | 1, 99, 511 | 600 | INDETERMINATE | - | 2 | 3 | FAILED / 1 | SUSPECTED 412; CONTRADICTORY: runs.log order/read |
| X8 | genuine_triple_in_a_file_out_of_order_elsewhere | S9@-400, X9@-410, S1@0, X1@1, S2@401 | 0, 401 | 600 | INDETERMINATE | - | 1 | 3 | FAILED / 1 | SUSPECTED 401; CONTRADICTORY: runs.log order/read |
| B6 | record_fault_closed_before_the_window | S1@-900, X7@-800, S2@-700 | 0, 240, 480 | 500 | VERIFIED | - | 0 | 0 | VERIFIED / 0 | note: closed record fault |
| X9 | unreadable_runs_log_line_beside_a_genuine_triple | S1@0, X1@1, S2@401, unreadable line | 0, 401, 640 | 700 | INDETERMINATE | - | 1 | 3 | FAILED / 1 | SUSPECTED 401; CONTRADICTORY: runs.log order/read |
| X10 | unreadable_bot_line_time_beside_a_genuine_triple | S1@0, X1@1, S2@401 | 0, 401, 640, unreadable time | 700 | INDETERMINATE | - | 1 | 3 | FAILED / 1 | SUSPECTED 401; CONTRADICTORY: log time |
| X11 | bot_line_times_backwards_beside_a_genuine_triple | S1@0, X1@1, S2@401 | 0, 401, 640, 500 | 700 | INDETERMINATE | - | 1 | 3 | FAILED / 1 | SUSPECTED 401; CONTRADICTORY: log time |

**Labels column.** CONFIRMED means the line `CONFIRMED RUNNER DOWNTIME ... engine-wide downtime not established`. SUSPECTED gives the
minutes of each interval between logged decisions (window edges included) over 255 that no confirmed stop accounts for. CONTRADICTORY
gives the reason. A case can carry both. Every case with interruptions also prints `INTERRUPTIONS: n UNEXPLAINED` with each time.
The S and X numbers group the cases; the label, not the letter, is the expectation.

## 6. Existing tests that would change
12 tests in `test_verify_gaps.py`. Their fixtures have no opening `start` record, so none of their stops meets condition 1. An earlier
version of this document wrongly called four of them confirmed.

| Test | Proposed change |
|---|---|
| an_engine_recorded_as_stopped_for_over_255_minutes_fails | add opening `start` to the fixture; verdict stays FAILED |
| an_engine_down_for_the_whole_window_fails_although_it_logged_nothing | same |
| a_genuine_stop_spanning_the_window_start_counts_only_the_part_inside | same |
| 255_minutes_inside_the_window_pass_and_256_fail_whatever_came_before | add opening `start`; results stay VERIFIED and FAILED |
| only_the_part_of_a_stop_inside_the_window_is_counted | add opening `start`; VERIFIED stays, exit 0 becomes 3 |
| a_genuine_stop_spanning_the_window_end_counts_only_the_part_inside | same |
| a_stop_longer_than_255_minutes_before_the_first_line_in_it_still_fails | FAILED becomes INDETERMINATE, rename |
| an_engine_that_never_came_back_fails | same |
| current_rule_a_pre_window_stop_with_nothing_until_300_minutes_inside_fails | same |
| a_second_exit_without_a_restart_between_does_not_hide_the_second_stop | same; 400 min shown as suspected |
| a_second_exit_is_kept_when_the_first_restart_record_is_missing_before_the_window | same |
| a_missing_restart_with_no_later_line_is_still_a_failure | same |

In `test_verify_gaps_evidence.py` the cases would take the expectations of section 5.

## 7. What this costs
- A running outage is never FAILED: confirmation needs the next `start`. Until then it is SUSPECTED.
- A power cut, the likeliest long outage, is INDETERMINATE.
- Losing or damaging one line anywhere can turn FAILED into INDETERMINATE. It still cannot pass.
- Any recorded restart, including a planned reboot, blocks until the owner explains it.

## 8. Decisions needed
1. Approve the two-question reporting and the exit codes, including exit 3 for an unexplained interruption?
2. Approve conditions 1 to 6? Conditions 2 to 4 are the strictest and can be relaxed separately.
3. Approve B3 as "does not block" and B4 as "keeps blocking"?

Windows event evidence is not part of this policy; see INSTRUMENTATION_PROPOSALS.md.
