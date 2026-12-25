"""What the gap checker's evidence proves, set beside what it says today. No acceptance policy is changed or approved here.

CONFIRMED_RUNNER  the runner recorded its exit and its own next start, over 255 minutes apart inside the window, records in order, nothing
               logged between, no other process left open. It proves that the RECORDED runner was down, not that no engine ran anywhere.
SUSPECTED      silence plus records that are incomplete. An outage over 255 minutes is possible and is not shown.
CONTRADICTORY  records that disagree with each other or with the engine log.

The classes are a proposal (docs/DOWNTIME_EVIDENCE_CLASSES.md). Where TODAY is FAILED for a class other than CONFIRMED_RUNNER, that is the
behaviour awaiting the owner's decision, recorded here so that a change to it is visible. Synthetic records only."""
import pytest

from test_verify_gaps import check, line, result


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
def test_proven_failure_is_reported_as_failure(tmp_path, capsys, name):
    """Any new policy must keep these."""
    rc, out = run_case(tmp_path, capsys, name)
    assert rc == 1 and result(out) == "FAILED", out


@pytest.mark.parametrize("name", [n for n, c in CASES.items() if c[0] != "CONFIRMED_RUNNER"])
def test_insufficient_evidence_never_passes(tmp_path, capsys, name):
    """Holds today and must hold under any new policy: never VERIFIED, never PENDING, never exit 0."""
    rc, out = run_case(tmp_path, capsys, name)
    assert rc != 0 and result(out) in ("FAILED", "INDETERMINATE"), out
