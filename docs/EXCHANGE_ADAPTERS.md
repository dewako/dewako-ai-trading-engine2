# Exchange adapters

Contract: `exchanges/base.py` (async). Used by the engine: `create_order`, `get_order(client_order_id=)`, `cancel_order`, `get_open_orders`, `get_positions`, `get_balance`, `get_markets`, `get_api_permissions`. `OrderNotFound` means the exchange positively has no such order; `OrderOutcomeUnknown` means the result is unknown; `NotImplementedForExchange` means not built. Order answers are parsed with `contract.parse_order(fields, operation=...)` (`fields`: the Order fields mapped from the exchange's answer): an answer that fails validation raises `InvalidExchangeResponse` (the exchange was reached; what it said is unknown) carrying only allowlisted evidence (`contract.order_evidence`) and validation details (`contract.validation_details`), never raw values. It is never final: the engine treats the outcome as unknown and reconciles. Never put `str()` of a pydantic `ValidationError`, or a validator's message, in a log, message or exception text: either can repeat the input. Use `contract.validation_details()` / `validation_summary()`. Exchange order id formats, as each adapter produces them (`contract.EXCHANGE_ORDER_ID_FORMATS`; an unparsable answer's exchange order id is kept as evidence only if it matches its adapter's format AND equals the id already recorded for the order): `paper` = `P` + a counter from 1 (`P[1-9][0-9]{0,11}`); `sim` = `S` + a counter from 1 (`S[1-9][0-9]{0,11}`); `binance`: none (no order support yet). A new adapter adds its documented format here and in that table, or its ids are always withheld.

## Capability matrix (truthful; "verified" means executed against the real service, which has not happened for any row)

| Adapter | Market data | Fake / test double | Testnet | Verified order lookup + reconciliation | Production submission |
|---|---|---|---|---|---|
| Paper | n/a | n/a (it is the simulator) | n/a | n/a | MARKET orders only, simulated money |
| Fake / FileLive (tests) | n/a | yes: lookup, fills, balances, timeouts, crash recovery | n/a | tests only; says nothing about a real exchange | **not applicable** |
| Binance | public REST provider (`market_data/binance_public.py`): written, unexecuted against the live service (network blocked here) | no | no | **no** | **NOT_IMPLEMENTED** (adapter: signed permission check only; unrun against the live exchange) |
| Bybit | public provider written, unexecuted | no | no | no | NOT_IMPLEMENTED (stub) |
| OKX | public provider written, unexecuted | no | no | no | NOT_IMPLEMENTED (stub) |

No live path exists that is verified. `live_execution_verified` is False for every real adapter, so the engine live lock refuses LIVE orders to them regardless of switches, flags, confirmation phrases or environment variables, and `activation_readiness()` refuses to turn live ON while no enabled LIVE exchange can pass (`test_live_activation.py`). Enabling any of these requires: testnet runs, verified `get_order(client_order_id=)`, fills and balances, and a reviewed change to the capability flag. None of that has been done.

Pre-trade validation (`execution/validation.py`): symbol listed/enabled, order type allowed, lot step (rounded down), min/max quantity, tick size (limit), min notional, available quote balance. Missing information blocks the order. Not covered: leverage/margin/liquidation/reduce-only/funding (futures are rejected outright).
