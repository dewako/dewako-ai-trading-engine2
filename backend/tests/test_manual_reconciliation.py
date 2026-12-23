"""Manual closing of paper incidents and of the 'orders' reconciliation flag (dewako/reconciliation/manual.py).
ADMIN only, written justification, consistent paper books, no unresolved order, permanent audit history, nothing automatic."""
import pytest

from dewako.persistence.audit import AuditLog
from dewako.reconciliation.manual import ManualReconciliation, Refused, accounting_problems
from dewako.reconciliation.state import ReconState
from dewako.safety.controller import NotAuthorized
from hardening_helpers import *

WHY = "checked orders, trades and cash against the paper ledger"


class Died(BaseException):
    pass


def _setup():
    """A paper engine with one completed fill, one CRITICAL incident and the orders flag raised: the state nothing cleared before."""
    db, target = tmp_db()
    ad = PaperAdapter()
    ad.set_price("BTC/USDT", 100.0)
    eng, safety = engine_for(db, ad, exchange="paper")
    res = run(eng.execute(decision("s1", entry_price=PAPER_ASK), bot_id="b1", environment="PAPER", exchange="paper", intent="ENTRY"))
    eng.open_incident("ACTIVE_ORDER_MISSING_ON_EXCHANGE", "order gone at the venue", severity="CRITICAL", scope="PAPER:paper",
                      order_id=res.order_id)
    safety.set_reconciliation_required(True, "order state could not be confirmed", by="execution")
    audit = AuditLog(db)
    return db, ad, eng, ManualReconciliation(db, audit, initial_cash=10_000.0, adapter=ad), audit


def _q(db, sql, *args):
    with db.read() as c:
        return [dict(r) for r in c.execute(sql, args)]


def _x(db, sql, *args):
    with db.tx() as c:
        c.execute(sql, args)


def _incident(db):
    return _q(db, "SELECT * FROM incidents ORDER BY id")[0]


def _audit(db, action):
    return _q(db, "SELECT username, result, metadata FROM audit_log WHERE action=? ORDER BY id", action)


def _state(db):
    return ReconState(db).current("orders")


def _unchanged(db):
    assert _incident(db)["status"] == "OPEN" and _state(db) == "RECONCILIATION_REQUIRED"


def test_admin_resolves_the_incident_then_clears_the_flag():
    db, _, _, svc, _ = _setup()
    iid = _incident(db)["id"]
    assert svc.report()["accounting_problems"] == [] and svc.report()["unresolved_orders"] == []
    svc.resolve_incident(iid, ADMIN, WHY, "c1")
    row = _incident(db)
    assert (row["status"], row["resolved_by"], row["resolution"]) == ("RESOLVED", "alice", WHY)
    assert _state(db) == "RECONCILIATION_REQUIRED"                      # resolving an incident never clears the flag by itself
    svc.clear_orders_flag(ADMIN, WHY, "c2")
    assert _state(db) == "HEALTHY"
    assert svc.report()["open_incidents"] == [] and svc.report()["reconciliation"] == []


def test_the_flag_is_not_cleared_while_a_paper_incident_is_open():
    db, _, _, svc, _ = _setup()
    with pytest.raises(Refused, match="still open"):
        svc.clear_orders_flag(ADMIN, WHY)
    _unchanged(db)


@pytest.mark.parametrize("actor", [TRADER, {"user_id": 3, "username": "v", "role": "VIEWER"},
                                   {"user_id": None, "username": "system", "role": "ADMIN"},
                                   {"user_id": None, "username": "AI", "role": "ADMIN"}])
def test_only_a_human_admin_may_resolve_or_clear(actor):
    db, _, _, svc, _ = _setup()
    with pytest.raises(NotAuthorized):
        svc.resolve_incident(_incident(db)["id"], actor, WHY)
    with pytest.raises(NotAuthorized):
        svc.clear_orders_flag(actor, WHY)
    _unchanged(db)
    assert [r["result"] for r in _audit(db, "INCIDENT_RESOLVED")] == ["DENIED"]
    assert [r["result"] for r in _audit(db, "RECONCILIATION_RESOLVED")] == ["DENIED"]


@pytest.mark.parametrize("text", ["", "   ", "short", "x" * 501])
def test_a_written_justification_is_mandatory(text):
    db, _, _, svc, _ = _setup()
    with pytest.raises(ValueError):
        svc.resolve_incident(_incident(db)["id"], ADMIN, text)
    with pytest.raises(ValueError):
        svc.clear_orders_flag(ADMIN, text)
    _unchanged(db)


@pytest.mark.parametrize("sql,expected", [
    ("UPDATE paper_accounts SET cash = cash + 5", "paper cash"),
    ("UPDATE positions SET quantity = quantity * 2", "trades net to"),
    ("UPDATE orders SET filled = filled / 2", "trades add up to"),
    ("UPDATE trades SET position_id = NULL", "in no position"),
    ("UPDATE risk_reservations SET status = 'ACTIVE'", "ACTIVE risk reservation"),
    ("DELETE FROM paper_accounts", "no stored paper cash"),
])
def test_inconsistent_accounting_refuses_both_actions(sql, expected):
    db, _, _, svc, _ = _setup()
    _x(db, sql)
    svc.adapter = None                                                   # the database check alone must find it
    with pytest.raises(Refused, match=expected):
        svc.resolve_incident(_incident(db)["id"], ADMIN, WHY)
    _x(db, "UPDATE incidents SET status='RESOLVED'")                     # so that the flag is refused for the books, not the incident
    with pytest.raises(Refused, match=expected):
        svc.clear_orders_flag(ADMIN, WHY)
    assert _state(db) == "RECONCILIATION_REQUIRED"
    assert [r["result"] for r in _audit(db, "INCIDENT_RESOLVED")] == ["REFUSED"]


@pytest.mark.parametrize("attr", ["cash", "holdings"])
def test_a_running_paper_exchange_that_disagrees_with_the_database_refuses(attr):
    db, ad, _, svc, _ = _setup()
    if attr == "cash":
        ad.cash += 1.0
    else:
        ad.holdings.clear()
    with pytest.raises(Refused, match="running paper exchange"):
        svc.resolve_incident(_incident(db)["id"], ADMIN, WHY)
    _unchanged(db)


def test_a_legacy_trade_without_a_recorded_fee_is_still_consistent():
    db, ad, _, svc, _ = _setup()
    _x(db, "UPDATE trades SET fee = 0, fee_source = 'LEGACY'")
    with db.read() as c:
        assert accounting_problems(c, initial_cash=10_000.0, fee_rate=0.001, adapter=ad) == []


def test_an_unresolved_order_refuses_both_actions():
    db, _, eng, svc, _ = _setup()

    def die(*a, **k):
        raise Died()
    eng._apply_exchange_order = die
    with pytest.raises(Died):
        run(eng.execute(decision("s2", entry_price=PAPER_ASK), bot_id="b2", environment="PAPER", exchange="paper", intent="ENTRY"))
    assert len(svc.report()["unresolved_orders"]) == 1
    with pytest.raises(Refused, match="is unresolved"):
        svc.resolve_incident(_incident(db)["id"], ADMIN, WHY)
    _x(db, "UPDATE incidents SET status='RESOLVED'")
    with pytest.raises(Refused, match="is unresolved"):
        svc.clear_orders_flag(ADMIN, WHY)
    assert _state(db) == "RECONCILIATION_REQUIRED"


@pytest.mark.parametrize("kind", ["EXIT_PROTECTION_UNVERIFIED", "EXIT_BLOCKED_WIDE_SPREAD"])
def test_exit_protection_incidents_are_never_closed_by_hand(kind):
    db, _, _, svc, _ = _setup()
    _x(db, "UPDATE incidents SET kind=?", kind)
    with pytest.raises(Refused, match="exit monitor"):
        svc.resolve_incident(_incident(db)["id"], ADMIN, WHY)
    _unchanged(db)


@pytest.mark.parametrize("scope", ["LIVE:binance", "audit_log", ""])
def test_only_paper_scoped_incidents_can_be_closed(scope):
    db, _, _, svc, _ = _setup()
    _x(db, "UPDATE incidents SET scope=?", scope)
    with pytest.raises(Refused, match="not a paper scope"):
        svc.resolve_incident(_incident(db)["id"], ADMIN, WHY)
    _unchanged(db)


def test_the_flag_is_not_cleared_by_hand_when_a_live_exchange_is_configured():
    db, _, _, svc, _ = _setup()
    svc.resolve_incident(_incident(db)["id"], ADMIN, WHY)
    svc.live_configured = lambda: True
    with pytest.raises(Refused, match="account reconciliation only"):
        svc.clear_orders_flag(ADMIN, WHY)
    assert _state(db) == "RECONCILIATION_REQUIRED"


def test_history_is_kept_and_the_audit_chain_stays_valid():
    db, _, _, svc, audit = _setup()
    before = _incident(db)
    events_before = ReconState(db).events("orders")
    with pytest.raises(Refused):
        svc.clear_orders_flag(ADMIN, "too early: the incident is open")
    svc.resolve_incident(before["id"], ADMIN, WHY)
    svc.clear_orders_flag(ADMIN, WHY)
    after = _incident(db)
    for k in ("id", "kind", "severity", "scope", "order_id", "detail", "created_at"):
        assert after[k] == before[k]                                     # the incident is closed, never rewritten or removed
    events = ReconState(db).events("orders")
    assert events[:len(events_before)] == events_before
    assert [(e["new_state"], e["actor"]) for e in events[len(events_before):]] == [("RECONCILING", "alice"), ("HEALTHY", "alice")]
    assert events[-1]["reason"] == WHY
    assert [r["result"] for r in _audit(db, "RECONCILIATION_RESOLVED")] == ["REFUSED", "OK"]
    ok = _audit(db, "INCIDENT_RESOLVED")[0]
    assert ok["username"] == "alice" and WHY in ok["metadata"] and "order gone at the venue" in ok["metadata"]
    assert audit.verify_chain()["ok"]
    with pytest.raises(Exception, match="append-only"):
        _x(db, "DELETE FROM audit_log")
    with pytest.raises(KeyError):
        svc.resolve_incident(before["id"], ADMIN, "a second attempt")     # a closed incident cannot be re-written
    assert _incident(db)["resolution"] == WHY


def test_an_order_that_goes_wrong_during_clearing_puts_the_flag_back():
    """The engine does not re-raise a flag that is already up, so the service looks again after its commit."""
    db, _, _, svc, _ = _setup()
    svc.resolve_incident(_incident(db)["id"], ADMIN, WHY)
    real, calls = svc._blockers, []

    def late(c):
        calls.append(1)
        return real(c) if len(calls) == 1 else ["order 99 is unresolved (UNKNOWN)"]
    svc._blockers = late
    svc.clear_orders_flag(ADMIN, WHY)
    assert _state(db) == "RECONCILIATION_REQUIRED"


def test_nothing_is_cleared_automatically_and_paper_entry_policy_is_unchanged():
    db, _, eng, svc, _ = _setup()
    svc.report()                                                         # reading changes nothing
    _unchanged(db)
    res = run(eng.execute(decision("s3", entry_price=PAPER_ASK), bot_id="b3", environment="PAPER", exchange="paper", intent="ENTRY"))
    assert res.outcome == "EXECUTED"                                     # this incident kind and the flag never blocked paper entries
    _unchanged(db)


def test_http_routes_are_admin_only_and_resolve_a_real_incident():
    from test_stage1_http import PW, _Env, _client, _need, _target, _users
    _need()
    with _Env():
        with _client(_target()) as c:
            h = _users(c)
            app = c.app.state.application
            app.rt.engine.open_incident("SYNC_RESPONSE_UNTRUSTED", "test", severity="CRITICAL", scope="PAPER:paper")
            app.rt.safety.set_reconciliation_required(True, "test", by="execution")
            rep = c.get("/reconciliation/paper", headers=h["viewer"]).json()
            iid = rep["open_incidents"][0]["id"]
            body = {"justification": WHY}
            for url in (f"/incidents/{iid}/resolve", "/reconciliation/paper/clear-orders-flag"):
                assert c.post(url, json=body).status_code == 401
                assert c.post(url, json=body, headers=h["viewer"]).status_code == 403
                assert c.post(url, json=body, headers=h["trader"]).status_code == 403
                assert c.post(url, json={"justification": "x"}, headers=h["admin"]).status_code == 422
                assert c.post(url, json={}, headers=h["admin"]).status_code == 422
            assert c.post("/reconciliation/paper/clear-orders-flag", json=body, headers=h["admin"]).status_code == 409
            assert c.post("/incidents/999/resolve", json=body, headers=h["admin"]).status_code == 404
            assert c.post(f"/incidents/{iid}/resolve", json=body, headers=h["admin"]).status_code == 200
            assert c.post("/reconciliation/paper/clear-orders-flag", json=body, headers=h["admin"]).status_code == 200
            rep = c.get("/reconciliation/paper", headers=h["viewer"]).json()
            assert rep["open_incidents"] == [] and rep["reconciliation"] == [] and rep["accounting_problems"] == []
