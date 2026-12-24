"""verify_decisions.py against decisions the real bot made (see verify_rig). Synthetic prices only."""
import datetime as dt
import json
import os

import pytest

from dewako.persistence.db import Database

from dewako.backtesting.sim_adapter import SimConfig
from dewako.execution.validation import QuoteGuardConfig
from dewako.strategies.dewako_eth import DewakoETH
from dewako.strategies.helpers import make_exit
from verify_rig import BOT, E, H4, T0, UTC, V, Rig, Rows, never_sell

H = dt.timedelta(hours=1)


def round_trip(tmp_path, **kw):
    """Entry at E, four fresh breakouts while held, twelve quiet candles, a close below the 10-bar low, three flat candles."""
    r = Rows()
    ups, quiet = r.up(4), r.flat(12)
    out = r.add(r.close - 12)
    after = r.flat(3)
    return Rig(tmp_path, r, **kw), ups, quiet, out, after


def statuses(by, indexes):
    return [by[i][0] for i in indexes]


def test_entry_holding_and_strategy_exit_all_match(tmp_path):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    assert [s for s, _ in rig.rows_of("SELECT side, state FROM orders ORDER BY id")] == ["BUY", "SELL"]
    by, counts = rig.verify()
    assert set(counts) == {"MATCH"}, {k: v for k, v in by.items() if v[0] != "MATCH"}
    assert counts["MATCH"] == after[-1] - (E - 5) + 1


def test_a_bot_that_never_exits_is_a_mismatch(tmp_path, monkeypatch):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    with monkeypatch.context() as m:                                  # the fault is in the bot only, not in the verifier's strategy
        m.setattr(DewakoETH, "manage_position", lambda self, state, position: None)
        rig.run(E - 5, out)
    by, counts = rig.verify()
    assert by[out][0] == "MISMATCH" and counts["MISMATCH"] == 1
    assert by[out][1] == "the exit rule was met while holding and the bot did nothing"


def test_a_bot_that_exits_without_a_rule_is_a_mismatch(tmp_path, monkeypatch):
    """Broken on a quiet candle, so nothing but the unsupported exit itself can be what is detected."""
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, ups[-1])
    with monkeypatch.context() as m:
        m.setattr(DewakoETH, "manage_position", lambda self, state, position: make_exit(self, state, "broken"))
        rig.at_close(quiet[0])
    assert [s for s, in rig.rows_of("SELECT side FROM orders ORDER BY id")] == ["BUY", "SELL"]
    by, counts = rig.verify()
    assert by[quiet[0]] == ("MISMATCH", "an exit was decided that the exit rule does not give") and counts["MISMATCH"] == 1


def test_an_unsupported_exit_on_a_breakout_candle_is_reported_as_an_exit_fault(tmp_path, monkeypatch):
    """The previous verifier read this EXECUTED as a correct entry."""
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, E)
    with monkeypatch.context() as m:
        m.setattr(DewakoETH, "manage_position", lambda self, state, position: make_exit(self, state, "broken"))
        rig.at_close(ups[0])
    by, counts = rig.verify()
    assert by[ups[0]][0] == "MISMATCH" and "an exit was decided that the exit rule does not give" in by[ups[0]][1]


def test_stop_exit_is_not_judged_and_the_next_candles_are_flat(tmp_path):
    r = Rows()
    quiet = r.flat(1, r.close - 10)[0]
    after = r.flat(3, r.close - 20)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, quiet)
    assert rig.monitor_at(rig.candles[E].c - 80)                      # through the stop
    rig.run(after[0], after[-1])
    by, counts = rig.verify()
    assert counts == {"MATCH": after[-1] - (E - 5) + 1}                 # every candle was really evaluated
    assert [n for n in V.load_books(rig.db_path, BOT).notes() if "stop" in n.lower()]


def test_re_entry_on_the_same_candle_after_a_stop_is_a_mismatch(tmp_path):
    """Default risk limits: the 30-minute cooldown passes inside the same 4h candle. The backtest decides once per candle."""
    r = Rows()
    up = r.up(1)[0]
    rig = Rig(tmp_path, r)
    rig.run(E - 5, up)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.tick_again(H + dt.timedelta(minutes=45))
    assert [s for s, in rig.rows_of("SELECT side FROM orders ORDER BY id")] == ["BUY", "SELL", "BUY"]
    by, counts = rig.verify()
    assert by[up][0] == "MISMATCH" and counts["MISMATCH"] == 1
    assert "held" in by[up][1]


def test_position_closed_between_the_close_and_a_late_decision_is_indeterminate(tmp_path):
    r = Rows()
    q = r.flat(1, r.close - 10)[0]
    rig = Rig(tmp_path, r)
    rig.run(E - 5, E)
    rig.at_close(q, ticks=0)                                          # the candle closes, the bot is not deciding yet
    assert rig.monitor_at(rig.candles[E].c - 80, after=H / 2)
    rig.tick_again(H)
    by, counts = rig.verify()
    assert by[q][0] == "INDETERMINATE" and counts["INDETERMINATE"] == 1
    assert "position changed between the candle close and the decision" in by[q][1]


def test_a_late_decision_with_unchanged_position_is_judged_normally(tmp_path):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, E)
    rig.at_close(ups[0], delay=2 * H)
    by, counts = rig.verify()
    assert set(counts) == {"MATCH"}


def test_a_restart_while_holding_changes_nothing(tmp_path):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, ups[1])
    rig.restart()
    rig.tick_again(H)
    rig.run(ups[2], after[-1])
    by, counts = rig.verify()
    assert set(counts) == {"MATCH"}


def test_entry_refused_by_the_risk_engine_is_a_match_without_a_position(tmp_path):
    r = Rows()
    rig = Rig(tmp_path, r, kill_switch=True)
    rig.run(E - 5, E)
    assert rig.rows_of("SELECT COUNT(*) FROM orders")[0][0] == 0
    by, counts = rig.verify()
    assert set(counts) == {"MATCH"}


def test_entry_rejected_by_the_exchange_is_reported_with_the_match(tmp_path):
    r = Rows()
    rig = Rig(tmp_path, r, sim=SimConfig(reject_rate=1.0, bar_seconds=14400))
    rig.run(E - 5, E)
    assert rig.rows_of("SELECT state FROM orders") == [("REJECTED",)]
    by, counts = rig.verify()
    assert by[E][0] == "MATCH" and "REJECTED" in by[E][1]


def test_a_rejected_exit_order_keeps_the_position_held(tmp_path):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, out - 1)
    rig.x.sim.cfg = never_sell(rig.x.sim.cfg)
    rig.run(out, out)
    assert rig.rows_of("SELECT state FROM orders ORDER BY id")[-1] == ("REJECTED",)
    assert rig.rows_of("SELECT status FROM positions")[0][0] != "CLOSED"
    by, counts = rig.verify()
    assert by[out][0] == "UNRESOLVED" and "REJECTED" in by[out][1]


@pytest.mark.parametrize("damage", [
    ["DELETE FROM position_events", "DELETE FROM positions"],                       # filled orders, no position
    ["UPDATE positions SET closed_at=NULL"],                                        # CLOSED without a close time
    ["UPDATE positions SET status='OPEN'"],                                         # open with a close time
    ["DELETE FROM trades", "DELETE FROM order_events", "DELETE FROM position_events", "DELETE FROM risk_reservations",
     "DELETE FROM positions", "DELETE FROM orders", "DELETE FROM execution_intents", "DELETE FROM signals"],   # log says EXECUTED
])
def test_inconsistent_records_are_never_a_pass(tmp_path, damage):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    rig.sql(*damage)
    by, counts = rig.verify()
    assert counts.get("INDETERMINATE", 0) >= 1


def test_records_no_candle_explains_are_never_a_pass(tmp_path, capsys):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    rig.sql("UPDATE execution_intents SET signal_id='feedfacefeedface' WHERE intent='EXIT'",
            "UPDATE signals SET signal_id='feedfacefeedface' WHERE side='SELL'")
    by, counts = rig.verify()
    assert counts["INDETERMINATE"] >= 1
    assert cli(tmp_path, rig, "--db", rig.db_path) == 3
    assert "belongs to no candle" in capsys.readouterr().out


def test_log_times_before_the_candle_closed_are_indeterminate(tmp_path):
    """A wrong --log-utc-offset must not silently move a decision to another position state."""
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    rig.db.close_all_idle()
    logged = V.parse_logs([rig.log_path], BOT)
    _, counts = V.verify(logged, list(rig.candles), "ETH/USDT", books=V.load_books(rig.db_path, BOT), log_utc_offset=4)
    assert counts.get("INDETERMINATE", 0) >= 10 and counts.get("MATCH", 0) <= 2


def cli(tmp_path, rig, *extra):
    candles = tmp_path / "candles.json"
    candles.write_text(json.dumps(rig.rows))
    rig.db.close_all_idle()
    return V.main(["--logs", str(tmp_path), "--bot", BOT, "--candles-json", str(candles), "--log-utc-offset", "0", *extra])


def test_command_line_reports_a_correct_round_trip_without_findings(tmp_path, capsys):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    assert cli(tmp_path, rig, "--db", rig.db_path) == 3
    text = capsys.readouterr().out
    assert "every evaluated candle matches" in text and "FINDINGS: none" in text and "EXIT 3: routine" in text


def test_command_line_fails_closed_without_records(tmp_path, capsys):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, E)
    assert cli(tmp_path, rig, "--db", str(tmp_path / "nothing.db")) == 2
    assert not (tmp_path / "nothing.db").exists()
    assert "matches the backtest" not in capsys.readouterr().out


def test_command_line_exit_code_for_indeterminate(tmp_path, capsys):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    rig.sql("UPDATE positions SET closed_at=NULL")
    assert cli(tmp_path, rig, "--db", rig.db_path) == 3
    assert "matches the backtest" not in capsys.readouterr().out


def test_until_reports_candles_missing_at_the_end(tmp_path, capsys):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, E)
    until = (rig.candles[E + 3].t).strftime("%Y-%m-%dT%H:%M")
    assert cli(tmp_path, rig, "--db", rig.db_path, "--until", until) == 3
    text = capsys.readouterr().out
    assert "MISSED 3" in text and f"to {rig.candles[E + 3].t:%Y-%m-%d %H:%M} UTC" in text


def test_verifying_does_not_write_the_database(tmp_path):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    rig.db.close_all_idle()
    before = rig.rows_of("SELECT (SELECT COUNT(*) FROM audit_log), (SELECT COUNT(*) FROM orders)")
    books = V.load_books(rig.db_path, BOT)
    with pytest.raises(Exception):
        books_conn = V.connect_read_only(rig.db_path)
        try:
            books_conn.execute("DELETE FROM orders")
        finally:
            books_conn.close()
    assert rig.rows_of("SELECT (SELECT COUNT(*) FROM audit_log), (SELECT COUNT(*) FROM orders)") == before
    assert books.problems == []


def test_since_reports_candles_missing_at_the_start(tmp_path, capsys):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, E)
    since = rig.candles[E - 8].t.strftime("%Y-%m-%dT%H:%M")
    assert cli(tmp_path, rig, "--db", rig.db_path, "--since", since) == 3
    assert "MISSED 3" in capsys.readouterr().out


def test_entry_blocked_by_the_quote_guard_stays_not_evaluated(tmp_path):
    """An engine refusal is logged BLOCKED: unchanged behaviour, a candle that still needs an explanation."""
    rig = Rig(tmp_path, Rows(), sim=SimConfig(min_half_spread=0.02, bar_seconds=14400))
    rig.run(E - 5, E)
    assert rig.rows_of("SELECT COUNT(*) FROM orders")[0][0] == 0
    by, counts = rig.verify()
    assert by[E][0] == "NOT_EVALUATED"


def test_a_decision_on_record_without_its_log_line_is_not_missed(tmp_path):
    """MISSED may pass when explained; an order proves the candle was evaluated, so it must not take that route."""
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    bar = rig.candles[E].t.isoformat()
    lines = open(rig.log_path).read().splitlines(keepends=True)
    open(rig.log_path, "w").write("".join(x for x in lines if f"bar {bar}:" not in x))
    by, counts = rig.verify()
    assert by[E][0] == "INDETERMINATE" and "no log line" in by[E][1]


# ------------------------------------------------------------------------------------------- every decision on a candle, by category
def judged(rig, **kw):
    rig.db.close_all_idle()
    events = []
    logged = V.parse_logs([rig.log_path], BOT)
    rows, counts = V.verify(logged, list(rig.candles), "ETH/USDT", books=V.load_books(rig.db_path, BOT), log_utc_offset=0, events=events, **kw)
    return {int((r[0] - T0) / H4): r[1] for r in rows}, counts, events


def of(events, candle, category=None):
    return [e for e in events if int((e["bar"] - T0) / H4) == candle and (category is None or e["category"] == category)]


def test_every_decision_line_on_a_candle_is_listed(tmp_path):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    by, counts, events = judged(rig)
    with open(rig.log_path) as f:
        lines = sum(1 for x in f if "dewako.bots: bot " in x)
    assert len([e for e in events if e["source"] == "log"]) == lines
    assert [e["outcome"] for e in of(events, E) if e["source"] == "log"] == ["EXECUTED", "NO_SIGNAL"]
    assert not [e for e in events if e["category"]]                     # a correct round trip has no finding of any kind
    assert [e["outcome"] for e in events if e["source"] == "position"] == ["OPENED", "CLOSED"]


def test_a_later_decision_on_the_candle_is_judged_at_its_own_time(tmp_path):
    """After a stop the bot is flat again while the entry rule is met: a later "no setup" there is a divergence of its own."""
    r = Rows()
    up = r.up(1)[0]
    rig = Rig(tmp_path, r)
    rig.run(E - 5, up)
    assert rig.monitor_at(rig.candles[E].c - 80)
    with open(rig.log_path) as f:
        later = V.parse_logs([rig.log_path], BOT)[rig.candles[up].t][0]
    stamp = (rig.candles[up].t + H4 + 2 * H).strftime("%Y-%m-%d %H:%M:%S,000")
    with open(rig.log_path, "a") as f:                                  # hand-made on purpose: the bot itself would re-enter here
        f.write(f"{stamp} INFO dewako.bots: bot {BOT} bar {rig.candles[up].t.isoformat()}: NO_SIGNAL (no setup)\n")
    by, counts, events = judged(rig)
    assert later[1] == "NO_SIGNAL" and by[up] == "MISMATCH"
    assert any("entry rule was met while flat" in e["detail"] for e in of(events, up, "STRATEGY"))


def test_stop_exit_is_listed_with_the_candle_range_it_is_checked_against(tmp_path):
    r = Rows()
    quiet = r.flat(1, r.close - 10)[0]
    after = r.add(r.close - 70, l=r.close - 90)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, quiet)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.run(after, after)
    by, counts, events = judged(rig)
    stop = [e for e in events if e["source"] == "exit monitor"]
    assert len(stop) == 1 and stop[0]["outcome"] == "STOP" and "reached" in stop[0]["detail"] and "NOT reached" not in stop[0]["detail"]
    assert [e["outcome"] for e in events if e["source"] == "position"] == ["OPENED", "CLOSED"]


def test_stop_exit_the_refetched_candle_does_not_reach_is_said(tmp_path):
    r = Rows()
    quiet = r.flat(1, r.close - 10)[0]
    after = r.flat(1, r.close)[0]
    rig = Rig(tmp_path, r)
    rig.run(E - 5, quiet)
    assert rig.monitor_at(rig.candles[E].c - 80)                        # a price the candle series never shows
    rig.run(after, after)
    by, counts, events = judged(rig)
    assert "NOT reached" in [e for e in events if e["source"] == "exit monitor"][0]["detail"]
    assert by[quiet] == "UNRESOLVED" and counts["UNRESOLVED"] == 1     # the decision matched; the sale is not supported


def test_risk_rejection_is_reported_apart_and_keeps_the_match(tmp_path):
    rig = Rig(tmp_path, Rows(), kill_switch=True)
    rig.run(E - 5, E)
    by, counts, events = judged(rig)
    assert set(counts) == {"MATCH"}
    assert of(events, E, "RISK") and not of(events, E, "STRATEGY") and not of(events, E, "EXECUTION")


def test_exchange_rejection_is_reported_as_execution_and_keeps_the_match(tmp_path):
    rig = Rig(tmp_path, Rows(), sim=SimConfig(reject_rate=1.0, bar_seconds=14400))
    rig.run(E - 5, E)
    by, counts, events = judged(rig)
    assert set(counts) == {"MATCH"}
    assert of(events, E, "EXECUTION") and not of(events, E, "STRATEGY") and not of(events, E, "RISK")


def test_each_rejected_exit_order_is_listed(tmp_path):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, out - 1)
    rig.x.sim.cfg = never_sell(rig.x.sim.cfg)
    rig.run(out, out)
    rig.tick_again(H)
    by, counts, events = judged(rig)
    assert by[out] == "UNRESOLVED"
    assert [e for e in of(events, out, "EXECUTION") if e["source"] == "order" and "REJECTED" in e["detail"]]


def test_an_engine_refusal_keeps_not_evaluated_and_is_execution(tmp_path):
    rig = Rig(tmp_path, Rows(), sim=SimConfig(min_half_spread=0.02, bar_seconds=14400))
    rig.run(E - 5, E)
    by, counts, events = judged(rig)
    assert by[E] == "NOT_EVALUATED" and of(events, E, "EXECUTION")


def test_an_entry_filled_on_a_retry_after_a_refusal_is_visible(tmp_path):
    """Same candle, same signal: refused at the close (kill switch), filled an hour later. The backtest decides once, at the close."""
    rig = Rig(tmp_path, Rows(), kill_switch=True)
    rig.run(E - 5, E)
    rig.kill = False
    rig.tick_again(H)
    assert rig.rows_of("SELECT side, state FROM orders") == [("BUY", "FILLED")]
    by, counts, events = judged(rig)
    assert by[E] == "MATCH"                                             # status unchanged: whether it should be is the reviewer's call
    assert any("after an earlier refusal" in e["detail"] for e in of(events, E, "EXECUTION"))
    assert of(events, E, "RISK")


def test_re_entry_after_a_stop_is_strategy_divergence(tmp_path):
    r = Rows()
    up = r.up(1)[0]
    rig = Rig(tmp_path, r)
    rig.run(E - 5, up)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.tick_again(H + dt.timedelta(minutes=45))
    by, counts, events = judged(rig)
    assert by[up] == "MISMATCH" and of(events, up, "STRATEGY")


def test_a_stop_on_the_entry_candle_does_not_buy_twice(tmp_path):
    r = Rows()
    r.add(r.close, l=r.close - 90)                                     # the candle that really reaches the stop
    rig = Rig(tmp_path, r)
    rig.run(E - 5, E)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.tick_again(H + dt.timedelta(minutes=45))
    assert [s for s, in rig.rows_of("SELECT side FROM orders ORDER BY id")] == ["BUY", "SELL"]
    by, counts, events = judged(rig)
    assert by[E] == "MATCH" and any(e["outcome"] == "DUPLICATE" for e in of(events, E, "EXECUTION"))


def test_an_order_without_a_decision_line_is_not_a_pass(tmp_path):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    with open(rig.log_path) as f:
        lines = f.readlines()
    with open(rig.log_path, "w") as f:
        f.write("".join(x for x in lines if not (f"bar {rig.candles[out].t.isoformat()}: EXECUTED" in x)))
    by, counts, events = judged(rig)
    assert by[out] == "INDETERMINATE" and of(events, out, "RECORDS")


def test_a_closed_position_without_a_closing_order_is_not_a_pass(tmp_path):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    rig.sql("DELETE FROM position_events WHERE order_id IN (SELECT id FROM orders WHERE side='SELL')")
    by, counts, events = judged(rig)
    assert counts.get("INDETERMINATE", 0) >= 1


# ------------------------------------------------------------------------------------------- coverage of a requested interval
SINCE = dt.datetime(2026, 12, 23, 8, tzinfo=UTC)
UNTIL = dt.datetime(2027, 1, 22, 4, tzinfo=UTC)
AFTER_WINDOW = dt.datetime(2027, 1, 22, 9, tzinfo=UTC)


def test_the_qualification_set_is_180_distinct_consecutive_candles():
    bars = V.expected_candles(*V.qualification_interval())
    assert len(bars) == len(set(bars)) == 180
    assert (bars[0], bars[-1]) == (SINCE, UNTIL)
    assert all(b - a == H4 for a, b in zip(bars, bars[1:]))


def test_the_window_in_the_script_is_the_window_in_the_record():
    with open(os.path.join(os.path.dirname(V.__file__), "..", "docs", "PAPER_QUALIFICATION_BASELINE_2026-12-23.md"), encoding="utf-8") as f:
        record = f.read()
    for stamp in V.QUALIFICATION_WINDOW:
        assert stamp in record


def window_cli(tmp_path, log_lines, *extra, now=AFTER_WINDOW):
    """Flat candles around the window, an empty books database, and whatever log lines are given."""
    start = SINCE - 1300 * H4
    rows = [[int((start + i * H4).timestamp() * 1000), str(2000 - i * 0.05), str(2005 - i * 0.05), str(1995 - i * 0.05), str(2000 - i * 0.05), "1"]
            for i in range(1300 + 181)]                                 # a slow downtrend: flat, and well clear of both thresholds
    (tmp_path / "candles.json").write_text(json.dumps(rows))
    Database(str(tmp_path / "books.db"))
    Database.close_all_idle()
    if log_lines is not None:
        (tmp_path / "engine-w.log").write_text("".join(log_lines))
    return V.main(["--logs", str(tmp_path), "--bot", BOT, "--db", str(tmp_path / "books.db"), "--candles-json",
                   str(tmp_path / "candles.json"), "--log-utc-offset", "0", *extra], now=now)


def flat_line(bar):
    at = (bar + H4 + dt.timedelta(seconds=20)).strftime("%Y-%m-%d %H:%M:%S,000")
    return f"{at} INFO dewako.bots: bot {BOT} bar {bar.isoformat()}: NO_SIGNAL (no setup)\n"


@pytest.mark.parametrize("logs", [
    None,                                                                # no log file at all
    ["2027-01-01 00:00:00,000 INFO dewako.workers: started\n"],          # a log without any decision
    [flat_line(SINCE - 5 * H4), flat_line(UNTIL + H4)],                  # decisions only outside the interval
])
def test_an_interval_without_logged_candles_reports_all_of_them(tmp_path, capsys, logs):
    assert window_cli(tmp_path, logs, "--qualification") == 2
    text = capsys.readouterr().out
    assert "expected 180 distinct candles" in text and "MISSED 180" in text and "nothing verified" in text
    assert text.count(" MISSED ") >= 180 and "matches the backtest" not in text


def test_a_complete_window_says_so(tmp_path, capsys):
    bars = V.expected_candles(*V.qualification_interval())
    assert window_cli(tmp_path, [flat_line(b) for b in bars], "--qualification") == 3
    text = capsys.readouterr().out
    assert "FINDINGS: none" in text and "EXIT 3: routine" in text
    assert "expected 180 distinct candles" in text and "with a decision line 180" in text and "coverage COMPLETE" in text
    assert "MATCH 180" in text


def test_one_hole_makes_coverage_incomplete_and_not_clean(tmp_path, capsys):
    bars = V.expected_candles(*V.qualification_interval())
    assert window_cli(tmp_path, [flat_line(b) for b in bars if b != bars[90]], "--qualification") == 3
    text = capsys.readouterr().out
    assert "coverage INCOMPLETE" in text and "MISSED 1" in text and "every evaluated candle matches" not in text


def test_an_interim_run_counts_what_has_not_closed(tmp_path, capsys):
    bars = V.expected_candles(*V.qualification_interval())
    assert window_cli(tmp_path, [flat_line(b) for b in bars[:6]], "--qualification", now=bars[5] + H4 + H) == 3
    text = capsys.readouterr().out
    assert "not yet closed 174" in text and "coverage INCOMPLETE" in text


def test_a_wrong_expected_count_stops_the_run(tmp_path, capsys):
    assert window_cli(tmp_path, [], "--since", "2026-12-23T08:00", "--until", "2027-01-22T00:00", "--expect", "180") == 2
    assert "179 distinct candles, not 180" in capsys.readouterr().out


def test_refetched_history_with_a_hole_is_indeterminate(tmp_path):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, E - 1)
    rig.db.close_all_idle()
    candles = [c for i, c in enumerate(rig.candles) if i != E - 100]
    rows, counts = V.verify(V.parse_logs([rig.log_path], BOT), candles, "ETH/USDT", books=V.load_books(rig.db_path, BOT), log_utc_offset=0)
    assert set(counts) == {"INDETERMINATE"}


def test_duplicate_refetched_candles_stop_the_run(tmp_path, capsys):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, E)
    rig.rows = rig.rows + [rig.rows[-1]]
    assert cli(tmp_path, rig, "--db", rig.db_path) == 2
    assert "duplicate candles" in capsys.readouterr().out


def test_laptop_style_local_log_times_without_an_offset_argument(tmp_path, capsys):
    """The laptop writes local time and -Action verify passes no offset."""
    import time
    rig, ups, quiet, out, after = round_trip(tmp_path, clock_of_log=time.localtime)
    rig.run(E - 5, after[-1])
    (tmp_path / "candles.json").write_text(json.dumps(rig.rows))
    rig.db.close_all_idle()
    assert V.main(["--logs", str(tmp_path), "--bot", BOT, "--candles-json", str(tmp_path / "candles.json"), "--db", rig.db_path]) == 3
    text = capsys.readouterr().out
    assert "MISMATCH" not in text.split("summary:")[1].splitlines()[0] and "FINDINGS: none" in text


def test_an_order_behind_only_a_blocked_line_is_not_merely_not_evaluated(tmp_path):
    """NOT_EVALUATED can pass when explained; a filled order with no line saying so must not take that route."""
    rig = Rig(tmp_path, Rows())
    rig.run(E - 5, E)
    bar = rig.candles[E].t.isoformat()
    with open(rig.log_path) as f:
        lines = [x for x in f if f"bar {bar}:" not in x]
    stamp = (rig.candles[E].t + H4 + dt.timedelta(seconds=40)).strftime("%Y-%m-%d %H:%M:%S,000")
    lines.append(f"{stamp} WARNING dewako.bots: bot {BOT} bar {bar}: BLOCKED (market data could not be validated)\n")
    with open(rig.log_path, "w") as f:
        f.writelines(lines)
    by, counts, events = judged(rig)
    assert by[E] == "INDETERMINATE" and any("no log line shows that decision" in e["detail"] for e in of(events, E, "RECORDS"))


def test_a_position_closed_with_no_exit_order_at_all_is_not_a_pass(tmp_path):
    r = Rows()
    quiet = r.flat(1, r.close - 10)[0]
    after = r.flat(2, r.close - 20)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, quiet)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.run(after[0], after[-1])
    sell = "(SELECT id FROM orders WHERE side='SELL')"
    rig.sql(f"DELETE FROM trades WHERE order_id IN {sell}", f"DELETE FROM position_events WHERE order_id IN {sell}",
            f"DELETE FROM order_events WHERE order_id IN {sell}", "DELETE FROM signals WHERE side='SELL'",
            "DELETE FROM execution_intents WHERE intent='EXIT'", "DELETE FROM orders WHERE side='SELL'")
    by, counts, events = judged(rig)
    assert counts.get("INDETERMINATE", 0) >= 1 and "MISMATCH" not in counts


@pytest.mark.parametrize("below_pct, buys", [(0.9, 2), (1.1, 1)])
def test_re_entry_under_the_laptops_price_limit(tmp_path, below_pct, buys):
    """DEWAKO_MAX_PRICE_DEVIATION_PCT is 1.0 on the paper laptop: a second buy needs the price back within 1% of the candle close.
    The attempt is reported either way."""
    r = Rows()
    up = r.up(1)[0]
    rig = Rig(tmp_path, r)
    rig.x.engine.quote_guard = QuoteGuardConfig(max_spread_pct=0.5, max_price_deviation_pct=1.0, max_quote_age_seconds=120.0,
                                                clock_skew_tolerance_seconds=2.0)
    rig.run(E - 5, up)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.tick_again(H + dt.timedelta(minutes=45), price=rig.candles[up].c * (1 - below_pct / 100))
    assert rig.rows_of("SELECT COUNT(*) FROM orders WHERE side='BUY'")[0][0] == buys
    by, counts, events = judged(rig)
    assert by[up] == "MISMATCH" and of(events, up, "STRATEGY")
    assert bool(of(events, up, "EXECUTION")) is (buys == 1)
