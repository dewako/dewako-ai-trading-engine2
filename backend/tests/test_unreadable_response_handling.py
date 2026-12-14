"""Owner review, 14 Dec 2026 (second round on the boolean-fee recovery path).

1. Balance baseline: a reconciliation run while DEWAKO's books lag the exchange (an unresolved order, fills not booked yet) neither
   compares balances nor becomes the baseline; repeated runs during and after produce no false balance mismatch when the venue and
   the books agree, and a change the books do NOT explain is still reported once they have caught up.
2. Evidence: when an exchange answer cannot be parsed, its sanitised raw content is kept (order events, audit, findings); secrets never.
3. Labels: an unparsable answer from a reachable exchange is INVALID_RESPONSE / exchange_response_invalid, never "unreachable".
4. Blocking: an unresolved order keeps trading blocked until a valid reconciliation and an authorised incident resolution.
Runs on SQLite, and on PostgreSQL in the PostgreSQL CI jobs (tmp_db)."""
import json
import math

import pytest

from bool_fee_venue import BoolFeeExchange
from dewako.core.types import Order
from dewako.exchanges.base import InvalidExchangeResponse, classify_error
from dewako.exchanges.contract import RESPONSE_EVIDENCE_LIMIT, RetryClass, normalize_error, parse_order, sanitize_response
from dewako.reconciliation.service import ReconciliationService
from dewako.risk.state import RiskStateStore
from dewako.safety.controller import LiveSwitch, NotAuthorized
from hardening_helpers import ADMIN, FAKE_LIVE_ASK, FakeLive, decision, engine_for, make_live_ready, run, tmp_db

SECRETS = ("FAKE-KEY-0123456789", "FAKEsig9f8e7d", "FAKE-lk-0123456789")


def setup(mode="ok"):
    db = tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    venue = BoolFeeExchange(mode)
    eng, safety = engine_for(db, venue)
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    rec = ReconciliationService(db, safety, eng)
    assert run(rec.run("fake"))["state"] == "HEALTHY"                            # the settled baseline before the order
    r = run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert (r.outcome, r.state) == ("UNRESOLVED", "RECONCILING")
    return db, venue, eng, safety, rec, r


def rows(db, q, *a):
    with db.read() as c:
        return [dict(x) for x in c.execute(q, a)]


def baselines(db):
    return [(x["taken_at"], x["asset"], x["total"]) for x in rows(db, "SELECT taken_at, asset, total FROM account_snapshots "
                                                                       "WHERE source='EXCHANGE' ORDER BY taken_at, asset")]


def types(res):
    return sorted(f["type"] for f in res["findings"])


def next_order(eng, sid):
    return run(eng.execute(decision(sid, qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))


def stored_text(db):
    """Every text the database holds that could carry evidence."""
    out = []
    for q in ("SELECT exchange_response, error FROM order_events", "SELECT metadata FROM audit_log",
              "SELECT detail FROM reconciliation_findings", "SELECT findings FROM reconciliation_runs", "SELECT detail FROM incidents"):
        out += [str(v) for r in rows(db, q) for v in r.values() if v is not None]
    return "\n".join(out)


# ================================================================================================ 1. balance baseline
def test_repeated_runs_during_and_after_an_unresolved_order_report_no_false_balance_mismatch():
    db, venue, eng, safety, rec, r = setup("ok")
    base = baselines(db)
    for _ in range(3):                                                             # repeated runs while the fee is unreadable
        res = run(rec.run("fake"))
        assert "balance_unexplained" not in types(res), res["findings"]
        (d,) = [f for f in res["findings"] if f["type"] == "balance_check_deferred"]
        assert d["reasons"] == [f"order {r.order_id} unresolved", f"order {r.order_id}: exchange fills 1.0 > booked 0.0"]
        assert d["exchange_balances"] == {"BTC": 1.0, "USDT": 99899.9}             # what the venue showed, kept as evidence
        assert baselines(db) == base                                              # not stored as a baseline
        assert res["state"] == "RECONCILIATION_REQUIRED"
    venue.bool_fee = False
    run(eng.recover("LIVE"))                                                       # the fill is booked now
    after = [run(rec.run("fake")) for _ in range(3)]                               # repeated runs after
    for res in after:
        assert res["result"] == "OK" and res["findings"] == [], res["findings"]   # compared with the settled baseline: it agrees
    assert baselines(db)[-2:] == [(baselines(db)[-1][0], "BTC", 1.0), (baselines(db)[-1][0], "USDT", 99899.9)]
    # Only the finding that was TRUE during the period is left, for a person to acknowledge (no balance finding at all):
    assert [f["finding_type"] for f in rec.open_findings("exchange:fake")] == ["fill_missing_locally"]
    (f,) = rec.open_findings("exchange:fake")
    rec.resolve_finding(f["id"], ADMIN, "venue fill seen while the fee was unreadable; booked once after the adapter answered validly")
    assert run(rec.run("fake"))["state"] == "HEALTHY"
    assert all("balance_unexplained" not in str(x["findings"]) for x in rows(db, "SELECT findings FROM reconciliation_runs"))


def test_fills_booked_late_on_a_settled_order_do_not_look_unexplained():
    """Partial: recovery books half; the venue fills the rest; a run before the engine syncs it sees exchange fills > booked."""
    db, venue, eng, safety, rec, r = setup("partial")
    venue.bool_fee = False
    run(eng.recover("LIVE"))
    assert rows(db, "SELECT state, filled FROM orders") == [{"state": "PARTIALLY_FILLED", "filled": 0.5}]
    assert run(rec.run("fake"))["findings"] == []                                 # settled: compared, agrees, baseline taken
    venue.complete(next(iter(venue.store)))
    res = run(rec.run("fake"))                                                    # books behind: not yet synced
    assert "balance_unexplained" not in types(res)
    (d,) = [f for f in res["findings"] if f["type"] == "balance_check_deferred"]
    assert d["reasons"] == [f"order {r.order_id}: exchange fills 1.0 > booked 0.5"]
    run(eng.recover("LIVE"))                                                       # sync books the second half
    for _ in range(2):
        res = run(rec.run("fake"))
        assert res["result"] == "OK" and res["findings"] == [], res["findings"]


def test_a_change_the_books_do_not_explain_is_still_reported_once_they_catch_up():
    db, venue, eng, safety, rec, r = setup("ok")
    venue.initial_usdt -= 50.0                                                     # a withdrawal nobody booked, during the period
    res = run(rec.run("fake"))
    assert "balance_unexplained" not in types(res) and "balance_check_deferred" in types(res)
    venue.bool_fee = False
    run(eng.recover("LIVE"))
    res = run(rec.run("fake"))
    (u,) = [f for f in res["findings"] if f["type"] == "balance_unexplained"]
    assert u["asset"] == "USDT" and abs(u["after"] - u["before"] - (-150.1)) < 1e-9 and u["explained_by_our_fills"] == -100.0


def test_the_exchanges_own_balance_consistency_is_still_checked_while_deferred():
    db, venue, eng, safety, rec, r = setup("ok")
    from dewako.exchanges.base import AccountBalance

    async def broken():
        return [AccountBalance("USDT", 100.0, 90.0, 0.0)]                         # available + locked != total
    venue.get_account_snapshot = broken
    res = run(rec.run("fake"))
    assert {"balance_check_deferred", "balance_inconsistent"} <= set(types(res))


# ================================================================================================ 2. evidence
@pytest.mark.parametrize("mode", ["ok", "partial"])
def test_the_unparsable_answer_is_kept_sanitised_in_order_events_and_audit(mode):
    db, venue, eng, safety, rec, r = setup(mode)
    ev = rows(db, "SELECT event_type, error, exchange_response FROM order_events WHERE event_type IN ('OUTCOME_UNKNOWN','RECONCILE_INCONCLUSIVE') ORDER BY id")
    assert [e["event_type"] for e in ev] == ["OUTCOME_UNKNOWN", "RECONCILE_INCONCLUSIVE"]
    for e, op in zip(ev, ("create_order", "get_order")):
        assert e["error"].startswith(f"INVALID_RESPONSE ({op}): fee: Value error, fee must be a number or null, not a boolean")
        kept = json.loads(e["exchange_response"])
        o = venue.store[kept["clientOrderId"]]
        assert kept["commission"] is True and kept["executedQty"] == str(o.filled) and kept["orderId"] == o.exchange_order_id
        assert kept["request"]["apiKey"] == "[redacted]" and kept["request"]["listenKey"] == "[redacted]"
        assert kept["request"]["headers"] == {"X-MBX-APIKEY": "[redacted]"}
        assert "signature=***" in kept["request"]["url"]
    audits = [a["metadata"] if isinstance(a["metadata"], dict) else json.loads(a["metadata"])
              for a in rows(db, "SELECT metadata FROM audit_log WHERE action='EXCHANGE_RESPONSE_INVALID' ORDER BY id")]
    assert [a["error"].split(":")[0] for a in audits] == ["INVALID_RESPONSE (create_order)", "INVALID_RESPONSE (get_order)"]
    assert all(a["response"]["commission"] is True and a["response"]["request"]["apiKey"] == "[redacted]" for a in audits)
    text = stored_text(db)
    assert not any(s in text for s in SECRETS), [s for s in SECRETS if s in text]


def test_an_adapter_that_does_not_use_parse_order_still_leaves_evidence():
    """A bare pydantic ValidationError (no raw answer available): where and why it failed is kept, never the input value."""
    class Bare(FakeLive):
        async def create_order(self, req):
            self.store[req.client_order_id] = self._order(req)
            return Order.model_validate({**self.store[req.client_order_id].model_dump(), "fee": True})
    db = tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    ad = Bare("ok")
    eng, safety = engine_for(db, ad)
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    (e,) = rows(db, "SELECT error, exchange_response FROM order_events WHERE event_type='OUTCOME_UNKNOWN'")
    assert e["error"].startswith("INVALID_RESPONSE: ")
    assert json.loads(e["exchange_response"]) == {"validation_errors": [
        {"loc": ["fee"], "type": "value_error", "msg": "Value error, fee must be a number or null, not a boolean (True)", "input_type": "bool"}]}


def test_sanitize_response_bounds_and_cleans_anything():
    nested = {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": 1}}}}}}}}
    raw = {"apiKey": "k", "Signature": "s", "auth_token": "t", "url": "x?signature=abc&timestamp=1", "nan": float("nan"),
           "inf": float("-inf"), "when": __import__("datetime").datetime(2026, 12, 14), "blob": b"\xff\xfeok", "deep": nested,
           "many": list(range(80)), "keys": {str(i): i for i in range(120)}, "long": "x" * 5000}
    out = sanitize_response(raw, limit=10**9)
    assert out["apiKey"] == out["Signature"] == out["auth_token"] == "[redacted]"
    assert out["url"] == "x?signature=***" and out["nan"] == "nan" and out["inf"] == "-inf"
    assert out["when"] == "2026-12-14 00:00:00" and out["blob"].endswith("ok") and len(out["long"]) == 1000
    assert out["many"][-1] == "[truncated: 30 more items]" and len(out["many"]) == 51
    assert out["keys"]["[truncated]"] == "20 more keys" and "[truncated: nested too deep]" in json.dumps(out)
    assert sanitize_response(out, limit=10**9) == out                              # idempotent
    json.dumps(out, allow_nan=False)                                               # always strict JSON
    assert sanitize_response(raw) == out                                          # about 3 KB after the per-field limits: kept whole
    big = {"apiKey": "FAKE-KEY-0123456789", "pages": ["y" * 1000] * 10}
    capped = sanitize_response(big)
    assert capped["truncated"] is True and capped["length"] > RESPONSE_EVIDENCE_LIMIT and len(capped["head"]) == RESPONSE_EVIDENCE_LIMIT
    assert "FAKE-KEY" not in json.dumps(capped) and sanitize_response(capped) == capped
    assert sanitize_response(None) is None and sanitize_response(1.5) == 1.5 and not math.isnan(sanitize_response(0.0))


# ================================================================================================ 3. labels
def test_classification_of_an_invalid_response():
    with pytest.raises(InvalidExchangeResponse) as e:
        parse_order({"fee": True}, operation="create_order", raw={"commission": True, "apiKey": "x"})
    assert e.value.operation == "create_order" and e.value.evidence == {"commission": True, "apiKey": "[redacted]"}
    assert classify_error(e.value) == "INVALID_RESPONSE"
    n = normalize_error(e.value, operation="create_order", adapter="fake")
    assert (n.code, n.outcome_known, n.retry) == ("INVALID_RESPONSE", False, RetryClass.RECONCILE_FIRST)   # never final for a write


def test_a_reconciliation_run_tells_an_unparsable_answer_from_an_unreachable_exchange():
    db, venue, eng, safety, rec, r = setup("partial")                              # the partial order is listed as open: unparsable
    res = run(rec.run("fake"))
    (f,) = res["findings"]
    assert (res["result"], res["state"], f["type"], f["operation"]) == ("ERROR", "FAILED", "exchange_response_invalid", "get_open_orders")
    assert f["response"]["commission"] is True and f["response"]["request"]["apiKey"] == "[redacted]"
    reason = rows(db, "SELECT reason FROM reconciliation_state WHERE scope='exchange:fake'")[0]["reason"]
    assert reason == "the exchange answered with a response DEWAKO could not parse"
    venue.get_fails = True                                                         # now truly unreachable
    res = run(rec.run("fake"))
    (f,) = res["findings"]
    assert (f["type"], f["operation"], f["detail"]) == ("exchange_unreachable", "get_open_orders", "ExchangeError")
    assert rows(db, "SELECT reason FROM reconciliation_state WHERE scope='exchange:fake'")[0]["reason"] == "could not read the exchange"
    ev = rows(db, "SELECT error, exchange_response FROM order_events WHERE event_type='RECONCILE_INCONCLUSIVE' ORDER BY id")
    assert ev[-1]["error"].startswith("ExchangeError: ") and ev[-1]["exchange_response"] is None     # unreachable: nothing to keep
    assert all(x["error"].startswith("INVALID_RESPONSE (get_order)") for x in ev[:-1])


def test_an_unparsable_sync_answer_blocks_like_an_untrusted_one_and_unreachable_still_leaves_it():
    db, venue, eng, safety, rec, r = setup("partial")
    venue.bool_fee = False
    run(eng.recover("LIVE"))
    rec2 = run(rec.run("fake"))
    assert rec2["state"] in ("RECONCILIATION_REQUIRED", "HEALTHY")
    venue.get_fails = True
    assert [(x.outcome, x.state) for x in run(eng.sync_active_orders("LIVE"))] == [("UNRESOLVED", "PARTIALLY_FILLED")]   # unreachable
    venue.get_fails, venue.bool_fee = False, True
    assert [(x.outcome, x.state) for x in run(eng.sync_active_orders("LIVE"))] == [("UNRESOLVED", "UNKNOWN")]           # invalid
    (e,) = rows(db, "SELECT error, exchange_response FROM order_events WHERE event_type='SYNC_UNTRUSTED_RESPONSE'")
    assert e["error"].startswith("INVALID_RESPONSE (get_order)") and json.loads(e["exchange_response"])["commission"] is True
    assert "SYNC_RESPONSE_UNTRUSTED" in [x["kind"] for x in rows(db, "SELECT kind FROM incidents WHERE status='OPEN'")]
    assert next_order(eng, "blocked").outcome == "BLOCKED"


# ================================================================================================ 4. blocking
def test_an_unresolved_order_stays_blocked_until_valid_reconciliation_and_authorised_incident_resolution():
    db, venue, eng, safety, rec, r = setup("ok")
    for _ in range(2):
        run(eng.recover("LIVE"))                                                   # 3 inconclusive attempts: incident
    (inc,) = rows(db, "SELECT id FROM incidents WHERE status='OPEN'")
    # Unauthorised people and non-human actors cannot close it.
    for actor in ({"user_id": 2, "username": "bob", "role": "TRADER"}, {"user_id": 3, "username": "system", "role": "ADMIN"},
                  {"user_id": 4, "username": "execution", "role": "ADMIN"}):
        with pytest.raises(NotAuthorized):
            safety.resolve_incident(inc["id"], actor, "trying to close it without authority")
    with pytest.raises(ValueError):
        safety.resolve_incident(inc["id"], ADMIN, "ok")                            # a written reason is required
    # An ADMIN closing the incident does not settle the order: still blocked.
    safety.resolve_incident(inc["id"], ADMIN, "investigating on the venue; order still unreadable")
    assert next_order(eng, "a").outcome == "BLOCKED"
    run(eng.recover("LIVE"))                                                       # still unreadable: a new incident opens
    assert len(rows(db, "SELECT id FROM incidents WHERE status='OPEN'")) == 1
    assert next_order(eng, "b").outcome == "BLOCKED"
    # The venue's answer parses: the order settles. Still blocked (no reconciliation yet, incident open).
    venue.bool_fee = False
    run(eng.recover("LIVE"))
    assert next_order(eng, "c").outcome == "BLOCKED"
    # A valid reconciliation without the incident closed: still blocked.
    assert run(rec.run("fake"))["result"] == "OK"
    for f in rec.open_findings("exchange:fake"):
        rec.resolve_finding(f["id"], ADMIN, "venue fill seen while unreadable; booked once")
    assert run(rec.run("fake"))["state"] == "HEALTHY"
    blocked = next_order(eng, "d")
    assert blocked.outcome == "BLOCKED" and "incident" in blocked.detail
    # Only now: the ADMIN closes the incident and re-enables live (a failed run had blocked it).
    (inc2,) = rows(db, "SELECT id FROM incidents WHERE status='OPEN'")
    safety.resolve_incident(inc2["id"], ADMIN, "fill confirmed on the venue and booked once; reconciliation clean")
    if safety.live_switch() is not LiveSwitch.ENABLED:
        safety.enable_live(ADMIN)
    ok = next_order(eng, "e")
    assert (ok.outcome, ok.state) == ("EXECUTED", "FILLED"), ok.detail
