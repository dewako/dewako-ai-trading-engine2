"""Cases that must not read as a clean MATCH. Expected answers come from the qualification wording ("evaluated and matching the
backtest"), the Risk Engine's sole authority over size, and the stop-loss rule, not from how verify_decisions.py works.

Synthetic prices, the real bot, temporary databases. Several cases EDIT the records or the log: they test detection, not that the bot
can produce that state."""
import contextlib
import datetime as dt
import io
import json

import pytest

from dewako.backtesting.sim_adapter import SimConfig
from dewako.execution.validation import QuoteGuardConfig
from verify_rig import BOT, E, H4, V, Rig, Rows, never_sell

H = dt.timedelta(hours=1)
TABLES = ("trades", "order_events", "position_events", "risk_reservations", "positions", "orders", "execution_intents")
SELL = "(SELECT id FROM orders WHERE side='SELL')"


def cli(rig, *extra):
    rig.db.close_all_idle()
    (rig.dir / "c.json").write_text(json.dumps(rig.rows))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = V.main(["--logs", str(rig.dir), "--bot", BOT, "--db", rig.db_path, "--candles-json", str(rig.dir / "c.json"),
                     "--log-utc-offset", "0", *extra])
    return rc, out.getvalue()


def round_trip(tmp_path):
    r = Rows()
    r.up(4)
    r.flat(12)
    out = r.add(r.close - 12)
    after = r.flat(3)
    return Rig(tmp_path, r), out, after


def entry(tmp_path, **kw):
    r = Rows()
    r.flat(3)
    return Rig(tmp_path, r, **kw)


def edit_log(rig, old, new):
    with open(rig.log_path) as f:
        text = f.read()
    assert old in text
    with open(rig.log_path, "w") as f:
        f.write(text.replace(old, new))


def forget_the_sale(rig):
    rig.sql(f"DELETE FROM trades WHERE order_id IN {SELL}", f"DELETE FROM order_events WHERE order_id IN {SELL}",
            f"DELETE FROM position_events WHERE order_id IN {SELL}", "DELETE FROM execution_intents WHERE intent='EXIT'",
            "DELETE FROM orders WHERE side='SELL'", "UPDATE positions SET status='OPEN', closed_at=NULL, quantity=0.83741")


def not_clean(rig, index, status):
    by, _ = rig.verify()
    rc, out = cli(rig)
    assert by[index][0] == status, (by[index], out)
    assert rc != 0 and "every evaluated candle matches" not in out
    return by, rc, out


# ------------------------------------------------------------------ controls: these must stay clean
def test_a_clean_round_trip_has_no_finding(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    rc, out = cli(rig)
    assert rc == 3 and "FINDINGS: none" in out and "EXIT 3: routine" in out and "no open item" in out, out
    assert "STRATEGY: no divergence" in out and "EXECUTION: no open item" in out and "EVIDENCE: no contradiction" in out


def test_a_stop_the_candle_reaches_and_the_monitor_sells_has_no_finding(tmp_path):
    r = Rows()
    low = r.add(r.close, l=r.close - 90)
    r.flat(2)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, E)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.run(low, len(r.rows) - 1)
    rc, out = cli(rig)
    assert rc == 3 and "FINDINGS: none" in out and "EXIT 3: routine" in out, out


# ------------------------------------------------------------------ X1b, X2b, X3: the records contradict the log
def test_x1b_executed_entry_with_no_order_is_not_a_match(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E - 1)
    rig.at_close(E, ticks=1)
    rig.sql(*[f"DELETE FROM {t}" for t in TABLES])
    rig.run(E + 1, E + 3)
    _, rc, out = not_clean(rig, E, "INDETERMINATE")
    assert rc == 3 and "EXECUTED but no filled order" in out


def test_x2b_executed_exit_with_no_order_is_not_a_match(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, out_i - 1)
    rig.at_close(out_i, ticks=1)
    forget_the_sale(rig)
    rig.run(after[0], after[-1])
    _, _, out = not_clean(rig, out_i, "INDETERMINATE")
    assert "EXECUTED but no filled order" in out


def test_x3_a_logged_risk_refusal_without_a_refusal_record_is_not_a_match(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E)
    edit_log(rig, ": EXECUTED", ": RISK_REJECTED (cooldown after loss)")
    _, _, out = not_clean(rig, E, "INDETERMINATE")
    assert "no refusal is recorded" in out


def test_a_logged_rejection_without_a_rejected_order_is_not_a_match(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E)
    edit_log(rig, ": EXECUTED", ": REJECTED (x)")
    not_clean(rig, E, "INDETERMINATE")


# ------------------------------------------------------------------ X4, X5: stops the evidence does not support
def test_x4_a_stop_level_reached_without_a_stop_exit_is_not_a_match(tmp_path):
    r = Rows()
    r.flat(1)
    low = r.add(r.close, l=r.close - 90)
    r.flat(2)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, len(r.rows) - 1)                                    # the exit monitor never runs
    _, rc, out = not_clean(rig, low, "UNRESOLVED")
    assert rc == 3 and "stop level" in out and "no stop exit" in out


def test_x5_a_stop_sale_the_candle_never_reaches_is_not_a_match(tmp_path):
    r = Rows()
    q = r.flat(1, r.close - 10)[0]
    after = r.flat(2)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, q)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.run(after[0], after[-1])
    _, rc, out = not_clean(rig, after[0], "UNRESOLVED")              # filed on the candle in which the sale happened
    assert rc == 3 and "NOT reached" in out


def test_known_conservative_flag_stop_level_reached_after_a_strategy_exit_in_the_same_candle(tmp_path):
    """A candle's low does not say when it happened. The position was sold seconds into this candle and the price reached the old
    stop only later, but OHLC cannot show that, so the verifier asks for review instead of guessing."""
    r = Rows()
    r.up(4)
    r.flat(12)
    out_i = r.add(r.close - 12)
    later = r.add(r.close, l=r.close - 300)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, later)
    _, rc, out = not_clean(rig, later, "UNRESOLVED")
    assert rc == 3 and "no stop exit" in out


# ------------------------------------------------------------------ X6, X7: size and stop against the records that authorised them
def test_x6_an_order_larger_than_the_risk_engine_approved_is_not_a_match(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E + 2)
    rig.sql("UPDATE orders SET quantity=quantity*5, filled=filled*5", "UPDATE trades SET quantity=quantity*5",
            "UPDATE positions SET quantity=quantity*5")
    _, _, out = not_clean(rig, E, "INDETERMINATE")
    assert "Risk Engine approved" in out


def test_x7_a_position_stop_that_differs_from_its_signal_is_not_a_match(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E + 2)
    rig.sql("UPDATE positions SET stop_loss=1.0")
    _, _, out = not_clean(rig, E, "INDETERMINATE")
    assert "stop" in out and "signal" in out


def test_a_stop_that_differs_from_the_strategy_rule_is_not_a_match(tmp_path):
    """Signal and position agree with each other, but not with the rule run on the same candles."""
    rig = entry(tmp_path)
    rig.run(E - 5, E + 2)
    rig.sql("UPDATE positions SET stop_loss=1.0", "UPDATE signals SET stop_price=1.0")
    _, _, out = not_clean(rig, E, "INDETERMINATE")
    assert "the strategy rule" in out


@pytest.mark.parametrize("damage,says", [
    ("DELETE FROM trades", "trades"),
    ("UPDATE positions SET quantity=quantity*2", "quantity"),
    ("DELETE FROM risk_decisions", "Risk Engine"),
])
def test_other_broken_records_are_not_a_match(tmp_path, damage, says):
    rig = entry(tmp_path)
    rig.run(E - 5, E + 2)
    rig.sql(damage)
    _, _, out = not_clean(rig, E, "INDETERMINATE")
    assert says in out


# ------------------------------------------------------------------ X9, X11: required exits that did not happen
def test_x9_a_rejected_required_exit_is_not_a_match(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, out_i - 1)
    rig.x.sim.cfg = never_sell(rig.x.sim.cfg)
    rig.run(out_i, after[-1])
    _, rc, out = not_clean(rig, out_i, "UNRESOLVED")
    assert rc == 3 and "required exit" in out


def test_a_rejected_stop_that_fills_on_a_retry_stays_unresolved(tmp_path):
    r = Rows()
    low = r.add(r.close, l=r.close - 90)
    r.flat(2)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, E)
    sim = rig.x.sim.cfg
    rig.x.sim.cfg = never_sell(sim)
    rig.monitor_at(rig.candles[E].c - 80)
    rig.x.sim.cfg = sim
    rig.monitor_at(rig.candles[E].c - 80, after=H + dt.timedelta(minutes=1))
    assert [x for x, in rig.rows_of("SELECT state FROM orders WHERE side='SELL' ORDER BY id")] == ["REJECTED", "FILLED"]
    rig.run(low, len(r.rows) - 1)
    _, rc, out = not_clean(rig, low, "UNRESOLVED")                   # filed on the candle in which the price moved
    assert rc == 3 and "stop exit order" in out


def test_x11_a_required_exit_the_engine_blocked_is_listed_as_unresolved(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, out_i - 1)
    rig.x.engine.quote_guard = QuoteGuardConfig(max_spread_pct=1e-9, max_price_deviation_pct=1.0, max_quote_age_seconds=120.0,
                                                clock_skew_tolerance_seconds=2.0)
    rig.run(out_i, out_i)
    by, _ = rig.verify()
    rc, out = cli(rig)
    assert by[out_i][0] == "NOT_EVALUATED"                            # P4: the status the criteria name is not changed
    assert rc == 3 and "required exit" in out, out


def test_a_required_exit_on_a_candle_the_bot_missed_is_listed_as_unresolved(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, out_i - 1)
    rig.run(after[0], after[-1])
    rc, out = cli(rig)
    assert rc != 0 and "required exit" in out, out


def test_a_missed_exit_candle_is_listed_even_when_a_stop_closed_the_position_afterwards(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, out_i - 1)
    rig.at_close(out_i, ticks=0)                                       # the candle closes and the bot logs nothing
    assert rig.monitor_at(100.0)
    rig.run(after[0], after[-1])
    _, out = cli(rig)
    assert "a required exit was not done" in out, out


def test_each_log_and_record_check_stands_on_its_own(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E)
    with open(rig.log_path) as f:
        line = next(x for x in f if ": EXECUTED" in x)
    with open(rig.log_path, "a") as f:
        f.write(line.replace(": EXECUTED", ": REJECTED (x)"))         # the EXECUTED line and its order stay
    _, rc, out = not_clean(rig, E, "INDETERMINATE")
    assert "no rejected order is recorded" in out


def test_a_filled_order_that_no_line_shows_reaching_the_exchange(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E)
    edit_log(rig, ": EXECUTED", ": BLOCKED (x)")
    _, _, out = not_clean(rig, E, "INDETERMINATE")
    assert "no line shows it reaching the exchange" in out


def test_a_rejected_exit_is_listed_even_when_a_stop_closes_the_position_in_the_same_candle(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, out_i - 1)
    sim = rig.x.sim.cfg
    rig.x.sim.cfg = never_sell(sim)
    rig.run(out_i, out_i)
    rig.x.sim.cfg = sim
    assert rig.monitor_at(100.0)
    rig.run(after[0], after[-1])
    _, out = cli(rig)
    assert "a required exit was refused, rejected or only partly filled" in out, out


def test_a_refused_second_entry_on_a_held_candle_is_put_to_the_owner(tmp_path):
    r = Rows()
    up = r.up(1)[0]
    rig = Rig(tmp_path, r)
    rig.x.engine.quote_guard = QuoteGuardConfig(max_spread_pct=0.5, max_price_deviation_pct=1.0, max_quote_age_seconds=120.0,
                                                clock_skew_tolerance_seconds=2.0)
    rig.run(E - 5, up)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.tick_again(H + dt.timedelta(minutes=45), price=rig.candles[up].c * 0.98)
    _, out = cli(rig)
    assert "ATTEMPTED, no order" in out and "OWNER DECISION" not in out and "ELIGIBILITY: BLOCKED" in out, out


# ------------------------------------------------------------------ T2, T3, X10: the owner's decisions, never silently accepted
@pytest.mark.parametrize("case", ["risk rejection", "delayed fill", "rejected entry"])
def test_entry_outcomes_the_backtest_does_not_have_are_flagged_for_the_owner(tmp_path, case):
    if case == "rejected entry":
        rig = entry(tmp_path, sim=SimConfig(reject_rate=1.0, bar_seconds=14400))
        rig.run(E - 5, E + 3)
    else:
        rig = entry(tmp_path, kill_switch=True)
        rig.run(E - 5, E)
        rig.kill = False
        if case == "delayed fill":
            rig.tick_again(H)
        else:
            rig.run(E + 1, E + 3)
    by, _ = rig.verify()
    rc, out = cli(rig)
    assert by[E][0] == "MATCH"                                        # the decision itself; no acceptance rule is invented
    assert rc == 3 and "OWNER DECISION" in out and "every evaluated candle matches" not in out, out
    assert "ELIGIBILITY: BLOCKED" in out
