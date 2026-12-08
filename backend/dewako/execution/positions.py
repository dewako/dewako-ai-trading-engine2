"""Persistent positions with an explicit state machine.

A LIVE position is only CLOSED by `confirm_close`, which the execution layer calls after the exchange reports the
closing order FILLED. Nothing else can set CLOSED.
"""
from __future__ import annotations

from typing import Any
from typing import Optional

from dewako.persistence.db import Database, now_iso

TRANSITIONS = {
    "OPENING": {"OPEN", "CLOSED", "UNKNOWN", "RECONCILING"},
    "OPEN": {"REDUCING", "CLOSING", "UNKNOWN", "RECONCILING", "OPEN"},
    "REDUCING": {"OPEN", "CLOSING", "CLOSED", "UNKNOWN", "RECONCILING"},
    "CLOSING": {"CLOSED", "OPEN", "UNKNOWN", "RECONCILING"},
    "UNKNOWN": {"RECONCILING"},
    "RECONCILING": {"OPEN", "CLOSED", "UNKNOWN"},
    "CLOSED": set(),
}


class PositionError(Exception):
    pass


class PositionStore:
    def __init__(self, db: Database):
        self.db = db

    def open_or_add(self, c: Any, *, bot_id: str, exchange: str, environment: str, symbol: str, side: str,
                    quantity: float, price: float, market_type: str = "SPOT", stop_loss: Optional[float] = None,
                    take_profit: Optional[float] = None, leverage: float = 1.0, order_id: Optional[int] = None,
                    correlation_id: str = "", fee: float = 0.0) -> int:
        """Called inside the order-fill transaction. Adds to the active position or opens one.
        `fee` is this fill's fee in the quote currency: kept as the position's entry_fees and charged against realised P&L as the position
        is reduced, so a closed position's realized_pnl is after every fee (fees_included=1; positions opened before migration 13 are 0)."""
        if market_type != "SPOT":
            raise PositionError(f"{market_type} positions are NOT_IMPLEMENTED")
        ts = now_iso()
        row = c.execute("SELECT * FROM positions WHERE bot_id=? AND exchange=? AND environment=? AND symbol=? AND status<>'CLOSED'",
                        (bot_id, exchange, environment, symbol)).fetchone()
        if row is None:
            if side == "BUY" and (stop_loss is None or not (0 < stop_loss < price)):
                # An unprotected long must be impossible to create (Stage 1 / P0-1). The engine refuses such entries before any order
                # exists; this is the second, independent line of defence at the point the position row is written.
                raise PositionError("a long position needs a stop_loss below the entry price; refusing to create an unprotected position")
            pid = c.execute("INSERT INTO positions(bot_id,exchange,environment,market_type,symbol,side,quantity,entry_price,average_price,"
                             "leverage,stop_loss,take_profit,status,opened_at,updated_at,entry_fees,fees_included) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                             (bot_id, exchange, environment, market_type, symbol, side, quantity, price, price, leverage, stop_loss,
                              take_profit, "OPEN", ts, ts, fee)).lastrowid
            self._event(c, pid, "POSITION_OPENED", None, "OPEN", quantity, price, order_id, correlation_id)
            return pid
        if row["side"] != side:
            raise PositionError("opposite-side fill must go through reduce/close, not open_or_add")
        if row["status"] not in ("OPEN", "OPENING"):
            raise PositionError(f"position is {row['status']}; cannot add")
        q = row["quantity"] + quantity
        if row["stop_loss"] is None and stop_loss is not None:
            c.execute("UPDATE positions SET stop_loss=? WHERE id=?", (stop_loss, row["id"]))
        if row["take_profit"] is None and take_profit is not None:
            c.execute("UPDATE positions SET take_profit=? WHERE id=?", (take_profit, row["id"]))
        avg = (row["quantity"] * (row["average_price"] or price) + quantity * price) / q
        c.execute("UPDATE positions SET quantity=?, average_price=?, entry_fees=entry_fees+?, updated_at=? WHERE id=?", (q, avg, fee, ts, row["id"]))
        self._event(c, row["id"], "POSITION_INCREASED", row["status"], row["status"], quantity, price, order_id, correlation_id)
        return row["id"]

    def reduce(self, c: Any, *, bot_id: str, exchange: str, environment: str, symbol: str, quantity: float,
               price: float, exchange_confirmed: bool, order_id: Optional[int] = None, correlation_id: str = "",
               fee: float = 0.0) -> tuple[Optional[int], float, bool]:
        """Apply a confirmed closing fill. Returns (position_id, realized_pnl, closed).
        realized_pnl is after fees for a position with fees_included: this fill's `fee` plus the share of the entry fees for the quantity
        closed. A position opened before migration 13 keeps the old (before fees) arithmetic, so its books stay consistent.
        `exchange_confirmed` must be True for LIVE (the order is FILLED on the exchange); otherwise nothing is closed."""
        row = c.execute("SELECT * FROM positions WHERE bot_id=? AND exchange=? AND environment=? AND symbol=? AND status<>'CLOSED'",
                        (bot_id, exchange, environment, symbol)).fetchone()
        if row is None:
            raise PositionError("no active position to reduce")
        if not exchange_confirmed:
            raise PositionError("a position may only be reduced or closed from an exchange-confirmed fill")
        if quantity > row["quantity"] + 1e-12:
            raise PositionError("closing quantity exceeds the position (short/flip not implemented for spot)")
        pnl = (price - row["average_price"]) * quantity * (1 if row["side"] == "BUY" else -1)
        left = row["quantity"] - quantity
        share = 0.0
        if row["fees_included"]:
            share = row["entry_fees"] if left <= 1e-12 else row["entry_fees"] * quantity / row["quantity"]
            pnl -= fee + share
        ts = now_iso()
        if left <= 1e-12:
            c.execute("UPDATE positions SET quantity=0, status='CLOSED', realized_pnl=realized_pnl+?, entry_fees=entry_fees-?, closed_at=?, "
                      "updated_at=? WHERE id=?", (pnl, share, ts, ts, row["id"]))
            self._event(c, row["id"], "POSITION_CLOSED", row["status"], "CLOSED", quantity, price, order_id, correlation_id)
            return row["id"], pnl, True
        from dewako.execution.exit_tracking import has_active_exit
        new_status = "REDUCING" if has_active_exit(c, row["id"], partial_only=True) else "OPEN"     # still being sold, or not
        c.execute("UPDATE positions SET quantity=?, status=?, realized_pnl=realized_pnl+?, entry_fees=entry_fees-?, updated_at=? WHERE id=?",
                  (left, new_status, pnl, share, ts, row["id"]))
        self._event(c, row["id"], "POSITION_REDUCED", row["status"], new_status, quantity, price, order_id, correlation_id)
        return row["id"], pnl, False

    @staticmethod
    def _event(c: Any, position_id: int, event: str, prev: Optional[str], new: str, qty: Optional[float], price: Optional[float],
               order_id: Optional[int], correlation_id: str) -> None:
        c.execute("INSERT INTO position_events(position_id,event_type,previous_status,new_status,quantity,price,order_id,correlation_id,created_at) "
                  "VALUES (?,?,?,?,?,?,?,?,?)", (position_id, event, prev, new, qty, price, order_id, correlation_id or "", now_iso()))

    def set_status(self, position_id: int, new: str, c: Optional[Any] = None) -> None:
        if new == "CLOSED":
            raise PositionError("CLOSED can only be set by an exchange-confirmed fill")
        def run(cc):
            r = cc.execute("SELECT status FROM positions WHERE id=?", (position_id,)).fetchone()
            if r is None:
                raise KeyError(position_id)
            if new not in TRANSITIONS[r["status"]]:
                raise PositionError(f"{r['status']} -> {new} is not allowed")
            cc.execute("UPDATE positions SET status=?, updated_at=? WHERE id=?", (new, now_iso(), position_id))
            self._event(cc, position_id, "POSITION_STATUS", r["status"], new, None, None, None, "")
        if c is not None:
            run(c)
        else:
            with self.db.tx() as cc:
                run(cc)

    def mark_incomplete_for_reconciliation(self) -> int:
        """Startup recovery: positions caught mid-change (OPENING/REDUCING/CLOSING/UNKNOWN) cannot be trusted. They become
        RECONCILING; the reconciliation run decides what they really are. Nothing is closed or opened here."""
        n = 0
        with self.db.tx() as c:
            from dewako.execution.exit_tracking import active_exits
            for r in c.execute("SELECT id, status FROM positions WHERE status IN ('OPENING','REDUCING','CLOSING','UNKNOWN')").fetchall():
                if r["status"] == "REDUCING":
                    ex = active_exits(c, r["id"])
                    if ex and all(e["status"] == "PARTIAL" for e in ex):
                        continue          # its exit order was re-synced with the exchange at startup and is a known, active partial fill
                if r["status"] != "UNKNOWN":
                    c.execute("UPDATE positions SET status='UNKNOWN', updated_at=? WHERE id=?", (now_iso(), r["id"]))
                    self._event(c, r["id"], "RECOVERY_UNCERTAIN", r["status"], "UNKNOWN", None, None, None, "")
                c.execute("UPDATE positions SET status='RECONCILING', updated_at=? WHERE id=?", (now_iso(), r["id"]))
                self._event(c, r["id"], "RECOVERY_RECONCILING", "UNKNOWN", "RECONCILING", None, None, None, "")
                n += 1
        return n

    def active(self, environment: str, bot_id: Optional[str] = None) -> list[dict]:
        q, a = "SELECT * FROM positions WHERE status<>'CLOSED' AND environment=?", [environment]
        if bot_id:
            q += " AND bot_id=?"; a.append(bot_id)
        with self.db.read() as c:
            return [dict(r) for r in c.execute(q, a)]

    def has_position(self, bot_id: str, environment: str) -> bool:
        return bool(self.active(environment, bot_id))
