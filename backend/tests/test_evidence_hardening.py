"""Owner review, 14 Dec 2026: hardening of the evidence allowlists.

1. Type safety: malformed or unhashable values supplied by an adapter never crash evidence checking (safe_details, _is_withheld,
   order_evidence, InvalidExchangeResponse itself).
2. Numbers: booleans, non-finite, oversized, over-precise and over-long values are withheld; numeric timestamps are bounded.
3. Exchange order ids: kept only if the adapter documents a format, the value matches it AND equals the id already recorded.
4. Malformed adapter evidence cannot crash execution or reconciliation and cannot put a raw value into any table or the logs.
Runs on SQLite, and on PostgreSQL in the PostgreSQL CI jobs (tmp_db). Every fake secret contains FAKE (secret-scan stopword)."""
import json
import logging
import math
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from dewako.core.types import OrderStatus
from dewako.exchanges.base import InvalidExchangeResponse
from dewako.exchanges.contract import (NUMBER_MAX_ABS, _is_withheld, _number, _time, order_evidence, parse_order, safe_details)
from dewako.execution.engine import _failure, _safe_error
from dewako.reconciliation.service import ReconciliationService
from dewako.risk.state import RiskStateStore
from hardening_helpers import FAKE_LIVE_ASK, FakeLive, decision, engine_for, make_live_ready, run, tmp_db
from secret_scan import API_KEY, NUMERIC, PASSWORD, SECRET, SIGNATURE, TOKEN, leaked, stored_text


class Hostile:
    """An object whose text, comparison and hashing are all hostile."""
    def __str__(self):
        return SECRET

    __repr__ = __str__

    def __eq__(self, other):
        raise RuntimeError(PASSWORD)

    def __hash__(self):
        raise RuntimeError(TOKEN)


# Odd values an adapter might put anywhere: list, dict, int, bool, null, plus unhashable / nested / hostile ones
ODD = [[SECRET], {"k": [TOKEN]}, NUMERIC, True, False, None, {SIGNATURE}, (API_KEY,), PASSWORD.encode(), Hostile(), float("nan"),
       [[[[PASSWORD]]]], {"withheld": [SECRET]}, {"withheld": {"a": TOKEN}}, {"withheld": "str", "id_check": [API_KEY]}]
ODD_IDS = ["list", "dict", "int", "true", "false", "null", "set", "tuple", "bytes", "hostile", "nan", "deep", "marker-list",
           "marker-dict", "marker-check-list"]


# ================================================================================================ 1. type safety
@pytest.mark.parametrize("v", [{"withheld": [1]}, {"withheld": {"a": 1}}, {"withheld": 5}, {"withheld": True}, {"withheld": None},
                               {"withheld": "str", "id_check": [1]}, {"withheld": "str", "id_check": {"a": 1}}, {"withheld": "str", "x": 1},
                               {"withheld": "nope"}, [1], 5, True, None, "str"])
def test_is_withheld_never_raises_and_accepts_only_its_own_markers(v):
    assert _is_withheld(v) is False
    assert _is_withheld({"withheld": "str"}) and _is_withheld({"withheld": "int", "id_check": "format_mismatch"})


@pytest.mark.parametrize("details", [None, 5, True, "text", {"loc": ["fee"]}, b"x", Hostile(),
                                     [None, 5, True, "x", [1], {"a": 1}],
                                     [{"loc": 5, "type": ["x"], "input_type": {"a": 1}}, {"loc": {"a": SECRET}, "type": {"t": 1},
                                       "input_type": [TOKEN]}, {"loc": [[SECRET], {"k": 1}, None, True, 3], "type": None, "input_type": None},
                                      {"loc": (SECRET, 1), "type": True, "input_type": True}, {"loc": None}, {"type": 5},
                                      {"loc": [NUMERIC, -1, 10_000, 9_999, 0]}]],
                         ids=["none", "int", "bool", "str", "dict", "bytes", "hostile", "list-of-odd", "malformed-dicts"])
def test_safe_details_never_raises(details):
    out = safe_details(details)
    assert isinstance(out, list) and len(out) <= 10
    for d in out:
        assert set(d) == {"loc", "type", "msg", "input_type"} and d["type"] == "custom_error" and d["input_type"] == "object"
        assert all(p == "<key>" or (isinstance(p, int) and not isinstance(p, bool) and 0 <= p <= 9_999) for p in d["loc"])
    if details and isinstance(details, list) and isinstance(details[-1], dict) and NUMERIC in (details[-1].get("loc") or []):
        assert out[-1]["loc"] == ["<key>", "<key>", "<key>", 9_999, 0]
    assert leaked(json.dumps(out)) == []


@pytest.mark.parametrize("v", ODD, ids=ODD_IDS)
def test_order_evidence_never_raises_on_odd_values_in_any_field(v):
    fields = ["client_order_id", "exchange_order_id", "symbol", "side", "type", "status", "quantity", "filled", "price", "fee",
              "timestamp", "other"]
    for ctx in ({}, {"exchange": "paper", "known_exchange_order_id": v}, {"exchange": v, "known_exchange_order_id": "P1"}):
        out = order_evidence({f: v for f in fields}, **ctx)
        numeric_null = {"quantity", "filled", "price", "fee"} if v is None else set()      # null in a numeric field means "not reported"
        assert all(_is_withheld(out[f]) for f in fields if f not in {"other"} | numeric_null) and out["other_fields_withheld"] == 1
        assert all(out[f] is None for f in numeric_null)
        assert leaked(json.dumps(out)) == []
    assert _is_withheld(order_evidence(v)) or isinstance(v, dict)


@pytest.mark.parametrize("op, evidence, details", [(v, v, v) for v in ODD], ids=ODD_IDS)
def test_invalid_exchange_response_can_be_built_and_read_from_anything(op, evidence, details):
    e = InvalidExchangeResponse(op, evidence, details)
    assert str(e) == "invalid response from the exchange (see the checked evidence)" and _safe_error(e) == "invalid response from the exchange"
    text, ev = _failure(e, {"exchange": "paper", "known_exchange_order_id": "P1"})
    assert text.startswith("INVALID_RESPONSE (other): ") and leaked(text) == [] and leaked(json.dumps(ev)) == []


# ================================================================================================ 2. numbers and timestamps
@pytest.mark.parametrize("v, want", [
    (True, {"withheld": "bool"}), (False, {"withheld": "bool"}), (None, None),
    (0, 0), (-5, -5), (10**12, 10**12), (-(10**12), -(10**12)), (10**12 + 1, {"withheld": "int"}), (10**100, {"withheld": "int"}),
    (NUMERIC, {"withheld": "int"}),
    (0.5, 0.5), (1e12, 1e12), (1.0000001e12, {"withheld": "float"}), (1e308, {"withheld": "float"}),
    (float("nan"), {"withheld": "float"}), (float("inf"), {"withheld": "float"}), (float("-inf"), {"withheld": "float"}),
    (Decimal("0.1"), "0.1"), (Decimal("NaN"), {"withheld": "decimal"}), (Decimal("sNaN"), {"withheld": "decimal"}),
    (Decimal("Infinity"), {"withheld": "decimal"}), (Decimal("1e13"), {"withheld": "decimal"}), (Decimal("1e-31"), {"withheld": "decimal"}),
    (Decimal("0." + "1" * 25), {"withheld": "decimal"}),
    ("1", "1"), (" 2.5 ", "2.5"), ("1e-3", "1e-3"), ("-0.00000001", "-0.00000001"), ("1e40", {"withheld": "str"}),
    ("1e-40", {"withheld": "str"}), ("9" * 13, {"withheld": "str"}), ("0." + "1" * 25, {"withheld": "str"}), ("1" * 33, {"withheld": "str"}),
    ("nan", {"withheld": "str"}), ("inf", {"withheld": "str"}), ("Infinity", {"withheld": "str"}), ("0x10", {"withheld": "str"}),
    ("1_000", {"withheld": "str"}), ("١٢٣", {"withheld": "str"}), ("", {"withheld": "str"}), (" " * 40 + "1", {"withheld": "str"}),
    (str(NUMERIC), {"withheld": "str"}), (SECRET, {"withheld": "str"}), (b"1", {"withheld": "bytes"}), ([1], {"withheld": "list"}),
])
def test_number_bounds(v, want):
    assert _number(v) == want


def test_number_bound_is_documented_and_finite():
    assert NUMBER_MAX_ABS == Decimal(10) ** 12 and math.isfinite(float(NUMBER_MAX_ABS))


@pytest.mark.parametrize("v, kept", [
    (1_230_768_000, True), (1_230_767_999, False), (1_765_700_000, True), (1_765_700_000_000, True), (4_102_444_799, True),
    (4_102_444_800, False), (4_102_444_800_000, False), (1_230_768_000_000, True), (10**30, False), (-1, False), (0, False),
    (float("nan"), False), (float("inf"), False), (True, False), (1.5e9, True),
    ("2026-12-14T06:00:00Z", True), ("2026-12-14 06:00:00.123456+04:00", True), ("2008-12-31T23:59:59Z", False),
    ("2100-01-01T00:00:00Z", False), ("2026-13-40T00:00:00Z", False), ("٢٠٢٦-12-14T06:00:00Z", False), ("2026-12-14T06:00:00Z" + " " * 30, False),
    (f"2026-12-14 {SECRET}", False), (datetime(2026, 12, 14, tzinfo=timezone.utc), True), (datetime(1999, 1, 1), False),
])
def test_timestamp_bounds(v, kept):
    out = _time(v)
    assert (not _is_withheld(out)) == kept, out


# ================================================================================================ 3. exchange order ids
@pytest.mark.parametrize("v, exchange, known, want", [
    ("P42", "paper", "P42", "P42"),
    ("S7", "sim", "S7", "S7"),
    ("P42", "paper", "P43", "differs_from_order"),
    ("P42", "paper", None, "format_ok_unconfirmed"),
    ("P0", "paper", "P0", "format_mismatch"),
    ("P1234567890123", "paper", "P1234567890123", "format_mismatch"),
    ("42", "paper", "42", "format_mismatch"),
    ("S7", "paper", "S7", "format_mismatch"),
    (str(NUMERIC), "paper", str(NUMERIC), "format_mismatch"),           # a numeric credential, even where it equals the record
    (SECRET, "paper", SECRET, "format_mismatch"),
    (42, "paper", 42, "format_mismatch"),
    ("123456", "binance", "123456", "no_documented_format"),            # no order support, so no documented format
    ("X1", "fake", "X1", "no_documented_format"),
    ("P42", None, "P42", "no_documented_format"),
    ("P42", ["paper"], "P42", "no_documented_format"),
])
def test_exchange_order_id_kept_only_with_documented_format_and_recorded_match(v, exchange, known, want):
    out = order_evidence({"exchange_order_id": v}, exchange=exchange, known_exchange_order_id=known)["exchange_order_id"]
    if want in ("P42", "S7"):
        assert out == want
    else:
        assert _is_withheld(out) and out["id_check"] == want, out


class PaperNamed(FakeLive):
    """A LIVE test venue that calls itself 'paper', so the paper id format applies; its sync answer is unparsable."""
    name = "paper"

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.answer_id, self.bad = None, False

    def _order(self, req, status=OrderStatus.FILLED, filled=None):
        return super()._order(req, status, filled).model_copy(update={"exchange_order_id": f"P{len(self.store) + 1}"})

    async def get_order(self, symbol, order_id=None, client_order_id=None):
        o = await super().get_order(symbol, order_id, client_order_id)
        if not self.bad:
            return o
        return parse_order({**o.model_dump(), "exchange_order_id": self.answer_id or o.exchange_order_id, "fee": True},
                           operation="get_order", exchange=self.name, known_exchange_order_id=order_id)


@pytest.mark.parametrize("answer_id, want", [(None, "P1"), ("P2", "differs_from_order"), (str(NUMERIC), "format_mismatch")])
def test_engine_keeps_an_exchange_id_only_when_it_matches_the_recorded_one(answer_id, want, caplog):
    caplog.set_level(logging.DEBUG)
    db = tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    ad = PaperNamed("open")
    eng, safety = engine_for(db, ad, exchange="fake")
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    r = run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert (r.outcome, r.state) == ("EXECUTED", "OPEN")
    ad.bad, ad.answer_id = True, answer_id
    assert [x.outcome for x in run(eng.sync_active_orders("LIVE"))] == ["UNRESOLVED"]
    with db.read() as c:
        kept = json.loads(c.execute("SELECT exchange_response FROM order_events WHERE event_type='SYNC_UNTRUSTED_RESPONSE'").fetchone()[0])
    got = kept["order"]["exchange_order_id"]
    assert got == want if want == "P1" else got == {"withheld": "str", "id_check": want}
    assert leaked(stored_text(db)) == [] and leaked(caplog.text) == []


# ================================================================================================ 4. malformed adapter evidence end to end
class Malformed(FakeLive):
    """Every order call that is switched on answers with a hand-built InvalidExchangeResponse whose parts are the odd value."""
    def __init__(self, odd, mode="open"):
        super().__init__(mode)
        self.odd, self.on = odd, set()

    def _raise(self, op):
        raise InvalidExchangeResponse(self.odd, {"exchange_order_id": self.odd, "fee": self.odd, "price": self.odd, "extra": self.odd},
                                      [{"loc": ["fee", self.odd], "type": self.odd, "msg": self.odd, "input_type": self.odd}, self.odd])

    async def create_order(self, req):
        o = await super().create_order(req)
        if "create_order" in self.on:
            self._raise("create_order")
        return o

    async def get_order(self, symbol, order_id=None, client_order_id=None):
        o = await super().get_order(symbol, order_id, client_order_id)
        if "get_order" in self.on:
            self._raise("get_order")
        return o

    async def get_open_orders(self, symbol=None):
        if "get_open_orders" in self.on:
            self._raise("get_open_orders")
        return await super().get_open_orders(symbol)

    async def cancel_order(self, symbol, order_id):
        o = await super().cancel_order(symbol, order_id)
        if "cancel_order" in self.on:
            self._raise("cancel_order")
        return o


@pytest.mark.parametrize("odd", ODD, ids=ODD_IDS)
def test_malformed_adapter_evidence_crashes_nothing_and_stores_nothing_raw(odd, caplog):
    caplog.set_level(logging.DEBUG)
    db = tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    ad = Malformed(odd)
    eng, safety = engine_for(db, ad)
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    # an accepted open order: sync and cancel then meet malformed answers
    a = run(eng.execute(decision("a", qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="a", environment="LIVE", exchange="fake"))
    assert (a.outcome, a.state) == ("EXECUTED", "OPEN")
    ad.on = {"get_order"}
    assert [(x.outcome, x.state) for x in run(eng.sync_active_orders("LIVE"))] == [("UNRESOLVED", "UNKNOWN")]
    ad.on = {"get_order", "cancel_order", "create_order", "get_open_orders"}
    for _ in range(3):
        assert [x.outcome for x in run(eng.recover("LIVE"))] == ["UNRESOLVED"]
    res = run(ReconciliationService(db, safety, eng).run("fake"))
    (f,) = res["findings"]
    assert (f["type"], f["operation"], res["state"]) == ("exchange_response_invalid", "other", "FAILED")
    # a fresh engine on a second order: create, then cancel, both malformed (trading is blocked by now, so drive cancel directly)
    db2 = tmp_db()[0]
    RiskStateStore(db2).init_scope("LIVE", 100_000.0)
    ad2 = Malformed(odd)
    eng2, safety2 = engine_for(db2, ad2)
    eng2.exchange_ids["fake"] = make_live_ready(db2, safety2)
    b = run(eng2.execute(decision("b", qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="b", environment="LIVE", exchange="fake"))
    assert (b.outcome, b.state) == ("EXECUTED", "OPEN")
    ad2.on = {"cancel_order", "get_order"}
    assert run(eng2.cancel(b.order_id)).outcome == "UNRESOLVED"
    db3 = tmp_db()[0]
    RiskStateStore(db3).init_scope("LIVE", 100_000.0)
    ad3 = Malformed(odd)
    ad3.on = {"create_order", "get_order"}
    eng3, safety3 = engine_for(db3, ad3)
    eng3.exchange_ids["fake"] = make_live_ready(db3, safety3)
    c = run(eng3.execute(decision("c", qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="c", environment="LIVE", exchange="fake"))
    assert (c.outcome, c.state) == ("UNRESOLVED", "RECONCILING")
    with db.read() as conn:
        kinds = [x[0] for x in conn.execute("SELECT event_type FROM order_events ORDER BY id")]
    assert "SYNC_UNTRUSTED_RESPONSE" in kinds and "RECONCILE_INCONCLUSIVE" in kinds
    for d in (db, db2, db3):
        assert leaked(stored_text(d)) == []
    assert leaked(caplog.text) == [], [x for x in caplog.text.splitlines() if leaked(x)][:3]
    assert "ALERT" in caplog.text
