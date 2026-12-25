"""scripts/verify_gaps.py: the 255-minute rule over a whole window, from the engine logs. Synthetic logs only."""
import datetime as dt
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import verify_gaps as G  # noqa: E402

from dewako.runtime.bot_runner import TickMonitor, TickResult  # noqa: E402

BOT = "dewako-eth-paper"
T0 = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)
M = dt.timedelta(minutes=1)


def line(minute, outcome="NO_SIGNAL", detail="no setup", bot=BOT):
    at = T0 + minute * M
    bar = (at - dt.timedelta(hours=4)).replace(minute=0, second=0).isoformat()
    return f"{at:%Y-%m-%d %H:%M:%S},000 INFO dewako.bots: bot {bot} bar {bar}: {outcome} ({detail})"


def check(tmp_path, capsys, lines, end=1000, now=None, runs=None, name="engine-1.log"):
    (tmp_path / name).write_text("\n".join(lines) + "\n")
    if runs:
        (tmp_path / "runs.log").write_text("\n".join(f"{T0 + m * M:%Y-%m-%dT%H:%M:%S} {what}" for m, what in runs) + "\n")
    rc = G.main(["--logs", str(tmp_path), "--bot", BOT, "--window-start", T0.isoformat(), "--window-end", (T0 + end * M).isoformat(),
                 "--log-utc-offset", "0"], now=now or T0 + (end + 10) * M)
    return rc, capsys.readouterr().out


def result(out):
    return next(x for x in out.splitlines() if x.startswith("RESULT:")).split()[1]


def test_every_interval_within_255_minutes_is_verified(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(m) for m in (1, 241, 481, 721, 961)])
    assert rc == 0 and result(out) == "VERIFIED"


def test_exactly_255_minutes_passes_and_one_second_more_does_not(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(0), line(255)], end=255)
    assert result(out) == "VERIFIED"
    late = line(255).replace(":00,000", ":01,000")
    rc, out = check(tmp_path, capsys, [line(0), late], end=256)
    assert rc == 3 and result(out) == "INDETERMINATE"


def test_error_and_blocked_lines_do_not_count_and_are_kept_as_evidence(tmp_path, capsys):
    lines = [line(0), line(120, "ERROR", "TimeoutError"), line(240, "BLOCKED", "market data could not be validated"), line(400)]
    rc, out = check(tmp_path, capsys, lines, end=400)
    assert rc == 3 and result(out) == "INDETERMINATE" and "400 min" in out
    assert "OPERATIONAL EVIDENCE: 2" in out and "TimeoutError" in out and "market data could not be validated" in out


def test_a_strategy_error_is_not_a_successful_decision(tmp_path, capsys):
    lines = [line(0), line(240, "NO_SIGNAL", "strategy error: KeyError"), line(400)]
    _, out = check(tmp_path, capsys, lines, end=400)
    assert result(out) == "INDETERMINATE"


def test_another_bot_does_not_cover_a_gap(tmp_path, capsys):
    lines = [line(0), line(200, bot="plumbing-test"), line(400)]
    _, out = check(tmp_path, capsys, lines, end=400)
    assert result(out) == "INDETERMINATE"


def test_the_window_edges_are_intervals_too(tmp_path, capsys):
    _, out = check(tmp_path, capsys, [line(300), line(500)], end=600)
    assert result(out) == "INDETERMINATE"
    _, out = check(tmp_path, capsys, [line(10), line(200)], end=600)
    assert result(out) == "INDETERMINATE"


def test_an_engine_recorded_as_stopped_for_over_255_minutes_fails(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(0), line(400)], end=400,
                    runs=[(1, "exit pid 1 code 1"), (399, "start pid 2 log engine-2.log")])
    assert rc == 1 and result(out) == "FAILED"


def test_a_short_recorded_stop_does_not_turn_an_unknown_gap_into_a_failure(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(0), line(400)], end=400,
                    runs=[(100, "exit pid 1 code 1"), (130, "start pid 2 log engine-2.log")])
    assert rc == 3 and result(out) == "INDETERMINATE"


def test_an_unfinished_window_is_pending_not_verified(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(1), line(241)], end=1000, now=T0 + 300 * M)
    assert rc == 3 and result(out) == "PENDING"


def test_no_decision_lines_verifies_nothing(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, ["2030-01-01 00:00:00,000 INFO other: x"])
    assert rc == 2 and "nothing verified" in out


def test_a_window_that_has_not_advanced_verifies_nothing_even_with_a_line_at_its_start(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(0)], end=1000, now=T0)
    assert rc == 2 and "nothing verified" in out


def test_any_line_from_a_recorded_stop_ends_what_runs_log_can_establish(tmp_path, capsys):
    """An ERROR line proves the engine was running as well as a decision does: no FAILED from a record it contradicts."""
    rc, out = check(tmp_path, capsys, [line(0), line(60, "ERROR", "TimeoutError"), line(500)], end=500,
                    runs=[(30, "exit pid 1 code 1")])
    assert rc == 3 and result(out) == "INDETERMINATE" and "contradict" in out


def test_a_stop_longer_than_255_minutes_before_the_first_line_in_it_still_fails(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(0), line(400, "ERROR", "TimeoutError"), line(500)], end=500,
                    runs=[(30, "exit pid 1 code 1")])
    assert rc == 1 and result(out) == "FAILED" and "370 min" in out


def test_log_times_running_backwards_are_not_trusted(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(0), line(240), line(100), line(400)], end=400)
    assert rc == 3 and result(out) == "INDETERMINATE" and "out of order" in out


def test_it_reads_the_lines_the_running_bot_writes(tmp_path, capsys):
    logger = logging.getLogger("dewako.bots")
    handler = logging.FileHandler(tmp_path / "engine-real.log")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    old = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        TickMonitor().observe(BOT, TickResult("NO_SIGNAL", "no setup", bar=T0.isoformat()))
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old)
    now = dt.datetime.now(dt.timezone.utc)
    rc = G.main(["--logs", str(tmp_path), "--bot", BOT, "--window-start", (now - 5 * M).isoformat(), "--window-end", now.isoformat()], now=now + M)
    assert rc == 0, capsys.readouterr().out


def test_the_qualification_option_uses_the_approved_window(tmp_path, capsys):
    start = dt.datetime(2026, 12, 23, 12, tzinfo=dt.timezone.utc)
    (tmp_path / "engine-1.log").write_text(f"{start:%Y-%m-%d %H:%M:%S},000 INFO dewako.bots: bot {BOT} bar x: NO_SIGNAL (no setup)\n")
    rc = G.main(["--logs", str(tmp_path), "--qualification", "--log-utc-offset", "0"], now=start + 10 * M)
    out = capsys.readouterr().out
    assert rc == 3 and result(out) == "PENDING" and "2026-12-23T11:46:08+00:00 to 2027-01-22T11:46:08+00:00" in out


# ------------------------------------------------------------------ pressure tests
def test_a_window_without_a_single_decision_is_never_verified(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(10, "ERROR", "x"), line(100, "BLOCKED", "y")], end=200)
    assert rc == 3 and result(out) == "INDETERMINATE" and "DECISIONS LOGGED: 0" in out


def test_an_engine_down_for_the_whole_window_fails_although_it_logged_nothing(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(-30), line(1100)], end=1000, now=T0 + 1200 * M,
                    runs=[(-20, "exit pid 1 code 1"), (1050, "start pid 2 log engine-2.log")])
    assert rc == 1 and result(out) == "FAILED"


def test_an_engine_that_never_came_back_fails(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(1), line(200)], end=600, runs=[(201, "exit pid 1 code 1")])
    assert rc == 1 and result(out) == "FAILED"


def test_decisions_outside_the_window_do_not_cover_it(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(-1), line(601)], end=600, now=T0 + 700 * M)
    assert rc == 2 and "nothing verified" in out
    rc, out = check(tmp_path, capsys, [line(-1), line(300), line(601)], end=600, now=T0 + 700 * M)
    assert rc == 3 and result(out) == "INDETERMINATE"


def test_decisions_exactly_on_both_edges_count(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(0), line(240), line(495)], end=495)
    assert rc == 0 and result(out) == "VERIFIED"


def test_only_the_part_of_a_stop_inside_the_window_is_counted(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(100), line(340)], end=495,
                    runs=[(-400, "exit pid 1 code 1"), (90, "start pid 2 log engine-2.log")])
    assert rc == 0 and result(out) == "VERIFIED"


def test_decisions_logged_while_the_engine_is_recorded_as_stopped_are_a_contradiction(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(0), line(200), line(400)], end=400,
                    runs=[(1, "exit pid 1 code 1"), (399, "start pid 2 log engine-2.log")])
    assert rc == 3 and result(out) == "INDETERMINATE" and "contradict" in out


def test_an_unreadable_run_log_line_is_not_a_crash_and_not_a_pass(tmp_path, capsys):
    (tmp_path / "runs.log").write_text("\x00\x00\x00 start pid 2 log x\n")
    rc, out = check(tmp_path, capsys, [line(1), line(200)], end=200)
    assert rc == 3 and result(out) == "INDETERMINATE" and "runs.log" in out


def test_a_window_that_ends_before_it_starts_verifies_nothing(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(1)], end=-5)
    assert rc == 2 and "nothing verified" in out


def test_a_refusal_counts_as_a_completed_decision_and_says_nothing_about_execution(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(1, "RISK_REJECTED", "cooldown after loss"), line(200)], end=200)
    assert result(out) == "VERIFIED" and "RISK_REJECTED 1" in out and "not evidence of execution" in out


# ------------------------------------------------------------------ state carried into the window from before it
def raw(tmp_path, capsys, lines, start=None, end=None, now=None, offset="0"):
    (tmp_path / "engine-1.log").write_text("\n".join(lines) + "\n")
    rc = G.main(["--logs", str(tmp_path), "--bot", BOT, "--window-start", start or T0.isoformat(),
                 "--window-end", end or (T0 + 1000 * M).isoformat(), "--log-utc-offset", offset], now=now or T0 + 1010 * M)
    return rc, capsys.readouterr().out


def test_a_line_before_the_window_ends_a_stop_recorded_before_it(tmp_path, capsys):
    """The counterexample: exit, then a line (engine running), no restart record, all before the window; first line inside at 300."""
    rc, out = check(tmp_path, capsys, [line(-400), line(300), line(540), line(780)], end=800, runs=[(-500, "exit pid 1 code 1")])
    assert rc == 3 and result(out) == "INDETERMINATE", out
    assert "recorded as stopped 2030" not in out and "before the window" in out


def test_the_same_with_no_line_inside_the_window_is_not_a_failure(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(-400)], end=800, runs=[(-500, "exit pid 1 code 1")])
    assert rc == 2 and "nothing verified" in out, out


def test_pre_window_stop_and_pre_window_contradiction_with_full_coverage_is_indeterminate(tmp_path, capsys):
    lines = [line(-400), line(1), line(241), line(481)]
    rc, out = check(tmp_path, capsys, lines, end=500, runs=[(-500, "exit pid 1 code 1")])
    assert rc == 3 and result(out) == "INDETERMINATE" and "contradict" in out, out


def test_pre_window_stop_contradicted_inside_the_window_early_is_indeterminate(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(100), line(340), line(580)], end=600, runs=[(-500, "exit pid 1 code 1")])
    assert rc == 3 and result(out) == "INDETERMINATE" and "contradict" in out, out


def test_current_rule_a_pre_window_stop_with_nothing_until_300_minutes_inside_fails(tmp_path, capsys):
    """Missing restart record and no line of any kind between: the current rule counts to the first line. See the policy question."""
    rc, out = check(tmp_path, capsys, [line(300), line(540)], end=600, runs=[(-500, "exit pid 1 code 1")])
    assert rc == 1 and result(out) == "FAILED" and "300 min" in out, out


def test_a_genuine_stop_spanning_the_window_start_counts_only_the_part_inside(tmp_path, capsys):
    runs = [(-200, "exit pid 1 code 1"), (300, "start pid 2 log engine-1.log")]
    rc, out = check(tmp_path, capsys, [line(-210), line(301), line(541)], end=600, runs=runs)
    assert rc == 1 and result(out) == "FAILED" and "300 min" in out and "500 min" not in out, out


def test_255_minutes_inside_the_window_pass_and_256_fail_whatever_came_before(tmp_path, capsys):
    for back, expected in ((255, "VERIFIED"), (256, "FAILED")):
        runs = [(-1000, "exit pid 1 code 1"), (back, "start pid 2 log engine-1.log")]
        _, out = check(tmp_path, capsys, [line(-1010), line(back), line(495)], end=500, runs=runs)
        if expected == "VERIFIED":
            assert result(out) == "VERIFIED", out
        else:
            assert result(out) == "FAILED", out


def test_a_genuine_stop_spanning_the_window_end_counts_only_the_part_inside(tmp_path, capsys):
    runs = [(400, "exit pid 1 code 1"), (900, "start pid 2 log engine-1.log")]
    rc, out = check(tmp_path, capsys, [line(1), line(241), line(399)], end=500, runs=runs)
    assert rc == 0 and result(out) == "VERIFIED", out


# ------------------------------------------------------------------ runs.log that is out of order or incomplete
def test_out_of_order_runs_log_entries_are_not_trusted(tmp_path, capsys):
    runs = [(-400, "exit pid 2 code 1"), (-390, "start pid 3 log b"), (-600, "exit pid 1 code 1"), (-590, "start pid 2 log a")]
    rc, out = check(tmp_path, capsys, [line(1), line(241), line(481)], end=500, runs=runs)
    assert rc == 3 and result(out) == "INDETERMINATE" and "runs.log times out of order" in out, out


def test_a_second_exit_without_a_restart_between_does_not_hide_the_second_stop(tmp_path, capsys):
    runs = [(10, "exit pid 1 code 1"), (500, "exit pid 2 code 1"), (900, "start pid 3 log c")]
    rc, out = check(tmp_path, capsys, [line(0), line(20), line(250), line(495), line(901)], end=1000, runs=runs)
    assert rc == 1 and result(out) == "FAILED" and "400 min" in out, out


def test_a_second_exit_is_kept_when_the_first_restart_record_is_missing_before_the_window(tmp_path, capsys):
    runs = [(-900, "exit pid 1 code 1"), (100, "exit pid 2 code 1"), (500, "start pid 3 log c")]
    rc, out = check(tmp_path, capsys, [line(-800), line(1), line(99), line(501)], end=600, runs=runs)
    assert rc == 1 and result(out) == "FAILED" and "400 min" in out, out


def test_a_missing_exit_record_is_indeterminate_not_failed(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(0), line(500)], end=500, runs=[(499, "start pid 2 log b")])
    assert rc == 3 and result(out) == "INDETERMINATE", out


def test_a_missing_restart_with_no_later_line_is_still_a_failure(tmp_path, capsys):
    rc, out = check(tmp_path, capsys, [line(-10), line(1)], end=600, runs=[(2, "exit pid 1 code 1")])
    assert rc == 1 and result(out) == "FAILED", out


# ------------------------------------------------------------------ bounds and input that cannot be read
def test_a_window_bound_that_cannot_be_read_is_not_a_failure_verdict(tmp_path, capsys):
    for bad in ({"start": "nonsense"}, {"end": "2030-13-01T00:00:00+00:00"}):
        rc, out = raw(tmp_path, capsys, [line(1)], **bad)
        assert rc == 2 and "nothing verified" in out and "window" in out, out


def test_a_window_that_ends_at_or_before_its_start_is_refused(tmp_path, capsys):
    for end in (T0, T0 - 60 * M):
        rc, out = raw(tmp_path, capsys, [line(1)], end=end.isoformat())
        assert rc == 2 and "does not end after it starts" in out, out


def test_a_window_in_the_future_has_not_started(tmp_path, capsys):
    rc, out = raw(tmp_path, capsys, [line(-5)], now=T0 - M)
    assert rc == 2 and "has not started" in out, out


def test_an_impossible_utc_offset_is_refused(tmp_path, capsys):
    for offset in ("99", "nan"):
        rc, out = raw(tmp_path, capsys, [line(1)], offset=offset)
        assert rc == 2 and "nothing verified" in out and "offset" in out, out


def test_an_engine_log_time_that_cannot_be_read_is_indeterminate(tmp_path, capsys):
    broken = line(2).replace("2030-01-01", "2030-13-45")
    rc, out = check(tmp_path, capsys, [line(1), broken, line(241)], end=300)
    assert rc == 3 and result(out) == "INDETERMINATE" and "cannot be read" in out, out


def test_a_pre_window_line_also_ends_a_paired_stop_that_reaches_into_the_window(tmp_path, capsys):
    """The same rule as for a line inside the window: a contradicted record gives no FAILED, and the silent interval stays blocking."""
    runs = [(-500, "exit pid 1 code 1"), (300, "start pid 2 log engine-1.log")]
    rc, out = check(tmp_path, capsys, [line(-400), line(301), line(541)], end=600, runs=runs)
    assert rc == 3 and result(out) == "INDETERMINATE" and "before the window" in out, out
