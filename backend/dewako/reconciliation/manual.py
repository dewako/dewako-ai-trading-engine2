"""Manual closing of PAPER incidents and of the paper 'orders' reconciliation flag, by a human ADMIN.

Why it exists: with only the paper exchange nothing runs account reconciliation, so a CRITICAL incident and the flag raised by order
recovery stayed for ever (docs/PAPER_MANUAL_RECONCILIATION.md). Nothing here runs by itself, repairs a book or changes a trading rule.

A request is refused unless all of these hold, checked inside the transaction that records the decision:
* the actor is a human ADMIN and gives a written justification;
* no order is unresolved;
* the paper books agree with each other (and with the running paper exchange, when one is given).
Exit-protection incidents are never closed here: they gate paper entries and only the exit monitor clears them.
Every request, accepted or refused, goes to the append-only audit log."""
from __future__ import annotations

from typing import Any, Callable, Optional

from dewako.persistence.db import now_iso
from dewako.reconciliation.state import ReconState
from dewako.safety.controller import NON_HUMAN, NotAuthorized

SETTLED = ("FILLED", "CANCELLED", "REJECTED", "EXPIRED", "FAILED")
MONITOR_OWNED = ("EXIT_PROTECTION_UNVERIFIED", "EXIT_BLOCKED_WIDE_SPREAD")
MIN_JUSTIFICATION, MAX_JUSTIFICATION = 8, 500
FLAG_SCOPE = "orders"
QTY_TOL, CASH_TOL = 1e-9, 0.01


class Refused(Exception):
    """The request was understood and recorded, and not carried out. `reasons` says why."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def _is_paper(scope: str) -> bool:
    return scope == "PAPER" or scope.startswith("PAPER:")


def unresolved_orders(c) -> list[dict]:
    marks = ",".join("?" * len(SETTLED))
    return [dict(r) for r in c.execute(f"SELECT id, state, environment FROM orders WHERE state NOT IN ({marks}) ORDER BY id", SETTLED)]


def accounting_problems(c, *, initial_cash: float, fee_rate: float, adapter: Optional[Any] = None) -> list[str]:
    """Disagreements between the PAPER orders, trades, positions, reservations and cash. An empty list means consistent.
    A trade marked LEGACY says fee 0 although the paper wallet was charged, so its fee is reconstructed (as scripts/paper_ledger.py does)."""
    out: list[str] = []
    for r in c.execute("SELECT o.id, o.state, o.quantity, o.filled, COALESCE((SELECT SUM(t.quantity) FROM trades t WHERE t.order_id=o.id), 0) AS traded "
                       "FROM orders o WHERE o.environment='PAPER' ORDER BY o.id"):
        if abs(r["filled"] - r["traded"]) > QTY_TOL:
            out.append(f"order {r['id']}: filled {r['filled']:g} but its trades add up to {r['traded']:g}")
        if r["state"] == "FILLED" and abs(r["filled"] - r["quantity"]) > QTY_TOL:
            out.append(f"order {r['id']}: FILLED with {r['filled']:g} of {r['quantity']:g}")
    for r in c.execute("SELECT id FROM trades WHERE environment='PAPER' AND position_id IS NULL ORDER BY id"):
        out.append(f"trade {r['id']}: a fill that is in no position")
    held: dict[str, float] = {}
    for r in c.execute("SELECT p.id, p.symbol, p.quantity, p.status, COALESCE((SELECT SUM(CASE WHEN t.side='BUY' THEN t.quantity ELSE -t.quantity END) "
                       "FROM trades t WHERE t.position_id=p.id), 0) AS net FROM positions p WHERE p.environment='PAPER' ORDER BY p.id"):
        if abs(r["quantity"] - r["net"]) > QTY_TOL:
            out.append(f"position {r['id']}: quantity {r['quantity']:g} but its trades net to {r['net']:g}")
        if r["status"] == "CLOSED":
            if abs(r["quantity"]) > QTY_TOL:
                out.append(f"position {r['id']}: CLOSED with quantity {r['quantity']:g}")
        else:
            held[r["symbol"]] = held.get(r["symbol"], 0.0) + r["quantity"]
    settled = ",".join("?" * len(SETTLED))
    for r in c.execute("SELECT v.order_id FROM risk_reservations v JOIN orders o ON o.id=v.order_id "
                       f"WHERE o.environment='PAPER' AND v.status='ACTIVE' AND o.state IN ({settled}) ORDER BY v.order_id", SETTLED):
        out.append(f"order {r['order_id']}: an ACTIVE risk reservation on a settled order")
    expected, fills = initial_cash, 0
    for r in c.execute("SELECT side, quantity, price, fee, fee_source FROM trades WHERE environment='PAPER'"):
        fills += 1
        notional = r["quantity"] * r["price"]
        fee = notional * fee_rate if r["fee_source"] == "LEGACY" else r["fee"]
        expected += (notional if r["side"] == "SELL" else -notional) - fee
    row = c.execute("SELECT cash FROM paper_accounts ORDER BY updated_at DESC LIMIT 1").fetchone()
    cash = row["cash"] if row else None
    if cash is None and fills:
        out.append("there are paper fills but no stored paper cash")
    elif cash is not None and abs(cash - expected) > CASH_TOL:
        out.append(f"paper cash {cash:.2f} but the trades give {expected:.2f}")
    if adapter is not None:
        if cash is not None and abs(adapter.cash - cash) > CASH_TOL:
            out.append(f"the running paper exchange holds {adapter.cash:.2f} cash, the database {cash:.2f}")
        for symbol in sorted(set(held) | set(adapter.holdings)):
            if abs(adapter.holdings.get(symbol, 0.0) - held.get(symbol, 0.0)) > 1e-8:
                out.append(f"{symbol}: the running paper exchange holds {adapter.holdings.get(symbol, 0.0):g}, open positions {held.get(symbol, 0.0):g}")
    return out


class ManualReconciliation:
    def __init__(self, db, audit, *, initial_cash: float, fee_rate: float = 0.001, adapter: Optional[Any] = None,
                 live_configured: Callable[[], bool] = lambda: False):
        self.db, self.audit, self.adapter = db, audit, adapter
        self.initial_cash, self.fee_rate, self.live_configured = initial_cash, fee_rate, live_configured
        self.state = ReconState(db)

    def _books(self, c) -> list[str]:
        return accounting_problems(c, initial_cash=self.initial_cash, fee_rate=self.fee_rate, adapter=self.adapter)

    def report(self) -> dict:
        """Read-only: what is open, and what would stand in the way of closing it."""
        with self.db.read() as c:
            return {"open_incidents": [dict(r) for r in c.execute("SELECT id, kind, severity, scope, order_id, detail, created_at FROM incidents "
                                                                  "WHERE status='OPEN' ORDER BY id")],
                    "reconciliation": [{"scope": r["scope"], "state": r["state"], "reason": r["reason"]} for r in
                                       c.execute("SELECT scope, state, reason FROM reconciliation_state WHERE state <> 'HEALTHY' ORDER BY scope")],
                    "unresolved_orders": unresolved_orders(c),
                    "accounting_problems": self._books(c)}

    def _require_admin(self, actor: dict, action: str, resource: str, justification: str, cid: str) -> str:
        if actor.get("role") != "ADMIN" or str(actor.get("username", "")).lower() in NON_HUMAN:
            self.audit.record(action, "DENIED", cid, actor=actor, resource=resource)
            raise NotAuthorized("only a human ADMIN may do this")
        text = (justification or "").strip()
        if not MIN_JUSTIFICATION <= len(text) <= MAX_JUSTIFICATION:
            raise ValueError(f"a written justification of {MIN_JUSTIFICATION} to {MAX_JUSTIFICATION} characters is required")
        return text

    def _refuse(self, reasons: list[str], actor: dict, action: str, resource: str, justification: str, cid: str) -> None:
        self.audit.record(action, "REFUSED", cid, actor=actor, resource=resource,
                          metadata={"justification": justification, "reasons": reasons[:10]})
        raise Refused(reasons)

    def _blockers(self, c) -> list[str]:
        pending = unresolved_orders(c)
        why = [f"order {o['id']} is unresolved ({o['state']})" for o in pending[:10]]
        return why + self._books(c)

    def resolve_incident(self, incident_id: int, actor: dict, justification: str, correlation_id: str = "") -> None:
        action, resource = "INCIDENT_RESOLVED", f"incident:{incident_id}"
        text = self._require_admin(actor, action, resource, justification, correlation_id)
        why: list[str] = []
        with self.db.tx() as c:
            row = c.execute("SELECT kind, scope, order_id, detail, status FROM incidents WHERE id=?", (incident_id,)).fetchone()
            if row is None or row["status"] != "OPEN":
                raise KeyError(f"no open incident {incident_id}")
            if row["kind"] in MONITOR_OWNED:
                why.append(f"{row['kind']} is cleared only by the exit monitor, once protection is verified")
            if not _is_paper(row["scope"]):
                why.append(f"scope {row['scope'] or '(none)'!r} is not a paper scope")
            why += self._blockers(c)
            if not why:
                n = c.execute("UPDATE incidents SET status='RESOLVED', resolved_by=?, resolved_at=?, resolution=? WHERE id=? AND status='OPEN'",
                              (actor["username"], now_iso(), text, incident_id)).rowcount
                if n != 1:
                    raise KeyError(f"no open incident {incident_id}")
                self.audit.record(action, "OK", correlation_id, actor=actor, resource=resource, conn=c,
                                  metadata={"justification": text, "kind": row["kind"], "order_id": row["order_id"], "detail": row["detail"],
                                            "checks": "no unresolved order; paper books consistent"})
        if why:
            self._refuse(why, actor, action, resource, text, correlation_id)

    def clear_orders_flag(self, actor: dict, justification: str, correlation_id: str = "") -> None:
        action, resource = "RECONCILIATION_RESOLVED", f"scope:{FLAG_SCOPE}"
        text = self._require_admin(actor, action, resource, justification, correlation_id)
        why: list[str] = []
        with self.db.tx() as c:
            r = c.execute("SELECT state FROM reconciliation_state WHERE scope=?", (FLAG_SCOPE,)).fetchone()
            state = r["state"] if r else None
            if state in (None, "HEALTHY"):
                why.append("the orders flag is not raised")
            if self.live_configured() or c.execute("SELECT COUNT(*) AS n FROM orders WHERE environment='LIVE'").fetchone()["n"]:
                why.append("live exchange or live orders present: this flag is then cleared by account reconciliation only")
            for i in c.execute("SELECT id, kind, scope FROM incidents WHERE status='OPEN' ORDER BY id"):
                if i["kind"] not in MONITOR_OWNED and _is_paper(i["scope"]):
                    why.append(f"incident {i['id']} ({i['kind']}) is still open: resolve it first, with its own justification")
            why += self._blockers(c)
            if not why:
                if state != "RECONCILING":
                    self.state.transition(FLAG_SCOPE, "RECONCILING", "manual verification", actor["username"], correlation_id, conn=c)
                self.state.transition(FLAG_SCOPE, "HEALTHY", text, actor["username"], correlation_id, conn=c)
                self.audit.record(action, "OK", correlation_id, actor=actor, resource=resource, conn=c,
                                  metadata={"justification": text, "previous_state": state,
                                            "checks": "no unresolved order; no open paper incident; paper books consistent"})
        if why:
            self._refuse(why, actor, action, resource, text, correlation_id)
        self._raise_again_if_needed(correlation_id)

    def _raise_again_if_needed(self, correlation_id: str) -> None:
        """The engine skips raising a flag that is already up. An order that went wrong between our checks and our commit would
        therefore be missed, so look once more afterwards and put the flag back."""
        with self.db.read() as c:
            why = self._blockers(c)
        if why and self.state.current(FLAG_SCOPE) == "HEALTHY":
            self.state.transition(FLAG_SCOPE, "RECONCILIATION_REQUIRED", why[0], "manual-reconciliation", correlation_id)
            self.audit.record("RECONCILIATION_FAILED", "OK", correlation_id, resource=f"scope:{FLAG_SCOPE}", metadata={"reason": why[0]})
