"""verify_decisions.py against decisions the real bot made (see verify_rig). Synthetic prices only."""
import datetime as dt
import json

import pytest

from dewako.backtesting.sim_adapter import SimConfig
from dewako.strategies.dewako_eth import DewakoETH
from dewako.strategies.helpers import make_exit
from verify_rig import BOT, E, H4, UTC, V, Rig, Rows, never_sell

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
    assert by[out][0] == "MATCH" and "REJECTED" in by[out][1]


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


def test_command_line_passes_a_correct_round_trip(tmp_path, capsys):
    rig, ups, quiet, out, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    assert cli(tmp_path, rig, "--db", rig.db_path) == 0
    assert "every evaluated candle matches" in capsys.readouterr().out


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
    assert cli(tmp_path, rig, "--db", rig.db_path, "--until", until) == 0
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
    assert cli(tmp_path, rig, "--db", rig.db_path, "--since", since) == 0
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
