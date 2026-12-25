"""The combined gate for FUTURE qualification windows (scripts/verify_qualification.py): the baseline fixes every input, the window is 30
days, offline candles are a rehearsal, and nothing is MET while the baseline's prior approval cannot be verified. Synthetic records and a
throwaway git repository only."""
import datetime as dt
import json
import os
import sqlite3
import subprocess
import urllib.error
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
START, END = "2027-01-01T00:00:00+00:00", "2027-01-31T00:00:00+00:00"           # 30 days, 180 candles
NOW = dt.datetime(2027, 2, 2, tzinfo=UTC)
COMMIT = "54eb2db46a457199fb81757bb15ecfaff15158f7"
CREATED = "2026-11-28T11:45:00+00:00"
BEFORE, AFTER = "2026-12-30T12:00:00+00:00", "2027-01-01T06:00:00+00:00"
LOG = "engine-20270101-000000.log"
# (minutes after the start, bar index, outcome, detail): one line at each candle close
CLEAN = [(240 * (i + 1), i, "NO_SIGNAL", "no setup") for i in range(180)]
# gaps of 240, 240, 255, 225, 240 ... minutes pass the gap rule, but the candle opening 08:00 on day one has no line
MISSED = [CLEAN[0], CLEAN[1], (735, 1, "NO_SIGNAL", "no setup"), *CLEAN[3:]]
KEYS = ["Downtime-Policy", "Qualification-Window", "Bot", "Bot-Created", "Symbol", "Database", "Log-Directory", "Log-UTC-Offset"]


def values(tmp_path):
    return {"Downtime-Policy": f"downtime-v3 @ {COMMIT}", "Qualification-Window": f"{START} to {END}", "Bot": BOT,
            "Bot-Created": CREATED, "Symbol": "ETH/USDT", "Database": str(tmp_path / "books.db"),
            "Log-Directory": str(tmp_path / "logs"), "Log-UTC-Offset": "0"}


def reference(tmp_path, **change):
    """The baseline's lines. change: {"Log_Directory": value, or None to leave the line out}."""
    out = values(tmp_path)
    for key, value in change.items():
        out[key.replace("_", "-")] = value
    return [f"{k}: {v}" for k, v in out.items() if v is not None]


def git(repo, *args, date=None):
    env = dict(os.environ, GIT_AUTHOR_DATE=date or BEFORE, GIT_COMMITTER_DATE=date or BEFORE)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", "-C", str(repo),
                    *args], check=True, capture_output=True, env=env)


def baseline(tmp_path, lines=None, date=BEFORE, commit=True):
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True, exist_ok=True)
    path = repo / "docs" / "BASELINE.md"
    path.write_text("# Baseline\n\n" + "".join(f"{x}\n" for x in (reference(tmp_path) if lines is None else lines)))
    if not (repo / ".git").exists():
        git(repo, "init", "-q")
    if commit:
        git(repo, "add", "-A", date=date)
        git(repo, "commit", "-q", "-m", "baseline", date=date)
    return path


def candle_rows(breakout=None):
    first = int((FIRST - ORIGIN) / H4)
    return rows_flat_then_breakout(n=first + 200, breakout_at=None if breakout is None else first + breakout)


def database(path, bot=BOT, symbol="ETH/USDT", created=CREATED, environment="PAPER"):
    Database(str(path))
    Database.close_all_idle()
    if bot:
        c = sqlite3.connect(path)
        with c:
            c.execute("INSERT INTO bots (bot_id, strategy_id, strategy_version, symbol, timeframe, environment, exchange, created_at, "
                      "updated_at) VALUES (?,?,?,?,?,?,?,?,?)", (bot, "s", "1", symbol, "4h", environment, "paper", created, created))
        c.close()


def records(tmp_path, lines=CLEAN, runs_log=True, extra_runs=(), db=True, logs_split=None):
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
    if db:
        database(tmp_path / "books.db")


@pytest.fixture
def binance(monkeypatch):
    """Stands in for the network in the authoritative mode: records what was asked for."""
    asked = []

    def install(rows=None, error=None):
        def fetch(symbol, start, end):
            asked.append(symbol)
            if error:
                raise error
            return rows if rows is not None else candle_rows()
        monkeypatch.setattr(Q.V, "fetch_binance", fetch)
        return asked
    install()
    install.asked = asked
    return install


def gate(capsys, path, now=NOW, extra=()):
    rc = Q.main(["--baseline", str(path), *extra], now=now)
    return rc, capsys.readouterr().out


def why(out):
    """The gate's own line, with its reasons: what either tool printed above it does not count."""
    found = [x for x in out.splitlines() if x.startswith("GATE:")]
    assert len(found) == 1, out
    return found[0]


def verdict(out):
    return why(out)[len("GATE: "):].split(" (")[0]


def refused(rc, out, reason=""):
    assert (rc, verdict(out)) == (2, "NOTHING VERIFIED") and reason in why(out), out


# ------------------------------------------------------------------ 5. prior approval is not verified, so nothing is MET
def test_with_every_rule_satisfied_the_gate_is_still_not_established(tmp_path, capsys, binance):
    records(tmp_path)
    rc, out = gate(capsys, baseline(tmp_path))
    assert (rc, verdict(out)) == (3, "NOT ESTABLISHED"), out
    assert "prior approval is not verified" in why(out) and "THIS IS NOT QUALIFICATION" in out
    assert "gap rule: VERIFIED, 0 interruption" in out and "candle coverage: MET, candle findings: 0" in out


def test_a_commit_backdated_after_the_fact_establishes_nothing(tmp_path, capsys, binance):
    """Git records whatever date the committer's computer is told. This commit is made today and claims December."""
    records(tmp_path)
    rc, out = gate(capsys, baseline(tmp_path, date="2026-01-01T00:00:00+00:00"))
    assert rc == 3 and verdict(out) == "NOT ESTABLISHED", out
    assert "is not proof" in out


def test_a_baseline_committed_after_the_start_is_refused(tmp_path, capsys, binance):
    records(tmp_path)
    refused(*gate(capsys, baseline(tmp_path, date=AFTER)), "committed before the window started")


def test_a_baseline_that_was_never_committed_outside_git_or_missing_is_refused(tmp_path, capsys, binance):
    records(tmp_path)
    refused(*gate(capsys, baseline(tmp_path, commit=False)), "committed before the window started")
    loose = tmp_path / "loose.md"
    loose.write_text("\n".join(reference(tmp_path)) + "\n")
    for path in (loose, tmp_path / "absent.md"):
        refused(*gate(capsys, path))


@pytest.mark.parametrize("change", [dict(Qualification_Window="2026-12-31T00:00:00+00:00 to 2027-01-30T00:00:00+00:00"), dict(Database=os.path.abspath("/elsewhere.db")),
                                    dict(Log_Directory=os.path.abspath("/elsewhere")), dict(Bot_Created="2027-01-05T00:00:00+00:00"),
                                    dict(Log_UTC_Offset="4")])
@pytest.mark.parametrize("commit_the_change", [True, False])
def test_an_input_changed_after_the_start_is_refused(tmp_path, capsys, binance, change, commit_the_change):
    records(tmp_path)
    baseline(tmp_path)
    refused(*gate(capsys, baseline(tmp_path, reference(tmp_path, **change), date=AFTER, commit=commit_the_change)), "differ")


# ------------------------------------------------------------------ 1. thirty days
@pytest.mark.parametrize("end", ["2027-01-02T00:00:00+00:00", "2027-01-30T23:59:59+00:00", "2027-01-31T00:00:01+00:00",
                                 "2027-02-01T00:00:00+00:00"])
def test_a_window_that_is_not_30_days_is_refused(tmp_path, capsys, binance, end):
    records(tmp_path)
    refused(*gate(capsys, baseline(tmp_path, reference(tmp_path, Qualification_Window=f"{START} to {end}"))), "30 days")


def test_30_days_is_measured_between_instants_not_clock_readings(tmp_path, capsys, binance):
    records(tmp_path)
    window = f"2027-01-01T04:00:00+04:00 to {END}"
    rc, out = gate(capsys, baseline(tmp_path, reference(tmp_path, Qualification_Window=window)))
    assert rc == 3 and verdict(out) == "NOT ESTABLISHED", out


# ------------------------------------------------------------------ 2. the baseline fixes bot, symbol, database and logs
@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("times", [0, 2])
def test_each_input_line_must_appear_exactly_once(tmp_path, capsys, binance, key, times):
    records(tmp_path)
    lines = [x for x in reference(tmp_path) if not x.startswith(key + ":")]
    lines += [f"{key}: {values(tmp_path)[key]}"] * times
    refused(*gate(capsys, baseline(tmp_path, lines)), f"exactly one {key} line")


@pytest.mark.parametrize("change,reason", [
    (dict(Downtime_Policy=f"downtime-v2 @ {COMMIT}"), "the approved policy is"),
    (dict(Downtime_Policy=f"downtime-v3 @ {COMMIT[:7]}"), "the approved policy is"),
    (dict(Downtime_Policy=f"downtime-v3 @ {'0' * 40}"), "the approved policy is"),
    (dict(Qualification_Window="2027-01-01T00:00:00 to 2027-01-31T00:00:00"), "UTC offset"),
    (dict(Qualification_Window="2026-12-23T11:46:08+00:00 to 2027-01-22T11:46:08+00:00"), "never applied retroactively"),
    (dict(Symbol="ETHUSDT"), "BASE/QUOTE"),
    (dict(Database="paper-state/books.db"), "absolute path"),
    (dict(Log_Directory="logs"), "absolute path"),
    (dict(Log_UTC_Offset="Dubai"), "offset in hours"),
    (dict(Log_UTC_Offset="99"), "offset in hours"),
])
def test_a_baseline_with_an_unusable_input_is_refused(tmp_path, capsys, binance, change, reason):
    records(tmp_path)
    refused(*gate(capsys, baseline(tmp_path, reference(tmp_path, **change))), reason)


@pytest.mark.parametrize("record,reason", [
    (dict(bot=None), "holds no bot"),
    (dict(bot="another-bot"), "holds no bot"),
    (dict(symbol="BTC/USDT"), "symbol"),
    (dict(created="2027-01-05T00:00:00+00:00"), "created"),
    (dict(environment="LIVE"), "PAPER"),
])
def test_the_database_must_hold_the_bot_the_baseline_names(tmp_path, capsys, binance, record, reason):
    """An empty, wrong or recreated database at the right path must not pass a quiet window."""
    records(tmp_path, db=False)
    database(tmp_path / "books.db", **record)
    refused(*gate(capsys, baseline(tmp_path)), reason)


def test_a_missing_database_or_log_folder_is_refused(tmp_path, capsys, binance):
    records(tmp_path, db=False)
    refused(*gate(capsys, baseline(tmp_path)), "database")
    database(tmp_path / "books.db")
    refused(*gate(capsys, baseline(tmp_path, reference(tmp_path, Log_Directory=str(tmp_path / "none")))), "log folder")


def test_the_candles_are_asked_for_the_symbol_of_the_baseline(tmp_path, capsys, binance):
    records(tmp_path)
    gate(capsys, baseline(tmp_path))
    assert binance.asked == ["ETHUSDT"]


def test_the_candle_request_follows_the_baseline_symbol_not_a_default(tmp_path, capsys, binance):
    records(tmp_path, db=False)
    database(tmp_path / "books.db", symbol="BTC/USDT")
    gate(capsys, baseline(tmp_path, reference(tmp_path, Symbol="BTC/USDT")))
    assert binance.asked == ["BTCUSDT"]


# ------------------------------------------------------------------ 3. no command-line overrides
@pytest.mark.parametrize("option", [["--logs", "x"], ["--db", "x"], ["--bot", "x"], ["--symbol", "BTC/USDT"], ["--log-utc-offset", "4"],
                                    ["--candles-json", "x"], ["--window-start", START], ["--window-end", END], ["--explanations", "x"],
                                    ["--accept", "x"], ["--offline", "x"], ["--base", "x"]])
def test_the_gate_takes_no_input_but_the_baseline(tmp_path, capsys, option):
    with pytest.raises(SystemExit) as stop:
        gate(capsys, tmp_path / "b.md", extra=option)
    assert stop.value.code == 2 and "unrecognized arguments" in capsys.readouterr().err


# ------------------------------------------------------------------ 4. offline candles are a rehearsal
@pytest.mark.parametrize("lines", [CLEAN, MISSED])
def test_offline_candles_are_a_rehearsal_with_their_own_exit_code(tmp_path, capsys, binance, lines):
    records(tmp_path, lines)
    (tmp_path / "k.json").write_text(json.dumps(candle_rows()))
    rc, out = gate(capsys, baseline(tmp_path), extra=["--offline-candles", str(tmp_path / "k.json")])
    assert (rc, verdict(out)) == (4, "OFFLINE REHEARSAL, NOT QUALIFICATION EVIDENCE"), out
    assert binance.asked == [] and "not fetched" in out
    assert out.splitlines()[0].startswith("OFFLINE REHEARSAL")        # said before any tool output can be read as a pass


def test_a_failed_candle_fetch_verifies_nothing(tmp_path, capsys, binance):
    """An uncaught error would leave exit code 1, which means MISMATCH."""
    records(tmp_path)
    binance(error=urllib.error.URLError("no network"))
    refused(*gate(capsys, baseline(tmp_path)), "no network")


# ------------------------------------------------------------------ the two coverage rules together
def test_a_gap_only_VERIFIED_does_not_meet_the_gate(tmp_path, capsys, binance):
    records(tmp_path, MISSED)
    rc, out = gate(capsys, baseline(tmp_path))
    assert (rc, verdict(out)) == (3, "NOT MET"), out
    assert "gap rule: VERIFIED" in out and "candle coverage is not met" in why(out)


def test_complete_candles_without_a_verified_gap_rule_do_not_meet_the_gate(tmp_path, capsys, binance):
    records(tmp_path, runs_log=False)
    rc, out = gate(capsys, baseline(tmp_path))
    assert (rc, verdict(out)) == (3, "NOT MET") and "gap rule is INDETERMINATE" in why(out) and "candle coverage: MET" in out, out


def test_a_recorded_interruption_alone_does_not_meet_the_gate(tmp_path, capsys, binance):
    second = "engine-20270101-130500.log"
    records(tmp_path, extra_runs=["2027-01-01T13:00:00 exit pid 1 code 1", f"2027-01-01T13:05:00 start pid 2 log {second}"],
            logs_split=(second, 3))
    rc, out = gate(capsys, baseline(tmp_path))
    assert "gap rule: VERIFIED, 1 interruption" in out and "candle coverage: MET, candle findings: 0" in out, out
    assert (rc, verdict(out)) == (3, "NOT MET") and "1 interruption(s) recorded" in why(out)


def test_a_candle_that_was_not_evaluated_alone_does_not_meet_the_gate(tmp_path, capsys, binance):
    records(tmp_path, [*CLEAN[:2], (720, 2, "ERROR", "TimeoutError"), (735, 1, "NO_SIGNAL", "no setup"), *CLEAN[3:]])
    rc, out = gate(capsys, baseline(tmp_path))
    assert "gap rule: VERIFIED, 0 interruption" in out and "candle coverage: MET, candle findings: 1" in out, out
    assert (rc, verdict(out)) == (3, "NOT MET") and "have findings" in why(out)


def test_a_candle_mismatch_is_exit_1(tmp_path, capsys, binance):
    records(tmp_path)
    binance(rows=candle_rows(breakout=2))           # the backtest enters on the third candle; the bot logged no signal
    rc, out = gate(capsys, baseline(tmp_path))
    assert (rc, verdict(out)) == (1, "NOT MET") and "MISMATCH" in why(out), out


def test_a_window_that_has_not_ended_is_pending(tmp_path, capsys, binance):
    records(tmp_path, CLEAN[:3])
    rc, out = gate(capsys, baseline(tmp_path), now=FIRST + dt.timedelta(hours=13))
    assert (rc, verdict(out)) == (3, "PENDING"), out


def test_the_gate_states_what_it_read(tmp_path, capsys, binance):
    records(tmp_path)
    _, out = gate(capsys, baseline(tmp_path))
    read = next(x for x in out.splitlines() if x.startswith("INPUTS"))
    for part in (BOT, "ETH/USDT", str(tmp_path / "logs"), str(tmp_path / "books.db"), "Binance"):
        assert part in read


def test_the_23_december_baseline_cannot_be_judged_by_the_gate(capsys):
    refused(*gate(capsys, ROOT / "docs" / "PAPER_QUALIFICATION_BASELINE_2026-12-23.md"))


# ------------------------------------------------------------------ neither single tool may read as qualification
def gaps(tmp_path, capsys, policy):
    rc = G.main(["--logs", str(tmp_path / "logs"), "--bot", BOT, "--window-start", START, "--window-end", END, "--log-utc-offset", "0",
                 *policy], now=NOW)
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
    (tmp_path / "k.json").write_text(json.dumps(candle_rows()))
    DECISIONS.main(["--logs", str(tmp_path / "logs"), "--db", str(tmp_path / "books.db"), "--candles-json", str(tmp_path / "k.json"),
                    "--log-utc-offset", "0", "--policy", "downtime-v3", "--window-start", START, "--window-end", END], now=NOW)
    out = capsys.readouterr().out
    assert "NOT A QUALIFICATION RESULT" in out and "verify_qualification.py" in out


def test_the_23_december_output_has_nothing_new(tmp_path, capsys):
    records(tmp_path)
    G.main(["--logs", str(tmp_path / "logs"), "--bot", BOT, "--qualification", "--log-utc-offset", "0"],
           now=dt.datetime(2027, 1, 23, tzinfo=UTC))
    out = capsys.readouterr().out
    assert "verify_qualification" not in out and "NOT A QUALIFICATION" not in out
