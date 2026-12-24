"""scripts/verify_risk.py: order sizes and risk refusals recomputed from records, without the Risk Engine's code. Real bot with the
production sizing headroom, synthetic prices, temporary databases."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import verify_risk as K  # noqa: E402

from dewako.risk.engine import RiskLimits  # noqa: E402
from dewako.risk.limits_store import SIZING_HEADROOM  # noqa: E402
from test_verify_decisions_counterexamples import entry  # noqa: E402
from verify_rig import BOT, E, Rig, Rows  # noqa: E402


def production_limits(**kw):
    lim = RiskLimits(**kw)
    return lim.model_copy(update={"max_position_pct": lim.max_position_pct * SIZING_HEADROOM,
                                  "max_exposure_pct": lim.max_exposure_pct * SIZING_HEADROOM})


def bought(tmp_path, limits=None):
    rig = Rig(tmp_path, Rows(), limits=limits or production_limits())
    rig.run(E - 5, E + 2)
    return rig


def check(rig, capsys, cash=10000.0):
    path = rig.dir / "candles.json"
    path.write_text(json.dumps(rig.rows))
    rig.db.close_all_idle()
    rc = K.main(["--db", rig.db_path, "--bot", BOT, "--candles-json", str(path), "--opening-cash", str(cash),
                 "--opening-at", rig.candles[0].t.isoformat()])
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


def refused(tmp_path):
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
    rig.sql("INSERT INTO risk_limits(limits, changed_by, reason, created_at) VALUES "
            f"('{json.dumps(RiskLimits(cooldown_minutes=10 ** 6).model_dump())}','test','','{rig.candles[0].t.isoformat()}')")
    return rig, again


def test_a_refusal_the_records_support_is_reproduced_and_clears_nothing(tmp_path, capsys):
    rig, _ = refused(tmp_path)
    rc, out = check(rig, capsys)
    assert rc == 3 and "refusal REPRODUCED" in out and "cooldown after loss" in out, out
    assert "No refusal is cleared" in out


def test_a_reason_the_records_contradict_is_contradicted(tmp_path, capsys):
    rig, _ = refused(tmp_path)
    rig.sql("UPDATE audit_log SET metadata=replace(metadata,'cooldown after loss','maximum open positions reached') "
            "WHERE action='RISK_REJECTED'")
    rc, out = check(rig, capsys)
    assert rc == 1 and "refusal CONTRADICTED" in out, out


def test_a_drawdown_refusal_cannot_be_reproduced(tmp_path, capsys):
    rig, _ = refused(tmp_path)
    rig.sql("UPDATE audit_log SET metadata=replace(metadata,'cooldown after loss','maximum drawdown reached') "
            "WHERE action='RISK_REJECTED'")
    rc, out = check(rig, capsys)
    assert rc == 3 and "refusal INDETERMINATE" in out and "peak equity history is not stored" in out, out


def test_nothing_to_check_is_not_a_pass(tmp_path, capsys):
    rig = entry(tmp_path)
    rig.run(E - 5, E - 2)
    rc, out = check(rig, capsys)
    assert rc == 2 and "nothing verified" in out
