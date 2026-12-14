"""Exchange-agnostic adapter contract (Phase 4.1).

This module adds NO new way to reach an exchange. It only makes the existing adapter surface explicit and checkable:
  * which operation needs which declared capability (an adapter may not be asked to do what it did not declare),
  * which environments exist and which of them the execution engine may execute in,
  * one normalised error object with a conservative retry class and credential redaction.
The execution engine remains the only caller of create_order/cancel_order.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, ValidationError

from dewako.core.types import Order
from dewako.exchanges.base import (AdapterCapabilities, ExchangeAdapter, InvalidExchangeResponse, NotImplementedForExchange, classify_error)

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


RESPONSE_EVIDENCE_LIMIT = 4000   # characters of JSON kept from one unparsable response
_SECRET_FIELD = re.compile(r"(?i)(secret|passw|token|api[_-]?key|passphrase|authori[sz]ation|private|signature|listen[_-]?key|cookie|session)")


def sanitize_response(raw: Any, limit: int = RESPONSE_EVIDENCE_LIMIT) -> Any:
    """A raw exchange response made safe to store as evidence: fields whose NAME looks secret are replaced by "[redacted]", string
    values go through redact() (key=value secrets, e.g. a signature in a URL), anything that is not JSON becomes text, non-finite numbers
    become text, nesting stops at depth 6, lists at 50 items, dicts at 100 keys, strings at 1000 characters; if the result is still longer
    than `limit` characters of JSON, only its first `limit` characters are kept, marked as truncated. Applying it twice changes nothing."""
    def walk(v: Any, depth: int) -> Any:
        if depth > 6:
            return "[truncated: nested too deep]"
        if isinstance(v, BaseModel):
            v = v.model_dump(mode="python")
        if isinstance(v, dict):
            items = [(k, x) for k, x in v.items() if k != "[truncated]"]       # a marker from an earlier pass is carried, not counted
            out = {str(k)[:100]: ("[redacted]" if _SECRET_FIELD.search(str(k)) else walk(x, depth + 1)) for k, x in items[:100]}
            if len(items) > 100:
                out["[truncated]"] = f"{len(items) - 100} more keys"
            elif "[truncated]" in v:
                out["[truncated]"] = str(v["[truncated]"])[:100]
            return out
        if isinstance(v, (list, tuple, set)):
            seq = list(v)
            marker = seq.pop() if seq and isinstance(seq[-1], str) and seq[-1].startswith("[truncated: ") and len(seq) == 51 else None
            out_l = [walk(x, depth + 1) for x in seq[:50]]
            return out_l + ([f"[truncated: {len(seq) - 50} more items]"] if len(seq) > 50 else [marker] if marker else [])
        if v is None or isinstance(v, bool) or isinstance(v, int):
            return v
        if isinstance(v, float):
            return v if math.isfinite(v) else repr(v)
        if isinstance(v, (bytes, bytearray)):
            v = bytes(v).decode("utf-8", "replace")
        return redact(str(v))[:1000]
    if isinstance(raw, dict) and set(raw) == {"truncated", "length", "head"} and raw["truncated"] is True:    # its own capped form
        return {"truncated": True, "length": raw["length"] if isinstance(raw["length"], int) else 0, "head": redact(str(raw["head"]))[:limit]}
    out = walk(raw, 0)
    text = json.dumps(out, sort_keys=True)
    if len(text) > limit:
        return {"truncated": True, "length": len(text), "head": text[:limit]}
    return out


def _input_strings(v: Any, depth: int = 0, out: Optional[set] = None) -> set:
    """Every text form of an input's leaves (strings, numbers, bytes; inside dicts, lists and tuples), to be cut out of messages."""
    out = set() if out is None else out
    if depth > 6 or len(out) > 200:
        return out
    if isinstance(v, dict):
        for k, x in v.items():
            _input_strings(k, depth + 1, out)
            _input_strings(x, depth + 1, out)
    elif isinstance(v, (list, tuple, set, frozenset)):
        for x in v:
            _input_strings(x, depth + 1, out)
    elif isinstance(v, (bytes, bytearray)):
        out.update({bytes(v).decode("utf-8", "replace"), repr(bytes(v))})
    elif v is not None and not isinstance(v, bool):
        out.update({str(v), repr(v)})
    return out


def validation_details(e: ValidationError, limit: int = 10) -> list[dict]:
    """What a validation failure can safely say: where (loc), what kind of error (type), pydantic's message with every text form of the
    input cut out (a validator may echo its input) and redacted, and the input's Python type. The input value itself is never kept,
    whatever field it sits under: a secret in `fee` is as secret as one in `apiKey`."""
    out = []
    for x in e.errors(include_url=False, include_context=False)[:limit]:
        inp = x.get("input")
        msg = str(x.get("msg", ""))
        for t in sorted(_input_strings(inp), key=len, reverse=True):
            if len(t) >= 4:
                msg = msg.replace(t, "<input>")
        out.append({"loc": [redact(str(p))[:100] for p in x.get("loc", ())], "type": str(x.get("type", ""))[:100],
                    "msg": redact(msg)[:300], "input_type": type(inp).__name__})
    return out


def validation_summary(e: ValidationError, limit: int = 10) -> str:
    """One line per error: 'loc: type: message', from validation_details (no input values)."""
    return "; ".join(f"{'.'.join(d['loc']) or 'value'}: {d['type']}: {d['msg']}" for d in validation_details(e, limit))


def parse_order(fields: Any, *, operation: str, raw: Any = None) -> Order:
    """How an adapter turns an exchange's order response into an Order: `fields` are the Order fields the adapter mapped from the
    exchange's answer, `raw` the answer itself (default: `fields`). If validation fails, InvalidExchangeResponse carries the sanitised
    raw answer, so the engine can record what the exchange actually said."""
    try:
        return Order.model_validate(fields)
    except ValidationError as e:
        errors = [f"{'.'.join(d['loc']) or 'response'}: {d['msg']}"[:300] for d in validation_details(e)]
        raise InvalidExchangeResponse(operation, sanitize_response(fields if raw is None else raw), errors) from e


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
