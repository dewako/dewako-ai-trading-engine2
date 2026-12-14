"""Owner review, 14 Dec 2026 (round on round-evidence-hardening.diff).

1. _time(): integers of any size never raise (bounds compared as integers, no float conversion).
2. Hostile dictionary KEYS (and str subclasses, and a hostile metaclass) never crash _is_withheld(), order_evidence(), safe_details(),
   safe_operation() or validation_details(), and are never hashed, compared or copied; results stay detailed, not a fallback.
3. ISO timestamps and datetimes are converted to UTC before the 2009..2099 bounds; naive values are defined as UTC.
4. parse_order() requires the exchange name; the error it raises has no chained exception.
5. End to end: these inputs crash neither execution, synchronisation, recovery nor reconciliation, and reach no table or log.
Runs on SQLite, and on PostgreSQL in the PostgreSQL CI jobs (tmp_db). Every fake secret contains FAKE (secret-scan stopword)."""
import contextlib
import json
import logging
from datetime import datetime, timedelta, timezone, tzinfo

import pytest
from pydantic import BaseModel

from dewako.core.types import OrderStatus
from dewako.exchanges.base import InvalidExchangeResponse
from dewako.exchanges.contract import (_is_withheld, _time, order_evidence, parse_order, safe_details, safe_operation, validation_details)
from dewako.execution.engine import _failure
from dewako.reconciliation.service import ReconciliationService
from dewako.risk.state import RiskStateStore
from hardening_helpers import FAKE_LIVE_ASK, FakeLive, decision, engine_for, make_live_ready, run, tmp_db
from secret_scan import API_KEY, NUMERIC, PASSWORD, SECRET, SIGNATURE, TOKEN, leaked, stored_text

ARMED = {"on": False}


@contextlib.contextmanager
def disarmed():
    was, ARMED["on"] = ARMED["on"], False
    try:
        yield
    finally:
        ARMED["on"] = was


@pytest.fixture(autouse=True)
def _disarm_after():
    yield
    ARMED["on"] = False


class HostileKey:
    """A dict key that behaves while the dict is built, then (armed) raises or lies with sensitive content. `like` sets its hash to
    that of a field name, so any lookup of that name would have to compare against it."""
    def __init__(self, mode, like):
        self.mode, self.h = mode, hash(like)

    def __hash__(self):
        if ARMED["on"] and self.mode == "hash_raises":
            raise RuntimeError(TOKEN)
        if ARMED["on"] and self.mode == "hash_numeric":
            return NUMERIC
        return self.h

    def __eq__(self, other):
        if ARMED["on"] and self.mode == "eq_raises":
            raise RuntimeError(PASSWORD)
        if ARMED["on"] and self.mode == "eq_secret":
            return SECRET                                       # truthy: claims to equal anything
        return self is other

    def __str__(self):
        return SIGNATURE

    __repr__ = __str__


class HostileStr(str):
    """A str subclass: passes isinstance(x, str); once armed its hash and equality raise, and its text is always a secret."""
    def __hash__(self):
        if ARMED["on"]:
            raise RuntimeError(API_KEY)
        return str.__hash__(self)

    def __eq__(self, other):
        if ARMED["on"]:
            raise RuntimeError(SECRET)
        return str.__eq__(self, other)

    def __str__(self):
        return TOKEN

    __repr__ = __str__


class LyingStr(str):
    """A str subclass whose text is a secret but which claims to equal whatever it is compared with, and hashes like `like`."""
    def __new__(cls, text, like):
        o = str.__new__(cls, text)
        o.like = like
        return o

    def __hash__(self):
        return hash(self.like)

    def __eq__(self, other):
        return True


class LyingMeta(type):
    def __eq__(cls, other):
        return True                                             # "I am a list"

    __hash__ = type.__hash__


class LyingSeq(metaclass=LyingMeta):
    """Claims (through its type) to be a list, and iterates and slices like a details list."""
    def __iter__(self):
        return iter([{"loc": ["fee"], "type": "missing", "input_type": "str"}])

    def __getitem__(self, item):
        return [{"loc": ["fee"], "type": "missing", "input_type": "str"}]


class Meta(type):
    def __eq__(cls, other):
        raise RuntimeError(PASSWORD)

    def __hash__(cls):
        raise RuntimeError(TOKEN)


class WeirdType(metaclass=Meta):
    pass


def plain(v) -> bool:
    """Only exact built-in types all the way down: a lying object (str subclass, ...) fails here even where == would say yes."""
    if v is None or type(v) in (bool, int, float, str):
        return True
    if type(v) is list:
        return all(plain(x) for x in v)
    if type(v) is dict:
        return all(type(k) is str and plain(x) for k, x in v.items())
    return False


def same(got, want) -> bool:
    """Equality that a lying __eq__ cannot fool: exact types, and identical JSON text."""
    return plain(got) and json.dumps(got, sort_keys=True) == json.dumps(want, sort_keys=True)


MODES = ["hash_raises", "eq_raises", "eq_secret", "hash_numeric"]
NAMES = ["withheld", "id_check", "fee", "exchange_order_id", "other_fields_withheld", "loc", "type", "input_type"]


def hostile_dict(base: dict, mode: str) -> dict:
    """Hostile keys go in FIRST: a later lookup of a field name then meets the hostile key (same hash) before the real one, so any
    code that looks keys up must compare against it."""
    with disarmed():
        d = {}
        for n in NAMES:
            d[HostileKey(mode, n)] = SECRET
        d[HostileStr("price_note")] = TOKEN              # a str-subclass key of its own (an equal one would replace "price")
        d.update(base)
    return d


# ================================================================================================ 1. huge integer timestamps
@pytest.mark.parametrize("v", [10**1000, -(10**1000), 10**309, -(10**309), 2**63, -(2**63), 2**64 + 1, 10**19, -1, 0])
def test_time_never_raises_on_any_integer(v):
    assert _time(v) == {"withheld": "int"}


@pytest.mark.parametrize("v, kept", [(1_230_768_000, True), (1_230_767_999, False), (4_102_444_799, True), (4_102_444_800, False),
                                     (1_230_768_000_000, True), (4_102_444_799_999, True), (4_102_444_800_000, False),
                                     (1e300, False), (-1e300, False), (float("inf"), False), (float("nan"), False)])
def test_time_epoch_edges(v, kept):
    assert (_time(v) == v) is kept


# ================================================================================================ 2. hostile keys and str subclasses
@pytest.mark.parametrize("mode", MODES)
def test_order_evidence_with_hostile_keys_stays_detailed(mode):
    d = hostile_dict({"fee": "0.1", "quantity": 1, "status": "filled", "exchange_order_id": "P1"}, mode)
    ARMED["on"] = True
    out = order_evidence(d, exchange="paper", known_exchange_order_id="P1")
    assert out == {"fee": "0.1", "quantity": 1, "status": "FILLED", "exchange_order_id": "P1", "other_fields_withheld": len(NAMES) + 1}
    assert leaked(json.dumps(out)) == []


def test_a_marker_with_a_key_that_claims_to_be_withheld_is_not_a_marker():
    with disarmed():
        m = {HostileKey("eq_secret", "withheld"): "str", "withheld": "str"}       # hostile first: a set() of the keys would merge them
    ARMED["on"] = True
    assert _is_withheld(m) is False
    assert order_evidence({"fee": m}) == {"fee": {"withheld": "dict"}}


@pytest.mark.parametrize("mode", MODES)
def test_is_withheld_with_hostile_keys(mode):
    ARMED["on"] = False
    marker = hostile_dict({"withheld": "str"}, mode)
    ARMED["on"] = True
    assert _is_withheld(marker) is False                       # a marker has no other keys
    assert _is_withheld({"withheld": "str"}) is True
    ARMED["on"] = False
    nested = hostile_dict({}, mode)
    ARMED["on"] = True
    out = order_evidence({"fee": marker, "price": nested, "quantity": {"withheld": "int", "id_check": "format_mismatch"}})
    # a well-formed marker (allowlisted words only) passes through unchanged; dicts with extra or hostile keys are not markers
    assert out == {"fee": {"withheld": "dict"}, "price": {"withheld": "dict"}, "quantity": {"withheld": "int", "id_check": "format_mismatch"}}


@pytest.mark.parametrize("mode", MODES)
def test_safe_details_with_hostile_keys_stays_detailed(mode):
    d = hostile_dict({"loc": ["fee", 2], "type": "missing", "input_type": "str"}, mode)
    ARMED["on"] = True
    out = safe_details([d, {"loc": [HostileStr("fee"), HostileKey(mode, "fee")], "type": HostileStr("missing"), "input_type": HostileStr("str")}])
    assert out == [{"loc": ["fee", 2], "type": "missing", "msg": "field required", "input_type": "str"},
                   {"loc": ["<key>", "<key>"], "type": "custom_error", "msg": "rejected by a custom validator", "input_type": "object"}]
    assert leaked(json.dumps(out)) == []


def test_str_subclasses_and_hostile_types_are_never_hashed_or_compared():
    ARMED["on"] = True
    assert safe_operation(HostileStr("get_order")) == "other" and safe_operation("get_order") == "get_order"
    out = order_evidence({"exchange_order_id": HostileStr("P1"), "client_order_id": HostileStr("DW" + "a" * 30), "status": HostileStr("FILLED"),
                          "fee": HostileStr("0.1"), "timestamp": HostileStr("2026-12-14T06:00:00Z"), "quantity": WeirdType(),
                          "side": WeirdType, "price": OrderStatus.FILLED},
                         exchange=HostileStr("paper"), known_exchange_order_id=HostileStr("P1"))
    assert out == {"client_order_id": {"withheld": "object"}, "exchange_order_id": {"withheld": "object", "id_check": "no_documented_format"},
                   "side": {"withheld": "object"}, "status": {"withheld": "object"}, "quantity": {"withheld": "object"},
                   "price": {"withheld": "object"}, "fee": {"withheld": "object"}, "timestamp": {"withheld": "object"}}
    assert safe_details(WeirdType()) == [] and safe_details(WeirdType) == []          # details itself of a hostile type
    assert safe_details(LyingSeq()) == []                                             # a type claiming to be list is not one
    assert safe_details([{"loc": LyingSeq(), "type": "missing"}])[0]["loc"] == []
    lying_op = LyingStr(SECRET, "get_order")
    assert same(safe_operation(lying_op), "other")                                    # never the lying object itself
    lying_id = order_evidence({"exchange_order_id": LyingStr("P1", "P1")}, exchange="paper", known_exchange_order_id="P1")
    assert same(lying_id, {"exchange_order_id": {"withheld": "object", "id_check": "format_mismatch"}})
    lying_known = order_evidence({"exchange_order_id": "P1"}, exchange="paper", known_exchange_order_id=LyingStr("P1", "P1"))
    assert same(lying_known, {"exchange_order_id": {"withheld": "str", "id_check": "format_ok_unconfirmed"}})
    lying_exchange = order_evidence({"exchange_order_id": "P1"}, exchange=LyingStr("paper", "paper"), known_exchange_order_id="P1")
    assert same(lying_exchange, {"exchange_order_id": {"withheld": "str", "id_check": "no_documented_format"}})
    enums = order_evidence({"side": WeirdType(), "status": WeirdType(), "type": LyingStr(SECRET, "MARKET")})
    assert same(enums, {"side": {"withheld": "object"}, "status": {"withheld": "object"}, "type": {"withheld": "object"}})
    details = safe_details([{"loc": ["fee"], "type": LyingStr(SECRET, "missing"), "input_type": LyingStr(SECRET, "str")}])
    assert same(details, [{"loc": ["fee"], "type": "custom_error", "msg": "rejected by a custom validator", "input_type": "object"}])
    assert safe_details([{"loc": WeirdType(), "type": "missing"}]) == [{"loc": [], "type": "missing", "msg": "field required",
                                                                        "input_type": "object"}]
    out2 = order_evidence({"exchange_order_id": "P1"}, exchange="paper", known_exchange_order_id=HostileStr("P1"))
    assert out2 == {"exchange_order_id": {"withheld": "str", "id_check": "format_ok_unconfirmed"}}
    assert leaked(json.dumps(out) + json.dumps(out2)) == []


@pytest.mark.parametrize("mode", MODES)
def test_validation_details_with_hostile_keys_in_the_input(mode):
    class Keyed(BaseModel):
        fee: dict[str, float]
    with disarmed():
        bad = {HostileKey(mode, "fee"): "x", "ok": "y"}
    ARMED["on"] = True
    try:
        Keyed(fee=bad)
    except Exception as e:                                     # a ValidationError, or whatever the hostile key raised
        out = validation_details(e) if hasattr(e, "errors") else []
        assert all(set(d) == {"loc", "type", "msg", "input_type"} for d in out) and leaked(json.dumps(out)) == []


@pytest.mark.parametrize("mode", MODES)
def test_parse_order_with_hostile_keys_raises_a_clean_error(mode):
    base = FakeLive()._order(_req()).model_dump()
    fields = hostile_dict({**base, "fee": True}, mode)
    ARMED["on"] = True
    with pytest.raises(InvalidExchangeResponse) as e:
        parse_order(fields, operation="get_order", exchange="paper", known_exchange_order_id="P1")
    assert e.value.__cause__ is None and e.value.__context__ is None
    assert e.value.evidence["other_fields_withheld"] == len(NAMES) + 1 and e.value.evidence["fee"] == {"withheld": "bool"}
    # pydantic itself may meet the lying key (eq_secret: it then reads the secret as `side`, an enum error) or a raising one
    # (unparsable_input); either way only allowlisted types and DEWAKO's fixed messages are kept
    from dewako.exchanges.contract import _CORE_ERROR_TYPES, DEWAKO_ERROR_MESSAGES
    assert e.value.details and all(d["type"] in _CORE_ERROR_TYPES | set(DEWAKO_ERROR_MESSAGES) for d in e.value.details)
    if mode == "eq_raises":
        assert e.value.details == [{"loc": [], "type": "unparsable_input", "msg": "the answer could not be read", "input_type": "dict"}]
    text, ev = _failure(e.value, {"exchange": "paper", "known_exchange_order_id": "P1"})
    assert leaked(text + json.dumps(ev) + str(e.value)) == []


def test_parse_order_requires_the_exchange_and_never_chains():
    with pytest.raises(TypeError):
        parse_order({"fee": True}, operation="create_order")          # exchange is required
    with pytest.raises(InvalidExchangeResponse) as e:
        parse_order({"fee": SECRET}, operation="create_order", exchange="paper")
    assert e.value.__cause__ is None and e.value.__context__ is None and leaked(str(e.value)) == []


def _req():
    from dewako.core.types import OrderRequest, OrderType, Side
    return OrderRequest(symbol="BTC/USDT", side=Side.BUY, type=OrderType.MARKET, quantity=1.0, client_order_id="c1")


# ================================================================================================ 3. timezones
class RaisingTz(tzinfo):
    def utcoffset(self, dt):
        raise RuntimeError(SECRET)


class NoneTz(tzinfo):
    def utcoffset(self, dt):
        return None


@pytest.mark.parametrize("v, want", [
    # offsets that cross the lower bound: the local year says one thing, UTC says another
    ("2009-01-01T03:59:59+04:00", None),                                   # 2008-12-31 23:59:59 UTC
    ("2009-01-01T04:00:00+04:00", "2009-01-01T00:00:00+00:00"),
    ("2008-12-31T20:00:00-04:00", "2009-01-01T00:00:00+00:00"),            # local year 2008, UTC 2009
    ("2008-12-31T19:59:59-04:00", None),
    # and the upper bound
    ("2099-12-31T19:59:59-04:00", "2099-12-31T23:59:59+00:00"),
    ("2099-12-31T20:00:00-04:00", None),                                   # 2100-01-01 00:00 UTC
    ("2100-01-01T03:59:59+04:00", "2099-12-31T23:59:59+00:00"),            # local year 2100, UTC 2099
    ("2100-01-01T04:00:00+04:00", None),
    ("2026-12-14T10:00:00+04:00", "2026-12-14T06:00:00+00:00"),
    ("2026-12-14T06:00:00Z", "2026-12-14T06:00:00+00:00"),
    # naive: defined as UTC
    ("2009-01-01T00:00:00", "2009-01-01T00:00:00+00:00"),
    ("2008-12-31T23:59:59", None),
    ("2099-12-31T23:59:59", "2099-12-31T23:59:59+00:00"),
    ("2100-01-01T00:00:00", None),
    # conversions that leave datetime's range
    ("0001-01-01T00:00:00+01:00", None),
    ("9999-12-31T23:59:59-01:00", None),
])
def test_iso_timestamps_are_bounded_in_utc(v, want):
    out = _time(v)
    assert out == want if want else out == {"withheld": "str"}, out


@pytest.mark.parametrize("v, want", [
    (datetime(2009, 1, 1, 3, 59, 59, tzinfo=timezone(timedelta(hours=4))), None),
    (datetime(2008, 12, 31, 20, 0, tzinfo=timezone(timedelta(hours=-4))), "2009-01-01T00:00:00+00:00"),
    (datetime(2100, 1, 1, 3, 0, tzinfo=timezone(timedelta(hours=4))), "2099-12-31T23:00:00+00:00"),
    (datetime(2009, 1, 1), "2009-01-01T00:00:00+00:00"),                   # naive: UTC
    (datetime(2008, 12, 31, 23, 59, 59), None),
    (datetime(2026, 12, 14, 6, tzinfo=NoneTz()), "2026-12-14T06:00:00+00:00"),   # utcoffset() None: naive, so UTC (not local time)
    (datetime(2026, 12, 14, 6, tzinfo=RaisingTz()), None),                 # a tzinfo that raises
    (datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=1))), None),        # leaves datetime's range in UTC
    (datetime(9999, 12, 31, 23, tzinfo=timezone(timedelta(hours=-2))), None),
])
def test_datetimes_are_bounded_in_utc(v, want):
    out = _time(v)
    assert out == want if want else out == {"withheld": "datetime"}, out


# ================================================================================================ 5. end to end
class Hostile(FakeLive):
    """Order calls switched on answer with an InvalidExchangeResponse built from hostile parts (or go through parse_order with them)."""
    def __init__(self, mode, via_parse=False):
        super().__init__("open")
        self.key_mode, self.via_parse, self.on = mode, via_parse, set()   # not self.mode: FakeLive's own fill mode

    def _evidence(self):
        return hostile_dict({"exchange_order_id": HostileStr("P1"), "timestamp": 10**1000, "fee": HostileStr("0.1"),
                             "price": 10**1000, "quantity": "2009-01-01T03:59:59+04:00"}, self.key_mode)

    def _raise(self, op, o=None):
        if self.via_parse and o is not None:
            fields = hostile_dict({**o.model_dump(), "fee": True, "timestamp": -(10**1000)}, self.key_mode)
            ARMED["on"] = True
            return parse_order(fields, operation=op, exchange=self.name)
        details = [hostile_dict({"loc": ["fee", HostileStr("x"), 10**1000], "type": HostileStr("missing")}, self.key_mode), WeirdType()]
        ev = self._evidence()
        ARMED["on"] = True
        raise InvalidExchangeResponse(HostileStr(op), ev, details)

    async def create_order(self, req):
        o = await super().create_order(req)
        return self._raise("create_order", o) if "create_order" in self.on else o

    async def get_order(self, symbol, order_id=None, client_order_id=None):
        o = await super().get_order(symbol, order_id, client_order_id)
        return self._raise("get_order", o) if "get_order" in self.on else o

    async def get_open_orders(self, symbol=None):
        orders = await super().get_open_orders(symbol)
        if "get_open_orders" in self.on:
            return [self._raise("get_open_orders", o) for o in orders] if orders else self._raise("get_open_orders")
        return orders

    async def cancel_order(self, symbol, order_id):
        o = await super().cancel_order(symbol, order_id)
        return self._raise("cancel_order", o) if "cancel_order" in self.on else o


def _engine(ad):
    db = tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    eng, safety = engine_for(db, ad)
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    return db, eng, safety


@pytest.mark.parametrize("via_parse", [False, True], ids=["hand-built", "parse_order"])
@pytest.mark.parametrize("mode", MODES)
def test_hostile_inputs_crash_no_path_and_reach_no_table_or_log(mode, via_parse, caplog):
    caplog.set_level(logging.DEBUG)
    # execution (create), synchronisation, recovery and reconciliation on one engine
    ad = Hostile(mode, via_parse)
    db, eng, safety = _engine(ad)
    a = run(eng.execute(decision("a", qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="a", environment="LIVE", exchange="fake"))
    assert (a.outcome, a.state) == ("EXECUTED", "OPEN")
    ad.on = {"get_order"}
    assert [(x.outcome, x.state) for x in run(eng.sync_active_orders("LIVE"))] == [("UNRESOLVED", "UNKNOWN")]
    ad.on = {"get_order", "get_open_orders", "cancel_order", "create_order"}
    for _ in range(3):
        assert [x.outcome for x in run(eng.recover("LIVE"))] == ["UNRESOLVED"]
    res = run(ReconciliationService(db, safety, eng).run("fake"))
    (f,) = res["findings"]
    assert (f["type"], res["state"]) == ("exchange_response_invalid", "FAILED") and f["operation"] in ("other", "get_open_orders")
    # cancel, and a create whose answer is hostile, each on a fresh engine
    ad2 = Hostile(mode, via_parse)
    db2, eng2, _ = _engine(ad2)
    b = run(eng2.execute(decision("b", qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="b", environment="LIVE", exchange="fake"))
    ad2.on = {"cancel_order", "get_order"}
    assert (b.outcome, run(eng2.cancel(b.order_id)).outcome) == ("EXECUTED", "UNRESOLVED")
    ad3 = Hostile(mode, via_parse)
    ad3.on = {"create_order", "get_order"}
    db3, eng3, _ = _engine(ad3)
    c = run(eng3.execute(decision("c", qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="c", environment="LIVE", exchange="fake"))
    assert (c.outcome, c.state) == ("UNRESOLVED", "RECONCILING")
    ARMED["on"] = False
    with db.read() as conn:
        ev = [json.loads(x[0]) for x in conn.execute("SELECT exchange_response FROM order_events WHERE exchange_response IS NOT NULL "
                                                     "AND event_type='SYNC_UNTRUSTED_RESPONSE'")]
    (order,) = [e["order"] for e in ev]
    assert order["other_fields_withheld"] == len(NAMES) + 1 and order["timestamp"] == {"withheld": "int"}   # detailed, not a fallback
    for d in (db, db2, db3):
        assert leaked(stored_text(d)) == []
    assert "ALERT" in caplog.text and leaked(caplog.text) == [], [x for x in caplog.text.splitlines() if leaked(x)][:3]
