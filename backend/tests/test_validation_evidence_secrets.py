"""Owner review, 14 Dec 2026: a bare pydantic ValidationError must never put its input values into storage or logs.

An adapter that builds an Order (or any model) without contract.parse_order raises a bare ValidationError. Its str() repeats every
input value, and a secret can sit under an ordinary field name (fee, price, quantity), where name-based redaction cannot see it. The
engine and the reconciliation service keep only: field location, error type, message (with the input cut out) and the input's type.

Every fake secret below contains FAKE (the repository's secret-scan stopword); none is a real credential.
Runs on SQLite, and on PostgreSQL in the PostgreSQL CI jobs (tmp_db)."""
import json
import logging

import pytest
from pydantic import BaseModel, ValidationError, field_validator

from dewako.core.types import Order, OrderStatus
from dewako.exchanges.contract import validation_details, validation_summary
from dewako.execution.engine import _failure, _safe_error
from dewako.reconciliation.service import ReconciliationService
from dewako.risk.state import RiskStateStore
from hardening_helpers import FAKE_LIVE_ASK, FakeLive, decision, engine_for, make_live_ready, run, tmp_db

API_KEY = "FAKE-apikey-AKIA0000EXAMPLE9"
SECRET = "FAKE-secret-sk_live_51HxQpLEAK"
SIGNATURE = "FAKE-signature-9f8e7d6c5b4a3210"
TOKEN = "FAKE-token-eyJhbGciOiJIUzI1NiJ9"
PASSWORD = "FAKE-password-hunter2hunter2"
NUMERIC = 987654321123456                                  # a non-string value that must not appear either
ALL = (API_KEY, SECRET, SIGNATURE, TOKEN, PASSWORD, str(NUMERIC))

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
}


def stored_text(db):
    """Every value in every table of the database (order events, audit, findings, incidents, everything)."""
    with db.read() as c:
        if db.is_pg:
            tables = [r[0] for r in c.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() "
                                              "AND table_type = 'BASE TABLE'")]
        else:
            tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        out = []
        for t in tables:
            out += [str(v) for r in c.execute(f'SELECT * FROM "{t}"') for v in tuple(r) if v is not None]
    assert len(tables) > 20
    return "\n".join(out)


def leaked(text):
    """Any 10-character stretch of a secret: a truncated or partial copy is a leak too."""
    return sorted({s for s in ALL for i in range(len(s) - 9) if s[i:i + 10] in text})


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
        assert d["loc"] == ["fee"] and d["type"] == "value_error" and d["msg"].startswith("Value error, cannot use fee ") and "<input>" in d["msg"]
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
    assert d["msg"] == "Value error, keys=<input>; pw=<input>; n=<input>" and d["input_type"] == "dict"
    assert leaked(json.dumps(d)) == [] and leaked(_safe_error(e.value)) == []


def test_non_string_inputs_are_described_by_type_only():
    for value, want in ((True, "bool"), ({"a": 1}, "dict"), ([1, 2], "list"), (object(), "object"), (b"x", "bytes")):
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
