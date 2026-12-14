"""Exchange-agnostic adapter contract (Phase 4.1).

This module adds NO new way to reach an exchange. It only makes the existing adapter surface explicit and checkable:
  * which operation needs which declared capability (an adapter may not be asked to do what it did not declare),
  * which environments exist and which of them the execution engine may execute in,
  * one normalised error object with a conservative retry class and credential redaction.
The execution engine remains the only caller of create_order/cancel_order.
"""
from __future__ import annotations

import dataclasses
import math
import re
import typing
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, ValidationError
from pydantic_core.core_schema import ErrorType

import dewako.core.types as _types
from dewako.core.types import Order
from dewako.exchanges.base import (AccountBalance, AdapterCapabilities, ExchangeAdapter, Fill, InvalidExchangeResponse,
                                   NotImplementedForExchange, classify_error)

# An adapter may DECLARE any of these. The engine EXECUTES only in ORDER_ENVIRONMENTS_ENABLED. TESTNET is deliberately absent: the
# database restricts order/position/trade environments to PAPER and LIVE (8 CHECK constraints) and no testnet adapter has been verified.
ADAPTER_ENVIRONMENTS = ("PAPER", "TESTNET", "LIVE")
ORDER_ENVIRONMENTS_ENABLED = ("PAPER", "LIVE")

# operation -> the capability flag that must be True before the operation may be requested from an adapter
OPERATION_CAPABILITY = {
    "get_ticker": "market_data",
    "get_orderbook": "market_data",
    "get_markets": "instrument_metadata",
    "get_balance": "account_snapshot",
    "get_account_snapshot": "account_snapshot",
    "get_open_orders": "open_orders",
    "get_order_history": "order_history",
    "create_order": "order_submission",
    "cancel_order": "cancellation",
    "get_order_by_order_id": "lookup_by_order_id",
    "get_order_by_client_order_id": "lookup_by_client_id",
    "get_fills": "fill_history",
    "get_positions": "spot_holdings",
    "get_api_permissions": "permissions_check",
}
MUTATING_OPERATIONS = frozenset({"create_order", "cancel_order"})


def supports(adapter: ExchangeAdapter, operation: str) -> bool:
    """True only if the adapter DECLARES the capability. Unknown operations are unsupported (fail closed)."""
    flag = OPERATION_CAPABILITY.get(operation)
    return bool(flag) and bool(getattr(adapter.capabilities(), flag, False))


def require(adapter: ExchangeAdapter, operation: str) -> None:
    if not supports(adapter, operation):
        raise NotImplementedForExchange(f"NOT_IMPLEMENTED: {adapter.name} does not declare the capability for {operation}")


def refusals_for_submission(adapter: ExchangeAdapter, environment: str) -> list[str]:
    """Everything about an adapter's declared surface that must hold before an ORDER may be sent through it (all environments).
    The live lock (verified / test double) is separate and unchanged; this is in addition to it."""
    why: list[str] = []
    if adapter.environment not in ADAPTER_ENVIRONMENTS:
        why.append(f"adapter {adapter.name} declares unknown environment {adapter.environment!r}")
        return why
    caps = adapter.capabilities()
    if not caps.order_submission:
        why.append(f"adapter {adapter.name} does not declare order_submission")
    if not caps.instrument_metadata:
        why.append(f"adapter {adapter.name} does not declare instrument_metadata: exchange rules cannot be validated")
    if not caps.account_snapshot:
        why.append(f"adapter {adapter.name} does not declare account_snapshot: balances cannot be checked")
    if environment != "PAPER" and not caps.lookup_by_client_id:
        why.append(f"adapter {adapter.name} cannot look an order up by client order id, so an ambiguous submission could never be resolved")
    return why


class RetryClass(str, Enum):
    NO_RETRY = "NO_RETRY"                 # permanent or definitive (rejected, unsupported, positively absent)
    BACKOFF_RETRY = "BACKOFF_RETRY"       # a READ may simply be repeated after a delay
    RECONCILE_FIRST = "RECONCILE_FIRST"   # a WRITE with an unknown outcome: look it up; never resend blindly


_SECRETISH = re.compile(r"(?i)\b(api[_-]?key|secret|token|password|passphrase|signature|key)\b(\s*[=:]\s*)\S+")


def redact(text: str, creds: Optional[dict] = None) -> str:
    """Mask supplied credential values and anything that looks like `key=...` in exchange error text."""
    for v in (creds or {}).values():
        if isinstance(v, str) and len(v) >= 4:
            text = text.replace(v, "***")
    return _SECRETISH.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)


# ------------------------------------------------------------------------------------------------ evidence: explicit allowlists only
# Nothing an exchange sends, and nothing a validator writes, is stored as it is. Validation failures keep where (allowlisted location
# parts), what kind (allowlisted error type), a message from DEWAKO's own table, and the input's type. Unparsable order answers keep
# only the allowlisted order fields whose value passes that field's check; every other value is recorded as {"withheld": <type>}.

_CORE_ERROR_TYPES = frozenset(typing.get_args(ErrorType))
# DEWAKO's own validation errors (raised as PydanticCustomError with these types) and their fixed messages
DEWAKO_ERROR_MESSAGES = {"fee_is_boolean": "fee must be a number or null, not a boolean"}
_MESSAGES = {
    "missing": "field required", "extra_forbidden": "field not allowed", "none_required": "must be null",
    "float_parsing": "not a valid number", "float_type": "not a valid number", "finite_number": "not a finite number",
    "int_parsing": "not a valid integer", "int_type": "not a valid integer", "int_from_float": "not a whole number",
    "decimal_parsing": "not a valid decimal", "decimal_type": "not a valid decimal",
    "bool_parsing": "not a valid boolean", "bool_type": "not a valid boolean",
    "string_type": "not a string", "string_too_long": "too long", "string_too_short": "too short",
    "string_pattern_mismatch": "wrong format", "enum": "not one of the allowed values", "literal_error": "not one of the allowed values",
    "dict_type": "not an object", "list_type": "not a list", "tuple_type": "not a list", "model_type": "not a valid object",
    "model_attributes_type": "not a valid object", "dataclass_type": "not a valid object",
    "datetime_parsing": "not a valid date-time", "datetime_type": "not a valid date-time", "datetime_from_date_parsing": "not a valid date-time",
    "date_parsing": "not a valid date", "date_type": "not a valid date",
    "greater_than": "out of range", "greater_than_equal": "out of range", "less_than": "out of range", "less_than_equal": "out of range",
    "multiple_of": "out of range", "too_long": "too many items", "too_short": "too few items",
    "union_tag_invalid": "unknown variant", "union_tag_not_found": "variant missing", "json_invalid": "not valid JSON", "json_type": "not valid JSON",
    "value_error": "rejected by a validator", "assertion_error": "rejected by a validator",
}
_INPUT_TYPES = {str: "str", bytes: "bytes", bytearray: "bytes", bool: "bool", int: "int", float: "float", type(None): "null",
                dict: "dict", list: "list", tuple: "list", set: "list", frozenset: "list", Decimal: "decimal", datetime: "datetime"}
_SAFE_LOC = (frozenset(f for c in vars(_types).values() if isinstance(c, type) and issubclass(c, BaseModel) and c is not BaseModel
                       for f in c.model_fields)
             | frozenset(f.name for c in (Fill, AccountBalance) for f in dataclasses.fields(c))
             | frozenset({"float", "int", "str", "bool", "none", "bytes", "list", "dict", "tuple", "set", "decimal", "datetime", "date",
                          "enum", "literal", "[key]"}))
_LOC_FUNCTION = re.compile(r"function-(after|before|plain|wrap)\[[A-Za-z_][A-Za-z0-9_]{0,60}\(\)\]")
EXCHANGE_OPERATIONS = frozenset({"create_order", "get_order", "cancel_order", "get_open_orders", "get_positions", "get_account_snapshot",
                                 "get_fills", "get_balance"})


def _type_name(v: Any) -> str:
    return _INPUT_TYPES.get(type(v), "object")


def _safe_error_type(t: Any) -> str:
    return t if isinstance(t, str) and (t in _CORE_ERROR_TYPES or t in DEWAKO_ERROR_MESSAGES) else "custom_error"


LOC_MAX_INDEX = 9_999        # pydantic puts list positions in a location; a larger number is not one of those


def _safe_loc(part: Any) -> Any:
    if isinstance(part, int) and not isinstance(part, bool) and 0 <= part <= LOC_MAX_INDEX:
        return part
    if isinstance(part, str) and (part in _SAFE_LOC or _LOC_FUNCTION.fullmatch(part)):
        return part
    return "<key>"


def _safe_message(error_type: str) -> str:
    return DEWAKO_ERROR_MESSAGES.get(error_type) or _MESSAGES.get(error_type) or (
        "rejected by a custom validator" if error_type == "custom_error" else f"failed validation ({error_type})")


def safe_operation(op: Any) -> str:
    return op if isinstance(op, str) and op in EXCHANGE_OPERATIONS else "other"


def validation_details(e: ValidationError, limit: int = 10) -> list[dict]:
    """Where (allowlisted location parts), what kind (allowlisted error type), a message from DEWAKO's own table, and the input's type.
    Neither the input nor pydantic's or a validator's message is kept: either can contain the input, transformed or not."""
    out = []
    for x in e.errors(include_url=False, include_context=False, include_input=True)[:limit]:
        t = _safe_error_type(x.get("type"))
        out.append({"loc": [_safe_loc(p) for p in x.get("loc", ())][:20], "type": t, "msg": _safe_message(t),
                    "input_type": _type_name(x.get("input"))})
    return out


def safe_details(details: Any, limit: int = 10) -> list[dict]:
    """Re-check details from anywhere (e.g. an adapter-built InvalidExchangeResponse) against the same allowlists."""
    out = []
    for d in (list(details[:limit]) if isinstance(details, (list, tuple)) else []):
        d = d if isinstance(d, dict) else {}
        t = _safe_error_type(d.get("type"))
        it = d.get("input_type")
        loc = d.get("loc")
        out.append({"loc": [_safe_loc(p) for p in (loc[:20] if isinstance(loc, (list, tuple)) else [])], "type": t,
                    "msg": _safe_message(t), "input_type": it if isinstance(it, str) and it in _TYPE_NAMES else "object"})
    return out


def details_summary(details: list[dict]) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in d['loc']) or 'value'}: {d['type']}: {d['msg']}" for d in details)


def validation_summary(e: ValidationError, limit: int = 10) -> str:
    """One line per error: 'loc: type: message', from validation_details (no input, no free text)."""
    return details_summary(validation_details(e, limit))


_NUMBER_TEXT = re.compile(r"[+-]?(\d{1,20}(\.\d{0,20})?|\.\d{1,20})([eE][+-]?\d{1,3})?", re.ASCII)   # ASCII digits only
_CLIENT_ID = re.compile(r"DW[0-9a-f]{30}")                                        # DEWAKO's own (order_store.client_order_id)
# Exchange order id formats, per adapter, as each adapter documents and produces them (docs/EXCHANGE_ADAPTERS.md). An adapter not
# listed here (Binance: no order support yet; test doubles) has no documented format, so its ids are always withheld.
EXCHANGE_ORDER_ID_FORMATS = {
    "paper": re.compile(r"P[1-9][0-9]{0,11}"),    # paper_trading/paper_exchange.py: "P" + itertools.count(1)
    "sim": re.compile(r"S[1-9][0-9]{0,11}"),      # backtesting/sim_adapter.py: "S" + itertools.count(1)
}
_ISO_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d{1,9})?(Z|[+-]\d\d:?\d\d)?", re.ASCII)


_TYPE_NAMES = frozenset(_INPUT_TYPES.values()) | {"object"}
ID_CHECKS = frozenset({"no_documented_format", "format_mismatch", "format_ok_unconfirmed", "differs_from_order"})


def _withheld(v: Any, **why: str) -> dict:
    return {"withheld": _type_name(v), **why}


def _is_withheld(v: Any) -> bool:
    """A marker this module wrote: {"withheld": <type name>} or, for exchange order ids, with {"id_check": <check>}. Type-safe: any
    other shape, including unhashable or non-string values in it, is not a marker."""
    if not isinstance(v, dict) or not isinstance(v.get("withheld"), str) or v["withheld"] not in _TYPE_NAMES:
        return False
    extra = set(v) - {"withheld"}
    return not extra or (extra == {"id_check"} and isinstance(v["id_check"], str) and v["id_check"] in ID_CHECKS)


# Numeric evidence: a quantity, price or fee DEWAKO could plausibly see. Anything beyond these bounds is withheld, not stored: a
# number is kept because it IS a quantity, price or fee, and an implausible one is just as likely to be something else.
NUMBER_MAX_ABS = Decimal(10) ** 12           # larger than any quantity, price or fee in this system
NUMBER_MAX_DIGITS = 24                       # significant digits
NUMBER_MAX_TEXT = 32                         # characters of a numeric string
NUMBER_MAX_EXPONENT = 30                     # |exponent| of a Decimal or of e-notation


def _number(v: Any) -> Any:
    """None (no value) as None; an int, float, Decimal or numeric string within the bounds above; anything else - booleans,
    non-finite values, oversized or over-precise numbers, numeric strings that are too long - withheld."""
    if v is None:
        return None
    if isinstance(v, bool):
        return _withheld(v)
    if isinstance(v, int):
        return v if abs(v) <= NUMBER_MAX_ABS else _withheld(v)
    if isinstance(v, float):
        return v if math.isfinite(v) and abs(v) <= NUMBER_MAX_ABS else _withheld(v)
    if isinstance(v, Decimal):
        d = v
    elif isinstance(v, str) and len(v) <= NUMBER_MAX_TEXT and _NUMBER_TEXT.fullmatch(v.strip()):
        try:
            d = Decimal(v.strip())
        except ArithmeticError:
            return _withheld(v)
    else:
        return _withheld(v)
    if not d.is_finite():
        return _withheld(v)
    t = d.as_tuple()
    if len(t.digits) > NUMBER_MAX_DIGITS or abs(t.exponent) > NUMBER_MAX_EXPONENT or abs(d) > NUMBER_MAX_ABS:
        return _withheld(v)
    return v.strip() if isinstance(v, str) else str(d)


def _one_of(values: frozenset):
    def check(v: Any) -> Any:
        v = v.value if isinstance(v, Enum) else v
        return v.upper() if isinstance(v, str) and v.upper() in values else _withheld(v)
    return check


def _matching(rx: re.Pattern):
    def check(v: Any) -> Any:
        return v if isinstance(v, str) and rx.fullmatch(v) else _withheld(v)
    return check


EPOCH_MIN_S, EPOCH_MAX_S = 1_230_768_000, 4_102_444_800        # 2009-01-01 .. 2100-01-01 UTC, in seconds


def _time(v: Any) -> Any:
    """A datetime or ISO-8601 text within 2009..2099, or an epoch number of seconds or milliseconds within the same range."""
    if isinstance(v, str) and len(v) <= 40 and _ISO_TIME.fullmatch(v):
        try:
            year = datetime.fromisoformat(v.replace("Z", "+00:00")).year
        except ValueError:
            return _withheld(v)
        return v if 2009 <= year <= 2099 else _withheld(v)
    if isinstance(v, datetime):
        return v.isoformat() if 2009 <= v.year <= 2099 else _withheld(v)
    if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
        if EPOCH_MIN_S <= v < EPOCH_MAX_S or EPOCH_MIN_S * 1000 <= v < EPOCH_MAX_S * 1000:
            return v
    return _withheld(v)


ORDER_EVIDENCE_FIELDS = {
    # symbol: always withheld - no pattern can tell a symbol from a short secret, and the order row already holds the real one
    # (a mismatch is reported by the engine's own check, without the value)
    # exchange_order_id: see _exchange_order_id (needs the adapter and the order's recorded id)
    "client_order_id": _matching(_CLIENT_ID), "exchange_order_id": _withheld, "symbol": _withheld,
    "side": _one_of(frozenset(x.value for x in _types.Side)), "type": _one_of(frozenset(x.value for x in _types.OrderType)),
    "status": _one_of(frozenset(x.value for x in _types.OrderStatus)),
    "quantity": _number, "filled": _number, "price": _number, "fee": _number, "timestamp": _time,
}


def _exchange_order_id(v: Any, exchange: Optional[str], known: Any) -> Any:
    """Kept only if this adapter documents a format, the value matches it AND it equals the id DEWAKO already recorded for the order:
    a format match alone does not show that a value is harmless. Otherwise withheld, with why."""
    rx = EXCHANGE_ORDER_ID_FORMATS.get(exchange) if isinstance(exchange, str) else None
    if rx is None:
        return _withheld(v, id_check="no_documented_format")
    if not isinstance(v, str) or not rx.fullmatch(v):
        return _withheld(v, id_check="format_mismatch")
    if not isinstance(known, str) or not known:
        return _withheld(v, id_check="format_ok_unconfirmed")
    return v if v == known else _withheld(v, id_check="differs_from_order")


def order_evidence(x: Any, *, exchange: Optional[str] = None, known_exchange_order_id: Any = None) -> dict:
    """What may be kept of an order answer DEWAKO could not trust: the allowlisted Order fields whose value passes that field's check
    (bounded numbers, known enum values, DEWAKO's own client-id form, bounded times, an exchange id only as _exchange_order_id allows;
    never the symbol); anything
    else as {"withheld": <type>}; other fields only counted. Applying it to its own output changes nothing."""
    if isinstance(x, BaseModel):
        try:
            x = x.model_dump(mode="python")
        except Exception:
            return _withheld(x)
    if not isinstance(x, dict):
        return _withheld(x)
    out: dict = {}
    for k, check in ORDER_EVIDENCE_FIELDS.items():
        if k in x:
            if _is_withheld(x[k]):
                out[k] = x[k]
            elif k == "exchange_order_id":
                out[k] = _exchange_order_id(x[k], exchange, known_exchange_order_id)
            else:
                out[k] = check(x[k])
    others = sum(1 for k in x if k not in ORDER_EVIDENCE_FIELDS and k != "other_fields_withheld")
    prior = x.get("other_fields_withheld")
    others += prior if isinstance(prior, int) and not isinstance(prior, bool) and 0 <= prior < 10**6 else 0
    if others:
        out["other_fields_withheld"] = others
    return out


def parse_order(fields: Any, *, operation: str, exchange: Optional[str] = None, known_exchange_order_id: Optional[str] = None) -> Order:
    """How an adapter turns an exchange's order answer into an Order (`fields`: the Order fields mapped from the answer). If validation
    fails, InvalidExchangeResponse carries only allowlisted evidence (order_evidence) and validation details, never raw values."""
    try:
        return Order.model_validate(fields)
    except ValidationError as e:
        raise InvalidExchangeResponse(safe_operation(operation), order_evidence(fields, exchange=exchange,
                                      known_exchange_order_id=known_exchange_order_id), validation_details(e)) from e


@dataclass(frozen=True)
class NormalizedError:
    code: str                    # RATE_LIMITED | NOT_FOUND | REJECTED | UNSUPPORTED | UNKNOWN_OUTCOME | UNAVAILABLE
    retry: RetryClass
    outcome_known: bool          # True only when the exchange definitively did / did not act
    message: str                 # sanitised, bounded
    operation: str
    adapter: str
    correlation_id: str = ""


def normalize_error(exc: BaseException, *, operation: str, adapter: str, correlation_id: str = "", creds: Optional[dict] = None) -> NormalizedError:
    """Conservative classification. For WRITES only definitive answers (rejected / unsupported / positively not found) are final;
    everything else, including rate limits and unrecognised errors, means 'the order may exist': reconcile before any retry."""
    code = classify_error(exc)
    mutating = operation in MUTATING_OPERATIONS
    if code in ("REJECTED", "UNSUPPORTED", "NOT_FOUND"):
        retry, known = RetryClass.NO_RETRY, True
    elif mutating:
        retry, known = RetryClass.RECONCILE_FIRST, False
    else:
        retry, known = RetryClass.BACKOFF_RETRY, False
    return NormalizedError(code, retry, known, redact(str(exc), creds)[:300], operation, adapter, correlation_id)
