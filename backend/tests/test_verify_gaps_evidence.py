"""What the gap checker's evidence proves, set beside what it says today. No acceptance policy is changed or approved here.

CONFIRMED_RUNNER  the runner recorded its exit and its own next start, over 255 minutes apart inside the window, records in order, nothing
               logged between, no other process left open. Version 3: not proof even of runner downtime, because a lost record cannot be detected.
SUSPECTED      silence plus records that are incomplete. An outage over 255 minutes is possible and is not shown.
CONTRADICTORY  records that disagree with each other or with the engine log.

The classes are the first proposal's labels for these records. Version 3 of docs/DOWNTIME_EVIDENCE_CLASSES.md confirms none of them.
Where TODAY is FAILED for a class other than CONFIRMED_RUNNER, that is the
behaviour awaiting the owner's decision, recorded here so that a change to it is visible. Synthetic records only."""
import pytest
from test_verify_gaps import BOT, T0, G, M, check, line, result


def ex(minute, pid=1):
    return (minute, f"exit pid {pid} code 1")


def st(minute, pid=2):
    return (minute, f"start pid {pid} log engine-1.log")


def lines(*minutes):
    return [line(m) for m in minutes]


# name: (class, runs.log, engine log lines, window end, TODAY, why this class)
CASES = {
    "paired_exit_and_start": ("CONFIRMED_RUNNER", [st(0, 1), ex(1, 1), st(401)], lines(0, 401, 640), 700, "FAILED",
                              "both ends of the stop are recorded"),
    "paired_spanning_window_start": ("CONFIRMED_RUNNER", [st(-900, 1), ex(-200, 1), st(300)], lines(-210, 301, 541), 600, "FAILED",
                                     "300 recorded minutes inside"),

    "exit_then_silence": ("SUSPECTED", [ex(2)], lines(-10, 1), 600, "FAILED",
                          "an engine started outside the runner writes neither runs.log nor engine*.log"),
    "exit_then_line_without_start_record": ("SUSPECTED", [ex(2)], lines(1, 402, 640), 700, "FAILED",
                                            "the line shows it ran again; when it started is not recorded"),
    "exit_before_window_then_late_first_line": ("SUSPECTED", [ex(-500)], lines(300, 540), 600, "FAILED",
                                                "the restart may have been at any time, inside or before the window"),
    "start_without_exit": ("SUSPECTED", [st(499)], lines(0, 500), 500, "INDETERMINATE",
                           "an exit is missing, so when it stopped is unknown"),
    "silence_without_any_record": ("SUSPECTED", [], lines(0, 500), 500, "INDETERMINATE", "nothing says why"),

    "exit_of_a_second_process_while_first_never_exited": (
        "CONTRADICTORY", [st(0, 1), st(1, 2), ex(2, 2)], lines(1), 600, "FAILED", "by these records process 1 is still running"),
    "exit_of_a_process_never_started": ("CONTRADICTORY", [st(0, 1), ex(2, 7)], lines(1), 600, "FAILED", "the pids do not pair"),
    "two_exits_without_a_start_between": ("CONTRADICTORY", [ex(10, 1), ex(500, 2), st(900, 3)], lines(0, 5, 901), 1000, "FAILED",
                                          "the second process has no start record"),
    "line_during_stop_early": ("CONTRADICTORY", [ex(1), st(900)], [line(0), line(60, "ERROR", "TimeoutError")], 800,
                               "INDETERMINATE", "it logged while recorded as stopped"),
    "line_during_stop_after_300_minutes": ("CONTRADICTORY", [ex(1), st(900)], lines(0, 300), 800, "FAILED",
                                           "the same contradiction, only later"),
    # true history could be two 10-minute stops: exit 100, start 110, exit 500, start 510
    "out_of_order_making_a_long_stop": ("CONTRADICTORY", [ex(100), st(510, 3), ex(500, 2), st(110)], lines(1, 99, 511), 600, "FAILED",
                                        "pairing follows file order, which is wrong here"),
    "out_of_order_short_stops": ("CONTRADICTORY", [ex(400, 2), st(410, 3), ex(100), st(110)], lines(1, 241, 481), 500,
                                 "INDETERMINATE", "the file is not in time order"),
}


def run_case(tmp_path, capsys, name):
    _, runs, log, end, _, _ = CASES[name]
    return check(tmp_path, capsys, log, end=end, runs=runs)


@pytest.mark.parametrize("name", list(CASES))
def test_what_the_checker_says_today(tmp_path, capsys, name):
    _, out = run_case(tmp_path, capsys, name)
    assert result(out) == CASES[name][4], out


@pytest.mark.parametrize("name", [n for n, c in CASES.items() if c[0] == "CONFIRMED_RUNNER"])
def test_today_fails_a_recorded_stop(tmp_path, capsys, name):
    """Any new policy must keep these."""
    rc, out = run_case(tmp_path, capsys, name)
    assert rc == 1 and result(out) == "FAILED", out


@pytest.mark.parametrize("name", [n for n, c in CASES.items() if c[0] != "CONFIRMED_RUNNER"])
def test_insufficient_evidence_never_passes(tmp_path, capsys, name):
    """Holds today and must hold under any new policy: never VERIFIED, never PENDING, never exit 0."""
    rc, out = run_case(tmp_path, capsys, name)
    assert rc != 0 and result(out) in ("FAILED", "INDETERMINATE"), out


# ------------------------------------------------------------------ version 2 counterexamples, in the launcher's layout
# name: (runs.log, {log file: bot lines}, window end, TODAY). Times are minutes from the window start. ("start", t, pid, file),
# ("exit", t, pid), ("unreadable",). A line is a minute, (minute, "ERROR") or "?" for an unreadable time. Proposed results:
# docs/DOWNTIME_EVIDENCE_CLASSES.md section 4. Only TODAY is asserted.
LAYOUT = {
    "C1": ([('start', 0, 1, 'A'), ('exit', 1, 1), ('start', 401, 2, 'B')],
           {'A': [0], 'B': [401, 640]}, 700, ('FAILED', 1)),  # clean stop between two recorded runs
    "C2": ([('start', -900, 1, 'A'), ('exit', -200, 1), ('start', 300, 2, 'B')],
           {'A': [-210], 'B': [301, 541]}, 600, ('FAILED', 1)),  # stop spanning the window start
    "C3": ([('start', 0, 1, 'A'), ('exit', 100, 1), ('start', 505, 2, 'B')],
           {'A': [0, 99], 'B': []}, 500, ('FAILED', 1)),  # stop spanning the window end
    "C4": ([('start', 0, 1, 'A'), ('exit', 10, 1), ('start', 266, 2, 'B')],
           {'A': [0, 10], 'B': [266, 500]}, 500, ('FAILED', 1)),  # 256 minutes
    "N1": ([('start', -10, 1, 'A')],
           {'A': [0, 240, 480]}, 500, ('VERIFIED', 0)),  # nothing wrong
    "N2": ([('start', 0, 1, 'A'), ('exit', 100, 1), ('start', 105, 2, 'B')],
           {'A': [0, 100], 'B': [105, 300, 500]}, 500, ('VERIFIED', 0)),  # short restart
    "N3": ([('start', 0, 1, 'A'), ('exit', 10, 1), ('start', 265, 2, 'B')],
           {'A': [0, 10], 'B': [265, 500]}, 500, ('VERIFIED', 0)),  # exactly 255 minutes
    "H1": ([('start', -900, 1, 'A'), ('exit', -800, 1), ('unreadable',), ('start', -700, 2, 'B')],
           {'A': [-890], 'B': [1, 241, 481]}, 500, ('INDETERMINATE', 3)),  # old unreadable line, closed before the window
    "H2": ([('start', -400, 9, 'Z'), ('exit', -390, 9), ('start', -500, 8, 'Y'), ('exit', -480, 8), ('start', -100, 1, 'A'), ('exit', 1, 1), ('start', 401, 2, 'B')],
           {'Z': [], 'Y': [], 'A': [0], 'B': [401]}, 600, ('FAILED', 1)),  # old blocks of entries out of order (each pair consistent), later a genuine stop
    "H3": ([('start', -900, 9, 'Z'), ('exit', -800, 9), ('unreadable',), ('start', -100, 1, 'A'), ('exit', 1, 1), ('start', 401, 2, 'B')],
           {'Z': [], 'A': [0], 'B': [401]}, 600, ('FAILED', 1)),  # old unreadable line, later a genuine stop
    "H4": ([('start', -900, 1, 'Z'), ('exit', -800, 7), ('exit', -790, 1), ('start', -100, 2, 'A'), ('exit', 1, 2), ('start', 401, 3, 'B')],
           {'Z': [], 'A': [0], 'B': [401]}, 600, ('FAILED', 1)),  # old unmatched exit, later a genuine stop
    "H5": ([('start', -900, 1, 'Z'), ('start', -600, 2, 'A'), ('exit', 1, 2), ('start', 401, 3, 'B')],
           {'Z': [-890], 'A': [0], 'B': [401]}, 600, ('FAILED', 1)),  # old run with no exit record (power cut): impact cannot be bounded
    "H6": ([('start', -100, 1, 'A'), ('exit', 1, 1), ('start', 401, 2, 'B')],
           {'Z': [-890], 'A': [0], 'B': [401]}, 600, ('FAILED', 1)),  # old log file that no start record names: cannot be bounded
    "B3": ([('start', -900, 1, 'A'), ('exit', -500, 1), ('start', -10, 2, 'B')],
           {'A': [-400], 'B': [1, 241, 481]}, 500, ('VERIFIED', 0)),  # contradiction closed before the window
    "T1": ([('start', 0, 1, 'A'), ('exit', 1, 1), ('unreadable',), ('start', 401, 2, 'B')],
           {'A': [0], 'B': [401, 640]}, 700, ('FAILED', 1)),  # unreadable line between the exit and the next start
    "T2": ([('start', -10, 1, 'A'), ('unreadable',)],
           {'A': [0, 240, 480]}, 500, ('INDETERMINATE', 3)),  # unreadable last line, nothing after to date it
    "T3": ([('start', -900, 1, 'A'), ('exit', -500, 1), ('unreadable',), ('start', 100, 2, 'B')],
           {'A': [], 'B': [101, 340]}, 500, ('INDETERMINATE', 3)),  # unreadable line that may be before or inside the window
    "T4": ([('start', -500, 9, 'Z'), ('exit', 200, 9), ('start', -10, 1, 'A')],
           {'Z': [], 'A': [0, 240, 480]}, 500, ('INDETERMINATE', 3)),  # out of order across the window start
    "T5": ([('start', 0, 1, 'A'), ('exit', 100, 1), ('start', 510, 3, 'C'), ('exit', 500, 3), ('start', 110, 2, 'B')],
           {'A': [1, 99], 'C': [511], 'B': []}, 600, ('FAILED', 1)),  # out of order around the stop itself
    "T6": ([('start', 0, 1, 'A'), ('exit', 1, 1), ('start', 401, 2, 'B')],
           {'A': [0, '?'], 'B': [401, 640]}, 700, ('FAILED', 1)),  # unreadable bot-line time in the run that stopped, never recovered
    "T7": ([('start', 0, 1, 'A'), ('exit', 1, 1), ('start', 401, 2, 'B')],
           {'A': [0], 'B': [401, 640, '?']}, 700, ('FAILED', 1)),  # unreadable bot-line time after a recorded stop
    "T8": ([('start', 0, 1, 'A'), ('exit', 1, 1), ('start', 401, 2, 'B'), ('unreadable',)],
           {'A': [0], 'B': [401, 640]}, 700, ('FAILED', 1)),  # unreadable runs.log line after a recorded stop
    "P1": ([('start', 0, 5, 'A'), ('exit', 100, 5), ('start', 105, 5, 'B'), ('exit', 300, 5), ('start', 701, 5, 'C')],
           {'A': [0, 100], 'B': [105, 300], 'C': [701, 900]}, 900, ('FAILED', 1)),  # same pid on consecutive clean runs
    "P2": ([('start', -900, 5, 'A'), ('start', -600, 5, 'B'), ('exit', 2, 5), ('start', 400, 5, 'C')],
           {'A': [-890], 'B': [0, 1], 'C': [401]}, 600, ('FAILED', 1)),  # reused pid shows the run with no exit had ended
    "P3": ([('start', -900, 5, 'A'), ('start', -600, 5, 'B'), ('exit', 2, 5), ('start', 400, 5, 'C')],
           {'A': [100], 'B': [0, 1], 'C': [401]}, 600, ('INDETERMINATE', 3)),  # the superseded run logs afterwards: the proof is wrong
    "P4": ([('start', 0, 5, 'A'), ('exit', 2, 5), ('start', 400, 5, 'C')],
           {'A': [0], 'B': [1], 'C': [401]}, 600, ('FAILED', 1)),  # two lines lost, pid reused, the lost run's log file remains
    "P5": ([('start', 0, 5, 'A'), ('exit', 2, 5), ('start', 400, 5, 'C')],
           {'A': [0], 'C': [401]}, 600, ('FAILED', 1)),  # the same with that log file gone
    "O1": ([('start', 0, 1, 'A'), ('start', 1, 2, 'B'), ('exit', 2, 2), ('start', 400, 3, 'C')],
           {'A': [0], 'B': [1], 'C': [401]}, 600, ('FAILED', 1)),  # second run exits while the first still runs, then silence
    "O2": ([('start', 0, 1, 'A'), ('start', 100, 2, 'B'), ('exit', 101, 2), ('exit', 300, 1), ('start', 701, 3, 'C')],
           {'A': [0, 240, 300], 'B': [], 'C': [701, 940]}, 1000, ('FAILED', 1)),  # overlap ends with both exits, then a genuine stop
    "O3": ([('start', 0, 1, 'A'), ('start', 100, 2, 'B'), ('exit', 200, 2)],
           {'A': [0, 240, 480], 'B': [101]}, 500, ('INDETERMINATE', 3)),  # both runs log, full coverage, one exits
    "O4": ([('start', -100, 1, 'A'), ('start', -50, 2, 'B'), ('exit', -40, 2)],
           {'A': [0, 240, 480], 'B': []}, 500, ('INDETERMINATE', 3)),  # pre-window second-run exit; the first run covers the window
    "H7": ([('start', -400, 9, 'Z'), ('exit', -410, 9), ('start', -100, 1, 'A'), ('exit', 1, 1), ('start', 401, 2, 'B')],
           {'Z': [], 'A': [0], 'B': [401]}, 600, ('FAILED', 1)),  # old exit dated before its own start: impact cannot be bounded
    "B4": ([('start', -900, 1, 'A'), ('exit', -500, 1)],
           {'A': [-400, 1, 241, 481]}, 500, ('INDETERMINATE', 3)),  # run recorded as exited logs inside the window
    "B5": ([('start', -900, 1, 'A'), ('exit', -500, 1)],
           {'A': [], 'Z': [1, 241, 481]}, 500, ('INDETERMINATE', 3)),  # lines in the window from a file no start record names
    "S1": ([('start', 0, 1, 'A'), ('exit', 2, 1)],
           {'A': [0, 1]}, 600, ('FAILED', 1)),  # exit then silence
    "S2": ([('start', 0, 1, 'A'), ('exit', 2, 1)],
           {'A': [1], 'Z': [402, 640]}, 700, ('FAILED', 1)),  # exit, silence, a line, no start record
    "S3": ([('start', 0, 1, 'A'), ('start', 499, 2, 'B')],
           {'A': [0], 'B': [500]}, 500, ('INDETERMINATE', 3)),  # start without exit
    "S4": ([('start', 0, 1, 'A')],
           {'A': [0, 500]}, 500, ('INDETERMINATE', 3)),  # silence with no record of a stop
    "S5": ([('exit', 1, 1), ('start', 399, 2, 'B')],
           {'A': [0], 'B': [400]}, 400, ('FAILED', 1)),  # exit with no opening start
    "S6": ([('start', 0, 1, 'A'), ('exit', 2, 7), ('start', 400, 3, 'C')],
           {'A': [1], 'C': [401]}, 600, ('FAILED', 1)),  # exit pid does not match
    "S7": ([('start', 0, 1, 'A'), ('exit', 1, 1), ('start', 401, 2, 'B')],
           {'B': [401, 640]}, 700, ('FAILED', 1)),  # a named log file is missing
    "X1": ([('start', 0, 1, 'A'), ('exit', 1, 1), ('start', 805, 2, 'B')],
           {'A': [0, (60, 'ERROR')], 'B': []}, 800, ('INDETERMINATE', 3)),  # line during the stop, early
    "X2": ([('start', 0, 1, 'A'), ('exit', 1, 1), ('start', 805, 2, 'B')],
           {'A': [0, 300], 'B': []}, 800, ('FAILED', 1)),  # line during the stop, after 300 minutes
    "L1": ([('start', 0, 1, 'A'), ('exit', 1, 1), ('start', 401, 2, 'B')],
           {'A': [0], 'A.out': [], 'B': [401, 500], 'B.out': []}, 500, ('FAILED', 1)),  # the launcher's stdout file (.out.log) belongs to its run
    "R1": ([],
           {'A': [0, 240, 480]}, 500, ('VERIFIED', 0)),  # full coverage but no runs.log at all
    "P6": ([('start', 0, 1, 'A'), ('exit', 2, 1), ('exit', 300, 3), ('start', 400, 2, 'C')],
           {'A': [0, 1], 'C': [401]}, 600, ('FAILED', 1)),  # a lost run's exit record survives inside the silence
    "P7": ([('start', 0, 1, 'A'), ('exit', 2, 1), ('start', 400, 2, 'C')],
           {'A': [0, 1], 'C': [401]}, 600, ('FAILED', 1)),  # a run leaves no record and no log: identical to a genuine stop
    "W1": ([('start', -100, 1, 'A'), ('exit', -20, 1), ('start', 1050, 2, 'B')],
           {'A': [-30], 'B': [1100]}, 1000, ('FAILED', 1)),  # stopped across the whole window, no line inside it
}


def layout_line(x):
    if x == "?":
        return line(2).replace("2030-01-01", "2030-13-45")
    return line(x[0], x[1], "TimeoutError") if isinstance(x, tuple) else line(x)


@pytest.mark.parametrize("name", LAYOUT)
def test_what_the_checker_says_today_on_the_launcher_layout(tmp_path, capsys, name):
    runs, files, end, (expected, code) = LAYOUT[name]
    for label, entries in files.items():
        (tmp_path / f"engine-{label}.log").write_text("".join(layout_line(x) + "\n" for x in entries))
    rows = []
    for r in runs:
        if r[0] == "unreadable":
            rows.append("\x00\x00 broken")
        else:
            what = f"start pid {r[2]} log engine-{r[3]}.log" if r[0] == "start" else f"exit pid {r[2]} code 1"
            rows.append(f"{T0 + r[1] * M:%Y-%m-%dT%H:%M:%S} {what}")
    if rows:
        (tmp_path / "runs.log").write_text("\n".join(rows) + "\n")
    rc = G.main(["--logs", str(tmp_path), "--bot", BOT, "--window-start", T0.isoformat(), "--window-end", (T0 + end * M).isoformat(),
                 "--log-utc-offset", "0"], now=T0 + (end + 10) * M)
    assert (result(capsys.readouterr().out), rc) == (expected, code)
