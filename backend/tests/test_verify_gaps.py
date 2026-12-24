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
