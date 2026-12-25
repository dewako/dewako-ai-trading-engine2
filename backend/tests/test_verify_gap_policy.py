"""The approved policy for FUTURE qualification windows (docs/DOWNTIME_EVIDENCE_CLASSES.md), asked for with --policy downtime-v3.

The 48 expected results of section 4 are read from the document itself, so the code is held to the approved text. Synthetic records only.

Not testable here: F1 to F7 describe a record format that does not exist (instrumentation is deferred), and I7 needs a FAILED that only
such records could give. Under today's records the policy never gives FAILED, and every case below asserts that."""
import datetime as dt
import json
import re
from pathlib import Path

import pytest
from test_verify_decisions import Database, rows_flat_then_breakout
from test_verify_decisions import V as DECISIONS
from test_verify_gaps import BOT, G, line
from test_verify_gaps_evidence import CASES as FIRST_CASES

DOC = Path(__file__).resolve().parents[2] / "docs" / "DOWNTIME_EVIDENCE_CLASSES.md"
T0 = dt.datetime(2030, 1, 1, tzinfo=dt.timezone.utc)      # test_verify_gaps.line() counts from the same instant
M = dt.timedelta(minutes=1)
POLICY = ["--policy", "downtime-v3"]


def log_name(created, taken):
    """The launcher's name for a run's log, engine-yyyyMMdd-HHmmss.log. A second run in the same second is named a second later."""
    at = T0 + created * M
    while f"engine-{at:%Y%m%d-%H%M%S}.log" in taken:
        at += dt.timedelta(seconds=1)
    return f"engine-{at:%Y%m%d-%H%M%S}.log"


def bot_line(token):
    if token == "?":
        return line(2).replace("2030-01-01", "2030-13-45")
    if token.endswith("(ERROR)"):
        return line(int(token[:-7]), "ERROR", "TimeoutError")
    return line(int(token))


def build(tmp_path, runs, files):
    """runs: the document's cell, e.g. 'S1@0→A, X1@2'. files: {label: (created minute or None, [line tokens])}."""
    names = {}
    for label, (created, _) in files.items():
        if not label.endswith(".out"):
            names[label] = log_name(created, names.values()) if created is not None else f"engine-{label}.log"
    for label, (created, tokens) in files.items():
        name = names[label[:-4]].replace(".log", ".out.log") if label.endswith(".out") else names[label]
        (tmp_path / name).write_text("".join(bot_line(t) + "\n" for t in tokens))
    rows = []
    for item in [r.strip() for r in runs.split(",")] if runs != "no file" else []:
        if item == "unreadable":
            rows.append("\x00\x00 broken")
            continue
        start = re.fullmatch(r"S(\d+)@(-?\d+)→(\S+)", item)
        if start:
            pid, at, label = start.groups()
            what = f"start pid {pid} log {names.get(label, f'engine-{label}.log')}"
        else:
            pid, at = re.fullmatch(r"X(\d+)@(-?\d+)", item).groups()
            what = f"exit pid {pid} code 1"
        rows.append(f"{T0 + int(at) * M:%Y-%m-%dT%H:%M:%S} {what}")
    if rows:
        (tmp_path / "runs.log").write_text("\n".join(rows) + "\n")


def run(tmp_path, capsys, end, now=None, extra=()):
    rc = G.main(["--logs", str(tmp_path), "--bot", BOT, *POLICY, "--window-start", T0.isoformat(),
                 "--window-end", (T0 + end * M).isoformat(), "--log-utc-offset", "0", *extra], now=now or T0 + (end + 10) * M)
    return rc, capsys.readouterr().out


def result(out):
    found = [x for x in out.splitlines() if x.startswith("RESULT:")]
    return found[0].split()[1] if found else "NOTHING"


def interruptions(out):
    found = next(x for x in out.splitlines() if x.startswith("INTERRUPTIONS:")).split()
    return 0 if found[1] == "NONE" else int(found[1])


# ------------------------------------------------------------------ section 4 of the document
def document_rows():
    text = DOC.read_text(encoding="utf-8")
    section = text[text.index("## 4. Expected results for today's records"):text.index("## 5. How these were checked")]
    rows = {}
    for row in section.splitlines():
        cells = [c.strip() for c in row.split("|")[1:-1]]
        if len(cells) == 9 and re.fullmatch(r"[A-Z]\d", cells[0]):
            ident, _, runs, files, end, expected, count, code, _ = cells
            assert ident not in rows
            parsed = {}
            for part in files.split("; "):
                label, created, tokens = re.fullmatch(r"(\S+)\((-?\d+)\): (.*)", part).groups()
                parsed[label] = (int(created), [] if tokens == "-" else tokens.split(","))
            rows[ident] = (runs, parsed, int(end), expected, int(count), int(code))
    return rows


ROWS = document_rows()


def test_every_row_of_the_document_is_tested():
    assert sorted(ROWS) == sorted(
        "C1 C2 C3 C4 N1 N2 N3 L1 H1 H2 H3 H4 H5 H6 H7 B3 B4 B5 T1 T2 T3 T4 T5 T6 T7 T8 P1 P2 P3 P4 P5 P6 P7 O1 O2 O3 O4 "
        "R1 S1 S2 S3 S4 S5 S6 S7 W1 X1 X2".split())


@pytest.mark.parametrize("ident", ROWS)
def test_the_document_row(tmp_path, capsys, ident):
    runs, files, end, expected, count, code = ROWS[ident]
    build(tmp_path, runs, files)
    rc, out = run(tmp_path, capsys, end)
    assert (result(out), interruptions(out), rc) == (expected, count, code), out
    assert "CONFIRMED RUNNER DOWNTIME" not in out and "RESULT: FAILED" not in out


# ------------------------------------------------------------------ false VERIFIED paths, as the document states them
ONE = "S1@0→A"
PROBES = {
    # name: (runs, files, end, result, interruptions)
    "V1_skipped_candle_passes_the_gap_rule": (ONE, {"A": (0, ["1", "239", "481", "720"])}, 720, "VERIFIED", 0),
    "V2_alive_a_minute_every_255": ("S1@0→A, X1@1, S2@255→B, X2@256, S3@510→C, X3@511, S4@765→D, X4@766",
                                    {"A": (0, ["0"]), "B": (255, ["255"]), "C": (510, ["510"]), "D": (765, ["765"])}, 765,
                                    "VERIFIED", 3),
    "V3_clock_set_back_hides_an_outage": ("S1@0→A, X1@1, S2@241→B", {"A": (0, ["0"]), "B": (241, ["241", "480"])}, 480,
                                          "VERIFIED", 1),
    "V4_second_runner_covers_a_failing_one": ("S1@0→A, S2@10→B", {"A": (0, ["0", "60(ERROR)"]), "B": (10, ["10", "240", "480"])},
                                              480, "VERIFIED", 0),
    "V5_unrecorded_start_without_a_line": (ONE, {"A": (0, ["0", "240", "480"]), "Z": (100, [])}, 480, "INDETERMINATE", 0),
    "V6_lost_records_and_logs_leave_no_trace": (ONE, {"A": (0, ["0", "240", "480"])}, 480, "VERIFIED", 0),
    "V7_no_runs_log": ("no file", {"A": (0, ["0", "240", "480"])}, 480, "INDETERMINATE", 0),
    "V8_healthy_and_asleep_look_the_same": (ONE, {"A": (0, ["0", "255", "510", "765"])}, 765, "VERIFIED", 0),
    "U2_the_runs_own_stdout_file": (ONE, {"A": (0, ["0", "240", "480"]), "A.out": (0, [])}, 480, "VERIFIED", 0),
    "U3_unrecorded_file_before_the_window": (ONE, {"A": (0, ["0", "240", "480"]), "Z": (-500, [])}, 480, "VERIFIED", 0),
    "U4_unrecorded_file_with_no_readable_date": (ONE, {"A": (0, ["0", "240", "480"]), "notime": (None, [])}, 480,
                                                 "INDETERMINATE", 0),
    "unrecorded_file_dated_on_the_window_start": ("S1@-10→A", {"A": (-10, ["0", "240", "480"]), "Z": (0, [])}, 480, "INDETERMINATE", 0),
    "unrecorded_file_dated_on_the_window_end": (ONE, {"A": (0, ["0", "240", "480"]), "Z": (480, [])}, 480, "INDETERMINATE", 0),
    "unrecorded_file_dated_after_the_window": (ONE, {"A": (0, ["0", "240", "480"]), "Z": (481, [])}, 480, "VERIFIED", 0),
}


@pytest.mark.parametrize("name", PROBES)
def test_probe(tmp_path, capsys, name):
    runs, files, end, expected, count = PROBES[name]
    build(tmp_path, runs, files)
    rc, out = run(tmp_path, capsys, end)
    assert (result(out), interruptions(out)) == (expected, count), out
    assert rc == (0 if expected == "VERIFIED" and not count else 3)


def test_verified_states_what_it_does_not_show(tmp_path, capsys):
    build(tmp_path, ONE, {"A": (0, ["0", "240", "480"])})
    _, out = run(tmp_path, capsys, 480)
    assert "not proof of continuous uptime" in out and "engine-wide availability is not measured" in out
    assert "INTERRUPTIONS: NONE RECORDED (this does not show that none happened)" in out
    assert "candle coverage is a separate mandatory requirement" in out


def test_exit_code_3_and_each_interruption_is_listed_and_there_is_no_way_to_excuse_one(tmp_path, capsys):
    """I1 to I5: the checker reads no explanation or acceptance, so a short restart is exit 3 whatever the owner writes."""
    runs, files, end = ROWS["N2"][:3]
    build(tmp_path, runs, files)
    rc, out = run(tmp_path, capsys, end)
    assert rc == 3 and "INTERRUPTIONS: 1 RECORDED (not assessed)" in out and "2030-01-01T01:40:00+00:00" in out
    for option in ("--explanations", "--accept"):
        with pytest.raises(SystemExit):
            run(tmp_path, capsys, end, extra=[option, "planned reboot"])


def test_an_unfinished_window_is_pending(tmp_path, capsys):
    build(tmp_path, ONE, {"A": (0, ["0", "240"])})
    rc, out = run(tmp_path, capsys, 1000, now=T0 + 300 * M)
    assert rc == 3 and result(out) == "PENDING"


@pytest.mark.parametrize("record", ["2030-01-01T01:00:00 start pid x log engine-1.log", "2030-01-01T01:00:00 start pid 3",
                                    "2030-01-01T01:00:00 exit pid", "2030-01-01T01:00:00 start pid 3 lgo engine-1.log"])
def test_a_record_without_a_pid_or_a_log_name_is_unreadable_not_a_crash(tmp_path, capsys, record):
    build(tmp_path, ONE, {"A": (0, ["0", "240", "480"])})
    with open(tmp_path / "runs.log", "a") as f:
        f.write(record + "\n")
    rc, out = run(tmp_path, capsys, 480)
    assert rc == 3 and result(out) == "INDETERMINATE" and "cannot be read" in out


# ------------------------------------------------------------------ one rule at a time
# Decisions cover the window in every case, so only the rule under test can change the result. (In section 4 many rows also have a long
# gap, which alone makes them INDETERMINATE.)
FULL = ["0", "240", "480"]
ALONE = {
    # name: (runs, files, result, interruptions)
    "fault_ending_exactly_at_the_window_start_is_closed":
        ("S1@-900→B, X1@-800, unreadable, S2@0→A", {"A": (0, FULL), "B": (-900, [])}, "VERIFIED", 0),
    "fault_ending_after_the_window_start_is_open":
        ("S1@-900→B, X1@-800, unreadable, S2@1→A", {"A": (1, ["1", "240", "480"]), "B": (-900, [])}, "INDETERMINATE", 1),
    "unreadable_line_before_a_backwards_one_is_dated_by_the_recovery":
        ("S1@-900→B, X1@-100, unreadable, S2@-500→C, X2@-50, S3@-10→A", {"A": (-10, FULL), "B": (-900, []), "C": (-500, [])},
         "VERIFIED", 0),
    "unreadable_line_whose_recovery_comes_after_the_window_start":
        ("S1@-900→B, X1@-100, unreadable, S2@-500→C, X2@50, S3@60→A", {"A": (60, ["60", "240", "480"]), "B": (-900, []), "C": (-500, [])},
         "INDETERMINATE", 1),
    "backwards_record_that_is_never_recovered":
        ("S1@-900→B, X1@-100, S2@-500→C, X2@-400, S3@-300→A", {"A": (-300, FULL), "B": (-900, []), "C": (-500, [])},
         "INDETERMINATE", 0),
    "a_start_dated_before_the_first_does_not_supersede_it":
        ("S1@-100→A, S1@-200→B, X1@-50", {"A": (-100, FULL), "B": (-200, [])}, "VERIFIED", 0),
    "a_run_logging_after_it_was_superseded":
        ("S1@-100→A, S1@-50→B", {"A": (-100, FULL), "B": (-50, [])}, "INDETERMINATE", 0),
    "an_exit_dated_before_its_start_does_not_end_the_run":
        ("S9@-500→A, X9@-600, S8@-100→B, X8@-50", {"A": (-500, FULL), "B": (-100, [])}, "VERIFIED", 0),
    "an_unmatched_exit_in_the_window":
        ("S1@-100→A, X7@100", {"A": (-100, FULL)}, "INDETERMINATE", 1),
    "an_exit_exactly_at_the_window_start":
        ("S1@-100→B, X1@0, S2@0→A", {"A": (0, FULL), "B": (-100, [])}, "VERIFIED", 1),
    "a_line_after_the_exit_of_its_run_with_no_other_fault":
        ("S1@-100→A, X1@100", {"A": (-100, FULL)}, "INDETERMINATE", 1),
    "an_earlier_exit_with_another_run_still_open":
        ("S1@-100→A, S2@-90→B, X2@-80", {"A": (-100, FULL), "B": (-90, [])}, "VERIFIED", 0),
    "an_earlier_exit_followed_by_a_start_before_the_window":
        ("S1@-100→B, X1@-90, S2@-80→A", {"A": (-80, FULL), "B": (-100, [])}, "VERIFIED", 0),
    "a_run_without_an_exit_that_keeps_logging_after_the_next_start":
        ("S1@-100→A, S2@100→B", {"A": (-100, FULL), "B": (100, [])}, "VERIFIED", 0),
}


@pytest.mark.parametrize("name", ALONE)
def test_one_rule_alone(tmp_path, capsys, name):
    runs, files, expected, count = ALONE[name]
    build(tmp_path, runs, files)
    rc, out = run(tmp_path, capsys, 480)
    assert (result(out), interruptions(out)) == (expected, count), out
    assert rc == (0 if expected == "VERIFIED" and not count else 3)


# ------------------------------------------------------------------ the counterexamples of the first proposal
@pytest.mark.parametrize("name", FIRST_CASES)
def test_an_earlier_counterexample_never_fails_and_never_passes(tmp_path, capsys, name):
    _, runs, entries, end, _, _ = FIRST_CASES[name]
    (tmp_path / "engine-1.log").write_text("".join(x + "\n" for x in entries))
    if runs:
        (tmp_path / "runs.log").write_text("\n".join(f"{T0 + m * M:%Y-%m-%dT%H:%M:%S} {what}" for m, what in runs) + "\n")
    rc, out = run(tmp_path, capsys, end)
    assert rc == 3 and result(out) == "INDETERMINATE", out


# ------------------------------------------------------------------ never retroactive
APPROVED_AFTER = "2026-12-25T13:32:00+00:00"


@pytest.mark.parametrize("window", [["--qualification"],
                                    ["--window-start", "2026-12-23T11:46:08+00:00", "--window-end", "2027-01-22T11:46:08+00:00"],
                                    ["--window-start", APPROVED_AFTER, "--window-end", "2027-02-01T00:00:00+00:00"]])
def test_the_policy_is_refused_for_a_window_that_did_not_start_after_its_approval(tmp_path, capsys, window):
    (tmp_path / "engine-1.log").write_text("")
    rc = G.main(["--logs", str(tmp_path), *POLICY, *window], now=dt.datetime(2027, 3, 1, tzinfo=dt.timezone.utc))
    out = capsys.readouterr().out
    assert rc == 2 and "never applied retroactively" in out and "RESULT" not in out


def test_without_the_option_nothing_changes(tmp_path, capsys):
    """V7 under today's rule, which still judges the 23 December window: no runs.log and full coverage is VERIFIED."""
    build(tmp_path, "no file", {"A": (0, ["0", "240", "480"])})
    rc = G.main(["--logs", str(tmp_path), "--bot", BOT, "--window-start", T0.isoformat(), "--window-end", (T0 + 480 * M).isoformat(),
                 "--log-utc-offset", "0"], now=T0 + 490 * M)
    out = capsys.readouterr().out
    assert rc == 0 and result(out) == "VERIFIED" and "INTERRUPTIONS" not in out


# ------------------------------------------------------------------ candle coverage, the second mandatory rule
H4 = dt.timedelta(hours=4)
ORIGIN = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
START, END = "2027-01-01T00:00:00+00:00", "2027-01-02T00:00:00+00:00"     # six candles close inside


def candles(tmp_path, capsys, skip=(), outcome=None, extra=(), window=("--window-start", START, "--window-end", END)):
    first = dt.datetime(2027, 1, 1, tzinfo=dt.timezone.utc)
    lines = []
    for i in range(6):
        bar = first + i * H4
        if i not in skip:
            kind, detail = (outcome or {}).get(i, ("NO_SIGNAL", "no setup"))
            lines.append(f"{(bar + H4):%Y-%m-%d %H:%M:%S},000 INFO dewako.bots: bot {BOT} bar {bar.isoformat()}: {kind} ({detail})\n")
    (tmp_path / "engine-20270101-000000.log").write_text("".join(lines))
    rows = rows_flat_then_breakout(n=int((first - ORIGIN) / H4) + 20)
    (tmp_path / "k.json").write_text(json.dumps(rows))
    Database(str(tmp_path / "books.db"))
    Database.close_all_idle()
    rc = DECISIONS.main(["--logs", str(tmp_path), "--candles-json", str(tmp_path / "k.json"), "--db", str(tmp_path / "books.db"),
                         "--log-utc-offset", "0", *window, *extra], now=dt.datetime(2027, 1, 3, tzinfo=dt.timezone.utc))
    return rc, capsys.readouterr().out


def rule(out):
    return next(x for x in out.splitlines() if x.startswith("CANDLE COVERAGE RULE"))


def test_every_candle_with_a_line_meets_the_coverage_rule(tmp_path, capsys):
    _, out = candles(tmp_path, capsys, extra=POLICY)
    assert ": MET" in rule(out) and "expected 6 distinct candles" in out


def test_V1_a_missed_candle_does_not_meet_the_rule_even_when_explained(tmp_path, capsys):
    (tmp_path / "why.json").write_text(json.dumps({"2027-01-01T08:00:00+00:00": "power cut"}))
    rc, out = candles(tmp_path, capsys, skip=(2,), extra=[*POLICY, "--explanations", str(tmp_path / "why.json")])
    assert rc == 3 and "NOT MET" in rule(out) and "MISSED 1" in rule(out)
    assert "qualification=BLOCKED" in out and "EXPLANATION AWAITS THE OWNER" not in out
    assert "ELIGIBILITY: BLOCKED" in out and "EXIT 3: findings that need review" in out


def test_a_candle_logged_only_as_an_error_is_covered_but_still_not_evaluated(tmp_path, capsys):
    rc, out = candles(tmp_path, capsys, outcome={2: ("ERROR", "TimeoutError")}, extra=POLICY)
    assert rc == 3 and ": MET" in rule(out) and "NOT_EVALUATED" in out


def test_without_the_option_an_explained_missed_candle_still_awaits_the_owner(tmp_path, capsys):
    """The 1 December text, which judges the 23 December window."""
    (tmp_path / "why.json").write_text(json.dumps({"2027-01-01T08:00:00+00:00": "power cut"}))
    _, out = candles(tmp_path, capsys, skip=(2,), extra=["--explanations", str(tmp_path / "why.json")],
                     window=("--since", "2027-01-01T00:00", "--until", "2027-01-01T20:00"))
    assert "CANDLE COVERAGE RULE" not in out
    assert "EXPLANATION AWAITS THE OWNER" in out and "ELIGIBILITY: NOT ESTABLISHED" in out


@pytest.mark.parametrize("window,extra", [
    (("--qualification",), ()),
    (("--window-start", "2026-12-23T11:46:08+00:00", "--window-end", "2027-01-22T11:46:08+00:00"), ()),
    (("--since", "2027-01-01T00:00", "--until", "2027-01-01T20:00"), ()),
    (("--window-start", START), ()),
    (("--window-start", START, "--window-end", END), ("--since", "2027-01-01T04:00")),
])
def test_the_coverage_rule_needs_a_whole_window_that_started_after_approval(tmp_path, capsys, window, extra):
    rc, out = candles(tmp_path, capsys, window=window, extra=[*POLICY, *extra])
    assert rc == 2 and "nothing verified" in out, out


def test_window_bounds_without_the_policy_are_refused(tmp_path, capsys):
    rc, out = candles(tmp_path, capsys)
    assert rc == 2 and "nothing verified" in out
