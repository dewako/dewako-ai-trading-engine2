# Paper incidents and the `orders` flag: manual resolution

Background: `docs/PAPER_ORDER_ID_REUSE_2026-12-22.md`. With only the paper exchange, nothing cleared a CRITICAL incident or the
`orders` reconciliation flag. This adds a warning and a manual path. It does not change which entries are blocked, any risk limit,
replay accounting, the baseline or anything about live trading.

## Seeing them
- `-Action preflight` has a check, "incidents and reconciliation flags". Any open incident (HIGH or CRITICAL), a scope that is not
  HEALTHY, or unreadable state is a **FAIL**, so `-Action testbot -Step baseline` writes nothing.
- `scripts/paper_ledger.py --write-baseline` refuses for the same reasons, so calling it directly does not get round the preflight.
  It also refuses on any accounting mismatch, including while a position is open. A refused or failed write leaves no file.
- `-Action reconcile` prints open incidents, raised flags, unresolved orders and accounting disagreements. It changes nothing.

## Closing them
```powershell
powershell -ExecutionPolicy Bypass -File .\dewako_paper.ps1 -Action reconcile
powershell -ExecutionPolicy Bypass -File .\dewako_paper.ps1 -Action reconcile -Step resolve -IncidentId 2 -Justification "what you checked and why it is safe"
powershell -ExecutionPolicy Bypass -File .\dewako_paper.ps1 -Action reconcile -Step clear -Justification "what you checked and why it is safe"
```
API: `GET /reconciliation/paper`, `POST /incidents/{id}/resolve`, `POST /reconciliation/paper/clear-orders-flag`
(the two POSTs need the ADMIN-only permission `reconciliation_resolve`).

A request is refused when:
- the caller is not a human ADMIN, or the justification is not 8 to 500 characters;
- any order is not FILLED, CANCELLED, REJECTED, EXPIRED or FAILED;
- the PAPER books disagree: order filled vs its trades, a FILLED order short of its quantity, a fill in no position, position
  quantity vs its trades, a CLOSED position with quantity, an ACTIVE reservation on a settled order, stored cash vs the cash the
  trades give (to 0.01), or the running paper exchange vs the database;
- resolving: the incident is `EXIT_PROTECTION_UNVERIFIED` or `EXIT_BLOCKED_WIDE_SPREAD` (those gate entries; only the exit monitor
  clears them), or its scope is not PAPER;
- clearing: a paper incident is still open, the flag is not raised, or a live exchange or live order exists.

Incidents are never deleted. Each request (accepted, `REFUSED` or `DENIED`) is in the append-only audit log, with the justification
for accepted and refused ones. A request rejected for a missing justification or an unknown incident number is not logged by this
service.

## What this does not prove
- The checks show that the books agree **with each other**. They do not show that the recorded prices or fills are right.
- After a restart the paper exchange is rebuilt from the database, so comparing the two is then no independent evidence.
- An order stuck in an unresolved state cannot be settled by this tool. While it exists, everything here is refused.
- The flag check and the engine are not one lock. The service looks again after clearing and raises the flag again if something is
  unsettled; an order that is merely in flight at that instant can also raise it. Then run the clear step again.
- LIVE and non-PAPER incidents (for example `AUDIT_CHAIN_BROKEN`) have no way to be closed. The older unchecked
  `SafetyController.resolve_incident` was removed. Such incidents keep the live gate closed; live trading is locked anyway.
