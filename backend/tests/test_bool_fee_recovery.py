"""Recovery of an order whose exchange response carried a boolean fee (owner review, 14 Dec 2026).

Order.fee rejects booleans, so the adapter's parse fails and the engine cannot learn the outcome from that response. These tests use a
venue that really accepted and filled the order (BoolFeeExchange: it keeps the truth and charges its fee to its own cash) and check that
  - the engine keeps the order's identity (the client order id it chose before sending) and the evidence, and never calls it absent;
  - nothing is booked and trading is blocked while the venue's answers cannot be read;
  - once they can be read, the fill is reconstructed from the venue exactly once (restart, retry, duplicate and concurrent reconciliation,
    a crash in the middle of booking), and position and cash agree with the venue exactly;
  - trading resumes only after reconciliation is clean and a human has closed the incident (and re-enabled live if it was blocked);
  - a venue that never stops sending a boolean leaves the order unresolved and trading blocked, with the venue's quantities on record.
Runs on SQLite, and on PostgreSQL in the PostgreSQL CI jobs (tmp_db)."""
import asyncio

import pytest

from bool_fee_venue import RATE, BoolFeeExchange
from dewako.execution import positions as P
from dewako.reconciliation.service import ReconciliationService
from dewako.risk.state import RiskStateStore
from dewako.safety.controller import LiveSwitch
from hardening_helpers import ADMIN, FAKE_LIVE_ASK, decision, engine_for, make_live_ready, run, tmp_db

MSG = "fee must be a number or null, not a boolean"


def setup(mode):
    db = tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    venue = BoolFeeExchange(mode)
    eng, safety = engine_for(db, venue)
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    first = run(ReconciliationService(db, safety, eng).run("fake"))       # the balance baseline before the order
    assert first["state"] == "HEALTHY"
    r = run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    return db, venue, eng, safety, r


def restart(db, venue, eng):
    """A new process on the same database: a fresh engine and safety controller; nothing in memory survives."""
    eng2, safety2 = engine_for(db, venue)
    eng2.exchange_ids = dict(eng.exchange_ids)
    return eng2, safety2


def rows(db, q, *a):
    with db.read() as c:
        return [dict(r) for r in c.execute(q, a)]


def trades(db):
    return [(t["quantity"], t["price"], t["fee"], t["fee_source"]) for t in rows(db, "SELECT * FROM trades ORDER BY id")]


def assert_books_match_venue(db, venue):
    """Our books explain the venue exactly: base asset = our position, quote cash = start - notional - fees we booked."""
    base, usdt = venue._net()
    pos = rows(db, "SELECT quantity FROM positions WHERE status<>'CLOSED'")
    assert abs(sum(p["quantity"] for p in pos) - base) < 1e-12
    t = rows(db, "SELECT side, quantity, price, fee FROM trades")
    spent = sum((1 if x["side"] == "BUY" else -1) * x["quantity"] * x["price"] + x["fee"] for x in t)
    assert abs(venue.initial_usdt - spent - usdt) < 1e-9, (venue.initial_usdt, spent, usdt)
    assert abs(sum(x["fee"] for x in t) - sum(venue.fee_of(o) for o in venue.store.values())) < 1e-12


def next_order(eng, sid):
    return run(eng.execute(decision(sid, qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))


# ------------------------------------------------------------------------------------------------ while the fee cannot be read
@pytest.mark.parametrize("mode", ["ok", "partial"])
def test_identity_and_evidence_are_kept_and_nothing_is_booked(mode):
    db, venue, eng, safety, r = setup(mode)
    assert r.outcome == "UNRESOLVED" and r.state == "RECONCILING"
    (o,) = rows(db, "SELECT * FROM orders")
    assert o["client_order_id"] in venue.store and venue.store[o["client_order_id"]].filled > 0   # the venue holds it, under our id
    assert o["state"] == "RECONCILING" and o["filled"] == 0 and o["exchange_order_id"] is None
    assert trades(db) == [] and rows(db, "SELECT * FROM positions") == []
    ev = rows(db, "SELECT event_type, error FROM order_events WHERE order_id=? ORDER BY id", o["id"])
    assert [e["event_type"] for e in ev if e["event_type"] in ("OUTCOME_UNKNOWN", "RECONCILE_START", "RECONCILE_INCONCLUSIVE")] == \
        ["OUTCOME_UNKNOWN", "RECONCILE_START", "RECONCILE_INCONCLUSIVE"]
    assert all(MSG in (e["error"] or "") for e in ev if e["event_type"] in ("OUTCOME_UNKNOWN", "RECONCILE_INCONCLUSIVE"))
    assert not any(e["event_type"] == "CONFIRMED_ABSENT" for e in ev)
    (a,) = rows(db, "SELECT metadata FROM audit_log WHERE action='ORDER_UNKNOWN'")
    assert MSG in str(a["metadata"])
    assert [x[0] for x in venue.responses] == ["create_order", "get_order"] and all(x[2] is True for x in venue.responses)
    assert next_order(eng, "blocked").outcome == "BLOCKED" and venue.create_calls == 1


# ------------------------------------------------------------------------------------------------ recovery once the answers can be read
@pytest.mark.parametrize("mode", ["ok", "partial"])
def test_recovery_after_restart_reconstructs_the_fill_once_and_reconciles(mode):
    db, venue, eng, safety, r = setup(mode)
    eng, safety = restart(db, venue, eng)
    assert [x.outcome for x in run(eng.recover("LIVE"))] == ["UNRESOLVED"]          # still unreadable after the restart
    eng, safety = restart(db, venue, eng)
    run(eng.recover("LIVE"))                                                       # 3rd inconclusive attempt: incident
    (inc,) = rows(db, "SELECT * FROM incidents WHERE status='OPEN'")
    assert inc["kind"] == "ORDER_UNRESOLVED" and inc["severity"] == "CRITICAL"
    assert trades(db) == []

    venue.bool_fee = False                                                         # the venue's answers can be read again
    eng, safety = restart(db, venue, eng)
    first = run(eng.recover("LIVE"))
    half = 0.5 * 100.0 * RATE
    if mode == "ok":
        assert [(x.outcome, x.state) for x in first] == [("EXECUTED", "FILLED")]
        want = [(1.0, 100.0, 0.1, "REPORTED")]
    else:
        assert [(x.outcome, x.state) for x in first] == [("EXECUTED", "PARTIALLY_FILLED")]
        assert trades(db) == [(0.5, 100.0, half, "REPORTED")]
        assert_books_match_venue(db, venue)
        venue.complete(next(iter(venue.store)))                                    # the rest fills on the venue later
        assert [(x.outcome, x.state) for x in run(eng.recover("LIVE"))] == [("EXECUTED", "FILLED")]
        want = [(0.5, 100.0, half, "REPORTED"), (0.5, 100.0, half, "REPORTED")]
    assert trades(db) == want
    (o,) = rows(db, "SELECT * FROM orders")
    assert o["state"] == "FILLED" and o["filled"] == 1.0 and o["exchange_order_id"] == venue.store[o["client_order_id"]].exchange_order_id
    assert_books_match_venue(db, venue)

    for _ in range(2):                                                             # duplicate recovery, in this and a new process
        assert run(eng.recover("LIVE")) == []
        assert run(eng.reconcile_order(o["id"])).outcome == "UNRESOLVED"           # not in an unresolved state: nothing applied
        eng, safety = restart(db, venue, eng)
    assert trades(db) == want and venue.create_calls == 1                         # never resent

    # Still blocked: the order is settled but nothing has said the account agrees yet.
    assert next_order(eng, "too-early").outcome == "BLOCKED"
    rec = ReconciliationService(db, safety, eng)
    res = run(rec.run("fake"))
    assert (res["result"], res["state"], res["findings"]) == ("OK", "HEALTHY", [])
    assert run(rec.run("fake"))["state"] == "HEALTHY"                              # a duplicate run changes nothing
    assert trades(db) == want
    blocked = next_order(eng, "incident-open")
    assert blocked.outcome == "BLOCKED" and "incident" in blocked.detail               # a human must still close the incident
    safety.resolve_incident(inc["id"], ADMIN, "venue answered with a boolean fee; fill confirmed on the venue and booked once")
    if safety.live_switch() is not LiveSwitch.ENABLED:
        safety.enable_live(ADMIN)
    ok = next_order(eng, "after")
    assert (ok.outcome, ok.state) == ("EXECUTED", "FILLED" if mode == "ok" else "PARTIALLY_FILLED"), ok.detail


def test_two_reconciliations_at_once_book_the_fill_once():
    db, venue, eng, safety, r = setup("ok")
    venue.bool_fee = False
    eng2, _ = restart(db, venue, eng)

    async def both():
        return await asyncio.gather(eng.reconcile_order(r.order_id), eng2.reconcile_order(r.order_id))
    outcomes = sorted(x.outcome for x in run(both()))
    assert outcomes == ["EXECUTED", "UNRESOLVED"]
    assert trades(db) == [(1.0, 100.0, 0.1, "REPORTED")]
    assert_books_match_venue(db, venue)


def test_a_crash_while_booking_the_recovered_fill_leaves_nothing_half_done(monkeypatch):
    db, venue, eng, safety, r = setup("ok")
    venue.bool_fee = False

    def killed(self, *a, **k):
        raise RuntimeError("process killed mid-transaction")
    monkeypatch.setattr(P.PositionStore, "open_or_add", killed)
    with pytest.raises(RuntimeError):
        run(eng.recover("LIVE"))
    monkeypatch.undo()
    (o,) = rows(db, "SELECT state, filled FROM orders")
    assert (o["state"], o["filled"]) == ("RECONCILING", 0) and trades(db) == [] and rows(db, "SELECT * FROM positions") == []
    eng, safety = restart(db, venue, eng)
    assert [(x.outcome, x.state) for x in run(eng.recover("LIVE"))] == [("EXECUTED", "FILLED")]
    assert trades(db) == [(1.0, 100.0, 0.1, "REPORTED")]
    assert_books_match_venue(db, venue)


def test_a_reconciliation_run_while_unreadable_keeps_trading_blocked_until_people_act():
    """A full reconciliation during the bad period sees the venue's fill (fill_missing_locally, position_unexpected): the balance
    comparison is deferred (books behind), not reported. After recovery the books match the venue exactly and the next run is clean; the
    one finding that was true during the period (fill_missing_locally, human-only) waits for an ADMIN; then the incident and live."""
    db, venue, eng, safety, r = setup("ok")
    bad = run(ReconciliationService(db, safety, eng).run("fake"))
    assert sorted(f["type"] for f in bad["findings"]) == ["balance_check_deferred", "fill_missing_locally", "position_unexpected",
                                                         "unresolved_order"]
    assert [f["exchange"] for f in bad["findings"] if f["type"] == "fill_missing_locally"] == [1.0]   # the venue's quantity, on record
    assert safety.live_switch() is LiveSwitch.BLOCKED
    venue.bool_fee = False
    eng, safety = restart(db, venue, eng)
    run(eng.recover("LIVE"))
    assert trades(db) == [(1.0, 100.0, 0.1, "REPORTED")]
    assert_books_match_venue(db, venue)
    rec = ReconciliationService(db, safety, eng)
    res = run(rec.run("fake"))
    assert (res["result"], res["findings"], res["state"]) == ("OK", [], "RECONCILIATION_REQUIRED")      # one human-only finding open
    assert next_order(eng, "blocked").outcome == "BLOCKED"
    (f,) = rec.open_findings("exchange:fake")
    assert f["finding_type"] == "fill_missing_locally"
    rec.resolve_finding(f["id"], ADMIN, "checked on the venue: the order filled once and is now booked once")
    assert run(rec.run("fake"))["state"] == "HEALTHY" and trades(db) == [(1.0, 100.0, 0.1, "REPORTED")]
    assert next_order(eng, "incident").outcome == "BLOCKED"
    for inc in rows(db, "SELECT id FROM incidents WHERE status='OPEN'"):
        safety.resolve_incident(inc["id"], ADMIN, "venue answered with a boolean fee; fill confirmed and booked once")
    assert next_order(eng, "live-off").outcome == "BLOCKED"                       # live was switched off by the failed run
    safety.enable_live(ADMIN)
    ok = next_order(eng, "after")
    assert (ok.outcome, ok.state) == ("EXECUTED", "FILLED"), ok.detail


# ------------------------------------------------------------------------------------------------ a venue that keeps sending a boolean
def test_a_venue_that_keeps_sending_a_boolean_leaves_the_order_unresolved_and_trading_blocked():
    db, venue, eng, safety, r = setup("ok")
    for _ in range(4):
        eng, safety = restart(db, venue, eng)
        assert [x.outcome for x in run(eng.recover("LIVE"))] == ["UNRESOLVED"]
    res = run(ReconciliationService(db, safety, eng).run("fake"))
    f = {x["type"]: x for x in res["findings"]}
    assert f["fill_missing_locally"]["exchange"] == 1.0 and f["position_unexpected"]["exchange"] == 1.0
    assert res["state"] == "RECONCILIATION_REQUIRED"
    states = {x["scope"]: x["state"] for x in rows(db, "SELECT scope, state FROM reconciliation_state")}
    assert states == {"exchange:fake": "RECONCILIATION_REQUIRED", "orders": "RECONCILIATION_REQUIRED"}   # two independent blocks
    (o,) = rows(db, "SELECT state, filled FROM orders")
    assert o == {"state": "RECONCILING", "filled": 0.0} and trades(db) == []
    assert rows(db, "SELECT COUNT(*) AS n FROM order_events WHERE event_type='CONFIRMED_ABSENT'")[0]["n"] == 0
    assert rows(db, "SELECT kind FROM incidents WHERE status='OPEN'") == [{"kind": "ORDER_UNRESOLVED"}]
    assert run(eng.retry(r.order_id)).outcome == "BLOCKED" and next_order(eng, "x").outcome == "BLOCKED"
    assert venue.create_calls == 1                                                 # never resent: no second order on the venue
