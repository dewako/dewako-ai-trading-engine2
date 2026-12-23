# Paper order ids restart after an engine restart (read-only investigation, 22 Dec 2026)

Code read at `main` `99f7ac5e8477a85cd6e033b47abaf67d56e94300`. Reproductions used temporary SQLite databases and scripts outside the
repository. No code, test, state, limit or setting was changed by the investigation. It was not run on PostgreSQL, on Windows or against the laptop.

**Update (same day):** the owner approved the fix. `PaperAdapter.get_order` now matches the client order id alone when one is supplied, with
regression tests in `backend/tests/test_paper_restart_order_ids.py`. The sections below describe the code **before** that change.

## Finding
`PaperAdapter` numbers orders `P1, P2, ...` from an in-memory counter (`paper_trading/paper_exchange.py` 24, 73), so numbering restarts with
every engine process. `get_order` (82-86) returns the first order where the client order id **or** the exchange order id matches. A new
order can therefore carry the same `P<n>` as an older, unfinished order in the database.

## Code paths
| Step | Where |
|---|---|
| `SUBMITTING` committed, `create_order` called, then `SUBMITTED` with the exchange id committed, then the fill applied in a **separate** transaction | `execution/engine.py` `_send` (about 413-457), `_apply_exchange_order` |
| Startup: the paper adapter gets cash and holdings from the database, but no orders | `runtime/application.py` `_restore_paper_state` |
| Startup recovery, before the workers start | `application.py` step 6 -> `ExecutionEngine.recover` |
| Active orders: `OrderNotFound` -> `UNKNOWN`, reconciliation required, CRITICAL incident | `engine.py` `sync_active_orders` |
| Unresolved orders: `OrderNotFound` -> `FAILED`; an answer for another client id -> stays `RECONCILING` | `engine.py` `reconcile_order`, `_valid` |
| Account reconciliation matches by client order id only, and runs for LIVE only | `reconciliation/service.py`; `application.py` `reconcile` worker |

## Can a reused id cause incorrect matching?
* **The adapter lookup can return the wrong order. The engine rejects it.** `_valid` compares the client order id before anything is applied.
  In every reproduction no fill, position or cash entry was booked from the wrong order.
* **The old order can then stay stuck.** It remains `RECONCILING` with "response is for a different client order id". This path does not
  call the 3-attempt escalation, so no `ORDER_UNRESOLVED` incident follows; a `SYNC_RESPONSE_UNTRUSTED` or
  `ACTIVE_ORDER_MISSING_ON_EXCHANGE` incident from the first step stays open.
* **A stuck entry** keeps its risk reservation `ACTIVE`.
* **A stuck exit** blocks further exits of that position: "exit quantity 1 exceeds the open position 1 less 1 already being sold". While it
  lasts, the stop cannot be executed. This is the serious case.
* **The next restart clears it** if recovery asks before any new order exists: the order becomes `FAILED`, the reservation is released and an
  exit can be sent again. The incident and the `orders` reconciliation flag stay (see the next but one section).

## How reachable
All of these are needed: (1) the process dies between the two commits above (or the fill transaction fails); (2) the order is not settled by
the first periodic recovery pass after startup; (3) the new process has issued at least as many orders as the old id number before a later
pass asks again. In a normal start, `order_recovery` is the first worker created and the paper lookup does not yield, so **by code reading**
that pass settles the order before any bot can send one. That ordering was not tested in a running application; the reproductions call
recovery directly and place the new orders first. So (2) in practice means recovery itself failed.

Laptop history: 110 orders, 110 trades, and the only incident is the exit-protection one. There is no sign it has occurred.

## Also seen, independent of id reuse
If the process dies in window (1), the next start raises `ACTIVE_ORDER_MISSING_ON_EXCHANGE` (CRITICAL) and marks `orders` reconciliation
required, then fails the order. The simulated fill is lost, consistently (cash was never persisted). The incident and flag do not clear
themselves for PAPER. In the engine-level reproduction new entries still executed.

## The reconciliation flag and incident in PAPER: what they block, and why they stay (code reading)
| Question | Finding |
|---|---|
| Live orders | blocked: `SafetyController.trading_state` returns `RECONCILIATION_REQUIRED` and `live_gate` refuses (LIVE is locked anyway) |
| Paper entries | **not blocked**: `_entry_protection_refusals` (`engine.py`) counts only `EXIT_PROTECTION_UNVERIFIED` and `EXIT_BLOCKED_WIDE_SPREAD` incidents and never reads the reconciliation state |
| Exits | not blocked |
| Readiness, `-Action preflight` | not affected: `Application.readiness` does not read incidents or the flag, and the script has no check for either |
| Visible where | `/health/detailed` (`reconciliation: unhealthy`), the incidents table, the audit log and server log |
| Clearing the flag | `_settle_orders_scope` runs only inside `ReconciliationService.run`, which the application calls only for LIVE adapters. `ExecutionEngine._maybe_clear_reconciliation` does nothing. With only the paper exchange, nothing clears it |
| Resolving the incident | `SafetyController.resolve_incident` exists, but no API route, dashboard or script calls it (same for `resolve_finding`) |

Later the same day `SafetyController.resolve_incident` was replaced: see `docs/PAPER_MANUAL_RECONCILIATION.md`.

**Should new paper entries be blocked?** A policy decision for the owner; nothing was changed.
* For blocking: the incident is CRITICAL, LIVE would be blocked, and a paper run meant to prove behaviour should not carry on past an
  unexplained order.
* Against: once the order is `FAILED` the paper books are consistent (the fill, cash and position were never committed), and with no way to
  resolve the incident, a block would stop paper trading permanently. While an order is still unresolved, its reservation and the
  exit-size check already limit what can be done.

**Proposal, in order (not implemented):**
1. Make it visible: a `preflight` check that WARNs on any open incident or non-healthy reconciliation scope. No change to what trades.
2. Give the owner a way to close it: an ADMIN-only route or script around `resolve_incident`, and, for the paper-only `orders` scope, a
   clear-with-written-reason that refuses while any order is `SUBMITTING`, `UNKNOWN` or `RECONCILING`. No automatic resolution.
3. Only then decide whether an open CRITICAL incident should block paper entries. That is a risk-policy change and needs its own approval
   and tests.

## Assessment and proposal made before the fix was approved
**Not a baseline blocker:** paper only, never books a wrong fill, needs a narrow crash plus a failed recovery, clears on a clean restart, and
the laptop shows no occurrence. This is the assistant's assessment; the owner decides. If it is going to be fixed, doing it **before** the
baseline means the 30 days run on the final code.

Smallest remediation, in `PaperAdapter.get_order` only: when a client order id is given, match on it alone; use the exchange id only when no
client id is given.
```python
async def get_order(self, symbol, order_id=None, client_order_id=None):
    for o in self.orders.values():
        if (o.client_order_id == client_order_id) if client_order_id is not None else (o.exchange_order_id == order_id):
            return o
    raise OrderNotFound("order not found")
```
A reused id then yields `OrderNotFound`, the same deterministic result as a clean restart. `backtesting/sim_adapter.py` has the same pattern;
replays do not restart, so leave it unchanged.

Deterministic regression test (fails on current code with `'RECONCILING' == 'FAILED'`, passes with the change above, both checked on SQLite):
```python
from hardening_helpers import *
from dewako.paper_trading.paper_exchange import PaperAdapter

def _paper():
    ad = PaperAdapter(); ad.set_price("BTC/USDT", 100.0); ad.set_price("ETH/USDT", 100.0); return ad

def test_reused_paper_order_id_does_not_capture_an_outstanding_order():
    db, _ = tmp_db()
    eng, _s = engine_for(db, _paper(), exchange="paper")
    def die(*a, **k): raise KeyboardInterrupt
    eng._apply_exchange_order = die
    with pytest.raises(KeyboardInterrupt):
        run(eng.execute(decision("old", entry_price=PAPER_ASK), bot_id="a", environment="PAPER", exchange="paper"))
    eng, _s = engine_for(db, _paper(), exchange="paper")          # restart: the id counter begins at P1 again
    run(eng.execute(decision("new", symbol="ETH/USDT", entry_price=PAPER_ASK), bot_id="b", environment="PAPER", exchange="paper"))
    run(eng.recover()); run(eng.recover())
    with db.read() as c:
        rows = [dict(r) for r in c.execute("SELECT state, exchange_order_id FROM orders ORDER BY id")]
        assert rows[0]["exchange_order_id"] == rows[1]["exchange_order_id"] == "P1"   # the precondition occurred
        assert rows[0]["state"] == "FAILED"
        assert c.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM incidents WHERE kind='SYNC_RESPONSE_UNTRUSTED'").fetchone()[0] == 0
```
