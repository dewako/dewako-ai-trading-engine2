"""Order sizes and risk refusals recomputed from the records and the candles, without the Risk Engine's code.

Read-only. For every BUY entry order it works out the stop (close - 2 x ATR14) from the candles and the equity from the opening cash and the
trades, then reports two things apart:
  limit  is the quantity inside what the approved limits allow for any price from the candle close up to 1% above it (the paper script's
         deviation limit)? VERIFIED / CONTRADICTED / INDETERMINATE
  exact  does it equal the quantity for the price in the order's reservation? MATCHES RECORDED PRICE / CONTRADICTED / INDETERMINATE.
         That price is self-reported by the bot: the quote itself is not stored, so a match is consistency, not proof.
Every recorded risk refusal is classed REPRODUCED / CONTRADICTED / INDETERMINATE. Only the kill switch, the loss streak, the cooldown
and the open-position count can be rebuilt. No refusal is cleared or waived by any result, and verify_decisions still blocks on it.

Exit code: 1 something CONTRADICTED, 3 otherwise (never a pass), 2 nothing verified.

usage: verify_risk.py --db FILE --opening-cash N --opening-at T [--bot NAME] [--symbol ETH/USDT] [--candles-json FILE]
       opening cash and time: the recorded qualification baseline
"""
from __future__ import annotations

import argparse
import datetime as dt
import decimal
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import verify_decisions as V  # noqa: E402  (candles, signal identity and the read-only connection only; no risk code)

# The approved figures, written out again. A test compares them with the Risk Engine's so that they cannot drift apart unnoticed.
RISK_PCT, POSITION_PCT, HEADROOM = 0.5, 10.0, 0.95
MAX_LOSSES, COOLDOWN_MIN, MAX_OPEN = 4, 30, 5
MAX_DEVIATION = 0.01                    # DEWAKO_MAX_PRICE_DEVIATION_PCT in scripts/windows/dewako_paper.ps1; not stored in the database
ATR_BARS, ATR_STOP = 14, 2.0
LOT = decimal.Decimal("0.00001")        # the paper exchange's quantity precision
NOISE = 1e-9
OK, BAD, UNKNOWN = "REPRODUCED", "CONTRADICTED", "INDETERMINATE"


def stop_from(candles, i: int) -> float:
    window = candles[max(0, i - ATR_BARS): i + 1]
    ranges = []
    for n, c in enumerate(window):
        prev = window[n - 1].c if n else c.o
        ranges.append(max(c.h - c.l, abs(c.h - prev), abs(c.l - prev)))
    return candles[i].c - ATR_STOP * sum(ranges[-ATR_BARS:]) / len(ranges[-ATR_BARS:])


def lots(x: float) -> set[float]:
    """x rounded down to the lot, allowing for floating-point noise either side of a lot boundary."""
    return {float(decimal.Decimal(str(x * f)).quantize(LOT, rounding=decimal.ROUND_DOWN)) for f in (1 - 1e-12, 1.0, 1 + 1e-12)}


def quantity_for(equity: float, ref: float, stop: float, price: float, limits: dict) -> float:
    q = min(equity * limits.get("risk_per_trade_pct", RISK_PCT) / 100 / (ref - stop),
            equity * (limits.get("max_position_pct", POSITION_PCT) * HEADROOM) / 100 / ref)
    if price - stop > (ref - stop) * (1 + NOISE):
        q = q * (ref - stop) / (price - stop)
    return q


class Records:
    def __init__(self, path: str, bot: str):
        if not os.path.isfile(path):
            raise ValueError(f"no database at {path}")
        c = V.connect_read_only(path)
        try:
            c.execute("BEGIN")
            def rows(sql, *args):
                return c.execute(sql, args).fetchall()
            self.orders = rows("SELECT o.id, o.quantity, o.created_at, i.signal_id FROM orders o JOIN execution_intents i ON i.id=o.intent_id "
                               "WHERE o.bot_id=? AND o.environment='PAPER' AND o.side='BUY' AND i.intent='ENTRY' ORDER BY o.id", bot)
            self.stored_stop = dict(rows("SELECT signal_id, stop_price FROM signals WHERE bot_id=?", bot))
            self.reserved = {r[0]: (r[1], r[2]) for r in rows("SELECT order_id, quantity, notional FROM risk_reservations")}
            self.trades = rows("SELECT t.order_id, o.side, t.quantity, t.price, t.fee, t.created_at FROM trades t JOIN orders o "
                               "ON o.id=t.order_id WHERE o.environment='PAPER'")
            self.positions = rows("SELECT id, bot_id, opened_at, closed_at, realized_pnl FROM positions WHERE environment='PAPER'")
            self.links = {(r[0], r[1]) for r in rows("SELECT position_id, order_id FROM position_events WHERE order_id IS NOT NULL")}
            self.limit_rows = rows("SELECT limits, created_at FROM risk_limits ORDER BY version")
            self.refusals = rows("SELECT resource, metadata, created_at FROM audit_log WHERE action='RISK_REJECTED' ORDER BY id")
            self.decided = rows("SELECT signal_id, reasons FROM risk_decisions WHERE bot_id=? AND approved=0", bot)
            self.switch = rows("SELECT action, created_at FROM audit_log WHERE action IN ('KILL_SWITCH_ENABLED','KILL_SWITCH_DISABLED') "
                               "AND result='OK' ORDER BY id")
        finally:
            c.close()
        self.bot = bot

    def limits_at(self, t: dt.datetime) -> dict:
        found = [json.loads(limits) for limits, at in self.limit_rows if V._utc(at) <= t]
        return found[-1] if found else {}

    def open_at(self, t: dt.datetime, without_order=None) -> list:
        return [p for p in self.positions
                if V._utc(p[2]) <= t and (p[3] is None or V._utc(p[3]) > t) and (p[0], without_order) not in self.links]

    def equity_at(self, t: dt.datetime, order_id: int, cash: float, since: dt.datetime) -> float:
        for oid, side, qty, price, fee, at in self.trades:
            if oid != order_id and since <= V._utc(at) <= t:
                cash += (qty * price if side == "SELL" else -qty * price) - (fee or 0.0)
        return cash


def check_order(order, books: Records, candles, by_signal, cash: float, since: dt.datetime) -> tuple[str, bool]:
    oid, quantity, created, sid = order
    at = V._utc(created)
    i = by_signal.get(sid)
    if i is None or i < ATR_BARS:
        return f"  order {oid}: limit={UNKNOWN} exact={UNKNOWN} ; no candle for its signal", False
    ref, stop = candles[i].c, stop_from(candles, i)
    stored = books.stored_stop.get(sid)
    notes, contradicted = [], False
    if stored is None or abs(stored - stop) > NOISE * stop:
        notes.append(f"stored stop differs: {stored} recorded, {stop:.8g} from the candles")
        contradicted = True
    if books.open_at(at, without_order=oid):
        notes.append("another position was open, so equity at that moment is not stored and cannot be rebuilt")
        limit = exact = UNKNOWN
    else:
        equity, lim = books.equity_at(at, oid, cash, since), books.limits_at(at)
        low = min(lots(quantity_for(equity, ref, stop, ref * (1 + MAX_DEVIATION), lim)))
        high = max(lots(quantity_for(equity, ref, stop, ref, lim)))
        limit = "VERIFIED" if low - 1e-9 <= quantity <= high + 1e-9 else BAD
        notes.append(f"quantity {quantity:.5f}, allowed {low:.5f} to {high:.5f} on equity {equity:.2f}")
        held = books.reserved.get(oid)
        if held is None:
            exact = UNKNOWN
            notes.append("no reservation records the price")
        else:
            price = held[1] / held[0]
            possible = ref * (1 - NOISE) <= price <= ref * (1 + MAX_DEVIATION) * (1 + NOISE)
            same = any(abs(quantity - q) < 1e-9 for q in lots(quantity_for(equity, ref, stop, price, lim)))
            exact = "MATCHES RECORDED PRICE" if possible and same else BAD
            notes.append(f"recorded price {price:.8g} (self-reported)")
    contradicted = contradicted or BAD in (limit, exact)
    return f"  order {oid}: limit={limit} exact={exact} ; " + "; ".join(notes), contradicted


def check_reason(reason: str, t: dt.datetime, books: Records) -> tuple[str, str]:
    lim = books.limits_at(t)
    override = (lim.get("paper_bot_overrides") or {}).get(books.bot) or {}
    closed = sorted((V._utc(p[3]), p[4] or 0.0) for p in books.positions if p[1] == books.bot and p[3] and V._utc(p[3]) <= t)
    if reason == "emergency stop active":
        before = [action for action, at in books.switch if V._utc(at) <= t]
        if before and before[-1] == "KILL_SWITCH_ENABLED":
            return OK, "the audit log shows the switch on"
        return UNKNOWN, "the audit log does not show the switch on; it is not the only source of a stop"
    if reason == "maximum consecutive losses reached":
        streak = 0
        for _, pnl in closed:
            streak = streak + 1 if pnl < 0 else 0 if pnl > 0 else streak
        needed = override.get("max_consecutive_losses", lim.get("max_consecutive_losses", MAX_LOSSES))
        return (OK if streak >= needed else BAD), f"{streak} losses in a row, limit {needed}"
    if reason == "cooldown after loss":
        minutes = override.get("cooldown_minutes", lim.get("cooldown_minutes", COOLDOWN_MIN))
        losses = [at for at, pnl in closed if pnl < 0]
        if losses and t - losses[-1] < dt.timedelta(minutes=minutes):
            return OK, f"last loss {losses[-1].isoformat()}, cooldown {minutes} min"
        return BAD, f"no loss within {minutes} min"
    if reason == "maximum open positions reached":
        n, most = len(books.open_at(t)), lim.get("max_open_positions", MAX_OPEN)
        return (OK if n >= most else BAD), f"{n} open, limit {most}"
    if reason == "maximum drawdown reached":
        return UNKNOWN, "peak equity history is not stored"
    return UNKNOWN, "its inputs at that moment are not stored"


def check_refusals(books: Records) -> tuple[list[str], bool]:
    seen: dict = {}
    for resource, metadata, at in books.refusals:
        sid = (resource or "").removeprefix("signal:")
        if sid in books.stored_stop:                     # this bot's signals
            seen.setdefault((sid, tuple(json.loads(metadata).get("reasons", []))), []).append(V._utc(at))
    lines, contradicted = [], False
    for (sid, reasons), times in seen.items():
        results = [(reason, *check_reason(reason, t, books)) for t in times for reason in reasons]
        states = {r[1] for r in results}
        state = BAD if BAD in states else OK if states == {OK} else UNKNOWN
        contradicted = contradicted or state == BAD
        detail = {}
        for reason, s, why in results:
            if reason not in detail or s == state:
                detail[reason] = f"{reason}: {s}, {why}"
        lines.append(f"  refusal {state} signal {sid}: {len(times)} record(s) {times[0].isoformat()} to {times[-1].isoformat()}; "
                     + "; ".join(detail.values()))
    audited = {sid for sid, _ in seen}
    lines += [f"  refusal {UNKNOWN} signal {sid}: {reasons} has no audit record" for sid, reasons in books.decided if sid not in audited]
    return lines, contradicted


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True)
    ap.add_argument("--bot", default="dewako-eth-paper")
    ap.add_argument("--symbol", default="ETH/USDT")
    ap.add_argument("--opening-cash", type=float, required=True)
    ap.add_argument("--opening-at", required=True)
    ap.add_argument("--candles-json")
    a = ap.parse_args(argv)
    since = V._utc(a.opening_at)
    try:
        books = Records(a.db, a.bot)
        if a.candles_json:
            with open(a.candles_json, encoding="utf-8") as f:
                rows = json.load(f)
        else:
            first = min([V._utc(o[2]) for o in books.orders], default=since)
            rows = V.fetch_binance(a.symbol.replace("/", ""), first - 20 * V.H4, dt.datetime.now(dt.timezone.utc))
        candles = V.to_candles(rows)
    except (OSError, ValueError, sqlite3.Error) as e:
        print(f"nothing verified: {e}")
        return 2
    by_signal = {V.decision_ids(c, a.symbol)[0]: i for i, c in enumerate(candles)} if books.orders else {}
    orders = [check_order(o, books, candles, by_signal, a.opening_cash, since) for o in books.orders if V._utc(o[2]) >= since]
    refusals, refusal_bad = check_refusals(books)
    if not orders and not refusals:
        print("nothing verified: no entry order and no risk refusal on record")
        return 2
    bad = refusal_bad or any(flag for _, flag in orders)
    print(f"risk check of bot {a.bot}: opening cash {a.opening_cash:.2f} at {since.isoformat()}")
    print(f"ENTRY ORDERS: {len(orders)}")
    print("\n".join(line for line, _ in orders))
    print(f"RISK REFUSALS: {len(refusals)}. No refusal is cleared by this report.")
    print("\n".join(refusals))
    print("RESULT: " + ("CONTRADICTED" if bad else "NOTHING CONTRADICTED; not a pass") + ". This grants no qualification.")
    return 1 if bad else 3


if __name__ == "__main__":
    sys.exit(main())
