# Downtime evidence: revised policy for independent review (version 2)

**PROPOSAL. NOT APPROVED. NOT IMPLEMENTED.** `verify_gaps.py` is unchanged.

## 0. Applicability
- A qualification window is judged by this policy only if its baseline document names this version **before the window starts**.
- **The window that started on 2026-12-23T11:46:08+00:00 names no such version. Nothing here applies to it**, including the parts that
  are more lenient than today's checker (an exit followed by silence would no longer be FAILED). Its criteria stay the text approved
  on 1 December and recorded in its baseline: "no unexplained stop and no gap over 255 minutes without a bot decision", with a restart
  "an event recorded in the period". Checker output for it remains what it is today.
- That text does not say who decides that a stop is explained. This policy does not settle it for that window.

## 1. Two separate questions
| Question | Reported by the checker as | Blocks a window that adopts this policy when |
|---|---|---|
| How long was there no proven decision? | `RESULT:` FAILED, INDETERMINATE, PENDING, VERIFIED | anything but VERIFIED |
| Was the run interrupted? | `INTERRUPTIONS:` NONE RECORDED, or n RECORDED (not assessed) | any one is not ACCEPTED |

Exit code: 1 FAILED; 0 only for VERIFIED with no interruption recorded; 3 otherwise; 2 nothing verified.

### Explained is not accepted
| State | Set by | Meaning | Blocks |
|---|---|---|---|
| UNEXPLAINED | default | no owner explanation | yes |
| EXPLAINED | owner writes a cause and evidence in the acceptance report | a claim, not a judgement | yes |
| ACCEPTED | owner records a separate, dated decision on that explanation | the interruption is tolerated | no |
| REJECTED | the same | not tolerated | yes |

- The checker reads no explanation or acceptance input, so neither can change RESULT or the exit code.
- ACCEPTED applies to one interruption. It cannot alter RESULT, and cannot turn INDETERMINATE or FAILED into a pass.
- A window with accepted interruptions passes with checker exit code 3. The exit code alone is not the qualification decision.
- In a one-person project the same owner explains and accepts. The separation records two decisions; it is not independent review.

| # | Records | Owner writes | Owner decides | State | Qualifies on interruptions | Checker exit |
|---|---|---|---|---|---|---|
| I1 | N2 | nothing | nothing | UNEXPLAINED | no | 3 |
| I2 | N2 | "planned reboot" | nothing | EXPLAINED | no | 3 |
| I3 | N2 | "planned reboot" | accepts | ACCEPTED | yes | 3 |
| I4 | N2 | "cause unknown" | accepts | not allowed: no explanation to accept | no | 3 |
| I5 | N2 | nothing | "accepted" | not allowed: nothing explained | no | 3 |
| I6 | S1 | "power cut" | accepts | ACCEPTED, RESULT stays INDETERMINATE | **window still fails to qualify** | 3 |
| I7 | C1 | "power cut" | accepts | ACCEPTED, RESULT stays FAILED | **window still fails to qualify** | 1 |

## 2. Lifecycle consistency (replaces the adjacent-entry conditions)
A **lifecycle** is a readable `start` record plus the log file it names (and that file's `.out.log`). It is:
- **ended** by a later `exit` with the same pid, not dated before the start;
- **superseded** by a later `start` with the same pid, not dated before it (Windows does not give a live process's pid to another);
- otherwise **not proven ended**.

An `engine*.log` file that no start record names is an **unrecorded lifecycle**, dated by the time in its name.

### CONFIRMED RUNNER DOWNTIME (the only class that can give FAILED)
From an `exit` that ends lifecycle L to the next readable `start` in file order, all of:
1. More than 255 minutes of that interval are inside the window.
2. At that `exit`, every other earlier lifecycle is ended or superseded. Overlapping runners are allowed if all have ended.
3. L's log file and the next start's log file are present.
4. No unrecorded log file is dated at or before that next `start`, or is undatable.
5. No bot line between the `exit` (plus 1 second) and that `start`.
6. No unreadable or out-of-order record, in `runs.log` or the logs, whose possible time range overlaps the interval.

It proves only that no recorded runner was running. **Engine-wide downtime is not established.**

SUSPECTED (over 255 minutes without a logged decision, not confirmed) and CONTRADICTORY are INDETERMINATE. Precedence: FAILED,
INDETERMINATE, PENDING, VERIFIED.

### Scoping a damaged or misordered record
| Fault | Time range it could belong to |
|---|---|
| unreadable line | from the highest time before it to the next readable time after it |
| time going backwards | from the earlier value to the previous highest, if the sequence later recovers |
| no later line that dates or recovers it | unbounded after its lower end |

A range that ends at or before the window start is **closed**: it does not block VERIFIED. Any other blocks VERIFIED. A range blocks a
confirmation only if it overlaps that interval. No new tolerance or threshold is introduced. This relies on both files being
append-only, which nothing enforces.

Also blocking VERIFIED: a bot line in the window from an unrecorded file, from a lifecycle after its `exit` or supersession; an
unmatched `exit` in the window; no `runs.log` while there are lines (R1).

### Interruptions counted
Each `exit` dated in the window; an earlier `exit` if nothing else was running and the next `start` is after the window start or
absent; each `start` in the window whose predecessor has no `exit` and logged nothing after it.

## 3. Approved in principle
- **B3:** a demonstrably closed pre-window fault does not block (B3, H1).
- **B4:** contradictory evidence inside the window blocks (B4, B5, P3).

## 4. What this cannot do
- **One lifecycle that never recorded an end blocks every later confirmation** (H5), however old, unless its pid is reused. A power
  cut or blue screen leaves exactly that. The laptop had two blue screens on 17 December. If its `runs.log` holds such a start,
  outages there will be INDETERMINATE, not FAILED. The file was not read for this review.
- The same holds for a log file from a start that left no record (H6).
- Neither can pass wrongly on that account. Bounding them needs a boot id or process creation time, which is not recorded today.
- **PID reuse is not solved.** If an `exit` and the following `start` are both lost and the pid is reused, only the extra log file
  shows it (P4). If that file is gone too, the result is a false FAILED (**P5**).
- The venv launcher's pid may not be the interpreter's. Not verified.
- Nothing stops a second engine: no single-instance lock, and startup work runs before the port is bound. Runner downtime is not
  engine downtime.
- Clock changes are not detected unless they make a file run backwards.
- A running outage is never FAILED until the next `start` is written.

## 5. Exact expected results
Window starts at minute 0; "now" is 10 minutes after End. `S1@0→A`: `start pid 1` at minute 0 naming log A. `X1@1`: `exit pid 1`.
Lines are decisions unless marked; `?` is an unreadable time. "Stop" is confirmed minutes, "Int." interruptions recorded.
"Today" is the current checker on the same files.

### Confirmed, clean and launcher layout
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Stop | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|---|
| C1 | clean stop between two recorded runs | S1@0→A, X1@1, S2@401→B | A(0): 0; B(401): 401,640 | 700 | FAILED | 400 | 1 | 1 | FAILED / 1 |
| C2 | stop spanning the window start | S1@-900→A, X1@-200, S2@300→B | A(-900): -210; B(300): 301,541 | 600 | FAILED | 300 | 1 | 1 | FAILED / 1 |
| C3 | stop spanning the window end | S1@0→A, X1@100, S2@505→B | A(0): 0,99; B(505): - | 500 | FAILED | 400 | 1 | 1 | FAILED / 1 |
| C4 | 256 minutes | S1@0→A, X1@10, S2@266→B | A(0): 0,10; B(266): 266,500 | 500 | FAILED | 256 | 1 | 1 | FAILED / 1 |
| N1 | nothing wrong | S1@-10→A | A(-10): 0,240,480 | 500 | VERIFIED | - | 0 | 0 | VERIFIED / 0 |
| N2 | short restart | S1@0→A, X1@100, S2@105→B | A(0): 0,100; B(105): 105,300,500 | 500 | VERIFIED | - | 1 | 3 | VERIFIED / 0 |
| N3 | exactly 255 minutes | S1@0→A, X1@10, S2@265→B | A(0): 0,10; B(265): 265,500 | 500 | VERIFIED | - | 1 | 3 | VERIFIED / 0 |
| L1 | the launcher's stdout file (.out.log) belongs to its run | S1@0→A, X1@1, S2@401→B | A(0): 0; A.out(0): -; B(401): 401,500; B.out(401): - | 500 | FAILED | 400 | 1 | 1 | FAILED / 1 |

### Unrelated historical corruption
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Stop | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|---|
| H1 | old unreadable line, closed before the window | S1@-900→A, X1@-800, unreadable, S2@-700→B | A(-900): -890; B(-700): 1,241,481 | 500 | VERIFIED | - | 0 | 0 | INDETERMINATE / 3 |
| H2 | old blocks of entries out of order (each pair consistent), later a genuine stop | S9@-400→Z, X9@-390, S8@-500→Y, X8@-480, S1@-100→A, X1@1, S2@401→B | Z(-400): -; Y(-500): -; A(-100): 0; B(401): 401 | 600 | FAILED | 400 | 1 | 1 | FAILED / 1 |
| H3 | old unreadable line, later a genuine stop | S9@-900→Z, X9@-800, unreadable, S1@-100→A, X1@1, S2@401→B | Z(-900): -; A(-100): 0; B(401): 401 | 600 | FAILED | 400 | 1 | 1 | FAILED / 1 |
| H4 | old unmatched exit, later a genuine stop | S1@-900→Z, X7@-800, X1@-790, S2@-100→A, X2@1, S3@401→B | Z(-900): -; A(-100): 0; B(401): 401 | 600 | FAILED | 400 | 1 | 1 | FAILED / 1 |
| H5 | old run with no exit record (power cut): impact cannot be bounded | S1@-900→Z, S2@-600→A, X2@1, S3@401→B | Z(-900): -890; A(-600): 0; B(401): 401 | 600 | INDETERMINATE | - | 1 | 3 | FAILED / 1 |
| H6 | old log file that no start record names: cannot be bounded | S1@-100→A, X1@1, S2@401→B | Z(-900): -890; A(-100): 0; B(401): 401 | 600 | INDETERMINATE | - | 1 | 3 | FAILED / 1 |
| B3 | contradiction closed before the window | S1@-900→A, X1@-500, S2@-10→B | A(-900): -400; B(-10): 1,241,481 | 500 | VERIFIED | - | 0 | 0 | VERIFIED / 0 |
| H7 | old exit dated before its own start: impact cannot be bounded | S9@-400→Z, X9@-410, S1@-100→A, X1@1, S2@401→B | Z(-400): -; A(-100): 0; B(401): 401 | 600 | INDETERMINATE | - | 1 | 3 | FAILED / 1 |

### Ambiguous corruption
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Stop | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|---|
| T1 | unreadable line between the exit and the next start | S1@0→A, X1@1, unreadable, S2@401→B | A(0): 0; B(401): 401,640 | 700 | INDETERMINATE | - | 1 | 3 | FAILED / 1 |
| T2 | unreadable last line, nothing after to date it | S1@-10→A, unreadable | A(-10): 0,240,480 | 500 | INDETERMINATE | - | 0 | 3 | INDETERMINATE / 3 |
| T3 | unreadable line that may be before or inside the window | S1@-900→A, X1@-500, unreadable, S2@100→B | A(-900): -; B(100): 101,340 | 500 | INDETERMINATE | - | 1 | 3 | INDETERMINATE / 3 |
| T4 | out of order across the window start | S9@-500→Z, X9@200, S1@-10→A | Z(-500): -; A(-10): 0,240,480 | 500 | INDETERMINATE | - | 1 | 3 | INDETERMINATE / 3 |
| T5 | out of order around the stop itself | S1@0→A, X1@100, S3@510→C, X3@500, S2@110→B | A(0): 1,99; C(510): 511; B(110): - | 600 | INDETERMINATE | - | 2 | 3 | FAILED / 1 |
| T6 | unreadable bot-line time in the run that stopped, never recovered | S1@0→A, X1@1, S2@401→B | A(0): 0,?; B(401): 401,640 | 700 | INDETERMINATE | - | 1 | 3 | FAILED / 1 |
| T7 | unreadable bot-line time after the stop: stop still proven | S1@0→A, X1@1, S2@401→B | A(0): 0; B(401): 401,640,? | 700 | FAILED | 400 | 1 | 1 | FAILED / 1 |
| T8 | unreadable runs.log line after the stop: stop still proven | S1@0→A, X1@1, S2@401→B, unreadable | A(0): 0; B(401): 401,640 | 700 | FAILED | 400 | 1 | 1 | FAILED / 1 |

### PID reuse
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Stop | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|---|
| P1 | same pid on consecutive clean runs | S5@0→A, X5@100, S5@105→B, X5@300, S5@701→C | A(0): 0,100; B(105): 105,300; C(701): 701,900 | 900 | FAILED | 401 | 2 | 1 | FAILED / 1 |
| P2 | reused pid proves the run with no exit had ended | S5@-900→A, S5@-600→B, X5@2, S5@400→C | A(-900): -890; B(-600): 0,1; C(400): 401 | 600 | FAILED | 398 | 1 | 1 | FAILED / 1 |
| P3 | the superseded run logs afterwards: the proof is wrong | S5@-900→A, S5@-600→B, X5@2, S5@400→C | A(-900): 100; B(-600): 0,1; C(400): 401 | 600 | INDETERMINATE | - | 1 | 3 | INDETERMINATE / 3 |
| P4 | two lines lost, pid reused, the lost run's log file remains | S5@0→A, X5@2, S5@400→C | A(0): 0; B(1): 1; C(400): 401 | 600 | INDETERMINATE | - | 1 | 3 | FAILED / 1 |
| P5 | LIMITATION: the same with that log file gone | S5@0→A, X5@2, S5@400→C | A(0): 0; C(400): 401 | 600 | FAILED | 398 | 1 | 1 | FAILED / 1 |

### Overlapping runner lifecycles
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Stop | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|---|
| O1 | second run exits while the first still runs, then silence | S1@0→A, S2@1→B, X2@2, S3@400→C | A(0): 0; B(1): 1; C(400): 401 | 600 | INDETERMINATE | - | 2 | 3 | FAILED / 1 |
| O2 | overlap ends with both exits, then a genuine stop | S1@0→A, S2@100→B, X2@101, X1@300, S3@701→C | A(0): 0,240,300; B(100): -; C(701): 701,940 | 1000 | FAILED | 401 | 2 | 1 | FAILED / 1 |
| O3 | both runs log, full coverage, one exits | S1@0→A, S2@100→B, X2@200 | A(0): 0,240,480; B(100): 101 | 500 | VERIFIED | - | 1 | 3 | INDETERMINATE / 3 |
| O4 | pre-window second-run exit; the first run covers the window | S1@-100→A, S2@-50→B, X2@-40 | A(-100): 0,240,480; B(-50): - | 500 | VERIFIED | - | 0 | 0 | INDETERMINATE / 3 |

### Insufficient or contradictory
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Stop | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|---|
| B4 | run recorded as exited logs inside the window | S1@-900→A, X1@-500 | A(-900): -400,1,241,481 | 500 | INDETERMINATE | - | 1 | 3 | INDETERMINATE / 3 |
| B5 | lines in the window from a file no start record names | S1@-900→A, X1@-500 | A(-900): -; Z(-450): 1,241,481 | 500 | INDETERMINATE | - | 1 | 3 | INDETERMINATE / 3 |
| S1 | exit then silence | S1@0→A, X1@2 | A(0): 0,1 | 600 | INDETERMINATE | - | 1 | 3 | FAILED / 1 |
| S2 | exit, silence, a line, no start record | S1@0→A, X1@2 | A(0): 1; Z(402): 402,640 | 700 | INDETERMINATE | - | 1 | 3 | FAILED / 1 |
| S3 | start without exit | S1@0→A, S2@499→B | A(0): 0; B(499): 500 | 500 | INDETERMINATE | - | 1 | 3 | INDETERMINATE / 3 |
| S4 | silence with no record of a stop | S1@0→A | A(0): 0,500 | 500 | INDETERMINATE | - | 0 | 3 | INDETERMINATE / 3 |
| S5 | exit with no opening start | X1@1, S2@399→B | A(0): 0; B(399): 400 | 400 | INDETERMINATE | - | 1 | 3 | FAILED / 1 |
| S6 | exit pid does not match | S1@0→A, X7@2, S3@400→C | A(0): 1; C(400): 401 | 600 | INDETERMINATE | - | 2 | 3 | FAILED / 1 |
| S7 | a named log file is missing | S1@0→A, X1@1, S2@401→B | B(401): 401,640 | 700 | INDETERMINATE | - | 1 | 3 | FAILED / 1 |
| X1 | line during the stop, early | S1@0→A, X1@1, S2@805→B | A(0): 0,60(ERROR); B(805): - | 800 | INDETERMINATE | - | 1 | 3 | INDETERMINATE / 3 |
| X2 | line during the stop, after 300 minutes | S1@0→A, X1@1, S2@805→B | A(0): 0,300; B(805): - | 800 | INDETERMINATE | - | 1 | 3 | FAILED / 1 |
| R1 | full coverage but no runs.log at all | no file | A(-10): 0,240,480 | 500 | INDETERMINATE | - | 0 | 3 | VERIFIED / 0 |

## 6. How these were checked, and what was not
- The expectations were written by hand and compared with a throwaway model of section 2: 45 of 45 agree. The model is not repository
  code and is not an implementation.
- A random test of section 2 (500,000 histories with dropped and damaged records, 500,000 with reordering too) found no
  confirmed interval in which a runner was really alive. It found two such holes in earlier drafts, both now closed. Its simulator
  assumes accurate clocks, surviving log files and unique pids among live processes, so it says nothing about P5 or clock changes.
- "Today" is measured, and asserted in `backend/tests/test_verify_gaps_evidence.py`.

## 7. Existing tests
The fixtures in `test_verify_gaps.py` do not have the launcher's layout (one dated log per `start`). Under this policy each needs
rebuilding, including every test that has no `runs.log` and expects VERIFIED or PENDING. Rebuilt in the model, the 12 tests listed
in version 1 give:

| Test | Expected |
|---|---|
| recorded_stopped_over_255; down_whole_window; spanning_window_start | FAILED, exit 1 (unchanged) |
| 255_and_256 | 255: VERIFIED, exit 3 (was 0). 256: FAILED, exit 1 |
| only_the_part; spanning_window_end | VERIFIED, exit 3 (was 0) |
| stop_longer_before_first_line; never_came_back; pre_window_stop_300; both second_exit tests; missing_restart_no_later_line | INDETERMINATE, exit 3 (was FAILED) |

The other tests have not been rebuilt or re-run against these rules.

## 8. Decisions needed
1. The four interruption states, with only ACCEPTED unblocking?
2. Rules 1 to 6 and the fault-range table, accepting that FAILED will be rare (section 4)?
3. No `runs.log` means INDETERMINATE (R1)? Today it can be VERIFIED.
4. P5 accepted as a known false FAILED, or must FAILED wait for a run id or boot id?

Windows event evidence is not part of this policy; see INSTRUMENTATION_PROPOSALS.md.
