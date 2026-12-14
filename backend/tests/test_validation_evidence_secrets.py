"""Owner review, 14 Dec 2026: a bare pydantic ValidationError must never put its input values into storage or logs.

An adapter that builds an Order (or any model) without contract.parse_order raises a bare ValidationError. Its str() repeats every
input value, and a secret can sit under an ordinary field name (fee, price, quantity), where name-based redaction cannot see it. The
engine and the reconciliation service keep only: field location, error type, message (with the input cut out) and the input's type.

Every fake secret below contains FAKE (the repository's secret-scan stopword); none is a real credential.
Runs on SQLite, and on PostgreSQL in the PostgreSQL CI jobs (tmp_db)."""
import base64
import codecs
import json
import logging
import urllib.parse
from typing import Annotated, Literal, Union

import pytest
from pydantic import BaseModel, Field, ValidationError, field_validator
from pydantic_core import PydanticCustomError

from dewako.core.types import Order, OrderStatus
from dewako.exchanges.contract import order_evidence, parse_order, safe_details, validation_details, validation_summary
from dewako.execution.engine import _failure, _safe_error
from dewako.reconciliation.service import ReconciliationService
from dewako.risk.state import RiskStateStore
from hardening_helpers import FAKE_LIVE_ASK, FakeLive, decision, engine_for, make_live_ready, run, tmp_db
from secret_scan import API_KEY, NUMERIC, PASSWORD, SECRET, SIGNATURE, TOKEN, leaked, stored_text, tail

# (field, value): ordinary field names; strings, nested structures and non-string values
CASES = {
    "fee-string": ("fee", API_KEY),
    "price-string": ("price", SECRET),
    "quantity-string": ("quantity", SIGNATURE),
    "fee-nested-dict": ("fee", {"detail": {"auth": [TOKEN, {"pw": PASSWORD}]}, "n": NUMERIC}),
    "price-list": ("price", [SIGNATURE, NUMERIC, None, 1.5]),
    "quantity-bytes": ("quantity", PASSWORD.encode()),
    "fee-tuple-in-dict": ("fee", {"k": (SECRET, {"deep": {"deeper": API_KEY}})}),
    "price-key-is-secret": ("price", {TOKEN: 1}),          # the secret as a dict KEY inside the value
    "fee-60-deep": ("fee", None),                           # filled below: 60 levels of nesting with the secrets at the bottom
    "price-500-values": ("price", [f"{s}-{i}" for i in range(100) for s in (API_KEY, SECRET, SIGNATURE, TOKEN, PASSWORD)]),
    "quantity-300-keys": ("quantity", {f"k{i}": (SECRET if i % 2 else {"pw": PASSWORD, "n": NUMERIC}) for i in range(300)}),
}
_deep = {"bottom": [API_KEY, {"t": TOKEN}, NUMERIC]}
for _i in range(60):
    _deep = {f"level{_i}": _deep, "pw": PASSWORD}
CASES["fee-60-deep"] = ("fee", _deep)


class LeakyVenue(FakeLive):
    """A venue whose answers an adapter parses WITHOUT parse_order, so a bare ValidationError reaches the engine. The bad value sits
    under an ordinary field (`field`). `bad` switches it off, `endpoints` says which calls answer badly."""
    def __init__(self, field, value, mode="ok", endpoints=("create_order", "get_order", "get_open_orders", "cancel_order")):
        super().__init__(mode)
        self.field, self.value, self.bad, self.endpoints = field, value, True, set(endpoints)

    def _answer(self, endpoint, o):
        if self.bad and endpoint in self.endpoints:
            return Order.model_validate({**o.model_dump(), self.field: self.value})
        return o

    async def create_order(self, req):
        self.create_calls += 1
        o = self._order(req, OrderStatus.OPEN, filled=0) if self.mode == "open" else self._order(req)
        self.store[req.client_order_id] = o
        return self._answer("create_order", o)

    async def get_order(self, symbol, order_id=None, client_order_id=None):
        o = await super().get_order(symbol, order_id, client_order_id)
        return self._answer("get_order", o)

    async def get_open_orders(self, symbol=None):
        return [self._answer("get_open_orders", o) for o in await super().get_open_orders(symbol)]

    async def cancel_order(self, symbol, order_id):
        o = await super().cancel_order(symbol, order_id)
        return self._answer("cancel_order", o)


def setup(field, value, mode="ok", **kw):
    db = tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    venue = LeakyVenue(field, value, mode, **kw)
    eng, safety = engine_for(db, venue)
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    return db, venue, eng, safety


# ------------------------------------------------------------------------------------------------ the helpers
@pytest.mark.parametrize("case", list(CASES))
def test_validation_details_keep_location_type_and_message_but_no_input(case):
    field, value = CASES[case]
    with pytest.raises(ValidationError) as e:
        Order.model_validate({**FakeLive()._order(_req()).model_dump(), field: value})
    assert leaked(str(e.value)), "precondition: pydantic's own text does repeat the input"
    d = validation_details(e.value)
    assert [x["loc"] for x in d] == [[field]] and d[0]["type"] and d[0]["msg"] and d[0]["input_type"] == type(value).__name__
    assert "input" not in d[0]
    for text in (json.dumps(d), validation_summary(e.value), _safe_error(e.value), *(json.dumps(x, default=str) for x in _failure(e.value))):
        assert leaked(text) == [], text


def test_a_validator_that_echoes_its_input_in_the_message_is_cut():
    class Echo(BaseModel):
        fee: float

        @field_validator("fee", mode="before")
        @classmethod
        def check(cls, v):
            raise ValueError(f"cannot use fee {v!r}; raw={v}; first={v[0] if isinstance(v, (list, tuple)) else v}")
    for value in (SECRET, [TOKEN, {"pw": PASSWORD}], PASSWORD.encode(), NUMERIC):
        with pytest.raises(ValidationError) as e:
            Echo(fee=value)
        (d,) = validation_details(e.value)
        assert d == {"loc": ["fee"], "type": "value_error", "msg": "rejected by a validator", "input_type": d["input_type"]}
        assert leaked(json.dumps(d)) == [] and leaked(_safe_error(e.value)) == [], d


def test_a_validator_that_echoes_single_nested_values_and_keys_is_cut():
    """The message names one nested value and one dict key on their own, not the whole input: each leaf and key is cut separately."""
    class Echo(BaseModel):
        fee: float

        @field_validator("fee", mode="before")
        @classmethod
        def check(cls, v):
            inner = v["outer"]
            raise ValueError(f"keys={','.join(inner)}; pw={inner[TOKEN]['pw']}; n={inner[TOKEN]['n']}")
    with pytest.raises(ValidationError) as e:
        Echo(fee={"outer": {TOKEN: {"pw": PASSWORD, "n": NUMERIC}}})
    (d,) = validation_details(e.value)
    assert d == {"loc": ["fee"], "type": "value_error", "msg": "rejected by a validator", "input_type": "dict"}
    assert leaked(json.dumps(d)) == [] and leaked(_safe_error(e.value)) == []


def test_non_string_inputs_are_described_by_type_only():
    for value, want in ((True, "bool"), ({"a": 1}, "dict"), ([1, 2], "list"), (object(), "object"), (b"x", "bytes"), ((1,), "list")):
        with pytest.raises(ValidationError) as e:
            Order.model_validate({**FakeLive()._order(_req()).model_dump(), "fee": value})
        assert validation_details(e.value)[0]["input_type"] == want


def _req():
    from dewako.core.types import OrderRequest, OrderType, Side
    return OrderRequest(symbol="BTC/USDT", side=Side.BUY, type=OrderType.MARKET, quantity=1.0, client_order_id="c1")


# ------------------------------------------------------------------------------------------------ end to end: storage and logs
@pytest.mark.parametrize("case", list(CASES))
def test_no_secret_reaches_order_events_audit_findings_or_logs(case, caplog):
    caplog.set_level(logging.DEBUG)
    field, value = CASES[case]
    db, venue, eng, safety = setup(field, value, mode="open")      # an open order: it is listed by get_open_orders, so recon reads it
    r = run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert (r.outcome, r.state) == ("UNRESOLVED", "RECONCILING")
    for _ in range(3):
        run(eng.recover("LIVE"))                                  # repeated failures: incident and alerts (logged)
    res = run(ReconciliationService(db, safety, eng).run("fake"))
    (f,) = res["findings"]
    assert (f["type"], f["operation"]) == ("exchange_response_invalid", "get_open_orders")
    assert [x["loc"] for x in f["response"]["validation_errors"]] == [[field]] and f["errors"][0].startswith(f"{field}: ")
    # useful diagnostics are there ...
    with db.read() as c:
        ev = [tuple(x) for x in c.execute("SELECT event_type, error, exchange_response FROM order_events "
                                          "WHERE event_type IN ('OUTCOME_UNKNOWN','RECONCILE_INCONCLUSIVE') ORDER BY id")]
    assert ev and all(e[1].startswith("INVALID_RESPONSE: 1 validation error(s) for Order: " + field + ": ") for e in ev)
    details = json.loads(ev[0][2])["validation_errors"]
    assert details[0]["loc"] == [field] and details[0]["input_type"] == type(value).__name__ and "input" not in details[0]
    # ... and no secret anywhere: order events, audit, findings, incidents, state, logs
    assert leaked(stored_text(db)) == []
    assert "ALERT: Incident ORDER_UNRESOLVED" in caplog.text and "ALERT: Reconciliation FAILED" in caplog.text   # logs were written
    assert leaked(caplog.text) == [], [x for x in caplog.text.splitlines() if leaked(x)][:3]
    assert "EXCHANGE_RESPONSE_INVALID" in stored_text(db)


@pytest.mark.parametrize("case", ["fee-string", "fee-nested-dict", "quantity-bytes", "price-key-is-secret"])
@pytest.mark.parametrize("path", ["sync", "cancel"])
def test_no_secret_from_the_sync_and_cancel_paths(case, path, caplog):
    caplog.set_level(logging.DEBUG)
    field, value = CASES[case]
    db, venue, eng, safety = setup(field, value, mode="open", endpoints=())    # the order is accepted and readable at first
    r = run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert (r.outcome, r.state) == ("EXECUTED", "OPEN")
    if path == "sync":
        venue.endpoints = {"get_order"}                                        # the sync answer is unparsable
        assert [(x.outcome, x.state) for x in run(eng.sync_active_orders("LIVE"))] == [("UNRESOLVED", "UNKNOWN")]
        want = ["SYNC_UNTRUSTED_RESPONSE"]
    else:
        venue.endpoints = {"cancel_order", "get_order"}                        # the cancel answer and the follow-up lookup are unparsable
        assert run(eng.cancel(r.order_id)).outcome == "UNRESOLVED"
        want = ["CANCEL_OUTCOME_UNKNOWN", "RECONCILE_INCONCLUSIVE"]
    with db.read() as c:
        ev = [tuple(x) for x in c.execute("SELECT event_type, error, exchange_response FROM order_events WHERE event_type IN "
                                          "('SYNC_UNTRUSTED_RESPONSE','CANCEL_OUTCOME_UNKNOWN','RECONCILE_INCONCLUSIVE') ORDER BY id")]
    assert [e[0] for e in ev] == want
    assert all(e[1].startswith(f"INVALID_RESPONSE: 1 validation error(s) for Order: {field}: ") for e in ev)
    assert all(json.loads(e[2])["validation_errors"][0]["input_type"] == type(value).__name__ for e in ev)
    assert leaked(stored_text(db)) == [] and leaked(caplog.text) == []


# ================================================================================================ validators that transform the input
TRANSFORMS = {
    "base64": lambda v: base64.b64encode(str(v).encode()).decode(),
    "hex": lambda v: str(v).encode().hex(),
    "rot13": lambda v: codecs.encode(str(v), "rot13"),
    "reversed": lambda v: str(v)[::-1],
    "upper": lambda v: str(v).upper(),
    "url": lambda v: urllib.parse.quote(str(v), safe=""),
    "json": lambda v: json.dumps(v, default=str),
    "spaced": lambda v: " ".join(str(v)),
    "slice": lambda v: str(v)[5:25],
}


@pytest.mark.parametrize("how", list(TRANSFORMS))
@pytest.mark.parametrize("value", [SECRET, {"auth": {"pw": PASSWORD}}, [TOKEN, SIGNATURE], NUMERIC, API_KEY.encode()],
                         ids=["str", "nested", "list", "number", "bytes"])
def test_a_validator_that_transforms_its_input_before_quoting_it_leaves_nothing(how, value):
    f = TRANSFORMS[how]

    class Transforming(BaseModel):
        fee: float

        @field_validator("fee", mode="before")
        @classmethod
        def check(cls, v):
            raise ValueError(f"cannot use {f(v)} (from {type(v).__name__})")
    with pytest.raises(ValidationError) as e:
        Transforming(fee=value)
    assert leaked(str(e.value)) or how == "slice" or isinstance(value, bytes), "precondition: pydantic's text carries the transformed input"
    (d,) = validation_details(e.value)
    assert d == {"loc": ["fee"], "type": "value_error", "msg": "rejected by a validator", "input_type": d["input_type"]}
    for text in (json.dumps(d), validation_summary(e.value), _safe_error(e.value), *(json.dumps(x, default=str) for x in _failure(e.value))):
        assert leaked(text) == [], text


def test_secrets_in_a_custom_error_type_a_discriminator_tag_and_a_dict_key():
    class Custom(BaseModel):
        fee: float

        @field_validator("fee", mode="before")
        @classmethod
        def check(cls, v):
            raise PydanticCustomError(f"bad_{v}", "custom {secret}", {"secret": v})

    class A(BaseModel):
        kind: Literal["a"]

    class B(BaseModel):
        kind: Literal["b"]

    class Tagged(BaseModel):
        item: Annotated[Union[A, B], Field(discriminator="kind")]

    class Keyed(BaseModel):
        fee: dict[str, float]                 # a DEWAKO field name (kept) whose dict key is a secret (hidden)
    errors = []
    for build in (lambda: Custom(fee=SECRET), lambda: Tagged(item={"kind": TOKEN}), lambda: Keyed(fee={PASSWORD: "x"})):
        with pytest.raises(ValidationError) as e:
            build()
        assert leaked(str(e.value)), "precondition"
        errors.append(e.value)
    c, t, k = (validation_details(x)[0] for x in errors)
    assert c == {"loc": ["fee"], "type": "custom_error", "msg": "rejected by a custom validator", "input_type": "str"}
    assert (t["type"], t["msg"]) == ("union_tag_invalid", "unknown variant") and t["loc"] == ["<key>"]   # not a DEWAKO field name
    assert k["loc"] == ["fee", "<key>"] and k["type"] == "float_parsing"
    for x in errors:
        assert leaked(json.dumps(validation_details(x))) == [] and leaked(_safe_error(x)) == []


def test_details_built_elsewhere_are_rechecked():
    forged = [{"loc": ["fee", SECRET, 3], "type": f"x_{TOKEN}", "msg": PASSWORD, "input_type": API_KEY, "input": SIGNATURE}, "junk", None]
    out = safe_details(forged)
    assert out[0] == {"loc": ["fee", "<key>", 3], "type": "custom_error", "msg": "rejected by a custom validator", "input_type": "object"}
    assert leaked(json.dumps(out)) == [] and len(out) == 3
    from dewako.exchanges.base import InvalidExchangeResponse
    forged_exc = InvalidExchangeResponse(f"get_order?sig={SIGNATURE}", {"exchange_order_id": SECRET, "apiKey": API_KEY}, forged)
    text, evidence = _failure(forged_exc)                           # an adapter that built the exception by hand, carelessly
    assert text.startswith("INVALID_RESPONSE (other): fee.<key>.3: custom_error: ")
    assert evidence["order"] == {"exchange_order_id": {"withheld": "str", "id_check": "no_documented_format"}, "other_fields_withheld": 1}
    assert leaked(text) == [] and leaked(json.dumps(evidence)) == []


class TransformingVenue(LeakyVenue):
    """End to end: the adapter's model has a validator that writes an encoded copy of the input into its error message."""
    def _answer(self, endpoint, o):
        if self.bad and endpoint in self.endpoints:
            how = TRANSFORMS[self.how]

            class AdapterOrder(Order):
                @field_validator("fee", mode="before")
                @classmethod
                def check(cls, v):
                    raise ValueError(f"venue fee {how(v)} rejected")
            return AdapterOrder.model_validate({**o.model_dump(), "fee": self.value})
        return o


@pytest.mark.parametrize("how", ["base64", "hex", "rot13", "json", "spaced"])
def test_transformed_inputs_reach_no_table_or_log(how, caplog):
    caplog.set_level(logging.DEBUG)
    db = tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    venue = TransformingVenue("fee", {"auth": [SECRET, {"pw": PASSWORD}], "n": NUMERIC}, "open")
    venue.how = how
    eng, safety = engine_for(db, venue)
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    for _ in range(3):
        run(eng.recover("LIVE"))
    res = run(ReconciliationService(db, safety, eng).run("fake"))
    assert res["findings"][0]["errors"] == ["fee: value_error: rejected by a validator"]
    assert "ALERT: Incident ORDER_UNRESOLVED" in caplog.text
    assert leaked(stored_text(db)) == [] and leaked(caplog.text) == []


# ================================================================================================ order evidence: an explicit allowlist
def test_order_evidence_keeps_only_values_that_pass_each_fields_check():
    good = {"client_order_id": "DW" + "a" * 30, "exchange_order_id": "P42", "symbol": "BTC/USDT", "side": "buy", "type": "MARKET",
            "status": "filled", "quantity": "1.5", "filled": 0.5, "price": "100.25", "fee": "0.1", "timestamp": "2026-12-14T06:00:00Z"}
    assert order_evidence(good, exchange="paper", known_exchange_order_id="P42") == {**good, "side": "BUY", "status": "FILLED",
                                                                                      "symbol": {"withheld": "str"},
                                                                                      "timestamp": "2026-12-14T06:00:00+00:00"}   # as UTC
    bad = {"client_order_id": API_KEY, "exchange_order_id": SECRET, "symbol": "FAKE" + "TOKEN", "side": TOKEN, "type": PASSWORD,
           "status": {"s": SIGNATURE}, "quantity": SIGNATURE, "filled": [PASSWORD], "price": {"p": NUMERIC}, "fee": TOKEN.encode(),
           "timestamp": f"2026-12-14 {SECRET}", "apiKey": API_KEY, "info": {"deep": [TOKEN]}}
    out = order_evidence(bad)
    assert out == {"client_order_id": {"withheld": "str"}, "exchange_order_id": {"withheld": "str", "id_check": "no_documented_format"}, "symbol": {"withheld": "str"},
                   "side": {"withheld": "str"}, "type": {"withheld": "str"}, "status": {"withheld": "dict"},
                   "quantity": {"withheld": "str"}, "filled": {"withheld": "list"}, "price": {"withheld": "dict"},
                   "fee": {"withheld": "bytes"}, "timestamp": {"withheld": "str"}, "other_fields_withheld": 2}
    kept = order_evidence(good, exchange="paper", known_exchange_order_id="P42")
    assert order_evidence(out) == out and order_evidence(kept) == {**kept, "exchange_order_id": {"withheld": "str", "id_check": "no_documented_format"}}
    assert order_evidence(kept, exchange="paper", known_exchange_order_id="P42") == kept                     # idempotent with context
    assert order_evidence(SECRET) == {"withheld": "str"} and order_evidence([API_KEY]) == {"withheld": "list"}
    assert order_evidence({"price": float("nan"), "fee": NUMERIC, "quantity": "1e-3"}) == {"price": {"withheld": "float"},
                                                                                             "fee": {"withheld": "int"}, "quantity": "1e-3"}
    assert leaked(json.dumps(out)) == []


def test_parse_order_keeps_no_value_outside_the_allowlist():
    base = FakeLive()._order(_req()).model_dump()
    fields = {**base, "exchange_order_id": SECRET, "client_order_id": API_KEY, "fee": True, "price": {"x": [TOKEN]},
              "request": {"headers": {"X": PASSWORD}}, "commission": SIGNATURE}
    with pytest.raises(Exception) as e:
        parse_order(fields, operation="create_order", exchange="fake")
    ev = e.value.evidence
    assert ev["exchange_order_id"] == {"withheld": "str", "id_check": "no_documented_format"} and ev["client_order_id"] == {"withheld": "str"} and ev["price"] == {"withheld": "dict"}
    assert ev["fee"] == {"withheld": "bool"} and ev["other_fields_withheld"] == 2
    assert leaked(json.dumps(ev, default=str)) == [] and leaked(str(e.value)) == []


class AllowlistVenue(FakeLive):
    """An adapter that maps a venue answer carrying secrets under ordinary fields into Order fields, through parse_order."""
    def _fields(self, o):
        return {**o.model_dump(), "exchange_order_id": SECRET, "fee": True, "price": {"sig": SIGNATURE}, "quantity": str(o.quantity),
                "request": {"apiKey": API_KEY, "token": TOKEN, "password": PASSWORD, "n": NUMERIC}}

    async def create_order(self, req):
        self.create_calls += 1
        o = self._order(req, OrderStatus.OPEN, filled=0)
        self.store[req.client_order_id] = o
        return parse_order(self._fields(o), operation="create_order", exchange=self.name)

    async def get_order(self, symbol, order_id=None, client_order_id=None):
        o = await super().get_order(symbol, order_id, client_order_id)
        return parse_order(self._fields(o), operation="get_order", exchange=self.name, known_exchange_order_id=order_id)

    async def get_open_orders(self, symbol=None):
        return [parse_order(self._fields(o), operation="get_open_orders", exchange=self.name) for o in await super().get_open_orders(symbol)]


def test_secrets_under_ordinary_answer_fields_reach_no_table_or_log(caplog):
    caplog.set_level(logging.DEBUG)
    db = tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    venue = AllowlistVenue("ok")
    eng, safety = engine_for(db, venue)
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    for _ in range(3):
        run(eng.recover("LIVE"))
    res = run(ReconciliationService(db, safety, eng).run("fake"))
    (f,) = res["findings"]
    assert f["response"]["order"]["exchange_order_id"] == {"withheld": "str", "id_check": "no_documented_format"} and f["response"]["order"]["other_fields_withheld"] == 1
    assert f["response"]["order"]["fee"] == {"withheld": "bool"} and f["response"]["order"]["quantity"] == "1.0"
    with db.read() as c:
        kept = json.loads(c.execute("SELECT exchange_response FROM order_events WHERE event_type='OUTCOME_UNKNOWN'").fetchone()[0])
    assert kept["order"]["price"] == {"withheld": "dict"} and kept["order"]["client_order_id"].startswith("DW")
    assert "ALERT: Incident ORDER_UNRESOLVED" in caplog.text
    assert leaked(stored_text(db)) == [] and leaked(caplog.text) == []
    assert tail(SECRET) not in stored_text(db)


def test_reconciliation_rechecks_a_hand_built_invalid_response(caplog):
    """An adapter that raises InvalidExchangeResponse itself, with raw values in the evidence, details and operation name."""
    from dewako.exchanges.base import InvalidExchangeResponse
    caplog.set_level(logging.DEBUG)

    class Careless(FakeLive):
        async def get_open_orders(self, symbol=None):
            raise InvalidExchangeResponse(f"open?token={TOKEN}", {"exchange_order_id": SECRET, "price": PASSWORD, "info": API_KEY},
                                          [{"loc": ["fee", SIGNATURE], "type": f"t_{SECRET}", "msg": PASSWORD, "input_type": TOKEN}])
    db = tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    eng, safety = engine_for(db, Careless("ok"))
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    res = run(ReconciliationService(db, safety, eng).run("fake"))
    (f,) = res["findings"]
    assert (f["type"], f["operation"]) == ("exchange_response_invalid", "other")
    assert f["response"] == {"order": {"exchange_order_id": {"withheld": "str", "id_check": "no_documented_format"}, "price": {"withheld": "str"}, "other_fields_withheld": 1},
                             "validation_errors": [{"loc": ["fee", "<key>"], "type": "custom_error",
                                                    "msg": "rejected by a custom validator", "input_type": "object"}]}
    assert leaked(stored_text(db)) == [] and leaked(caplog.text) == []
