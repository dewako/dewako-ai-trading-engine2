"""The combined gate for FUTURE qualification windows (scripts/verify_qualification.py): gap rule AND candle coverage AND a baseline
that named the approved policy before the window started. Synthetic records and a throwaway git repository only."""
import datetime as dt
import json
import os
import subprocess
from pathlib import Path

import pytest
from test_verify_decisions import Database, rows_flat_then_breakout
from test_verify_decisions import V as DECISIONS
from test_verify_gaps import BOT, G

import verify_qualification as Q

ROOT = Path(__file__).resolve().parents[2]
UTC = dt.timezone.utc
FIRST = dt.datetime(2027, 1, 1, tzinfo=UTC)
ORIGIN = dt.datetime(2026, 1, 1, tzinfo=UTC)
H4 = dt.timedelta(hours=4)
START, END = "2027-01-01T00:00:00+00:00", "2027-01-02T00:00:00+00:00"           # six candles close inside
COMMIT = "54eb2db46a457199fb81757bb15ecfaff15158f7"
POLICY_LINE = f"Downtime-Policy: downtime-v3 @ {COMMIT}"
WINDOW_LINE = f"Qualification-Window: {START} to {END}"
BEFORE, AFTER = "2026-12-30T12:00:00+00:00", "2027-01-01T06:00:00+00:00"
LOG = "engine-20270101-000000.log"
# (minutes after the start, bar index, outcome, detail): one line at each candle close
CLEAN = [(240 * (i + 1), i, "NO_SIGNAL", "no setup") for i in range(6)]
# gaps of 240, 240, 255, 225, 240, 240 minutes pass the gap rule, but the candle opening 08:00 has no line
MISSED = [CLEAN[0], CLEAN[1], (735, 1, "NO_SIGNAL", "no setup"), *CLEAN[3:]]


def git(repo, *args, date=None):
    env = dict(os.environ, GIT_AUTHOR_DATE=date or BEFORE, GIT_COMMITTER_DATE=date or BEFORE)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", "-C", str(repo),
                    *args], check=True, capture_output=True, env=env)


def baseline(tmp_path, lines=(POLICY_LINE, WINDOW_LINE), date=BEFORE, commit=True):
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True, exist_ok=True)
    path = repo / "docs" / "BASELINE.md"
    path.write_text("# Baseline\n\n" + "".join(f"{x}\n" for x in lines))
    if not (repo / ".git").exists():
        git(repo, "init", "-q")
    if commit:
        git(repo, "add", "-A", date=date)
        git(repo, "commit", "-q", "-m", "baseline", date=date)
    return path


def records(tmp_path, lines=CLEAN, runs_log=True, extra_runs=(), database=True, breakout=None, logs_split=None):
    logs = tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    def text(part):
        return "".join(f"{FIRST + dt.timedelta(minutes=m):%Y-%m-%d %H:%M:%S},000 INFO dewako.bots: bot {BOT} bar "
                       f"{(FIRST + i * H4).isoformat()}: {kind} ({detail})\n" for m, i, kind, detail in part)
    (logs / LOG).write_text(text(lines))
    if logs_split:                                              # (second log's name, index of its first line)
        (logs / LOG).write_text(text(lines[:logs_split[1]]))
        (logs / logs_split[0]).write_text(text(lines[logs_split[1]:]))
    if runs_log:
        (logs / "runs.log").write_text("\n".join([f"2027-01-01T00:00:00 start pid 1 log {LOG}", *extra_runs]) + "\n")
    first = int((FIRST - ORIGIN) / H4)
    rows = rows_flat_then_breakout(n=first + 20, breakout_at=None if breakout is None else first + breakout)
    (tmp_path / "k.json").write_text(json.dumps(rows))
    if database:
        Database(str(tmp_path / "books.db"))
        Database.close_all_idle()


def gate(tmp_path, capsys, path, now=dt.datetime(2027, 1, 3, tzinfo=UTC), extra=()):
    rc = Q.main(["--baseline", str(path), "--logs", str(tmp_path / "logs"), "--db", str(tmp_path / "books.db"), "--bot", BOT,
                 "--candles-json", str(tmp_path / "k.json"), "--log-utc-offset", "0", *extra], now=now)
    return rc, capsys.readouterr().out


def why(out):
    """The gate's own line, with its reasons: what either tool printed above it does not count."""
    return next(x for x in out.splitlines() if x.startswith("GATE:"))


def verdict(out):
    found = [x for x in out.splitlines() if x.startswith("GATE:")]
    assert len(found) <= 1, out
    return found[0][len("GATE: "):].split(" (")[0] if found else None


def test_both_rules_and_a_valid_reference_meet_the_gate_and_that_is_still_not_qualification(tmp_path, capsys):
    records(tmp_path)
    rc, out = gate(tmp_path, capsys, baseline(tmp_path))
    assert (rc, verdict(out)) == (0, "MET"), out
    assert "THIS IS NOT QUALIFICATION" in out and "gap rule: VERIFIED" in out and "candle coverage: MET" in out


def test_a_gap_only_VERIFIED_does_not_meet_the_gate(tmp_path, capsys):
    records(tmp_path, MISSED)
    rc, out = gate(tmp_path, capsys, baseline(tmp_path))
    assert (rc, verdict(out)) == (3, "NOT MET"), out
    assert "gap rule: VERIFIED" in out and "candle coverage: NOT MET" in out
    assert "candle coverage is not met" in why(out)


def test_complete_candles_without_a_verified_gap_rule_do_not_meet_the_gate(tmp_path, capsys):
    records(tmp_path, runs_log=False)
    rc, out = gate(tmp_path, capsys, baseline(tmp_path))
    assert (rc, verdict(out)) == (3, "NOT MET") and "gap rule: INDETERMINATE" in out and "candle coverage: MET" in out, out


def test_a_recorded_interruption_alone_does_not_meet_the_gate_and_nothing_here_can_accept_it(tmp_path, capsys):
    second = "engine-20270101-130500.log"
    records(tmp_path, extra_runs=["2027-01-01T13:00:00 exit pid 1 code 1", f"2027-01-01T13:05:00 start pid 2 log {second}"],
            logs_split=(second, 3))
    rc, out = gate(tmp_path, capsys, baseline(tmp_path))
    assert "gap rule: VERIFIED, 1 interruption" in out and "candle coverage: MET, candle findings: 0" in out, out
    assert (rc, verdict(out)) == (3, "NOT MET") and "1 interruption(s) recorded" in why(out)


def test_a_candle_that_was_not_evaluated_alone_does_not_meet_the_gate(tmp_path, capsys):
    records(tmp_path, [*CLEAN[:2], (720, 2, "ERROR", "TimeoutError"), (735, 1, "NO_SIGNAL", "no setup"), *CLEAN[3:]])
    rc, out = gate(tmp_path, capsys, baseline(tmp_path))
    assert "gap rule: VERIFIED, 0 interruption" in out and "candle coverage: MET, candle findings: 1" in out, out
    assert (rc, verdict(out)) == (3, "NOT MET") and "have findings" in why(out)


def test_a_candle_mismatch_is_exit_1(tmp_path, capsys):
    records(tmp_path, breakout=2)                   # the backtest enters on the third candle; the bot logged no signal
    rc, out = gate(tmp_path, capsys, baseline(tmp_path))
    assert (rc, verdict(out)) == (1, "NOT MET") and "MISMATCH" in why(out), out


def test_a_window_that_has_not_ended_is_pending(tmp_path, capsys):
    records(tmp_path, CLEAN[:3])
    rc, out = gate(tmp_path, capsys, baseline(tmp_path), now=FIRST + dt.timedelta(hours=13))
    assert (rc, verdict(out)) == (3, "PENDING"), out


def test_without_the_database_nothing_is_verified(tmp_path, capsys):
    records(tmp_path, database=False)
    rc, out = gate(tmp_path, capsys, baseline(tmp_path))
    assert (rc, verdict(out)) == (2, "NOTHING VERIFIED"), out


@pytest.mark.parametrize("lines,reason", [
    ([WINDOW_LINE], "exactly one Downtime-Policy"),
    ([POLICY_LINE], "exactly one Qualification-Window"),
    ([POLICY_LINE, POLICY_LINE, WINDOW_LINE], "exactly one Downtime-Policy"),
    ([POLICY_LINE, WINDOW_LINE, WINDOW_LINE], "exactly one Qualification-Window"),
    ([f"Downtime-Policy: downtime-v2 @ {COMMIT}", WINDOW_LINE], "the approved policy is"),
    ([f"Downtime-Policy: downtime-v3 @ {COMMIT[:7]}", WINDOW_LINE], "the approved policy is"),
    ([f"Downtime-Policy: downtime-v3 @ {'0' * 40}", WINDOW_LINE], "the approved policy is"),
    ([POLICY_LINE, "Qualification-Window: 2027-01-01T00:00:00 to 2027-01-02T00:00:00"], "UTC offset"),
    ([POLICY_LINE, f"Qualification-Window: {END} to {START}"], "does not end after it starts"),
    ([POLICY_LINE, "Qualification-Window: 2026-12-23T11:46:08+00:00 to 2027-01-22T11:46:08+00:00"], "never applied retroactively"),
])
def test_a_baseline_that_does_not_name_the_approved_policy_is_refused(tmp_path, capsys, lines, reason):
    records(tmp_path)
    rc, out = gate(tmp_path, capsys, baseline(tmp_path, lines))
    assert (rc, verdict(out)) == (2, "NOTHING VERIFIED") and reason in why(out), out


def test_a_baseline_committed_after_the_start_is_refused(tmp_path, capsys):
    records(tmp_path)
    rc, out = gate(tmp_path, capsys, baseline(tmp_path, date=AFTER))
    assert rc == 2 and "committed before the window started" in out, out


def test_a_baseline_that_was_never_committed_is_refused(tmp_path, capsys):
    records(tmp_path)
    rc, out = gate(tmp_path, capsys, baseline(tmp_path, commit=False))
    assert rc == 2 and "committed before the window started" in out, out


@pytest.mark.parametrize("commit_the_change", [True, False])
def test_a_reference_changed_after_the_start_is_refused(tmp_path, capsys, commit_the_change):
    records(tmp_path)
    baseline(tmp_path)
    moved = f"Qualification-Window: {START} to 2027-01-01T20:00:00+00:00"
    rc, out = gate(tmp_path, capsys, baseline(tmp_path, [POLICY_LINE, moved], date=AFTER, commit=commit_the_change))
    assert rc == 2 and "differ" in out, out


def test_the_policy_added_only_after_the_start_is_refused(tmp_path, capsys):
    records(tmp_path)
    baseline(tmp_path, [WINDOW_LINE])
    rc, out = gate(tmp_path, capsys, baseline(tmp_path, date=AFTER))
    assert rc == 2 and "differ" in out, out


def test_a_baseline_outside_a_git_repository_or_missing_is_refused(tmp_path, capsys):
    records(tmp_path)
    loose = tmp_path / "loose.md"
    loose.write_text(f"{POLICY_LINE}\n{WINDOW_LINE}\n")
    for path in (loose, tmp_path / "absent.md"):
        rc, out = gate(tmp_path, capsys, path)
        assert (rc, verdict(out)) == (2, "NOTHING VERIFIED"), out


def test_the_23_december_baseline_cannot_be_judged_by_the_gate(tmp_path, capsys):
    records(tmp_path)
    rc, out = gate(tmp_path, capsys, ROOT / "docs" / "PAPER_QUALIFICATION_BASELINE_2026-12-23.md")
    assert (rc, verdict(out)) == (2, "NOTHING VERIFIED"), out


@pytest.mark.parametrize("option", [["--explanations", "x.json"], ["--accept", "x"], ["--window-start", START]])
def test_the_gate_takes_no_explanation_acceptance_or_window(tmp_path, capsys, option):
    with pytest.raises(SystemExit):
        gate(tmp_path, capsys, tmp_path / "b.md", extra=option)


# ------------------------------------------------------------------ neither single tool may read as qualification
def gaps(tmp_path, capsys, policy):
    rc = G.main(["--logs", str(tmp_path / "logs"), "--bot", BOT, "--window-start", START, "--window-end", END, "--log-utc-offset", "0",
                 *policy], now=dt.datetime(2027, 1, 3, tzinfo=UTC))
    return rc, capsys.readouterr().out


def test_the_gap_tool_says_its_VERIFIED_is_not_a_qualification_result(tmp_path, capsys):
    records(tmp_path, MISSED)
    rc, out = gaps(tmp_path, capsys, ["--policy", "downtime-v3"])
    assert rc == 0 and "RESULT: VERIFIED" in out                        # the approved exit code of the gap rule is unchanged
    assert "NOT A QUALIFICATION RESULT" in out and "verify_qualification.py" in out


def test_the_old_rule_on_a_window_after_approval_warns_that_it_is_not_the_policy(tmp_path, capsys):
    records(tmp_path, MISSED)
    _, out = gaps(tmp_path, capsys, [])
    assert "NOT A QUALIFICATION RESULT" in out and "verify_qualification.py" in out


def test_the_decision_tool_under_the_policy_says_the_same(tmp_path, capsys):
    records(tmp_path)
    DECISIONS.main(["--logs", str(tmp_path / "logs"), "--db", str(tmp_path / "books.db"), "--candles-json", str(tmp_path / "k.json"),
                    "--log-utc-offset", "0", "--policy", "downtime-v3", "--window-start", START, "--window-end", END],
                   now=dt.datetime(2027, 1, 3, tzinfo=UTC))
    out = capsys.readouterr().out
    assert "NOT A QUALIFICATION RESULT" in out and "verify_qualification.py" in out


def test_the_23_december_output_has_nothing_new(tmp_path, capsys):
    records(tmp_path)
    G.main(["--logs", str(tmp_path / "logs"), "--bot", BOT, "--qualification", "--log-utc-offset", "0"],
           now=dt.datetime(2027, 1, 23, tzinfo=UTC))
    out = capsys.readouterr().out
    assert "verify_qualification" not in out and "NOT A QUALIFICATION" not in out


def test_the_gate_states_what_it_read_and_that_candles_came_from_a_file(tmp_path, capsys):
    """A MET built on a supplied candle file must not look like one built on fetched candles."""
    records(tmp_path)
    _, out = gate(tmp_path, capsys, baseline(tmp_path))
    read = next(x for x in out.splitlines() if x.startswith("INPUTS:"))
    assert BOT in read and str(tmp_path / "logs") in read and str(tmp_path / "books.db") in read
    assert str(tmp_path / "k.json") in read and "not fetched" in read
    assert "candles from a file" in next(x for x in out.splitlines() if x.startswith("GATE:"))
