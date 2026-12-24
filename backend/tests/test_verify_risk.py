"""scripts/verify_risk.py: order sizes and risk refusals recomputed from records, without the Risk Engine's code. Real bot with the
production sizing headroom, synthetic prices, temporary databases."""
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import verify_risk as K  # noqa: E402

from dewako.backtesting.replay import VirtualClock
from dewako.core import timesource
from dewako.persistence.audit import AuditLog
from dewako.risk.engine import RiskLimits  # noqa: E402
from dewako.risk.limits_store import SIZING_HEADROOM, RiskLimitsStore  # noqa: E402
from test_verify_decisions_counterexamples import entry  # noqa: E402
from verify_rig import BOT, E, H4, Rig, Rows  # noqa: E402


def test_the_scripts_own_constants_still_match_the_risk_engine():
    assert K.HEADROOM == SIZING_HEADROOM
    assert set(K.NEEDED) <= set(RiskLimits().model_dump())


def production_limits(**kw):
    lim = RiskLimits(**kw)
    return lim.model_copy(update={"max_position_pct": lim.max_position_pct * SIZING_HEADROOM,
                                  "max_exposure_pct": lim.max_exposure_pct * SIZING_HEADROOM})


def store_limits(rig, version=None, at=None, raw=None, **kw):
    """A row of the risk_limits history, as the application writes one."""
    cols, extra = ("", "") if version is None else ("version,", f"{version},")
    body = raw if raw is not None else json.dumps(RiskLimits(**kw).model_dump())
    when = (at or rig.candles[0].t).isoformat()
    rig.sql(f"INSERT INTO risk_limits({cols}limits, changed_by, reason, created_at) VALUES ({extra}'{body}','test','','{when}')")


def bought(tmp_path, limits=None, stored=True):
    r = Rows()
    r.flat(2)
    rig = Rig(tmp_path, r, limits=limits or production_limits())
    rig.run(E - 5, E + 2)
    if stored:
        store_limits(rig)
    return rig


def check(rig, capsys, cash=10000.0, start=None, end=None, candles=None, window=None):
    path = rig.dir / "candles.json"
    path.write_text(json.dumps(rig.rows if candles is None else candles))
    if window is None:
        window = ["--window-start", (start or rig.candles[0].t).isoformat(),
                  "--window-end", (end or rig.candles[-1].t + 2 * H4).isoformat()]
    rig.db.close_all_idle()
    rc = K.main(["--db", rig.db_path, "--bot", BOT, "--candles-json", str(path), "--opening-cash", str(cash),
                 "--opening-at", rig.candles[0].t.isoformat(), *window])
    return rc, capsys.readouterr().out


def order_line(out):
    return next(x for x in out.splitlines() if x.startswith("  order "))


def test_a_correct_order_is_within_bounds_and_matches_the_recorded_price(tmp_path, capsys):
    rc, out = check(bought(tmp_path), capsys)
    assert rc == 3 and "limit=VERIFIED" in order_line(out) and "exact=MATCHES RECORDED PRICE" in order_line(out), out
    assert "self-reported" in out


def test_sizing_without_the_production_headroom_is_contradicted(tmp_path, capsys):
    rc, out = check(bought(tmp_path, limits=RiskLimits()), capsys)
    assert rc == 1 and "limit=CONTRADICTED" in order_line(out), out


def test_a_tampered_quantity_is_contradicted_although_the_approval_agrees_with_it(tmp_path, capsys):
    rig = bought(tmp_path)
    rig.sql("UPDATE orders SET quantity=quantity*2", "UPDATE risk_decisions SET quantity=quantity*2")
    rc, out = check(rig, capsys)
    assert rc == 1 and "limit=CONTRADICTED" in order_line(out), out


def test_a_stop_that_differs_from_the_candles_is_contradicted(tmp_path, capsys):
    rig = bought(tmp_path)
    rig.sql("UPDATE signals SET stop_price=stop_price-5")
    rc, out = check(rig, capsys)
    assert rc == 1 and "stored stop differs" in out


def test_without_a_reservation_the_exact_size_is_indeterminate(tmp_path, capsys):
    rig = bought(tmp_path)
    rig.sql("DELETE FROM risk_reservations")
    rc, out = check(rig, capsys)
    assert rc == 3 and "limit=VERIFIED" in order_line(out) and "exact=INDETERMINATE" in order_line(out), out


def test_equity_is_indeterminate_while_another_position_is_open(tmp_path, capsys):
    rig = bought(tmp_path)
    rig.sql("INSERT INTO positions(bot_id,exchange,environment,symbol,side,quantity,status,opened_at,updated_at) "
            f"VALUES ('other','paper','PAPER','BTC/USDT','BUY',1,'OPEN','{rig.candles[1].t.isoformat()}','{rig.candles[1].t.isoformat()}')")
    rc, out = check(rig, capsys)
    assert rc == 3 and "limit=INDETERMINATE" in order_line(out) and "position was open" in out, out


def refused(tmp_path, stored=True):
    """A stopped-out loss, then a breakout while a very long cooldown is running: the Risk Engine refuses it."""
    r = Rows()
    r.flat(1)
    low = r.add(r.close, l=r.close - 90)
    r.flat(25)
    again = r.add(r.close + 60)
    r.flat(1)
    rig = Rig(tmp_path, r, limits=production_limits(cooldown_minutes=10 ** 6))
    rig.run(E - 5, E)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.run(low, len(r.rows) - 1)
    assert rig.rows_of("SELECT COUNT(*) FROM audit_log WHERE action='RISK_REJECTED'")[0][0] > 0
    if stored:
        store_limits(rig, cooldown_minutes=10 ** 6)
    return rig, again


def rewrite_reason(rig, new):
    """The audit log is append-only; this removes that guard in the test database to stand for a record that says something else."""
    rig.sql("DROP TRIGGER audit_log_no_update",
            f"UPDATE audit_log SET metadata=replace(metadata,'cooldown after loss','{new}') WHERE action='RISK_REJECTED'")


def test_a_refusal_the_records_support_is_reproduced_and_clears_nothing(tmp_path, capsys):
    rig, _ = refused(tmp_path)
    rc, out = check(rig, capsys)
    assert rc == 3 and "refusal REPRODUCED" in out and "cooldown after loss" in out, out
    assert "No refusal is cleared" in out


def test_a_reason_the_records_contradict_is_contradicted(tmp_path, capsys):
    rig, _ = refused(tmp_path)
    rewrite_reason(rig, "maximum open positions reached")
    rc, out = check(rig, capsys)
    assert rc == 1 and "refusal CONTRADICTED" in out, out


def test_a_drawdown_refusal_cannot_be_reproduced(tmp_path, capsys):
    rig, _ = refused(tmp_path)
    rewrite_reason(rig, "maximum drawdown reached")
    rc, out = check(rig, capsys)
    assert rc == 3 and "refusal INDETERMINATE" in out and "peak equity history is not stored" in out, out


def test_nothing_to_check_is_not_a_pass(tmp_path, capsys):
    rig = entry(tmp_path)
    rig.run(E - 5, E - 2)
    rc, out = check(rig, capsys)
    assert rc == 2 and "nothing verified" in out


def set_limits(rig, **kw):
    store_limits(rig, **kw)


def test_a_cooldown_refusal_after_the_cooldown_has_passed_is_contradicted(tmp_path, capsys):
    rig, _ = refused(tmp_path)
    set_limits(rig, cooldown_minutes=0)
    rc, out = check(rig, capsys)
    assert rc == 1 and "refusal CONTRADICTED" in out and "no loss within 0 min" in out, out


def test_the_loss_streak_is_counted_from_the_closed_positions(tmp_path, capsys):
    rig, _ = refused(tmp_path)
    rewrite_reason(rig, "maximum consecutive losses reached")
    rc, out = check(rig, capsys)
    assert rc == 1 and "1 losses in a row, limit 4" in out, out
    set_limits(rig, max_consecutive_losses=1)
    rc, out = check(rig, capsys)
    assert rc == 3 and "refusal REPRODUCED" in out, out


def test_a_stop_of_all_trading_is_reproduced_only_from_the_audit_log(tmp_path, capsys):
    rig, _ = refused(tmp_path)
    rewrite_reason(rig, "emergency stop active")
    rc, out = check(rig, capsys)
    assert rc == 3 and "refusal INDETERMINATE" in out, out
    rig.sql("INSERT INTO audit_log(created_at, action, result, correlation_id) VALUES "
            f"('{rig.candles[0].t.isoformat()}','KILL_SWITCH_ENABLED','OK','t')")
    rc, out = check(rig, capsys)
    assert rc == 3 and "refusal REPRODUCED" in out, out


# ------------------------------------------------------------------ one window boundary for every evaluated event
S = dt.timedelta(seconds=1)


def close_of(rig, i):
    return rig.candles[i].t + H4


def test_without_a_window_nothing_is_evaluated(tmp_path, capsys):
    rc, out = check(bought(tmp_path), capsys, window=[])
    assert rc == 2 and "nothing verified" in out


def test_events_before_and_after_the_window_are_counted_but_not_evaluated(tmp_path, capsys):
    rig, again = refused(tmp_path)
    rc, out = check(rig, capsys, end=close_of(rig, again) - S)
    assert "ENTRY ORDERS: 1" in out and "RISK REFUSALS: 0" in out and "OUTSIDE THE WINDOW: 0 order(s), 1 refusal(s)" in out, out
    rc, out = check(rig, capsys, start=close_of(rig, again) - S)
    assert "ENTRY ORDERS: 0" in out and "RISK REFUSALS: 1" in out and "OUTSIDE THE WINDOW: 1 order(s), 0 refusal(s)" in out, out


def test_an_event_belongs_to_its_candle_not_to_the_time_it_was_written(tmp_path, capsys):
    rig, again = refused(tmp_path)                         # the refusal is written after the close of its candle
    rc, out = check(rig, capsys, start=close_of(rig, again))
    assert rc == 2 and "nothing verified" in out, out


def test_a_candle_closing_exactly_at_the_window_end_is_inside(tmp_path, capsys):
    rig, again = refused(tmp_path)
    rc, out = check(rig, capsys, end=close_of(rig, again))
    assert "RISK REFUSALS: 1" in out, out


def test_history_before_the_window_is_still_used_to_judge_what_is_inside(tmp_path, capsys):
    rig, again = refused(tmp_path)
    rc, out = check(rig, capsys, start=close_of(rig, again) - S)
    assert "refusal REPRODUCED" in out, out


def test_the_qualification_option_evaluates_only_the_approved_window(tmp_path, capsys):
    rig, _ = refused(tmp_path)
    rc, out = check(rig, capsys, window=["--qualification"])
    assert rc == 2 and "nothing verified" in out, out


def test_a_refusal_that_cannot_be_placed_on_a_candle_is_not_dropped(tmp_path, capsys):
    rig, again = refused(tmp_path)
    rc, out = check(rig, capsys, candles=rig.rows[:again])
    assert rc == 3 and "refusal INDETERMINATE" in out and "no candle for its signal" in out, out


# ------------------------------------------------------------------ historical risk limits are never substituted
def unestablished(out):
    assert "limit=INDETERMINATE" in order_line(out) and "exact=INDETERMINATE" in order_line(out), out
    assert "limits in force cannot be established" in out, out


def test_no_stored_version_is_not_replaced_by_the_defaults(tmp_path, capsys):
    rc, out = check(bought(tmp_path, stored=False), capsys)
    assert rc == 3
    unestablished(out)


def test_a_version_created_after_the_event_says_nothing_about_it(tmp_path, capsys):
    rig = bought(tmp_path, stored=False)
    store_limits(rig, at=rig.candles[-1].t + 10 * H4)
    rc, out = check(rig, capsys)
    unestablished(out)


def test_a_missing_version_number_around_the_event_is_indeterminate(tmp_path, capsys):
    rig = bought(tmp_path, stored=False)
    store_limits(rig, version=1)
    store_limits(rig, version=3, at=rig.candles[-1].t + 10 * H4)
    rc, out = check(rig, capsys)
    unestablished(out)


def test_a_gap_entirely_before_the_version_in_force_does_not_matter(tmp_path, capsys):
    rig = bought(tmp_path, stored=False)
    store_limits(rig, version=1)
    store_limits(rig, version=3)
    rc, out = check(rig, capsys)
    assert "limit=VERIFIED" in order_line(out), out


def test_an_audited_change_that_the_table_does_not_hold_is_indeterminate(tmp_path, capsys):
    rig = bought(tmp_path)
    changed = json.dumps({"limits": RiskLimits(risk_per_trade_pct=1.0).model_dump()})
    rig.sql("INSERT INTO audit_log(created_at, action, result, correlation_id, metadata) VALUES "
            f"('{rig.candles[1].t.isoformat()}','RISK_LIMITS_CHANGED','OK','t','{changed}')")
    rc, out = check(rig, capsys)
    unestablished(out)


@pytest.mark.parametrize("raw", ['{"risk_per_trade_pct": 0.5}', "not json", "[]"])
def test_an_incomplete_or_unreadable_version_is_not_filled_in(tmp_path, capsys, raw):
    rig = bought(tmp_path, stored=False)
    store_limits(rig, raw=raw)
    rc, out = check(rig, capsys)
    assert rc == 3
    unestablished(out)


def test_versions_written_out_of_time_order_are_indeterminate(tmp_path, capsys):
    rig = bought(tmp_path, stored=False)
    store_limits(rig, at=rig.candles[1].t)
    store_limits(rig, at=rig.candles[0].t)
    rc, out = check(rig, capsys)
    unestablished(out)


def test_a_refusal_that_depends_on_unknown_limits_is_indeterminate(tmp_path, capsys):
    rig, _ = refused(tmp_path, stored=False)
    rc, out = check(rig, capsys)
    assert rc == 3 and "refusal INDETERMINATE" in out and "limits in force cannot be established" in out, out


def test_a_quantity_below_the_range_cannot_be_called_wrong(tmp_path, capsys):
    rig = bought(tmp_path)                                 # the price-deviation setting is not stored, so a wider one is possible
    rig.sql("UPDATE orders SET quantity=quantity/2", "DELETE FROM risk_reservations")
    rc, out = check(rig, capsys)
    assert rc == 3 and "limit=INDETERMINATE" in order_line(out), out


def test_a_recorded_price_beyond_the_scripts_deviation_setting_is_indeterminate(tmp_path, capsys):
    rig = bought(tmp_path)
    ref, price = rig.candles[E].c, rig.candles[E].c * 1.02      # the quantity a bot with a wider setting would have sent at 2% above
    (quantity, held, notional), = rig.rows_of("SELECT o.quantity, v.quantity, v.notional FROM orders o JOIN risk_reservations v ON v.order_id=o.id")
    stop = K.stop_from(rig.candles, E)
    scaled = min(K.lots(quantity * (notional / held - stop) / (price - stop)))
    rig.sql(f"UPDATE orders SET quantity={scaled}", f"UPDATE risk_reservations SET quantity={scaled}, notional={scaled * price}")
    rc, out = check(rig, capsys)
    assert "exact=INDETERMINATE" in order_line(out), out


# ------------------------------------------------------------------ blocking, and decision apart from execution
def test_anything_indeterminate_is_reported_as_blocking(tmp_path, capsys):
    rc, out = check(bought(tmp_path, stored=False), capsys)
    assert "RESULT: INDETERMINATE - blocks automatic qualification" in out, out


def test_a_reproduced_refusal_is_a_completed_decision_that_did_not_execute(tmp_path, capsys):
    rig, _ = refused(tmp_path)
    rc, out = check(rig, capsys)
    text = next(x for x in out.splitlines() if x.startswith("  refusal "))
    assert "decision=COMPLETED" in text and "execution=NOT PASSED" in text, text


def test_limits_written_by_the_application_itself_are_accepted(tmp_path, capsys):
    rig = bought(tmp_path, stored=False)
    with timesource.virtual_time(VirtualClock(rig.candles[0].t)):
        RiskLimitsStore(rig.db, AuditLog(rig.db)).set(RiskLimits(), actor={"username": "test"})
    rc, out = check(rig, capsys)
    assert "limit=VERIFIED" in order_line(out), out
