"""The owner's instructions of 24 Dec 2026 on how verify_decisions.py reports and when it may look clean:
UNRESOLVED and INDETERMINATE block; strategy, execution, risk, evidence and qualification are reported apart; a prohibited re-entry
attempt is evaluated without an order; no timing threshold is invented and nothing is automatically clean until a timing policy is
approved; an explanation for a missed candle does not excuse a missed entry or exit. Real bot, synthetic prices, temporary databases."""
import datetime as dt
import json

import pytest

from dewako.backtesting.sim_adapter import SimConfig
from dewako.execution.validation import QuoteGuardConfig
from test_verify_decisions_counterexamples import cli, entry, round_trip
from dewako.risk.engine import RiskLimits
from verify_rig import E, H4, V, Rig, Rows, never_sell

H = dt.timedelta(hours=1)
STRICT = dict(max_spread_pct=0.5, max_price_deviation_pct=1.0, max_quote_age_seconds=120.0, clock_skew_tolerance_seconds=2.0)


def explained_cli(rig, explanations):
    path = rig.dir / "why.json"
    path.write_text(json.dumps({rig.candles[i].t.isoformat(): text for i, text in explanations.items()}))
    return cli(rig, "--explanations", str(path))


def section(out, start):
    """The line beginning with `start` and the indented lines under it."""
    lines = out.splitlines()
    at = next(i for i, x in enumerate(lines) if x.startswith(start))
    end = next((i for i in range(at + 1, len(lines)) if not lines[i].startswith("  ")), len(lines))
    return "\n".join(lines[at:end])


def outcomes(out, rig, index):
    """The five separate outcomes printed for one candle."""
    return next(x for x in section(out, "OUTCOMES").splitlines() if x.startswith(f"  {rig.candles[index].t:%m-%d %H:%M} "))


# ------------------------------------------------------------------ interim exit 3 is not a finding
def test_a_run_without_findings_is_routine_and_still_not_clean(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    rc, out = cli(rig)
    assert rc == 3
    assert "FINDINGS: none" in out and "EXIT 3: routine" in out and "timing policy is not approved" in out
    assert "ELIGIBILITY: NOT ESTABLISHED" in out and "BLOCKED" not in out


def test_a_finding_blocks_and_is_told_apart_from_routine(tmp_path):
    r = Rows()
    r.flat(1)
    r.add(r.close, l=r.close - 90)
    r.flat(1)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, len(r.rows) - 1)
    rc, out = cli(rig)
    assert rc == 3 and "EXIT 3: routine" not in out
    assert "FINDINGS: 1" in out and "ELIGIBILITY: BLOCKED" in out


def test_there_is_no_approved_timing_policy():
    assert V.TIMING_POLICY is None


# ------------------------------------------------------------------ delayed decisions and fills: reported, not judged
def test_a_late_first_decision_is_reported_with_its_minutes(tmp_path):
    r = Rows()
    r.flat(2)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, E - 1)
    rig.at_close(E, delay=dt.timedelta(hours=3, minutes=50))
    rc, out = cli(rig)
    timing = section(out, "TIMING")
    assert rc == 3 and "no timing limit is approved" in timing and "230 min after the close" in timing
    assert "MISMATCH" not in out and "BLOCKED" not in out


def test_a_fill_recorded_long_after_its_order_is_reported(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E)
    rig.sql(f"UPDATE trades SET created_at='{(rig.candles[E].t + H4 + 3 * H).isoformat()}'")
    _, out = cli(rig)
    assert "filled 180 min after the close" in section(out, "TIMING")


def test_an_entry_filled_after_a_risk_refusal_shows_each_outcome_apart(tmp_path):
    rig = entry(tmp_path, kill_switch=True)
    rig.run(E - 5, E)
    rig.kill = False
    rig.tick_again(H)
    rc, out = cli(rig)
    line = outcomes(out, rig, E)
    for part in ("strategy=OK", "execution=FILLED AFTER REFUSAL", "risk=REFUSED", "evidence=CONSISTENT", "qualification=BLOCKED"):
        assert part in line, line
    assert rc == 3 and "60 min after the close" in section(out, "TIMING")


# ------------------------------------------------------------------ rejected entries, blocked exits
def test_a_rejected_entry_is_a_correct_decision_and_a_failed_execution(tmp_path):
    rig = entry(tmp_path, sim=SimConfig(reject_rate=1.0, bar_seconds=14400))
    rig.run(E - 5, E + 3)
    _, out = cli(rig)
    line = outcomes(out, rig, E)
    for part in ("strategy=OK", "execution=NOT DONE", "risk=NO REFUSAL", "qualification=BLOCKED"):
        assert part in line, line
    assert "EXECUTION: no open item" not in out and "ELIGIBILITY: BLOCKED" in out


def test_a_blocked_exit_is_not_a_judged_decision_and_not_an_execution(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, out_i - 1)
    rig.x.engine.quote_guard = QuoteGuardConfig(**{**STRICT, "max_spread_pct": 1e-9})
    rig.run(out_i, out_i)
    _, out = explained_cli(rig, {out_i: "quotes too wide"})
    line = outcomes(out, rig, out_i)
    for part in ("strategy=NOT JUDGED", "execution=NOT DONE", "qualification=BLOCKED"):
        assert part in line, line
    missed = section(out, "MISSED / NOT_EVALUATED")
    assert "quotes too wide" in missed and "required exit missed" in missed
    assert "ELIGIBILITY: BLOCKED" in out


# ------------------------------------------------------------------ explanations never excuse a missed trade
def test_an_explained_missed_exit_closed_by_a_stop_is_still_a_missed_exit(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, out_i - 1)
    rig.at_close(out_i, ticks=0)
    assert rig.monitor_at(100.0)
    rig.run(after[0], after[-1])
    rc, out = explained_cli(rig, {out_i: "power cut"})
    missed = section(out, "MISSED / NOT_EVALUATED")
    assert "power cut" in missed and "required exit missed" in missed and "does not excuse" in missed
    assert rc == 3 and "ELIGIBILITY: BLOCKED" in out


def test_an_explained_missed_entry_is_still_a_missed_entry(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E - 1)
    rig.run(E + 1, E + 3)
    _, out = explained_cli(rig, {E: "laptop asleep"})
    missed = section(out, "MISSED / NOT_EVALUATED")
    assert "laptop asleep" in missed and "required entry missed" in missed
    assert "ELIGIBILITY: BLOCKED" in out


@pytest.mark.parametrize("explained", [True, False])
def test_a_missed_candle_with_nothing_due_blocks_only_without_an_explanation(tmp_path, explained):
    rig = entry(tmp_path)
    rig.run(E - 5, E)
    rig.run(E + 2, E + 3)
    _, out = explained_cli(rig, {E + 1: "restart"} if explained else {})
    missed = section(out, "MISSED / NOT_EVALUATED")
    assert "no entry or exit was due" in missed
    assert ("restart" in missed) == explained and ("none on record" in missed) != explained
    assert ("ELIGIBILITY: BLOCKED" in out) != explained
    assert "ELIGIBILITY: NOT ESTABLISHED" in out or not explained


def test_an_unreadable_explanation_file_stops_the_run(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E)
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2]")
    rc, out = cli(rig, "--explanations", str(bad))
    assert rc == 2 and "nothing verified" in out


# ------------------------------------------------------------------ re-entry: attempts and trades
@pytest.mark.parametrize("how,says", [("filled", "TRADED"), ("price limit", "ATTEMPTED, no order"), ("risk", "ATTEMPTED, no order")])
def test_a_prohibited_re_entry_is_evaluated_with_or_without_an_order(tmp_path, how, says):
    r = Rows()
    up = r.up(1)[0]
    rig = Rig(tmp_path, r)
    rig.x.engine.quote_guard = QuoteGuardConfig(**STRICT)
    rig.run(E - 5, up)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.kill = how == "risk"
    rig.tick_again(H + dt.timedelta(minutes=45), price=rig.candles[up].c * (0.98 if how == "price limit" else 0.995))
    _, out = cli(rig)
    assert says in section(out, "RE-ENTRY")
    assert "strategy=DIVERGENT" in outcomes(out, rig, up) and "ELIGIBILITY: BLOCKED" in out


def test_a_second_entry_stopped_by_the_duplicate_guard_is_still_listed(tmp_path):
    r = Rows()
    r.add(r.close, l=r.close - 90)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, E)
    assert rig.monitor_at(rig.candles[E].c - 80)
    rig.tick_again(H + dt.timedelta(minutes=45))
    _, out = cli(rig)
    listed = section(out, "RE-ENTRY")
    assert "ATTEMPTED, no order" in listed and "duplicate guard" in listed
    assert "MISMATCH" not in out and "OWNER DECISION" in out


# ------------------------------------------------------------------ stop timing inside a candle
def test_a_stop_level_reached_in_a_candle_held_throughout_says_so(tmp_path):
    r = Rows()
    r.flat(1)
    r.add(r.close, l=r.close - 90)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, len(r.rows) - 1)
    _, out = cli(rig)
    assert "held for the whole candle" in out and "cannot be established" not in out


def test_a_stop_level_reached_in_a_partly_held_candle_says_the_timing_is_unknown(tmp_path):
    r = Rows()
    r.up(4)
    r.flat(12)
    r.add(r.close - 12)
    later = r.add(r.close, l=r.close - 300)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, later)
    _, out = cli(rig)
    assert "held for only part of the candle" in out and "cannot be established" in out


# ------------------------------------------------------------------ what the script does not check
def test_the_report_names_the_checks_it_does_not_make(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E)
    _, out = cli(rig)
    outside = section(out, "NOT CHECKED")
    for words in ("255 minutes", "reconciliation", "sizing", "test-bot"):
        assert words in outside, outside


def test_an_order_over_approval_is_shown_on_its_own_candle_only(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    rig.sql("UPDATE risk_decisions SET quantity=quantity/2 WHERE risk_decision_id IN "
            "(SELECT i.risk_decision_id FROM execution_intents i JOIN orders o ON o.intent_id=i.id WHERE o.side='BUY')")
    _, out = cli(rig)
    assert "risk=APPROVAL VIOLATION" in outcomes(out, rig, E)
    assert "APPROVAL VIOLATION" not in outcomes(out, rig, out_i)


# ------------------------------------------------------------------ a completed decision is not a successful execution
def test_a_refused_entry_is_a_completed_decision_that_still_blocks(tmp_path):
    r = Rows()
    r.flat(1)
    rig = Rig(tmp_path, r, limits=RiskLimits(min_confidence=1.0))
    rig.run(E - 5, E)
    rc, out = cli(rig)
    line = outcomes(out, rig, E)
    assert "decision=COMPLETED" in line and "execution=NOT DONE" in line and "risk=REFUSED" in line, line
    assert "qualification=BLOCKED" in line and rc == 3


def test_a_candle_that_was_never_evaluated_has_no_completed_decision(tmp_path):
    rig = entry(tmp_path)
    rig.run(E - 5, E)
    rig.run(E + 2, E + 3)
    _, out = cli(rig)
    assert "decision=NOT COMPLETED" in outcomes(out, rig, E + 1)


# ------------------------------------------------------------------ a monitor sale counts as execution in its own candle
def test_a_monitor_stop_sale_is_filled_in_the_candle_of_the_sale_and_not_the_next(tmp_path):
    r = Rows()
    low = r.add(r.close, l=r.close - 90)
    after = r.flat(2)
    rig = Rig(tmp_path, r)
    rig.run(E - 5, E)
    assert rig.monitor_at(rig.candles[E].c - 80)                       # sells after E closed, so inside the next candle
    rig.run(low, len(r.rows) - 1)
    _, out = cli(rig, "--verbose")
    assert "execution=FILLED" in outcomes(out, rig, low), out
    assert "execution=NOTHING DUE" in outcomes(out, rig, after[0]), out

