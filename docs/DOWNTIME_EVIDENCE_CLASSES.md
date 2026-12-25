# Downtime evidence: policy for future qualification windows (version 3)

**Owner decisions of 25 December 2026 recorded. NOT IMPLEMENTED: no checker change is authorised.** `verify_gaps.py` and
`verify_decisions.py` are unchanged.

## 0. Applicability
- This policy applies only to a window that **starts after it was approved** and whose baseline document names it, with its commit,
  before the window starts.
- **It does not apply to the window that started on 2026-12-23T11:46:08+00:00, in any part**, whether stricter or more lenient. That
  window keeps the text approved on 1 December and recorded in its baseline: "no unexplained stop and no gap over 255 minutes without a
  bot decision", a restart being "an event recorded in the period", and candle results of "only MATCH, NEAR or explained
  MISSED/NOT_EVALUATED". Checker output for it is what it was before this policy.
- A limit of today's checker, which changes nothing about how that window is judged: it can print FAILED from records that do not prove
  a stop (P6, P7).
- **No tool enforces this policy.** Until a checker change is approved and made, a future window needs these rules applied by hand, and
  `verify_gaps.py` can give VERIFIED or FAILED where this policy says INDETERMINATE.

## Three separate questions
| | Decision coverage | Runner continuity | Engine-wide availability |
|---|---|---|---|
| Asks | were decisions logged, often enough and for every candle? | was the recorded runner interrupted or down? | was any Dewako engine running? |
| Evidence | engine logs | `runs.log` and log files | **none** |
| Outcome | gap rule: VERIFIED, INDETERMINATE or PENDING. Candle rule: complete or not | interruptions recorded; FAILED only for confirmed runner downtime | **not measured** |
| Required to qualify | **both** rules | every recorded interruption ACCEPTED | not a criterion |
| Never shows | that anything ran between decision lines | that no interruption happened | anything: no claim may be made |

Passing one answers nothing about the others.

### Decision coverage: two mandatory rules
1. **Gap rule.** No interval over 255 minutes between qualifying decision lines, by recorded timestamps, window edges included, subject
   to the record checks of section 2.
2. **Candle coverage.** Every 4h candle that closes inside the window has a decision line: `verify_decisions.py` over exactly those
   candles reports coverage COMPLETE, MISSED 0.

Neither replaces the other: V1 passes the gap rule and fails coverage.

- **Coverage is stricter than the 1 December text:** an explained MISSED candle no longer qualifies a future window.
- Coverage counts a candle whose only line is an ERROR or BLOCKED. Such a NOT_EVALUATED candle still needs the owner's explanation, and
  MISMATCH, INDETERMINATE and UNRESOLVED still block, as before.

### Runner continuity
| Term | Meaning | Result |
|---|---|---|
| Recorded interruption | a stop or unrecorded end that `runs.log` shows (section 2) | listed; blocks until ACCEPTED |
| **Confirmed runner downtime** | over 255 minutes, within one boot, with no process launched by the recording runner alive and no bot line logged | **the only meaning of FAILED** |

Confirming it needs complete records (section 3), which do not exist. Instrumentation is deferred, so **FAILED cannot be reached**. It
would be printed as "CONFIRMED RUNNER DOWNTIME; engine-wide downtime not established".

### Engine-wide availability
Not established and never reported. An engine started another way writes no record, and nothing stops a second one. A running process
is also not evidence that the bot was deciding, or that the exit monitor was protecting a position.

## What VERIFIED establishes
**Only this:** in the log files read, no interval between qualifying decision lines of this bot id, window edges included, is over 255
minutes **by the timestamps written**, and the record checks of section 2 found no open fault or contradiction.

It does **not** establish:

| Not established | Probe | Today | This policy |
|---|---|---|---|
| Every 4h candle was evaluated (candle coverage checks this) | V1: lines 242 minutes apart skip a candle | VERIFIED | VERIFIED |
| The engine ran continuously | V2: alive 1 minute in every 255 | VERIFIED | VERIFIED, 3 interruptions |
| | V8: asleep between candles; the log is the same as a healthy engine's | VERIFIED | VERIFIED, no interruption |
| The timestamps are true | V3: 8 hours down, clock set back 4 hours at restart | VERIFIED | VERIFIED, 1 interruption |
| One engine made the decisions | V4: a second runner supplies them while the first only errors | VERIFIED | VERIFIED, no interruption |
| No unrecorded engine started | V5: unrecorded log file in the window with no bot line | VERIFIED | INDETERMINATE |
| No interruption happened | V6: a restart's records and log are both lost | VERIFIED | VERIFIED, no interruption |
| | V7: no `runs.log` | VERIFIED | INDETERMINATE |

- A healthy engine writes a line only when the bar, outcome or detail changes: about one per candle, plus one after each restart. So the
  255-minute rule has 15 minutes of slack and says nothing about the minutes between lines.
- Also not established: which database, strategy version or parameters produced a line; that any trade or protective exit was executed;
  that lines were not edited.
- **V3 also passes the candle check.** The bot drops candles that its own clock says are unfinished, so stamps and candles stay
  consistent with a clock that is behind. Only an outside time source could show it, and none is recorded.
- A report must say "no interruption recorded", never "no interruption" or "ran continuously".

The "This policy" column is the gap rule with its record checks. V1 also fails candle coverage, and V5 is INDETERMINATE under the rule
below. V2 depends on the owner refusing to accept the listed interruptions. V3, V4, V6 and V8 cannot be closed from the records that
exist.

### Unrecorded engine log inside the window
An `engine*.log` that no `start` record names, dated by its name inside the window (both edges included), makes the result
INDETERMINATE, **whether or not it holds a bot line**. A `.out.log` belongs to its named run. A name with no readable time is treated as
inside, since it cannot be shown to be outside.

| # | Files beside one recorded run that covers the window | This policy | Today |
|---|---|---|---|
| U1 | unrecorded file dated inside, no bot line | INDETERMINATE | VERIFIED |
| U2 | the recorded run's own `.out.log` | VERIFIED | VERIFIED |
| U3 | unrecorded file dated before the window, no bot line in it | VERIFIED | VERIFIED |
| U4 | unrecorded file whose name has no readable time | INDETERMINATE | VERIFIED |

Costs and limits: a launcher killed before it writes `start` blocks the window; an unrecorded engine that started before the window and
logs no bot line inside it is not detected (U3).

The probes are synthetic and were run against today's checker and the throwaway model outside the repository. They are not committed
tests. The same holds for U1 to U4. Candle results follow from the line's bar field and the rule in `verify_decisions.py`; that script was not run on them.

## 1. Why today's records cannot confirm a stop
A confirmed stop says that no recorded runner was alive for the whole interval. That needs every record of that time to be present.

| Case | What the records look like | What may really have happened |
|---|---|---|
| P7 | `start`, `exit`, 400 minutes, `start`: **identical to a genuine stop** | a run in between lost both records and its log |
| P5 | the same, with one pid used twice | indistinguishable from an ordinary pid reuse |
| P6 | an extra `exit` inside the "silence" | that run was alive; version 2 wrongly confirmed the stop |

- P7 and a genuine stop are the same bytes, so **no rule on these files can separate them**.
- A unique run id alone would not either: a run that leaves nothing has no id to see. What is missing is a way to **detect a lost
  record**.
- The launcher also writes the `start` record **after** it has started the engine, so a launcher killed in between leaves a running
  engine with no record.
- Version 2 listed P5 as the case giving a false FAILED. As written there, P5 did not show one. P6 and P7 do.

## 2. What is kept for today's records
They still decide VERIFIED or INDETERMINATE and count interruptions.

A **lifecycle** is a readable `start` record plus the log file it names (and that file's `.out.log`). It is **ended** by a later `exit`
with the same pid, **superseded** by a later `start` with the same pid (in both cases not dated before the start), and otherwise **not
proven ended**. Overlapping lifecycles are allowed. An `engine*.log` file that no `start` names is an **unrecorded lifecycle**.

### Scoping a damaged or misordered record
| Fault | Time range it could belong to |
|---|---|
| unreadable line | from the highest time before it to the next readable time after it |
| time going backwards | from the earlier value to the previous highest, if the sequence later recovers |
| no later line that dates or recovers it | unbounded after its lower end |

A range that ends at or before the window start is **closed** and does not block VERIFIED. Any other does. No new tolerance is introduced.

Also blocking VERIFIED: a bot line in the window from an unrecorded file, or from a lifecycle after its `exit` or supersession (B4);
an unmatched `exit` in the window; lines with no `runs.log` (R1, approved); an unrecorded engine log dated inside the window (above). A closed pre-window fault does not block (B3).

### Interruptions counted
Each `exit` dated in the window; an earlier `exit` if nothing else was running and the next `start` is after the window start or
absent; each `start` in the window whose predecessor has no `exit` and logged nothing after it. **NONE RECORDED does not show that none
happened.**

Runner downtime is not engine-wide downtime: nothing stops a second engine, and one started by hand writes no record.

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
| I7 | F1 (section 3) | "power cut" | accepts | ACCEPTED, RESULT stays FAILED | **window still fails to qualify** | 1 |

## 3. What FAILED would need (instrumentation proposal, not implemented)
| Field or behaviour | Needed? | Why |
|---|---|---|
| Sequence number on every record, from a counter saved separately and advanced before the write | **necessary** | detects lost records |
| `starting` record written **before** the process is launched | **necessary** | no running engine without a record |
| Boot id | **necessary** | a reboot closes earlier runs; limits an old gap to its own boot |
| Uptime counter that includes sleep | **necessary** | detects a clock change within a boot |
| One writer at a time (lock) | **necessary** | two launchers must not take the same number |
| Unique run id on `starting` and `exit` | recommended, not strictly necessary | with no record missing, live pids are already unique |
| Process creation time | not necessary | adds nothing once a run id exists |

### The six conditions, and what each assumes
Confirm from an `exit` to the next record, which must be a `starting` record, only if:

| Condition | Assumes | Checkable with today's records? |
|---|---|---|
| 1. More than 255 minutes of the interval are inside the window | the wall clock is right | no |
| 2. Every run of that boot started by then has its `exit` | a `starting` record precedes every run; a reboot ends every process | no |
| 3. That run's log and the next one's are present | log files are not removed | only their presence |
| 4. No unrecorded log file is dated at or before the end | file names carry the true start time | partly |
| 5. No bot line inside the interval | a running engine may also log nothing, so this can only disprove | yes |
| 6. Sequence unbroken from the last record before that boot to the end of the interval, and no damaged record that could fall in it | the counter is never reused or reset; files are only appended to | **no: there is no sequence** |

Two further assumptions cover all six:
- The exit of the process the launcher waits on means the engine ended. With a Windows virtual environment that process may be a
  redirector. **Not verified; test it before enabling FAILED.**
- Nobody edits the records. A sequence number detects accidental loss, not deliberate change.

### Across a reboot
The uptime counter restarts, so only the wall clock measures a stop that spans a reboot, and a clock set forward would look like
downtime. **Approved in principle: FAILED only within one boot.** A stop spanning a reboot, including a power cut, stays INDETERMINATE (F7).

The tolerance for comparing wall clock with uptime would be a new threshold. It is left for the owner and is not set here.

### Expected results for the new format
Window 0 to 600. `T`: `starting`, `X`: `exit`; `T@0#1/b1 a` is time 0, sequence 1, boot 1, run a.

| # | Case | Records | Expected |
|---|---|---|---|
| F1 | stop within one boot | T@0#1/b1 a, X@1#2/b1 a, T@401#3/b1 b | FAILED |
| F2 | P5 with numbers | T@0#1/b1 a, X@2#4/b1 b, T@400#5/b1 c | INDETERMINATE |
| F3 | P6 with numbers | T@0#1/b1 a, X@2#2/b1 a, X@300#4/b1 d, T@400#5/b1 c | INDETERMINATE |
| F4 | P7 with numbers | T@0#1/b1 a, X@2#2/b1 a, T@400#5/b1 c | INDETERMINATE |
| F5 | stop after an earlier power cut | T@-900#1/b1 z, T@-600#2/b2 a, X@1#3/b2 a, T@401#4/b2 b | FAILED |
| F6 | unclosed run in the same boot | T@-900#1/b1 z, T@-600#2/b1 a, X@1#3/b1 a, T@401#4/b1 b | INDETERMINATE |
| F7 | stop across a reboot | T@0#1/b1 a, X@1#2/b1 a, T@401#3/b2 b | INDETERMINATE |

A clock set forward within one boot would be INDETERMINATE by the uptime check; this was not modelled.

## 4. Expected results for today's records
Window starts at minute 0; "now" is 10 minutes after End. `S1@0→A`: `start pid 1` at minute 0 naming log A. `X1@1`: `exit pid 1`.
Lines are decisions unless marked; `?` is an unreadable time. "Int." is interruptions recorded. "Today" is the current checker.
No row has a confirmed stop. Exit codes: 1 FAILED; 0 only VERIFIED with no interruption; 3 otherwise; 2 nothing verified.

### Recorded stops and clean runs
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|
| C1 | clean stop between two recorded runs | S1@0→A, X1@1, S2@401→B | A(0): 0; B(401): 401,640 | 700 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| C2 | stop spanning the window start | S1@-900→A, X1@-200, S2@300→B | A(-900): -210; B(300): 301,541 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| C3 | stop spanning the window end | S1@0→A, X1@100, S2@505→B | A(0): 0,99; B(505): - | 500 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| C4 | 256 minutes | S1@0→A, X1@10, S2@266→B | A(0): 0,10; B(266): 266,500 | 500 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| N1 | nothing wrong | S1@-10→A | A(-10): 0,240,480 | 500 | VERIFIED | 0 | 0 | VERIFIED / 0 |
| N2 | short restart | S1@0→A, X1@100, S2@105→B | A(0): 0,100; B(105): 105,300,500 | 500 | VERIFIED | 1 | 3 | VERIFIED / 0 |
| N3 | exactly 255 minutes | S1@0→A, X1@10, S2@265→B | A(0): 0,10; B(265): 265,500 | 500 | VERIFIED | 1 | 3 | VERIFIED / 0 |
| L1 | the launcher's stdout file (.out.log) belongs to its run | S1@0→A, X1@1, S2@401→B | A(0): 0; A.out(0): -; B(401): 401,500; B.out(401): - | 500 | INDETERMINATE | 1 | 3 | FAILED / 1 |

### Unrelated historical corruption
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|
| H1 | old unreadable line, closed before the window | S1@-900→A, X1@-800, unreadable, S2@-700→B | A(-900): -890; B(-700): 1,241,481 | 500 | VERIFIED | 0 | 0 | INDETERMINATE / 3 |
| H2 | old blocks of entries out of order (each pair consistent), later a recorded stop | S9@-400→Z, X9@-390, S8@-500→Y, X8@-480, S1@-100→A, X1@1, S2@401→B | Z(-400): -; Y(-500): -; A(-100): 0; B(401): 401 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| H3 | old unreadable line, later a recorded stop | S9@-900→Z, X9@-800, unreadable, S1@-100→A, X1@1, S2@401→B | Z(-900): -; A(-100): 0; B(401): 401 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| H4 | old unmatched exit, later a recorded stop | S1@-900→Z, X7@-800, X1@-790, S2@-100→A, X2@1, S3@401→B | Z(-900): -; A(-100): 0; B(401): 401 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| H5 | old run with no exit record (power cut): impact cannot be bounded | S1@-900→Z, S2@-600→A, X2@1, S3@401→B | Z(-900): -890; A(-600): 0; B(401): 401 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| H6 | old log file that no start record names: cannot be bounded | S1@-100→A, X1@1, S2@401→B | Z(-900): -890; A(-100): 0; B(401): 401 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| B3 | contradiction closed before the window | S1@-900→A, X1@-500, S2@-10→B | A(-900): -400; B(-10): 1,241,481 | 500 | VERIFIED | 0 | 0 | VERIFIED / 0 |
| H7 | old exit dated before its own start: impact cannot be bounded | S9@-400→Z, X9@-410, S1@-100→A, X1@1, S2@401→B | Z(-400): -; A(-100): 0; B(401): 401 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |

### Ambiguous corruption
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|
| T1 | unreadable line between the exit and the next start | S1@0→A, X1@1, unreadable, S2@401→B | A(0): 0; B(401): 401,640 | 700 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| T2 | unreadable last line, nothing after to date it | S1@-10→A, unreadable | A(-10): 0,240,480 | 500 | INDETERMINATE | 0 | 3 | INDETERMINATE / 3 |
| T3 | unreadable line that may be before or inside the window | S1@-900→A, X1@-500, unreadable, S2@100→B | A(-900): -; B(100): 101,340 | 500 | INDETERMINATE | 1 | 3 | INDETERMINATE / 3 |
| T4 | out of order across the window start | S9@-500→Z, X9@200, S1@-10→A | Z(-500): -; A(-10): 0,240,480 | 500 | INDETERMINATE | 1 | 3 | INDETERMINATE / 3 |
| T5 | out of order around the stop itself | S1@0→A, X1@100, S3@510→C, X3@500, S2@110→B | A(0): 1,99; C(510): 511; B(110): - | 600 | INDETERMINATE | 2 | 3 | FAILED / 1 |
| T6 | unreadable bot-line time in the run that stopped, never recovered | S1@0→A, X1@1, S2@401→B | A(0): 0,?; B(401): 401,640 | 700 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| T7 | unreadable bot-line time after a recorded stop | S1@0→A, X1@1, S2@401→B | A(0): 0; B(401): 401,640,? | 700 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| T8 | unreadable runs.log line after a recorded stop | S1@0→A, X1@1, S2@401→B, unreadable | A(0): 0; B(401): 401,640 | 700 | INDETERMINATE | 1 | 3 | FAILED / 1 |

### PID reuse and lost records
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|
| P1 | same pid on consecutive clean runs | S5@0→A, X5@100, S5@105→B, X5@300, S5@701→C | A(0): 0,100; B(105): 105,300; C(701): 701,900 | 900 | INDETERMINATE | 2 | 3 | FAILED / 1 |
| P2 | reused pid shows the run with no exit had ended | S5@-900→A, S5@-600→B, X5@2, S5@400→C | A(-900): -890; B(-600): 0,1; C(400): 401 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| P3 | the superseded run logs afterwards: the proof is wrong | S5@-900→A, S5@-600→B, X5@2, S5@400→C | A(-900): 100; B(-600): 0,1; C(400): 401 | 600 | INDETERMINATE | 1 | 3 | INDETERMINATE / 3 |
| P4 | two lines lost, pid reused, the lost run's log file remains | S5@0→A, X5@2, S5@400→C | A(0): 0; B(1): 1; C(400): 401 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| P5 | the same with that log file gone | S5@0→A, X5@2, S5@400→C | A(0): 0; C(400): 401 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| P6 | a lost run's exit record survives inside the silence | S1@0→A, X1@2, X3@300, S2@400→C | A(0): 0,1; C(400): 401 | 600 | INDETERMINATE | 2 | 3 | FAILED / 1 |
| P7 | a run leaves no record and no log: identical to a genuine stop | S1@0→A, X1@2, S2@400→C | A(0): 0,1; C(400): 401 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |

### Overlapping runner lifecycles
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|
| O1 | second run exits while the first still runs, then silence | S1@0→A, S2@1→B, X2@2, S3@400→C | A(0): 0; B(1): 1; C(400): 401 | 600 | INDETERMINATE | 2 | 3 | FAILED / 1 |
| O2 | overlap ends with both exits, then a genuine stop | S1@0→A, S2@100→B, X2@101, X1@300, S3@701→C | A(0): 0,240,300; B(100): -; C(701): 701,940 | 1000 | INDETERMINATE | 2 | 3 | FAILED / 1 |
| O3 | both runs log, full coverage, one exits | S1@0→A, S2@100→B, X2@200 | A(0): 0,240,480; B(100): 101 | 500 | VERIFIED | 1 | 3 | INDETERMINATE / 3 |
| O4 | pre-window second-run exit; the first run covers the window | S1@-100→A, S2@-50→B, X2@-40 | A(-100): 0,240,480; B(-50): - | 500 | VERIFIED | 0 | 0 | INDETERMINATE / 3 |

### Insufficient or contradictory
| # | Case | runs.log, in file order | log files(created): bot lines | End | RESULT | Int. | Exit | Today |
|---|---|---|---|---|---|---|---|---|
| B4 | run recorded as exited logs inside the window | S1@-900→A, X1@-500 | A(-900): -400,1,241,481 | 500 | INDETERMINATE | 1 | 3 | INDETERMINATE / 3 |
| B5 | lines in the window from a file no start record names | S1@-900→A, X1@-500 | A(-900): -; Z(-450): 1,241,481 | 500 | INDETERMINATE | 1 | 3 | INDETERMINATE / 3 |
| S1 | exit then silence | S1@0→A, X1@2 | A(0): 0,1 | 600 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| S2 | exit, silence, a line, no start record | S1@0→A, X1@2 | A(0): 1; Z(402): 402,640 | 700 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| S3 | start without exit | S1@0→A, S2@499→B | A(0): 0; B(499): 500 | 500 | INDETERMINATE | 1 | 3 | INDETERMINATE / 3 |
| S4 | silence with no record of a stop | S1@0→A | A(0): 0,500 | 500 | INDETERMINATE | 0 | 3 | INDETERMINATE / 3 |
| S5 | exit with no opening start | X1@1, S2@399→B | A(0): 0; B(399): 400 | 400 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| S6 | exit pid does not match | S1@0→A, X7@2, S3@400→C | A(0): 1; C(400): 401 | 600 | INDETERMINATE | 2 | 3 | FAILED / 1 |
| S7 | a named log file is missing | S1@0→A, X1@1, S2@401→B | B(401): 401,640 | 700 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| X1 | line during the stop, early | S1@0→A, X1@1, S2@805→B | A(0): 0,60(ERROR); B(805): - | 800 | INDETERMINATE | 1 | 3 | INDETERMINATE / 3 |
| X2 | line during the stop, after 300 minutes | S1@0→A, X1@1, S2@805→B | A(0): 0,300; B(805): - | 800 | INDETERMINATE | 1 | 3 | FAILED / 1 |
| R1 | full coverage but no runs.log at all | no file | A(-10): 0,240,480 | 500 | INDETERMINATE | 0 | 3 | VERIFIED / 0 |
| W1 | stopped across the whole window, no line inside it | S1@-100→A, X1@-20, S2@1050→B | A(-100): -30; B(1050): 1100 | 1000 | INDETERMINATE | 1 | 3 | FAILED / 1 |

**Changed from version 2:** every row it gave as FAILED (C1 to C4, H2 to H4, T7, T8, P1, P2, P5, O2, L1) is now INDETERMINATE, exit 3.
P6, P7 and W1 are new.

## 5. How these were checked, and what was not
- 48 hand-written results for today's records match a throwaway model. "Today" is measured and asserted in
  `backend/tests/test_verify_gaps_evidence.py`. The model is not an implementation.
- A random test of the new-format rules (500,000 histories with deleted records, pid reuse, overlaps and power cuts) confirmed 86,338
  stops, none with a runner alive. Without the sequence rule it gave 12,688 false confirmations.
  Pairing by pid instead of run id gave the same confirmations and none false.
- **That result holds only inside the simulator's assumptions**, which are the ones listed in section 3: a record before every run, a
  counter never reused, correct clocks, a reboot ending every process, and exit meaning ended. It did not alter, reorder or forge
  records, or lose the counter. It is not evidence that the launcher or Windows behaves that way.
- F1 to F7 were checked with the same model.
- With the unrecorded-log rule added to the model, none of the 48 rows of section 4 changes; U1 to U4 give the results shown.

## 6. Existing tests
No current fixture in `test_verify_gaps.py` could give FAILED under this policy. Every test that expects it would expect INDETERMINATE,
exit 3, and each fixture needs the one-log-per-`start` layout. Nothing there is changed now, and the tests were not rebuilt or re-run
against these rules.

## 7. Owner decisions, 25 December 2026
1. Existing records never give a confirmed FAILED.
2. Future FAILED only within one boot (approved in principle; no records support it yet).
3. New instrumentation is deferred.
4. VERIFIED has the limited meaning above and is not proof of continuous uptime.
5. Complete candle coverage is a separate mandatory requirement.
6. An unrecorded engine log inside the window is INDETERMINATE, future windows only.
7. B3, B4, the four interruption states (future windows only) and no `runs.log` as INDETERMINATE.
8. Nothing here applies retroactively to the 23 December window.

Not decided here: the clock comparison tolerance in section 3, needed only if instrumentation is taken up. Windows event evidence is not
part of this policy; see INSTRUMENTATION_PROPOSALS.md.
