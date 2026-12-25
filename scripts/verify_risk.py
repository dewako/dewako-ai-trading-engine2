"""Order sizes and risk refusals recomputed from the records and the candles, without the Risk Engine's code.

Read-only. Only events on candles that close inside the window are evaluated (after its start, not after its end); an event belongs to the candle
of its signal, not to the time it was written. History before the window is still used to rebuild equity and the loss streak. An event
whose candle cannot be found is kept, as INDETERMINATE, if it was written inside the window.

The limits used are the stored version in force at that moment. If that cannot be established (no version yet, a missing version number,
an incomplete row, disagreement with the audit log), nothing is substituted: the result is INDETERMINATE.

For every BUY entry order it works out the stop (close - 2 x ATR14) from the candles and the equity from the opening cash and the
trades, then reports two things apart:
  limit  is the quantity inside what the limits in force allow? Above the figure at the candle close it is CONTRADICTED. Down to the
         figure 1% above the close (the paper script's deviation limit) it is VERIFIED. Below that it is INDETERMINATE, because that
         setting is not stored and a wider one would allow it.
  exact  does it equal the quantity for the price in the order's reservation? MATCHES RECORDED PRICE / CONTRADICTED / INDETERMINATE.
         That price is self-reported by the bot: the quote itself is not stored, so a match is consistency, not proof.
Every recorded risk refusal is classed REPRODUCED / CONTRADICTED / INDETERMINATE. Only the kill switch, the loss streak, the cooldown
and the open-position count can be rebuilt. A refusal is a completed decision and never a passed execution. No refusal is cleared or
waived by any result, and verify_decisions still blocks on it.

Exit code: 1 something CONTRADICTED, 3 otherwise (never a pass), 2 nothing verified. CONTRADICTED and INDETERMINATE block.

usage: verify_risk.py --db FILE --opening-cash N --opening-at T (--qualification | --window-start T --window-end T)
                      [--bot NAME] [--symbol ETH/USDT] [--candles-json FILE]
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

# The sizing headroom is code, not a stored limit. A test compares it with the application's so that they cannot drift apart unnoticed.
HEADROOM = 0.95
NEEDED = ("risk_per_trade_pct", "max_position_pct", "max_consecutive_losses", "cooldown_minutes", "max_open_positions")
NO_LIMITS = "the limits in force cannot be established"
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
    q = min(equity * limits["risk_per_trade_pct"] / 100 / (ref - stop),
            equity * (limits["max_position_pct"] * HEADROOM) / 100 / ref)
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
            self.limit_rows = rows("SELECT version, limits, created_at FROM risk_limits ORDER BY version")
            self.limit_changes = rows("SELECT metadata, created_at FROM audit_log WHERE action='RISK_LIMITS_CHANGED' AND result='OK' "
                                      "ORDER BY id")
            self.refusals = rows("SELECT resource, metadata, created_at FROM audit_log WHERE action='RISK_REJECTED' ORDER BY id")
            self.decided = rows("SELECT signal_id, reasons, decided_at FROM risk_decisions WHERE bot_id=? AND approved=0", bot)
            self.switch = rows("SELECT action, created_at FROM audit_log WHERE action IN ('KILL_SWITCH_ENABLED','KILL_SWITCH_DISABLED') "
                               "AND result='OK' ORDER BY id")
        finally:
            c.close()
        self.bot = bot

    def limits_at(self, t: dt.datetime) -> dict | None:
        """The stored limits in force at `t`, or None if the records do not establish them. Nothing is filled in."""
        try:
            times = [V._utc(at) for _, _, at in self.limit_rows]
            if times != sorted(times):
                return None
            held = [n for n, at in enumerate(times) if at <= t]
            if not held:
                return None
            n = held[-1]
            if n + 1 < len(times) and self.limit_rows[n + 1][0] != self.limit_rows[n][0] + 1:
                return None                                # a version that is no longer there may have been in force
            limits = json.loads(self.limit_rows[n][1])
            if not isinstance(limits.get("paper_bot_overrides"), dict) or not all(isinstance(limits.get(k), (int, float)) for k in NEEDED):
                return None
            changes = [json.loads(m)["limits"] for m, at in self.limit_changes if V._utc(at) <= t]
            if changes and any(changes[-1].get(k) != limits[k] for k in (*NEEDED, "paper_bot_overrides")):
                return None                                # the audit log records a change the table does not hold
        except (ValueError, TypeError, KeyError, AttributeError):
            return None
        return limits

    def open_at(self, t: dt.datetime, without_order=None) -> list:
        return [p for p in self.positions
                if V._utc(p[2]) <= t and (p[3] is None or V._utc(p[3]) > t) and (p[0], without_order) not in self.links]

    def equity_at(self, t: dt.datetime, order_id: int, cash: float, since: dt.datetime) -> float:
        for oid, side, qty, price, fee, at in self.trades:
            if oid != order_id and since <= V._utc(at) <= t:
                cash += (qty * price if side == "SELL" else -qty * price) - (fee or 0.0)
        return cash


def check_order(order, books: Records, candles, by_signal, cash: float, since: dt.datetime) -> tuple[str, bool, bool]:
    """The report line, whether something is contradicted, and whether something is indeterminate."""
    oid, quantity, created, sid = order
    at = V._utc(created)
    i = by_signal.get(sid)
    if i is None or i < ATR_BARS:
        return f"  order {oid}: limit={UNKNOWN} exact={UNKNOWN} ; no candle for its signal", False, True
    ref, stop = candles[i].c, stop_from(candles, i)
    stored = books.stored_stop.get(sid)
    notes, contradicted = [], False
    if stored is None or abs(stored - stop) > NOISE * stop:
        notes.append(f"stored stop differs: {stored} recorded, {stop:.8g} from the candles")
        contradicted = True
    lim = books.limits_at(at)
    if lim is None:
        notes.append(NO_LIMITS)
        limit = exact = UNKNOWN
    elif books.open_at(at, without_order=oid):
        notes.append("another position was open, so equity at that moment is not stored and cannot be rebuilt")
        limit = exact = UNKNOWN
    else:
        equity = books.equity_at(at, oid, cash, since)
        low = min(lots(quantity_for(equity, ref, stop, ref * (1 + MAX_DEVIATION), lim)))
        high = max(lots(quantity_for(equity, ref, stop, ref, lim)))
        limit = BAD if quantity > high + 1e-9 else "VERIFIED" if quantity >= low - 1e-9 else UNKNOWN
        notes.append(f"quantity {quantity:.5f}, allowed {low:.5f} to {high:.5f} on equity {equity:.2f}")
        held = books.reserved.get(oid)
        if held is None:
            exact = UNKNOWN
            notes.append("no reservation records the price")
        else:
            price = held[1] / held[0]
            same = any(abs(quantity - q) < 1e-9 for q in lots(quantity_for(equity, ref, stop, price, lim)))
            if price < ref * (1 - NOISE) or not same:         # the bot never prices a buy below the close it decided on
                exact = BAD
            else:
                exact = "MATCHES RECORDED PRICE" if price <= ref * (1 + MAX_DEVIATION) * (1 + NOISE) else UNKNOWN
            notes.append(f"recorded price {price:.8g} (self-reported)")
    contradicted = contradicted or BAD in (limit, exact)
    return f"  order {oid}: limit={limit} exact={exact} ; " + "; ".join(notes), contradicted, UNKNOWN in (limit, exact)


def check_reason(reason: str, t: dt.datetime, books: Records) -> tuple[str, str]:
    lim = books.limits_at(t)
    override = (lim["paper_bot_overrides"].get(books.bot) or {}) if lim else {}
    closed = sorted((V._utc(p[3]), p[4] or 0.0) for p in books.positions if p[1] == books.bot and p[3] and V._utc(p[3]) <= t)
    if reason == "emergency stop active":
        before = [action for action, at in books.switch if V._utc(at) <= t]
        if before and before[-1] == "KILL_SWITCH_ENABLED":
            return OK, "the audit log shows the switch on"
        return UNKNOWN, "the audit log does not show the switch on; it is not the only source of a stop"
    needs_limits = ("maximum consecutive losses reached", "cooldown after loss", "maximum open positions reached")
    if lim is None and reason in needs_limits:
        return UNKNOWN, NO_LIMITS
    if reason == "maximum consecutive losses reached":
        streak = 0
        for _, pnl in closed:
            streak = streak + 1 if pnl < 0 else 0 if pnl > 0 else streak
        needed = override.get("max_consecutive_losses", lim["max_consecutive_losses"])
        return (OK if streak >= needed else BAD), f"{streak} losses in a row, limit {needed}"
    if reason == "cooldown after loss":
        minutes = override.get("cooldown_minutes", lim["cooldown_minutes"])
        losses = [at for at, pnl in closed if pnl < 0]
        if losses and t - losses[-1] < dt.timedelta(minutes=minutes):
            return OK, f"last loss {losses[-1].isoformat()}, cooldown {minutes} min"
        return BAD, f"no loss within {minutes} min"
    if reason == "maximum open positions reached":
        n, most = len(books.open_at(t)), lim["max_open_positions"]
        return (OK if n >= most else BAD), f"{n} open, limit {most}"
    if reason == "maximum drawdown reached":
        return UNKNOWN, "peak equity history is not stored"
    return UNKNOWN, "its inputs at that moment are not stored"


def check_refusals(books: Records, place) -> tuple[list[str], bool, bool, int]:
    """Report lines, whether anything is contradicted or indeterminate, and how many refusals lie outside the window.
    `place(signal id, time written)` gives (inside the window, candle found)."""
    seen: dict = {}
    for resource, metadata, at in books.refusals:
        sid = (resource or "").removeprefix("signal:")
        if sid in books.stored_stop:                     # this bot's signals
            seen.setdefault((sid, tuple(json.loads(metadata).get("reasons", []))), []).append(V._utc(at))
    lines, contradicted, unknown, outside = [], False, False, 0
    for (sid, reasons), times in seen.items():
        inside, found = place(sid, times[0])
        if not inside:
            outside += 1
            continue
        results = [(reason, *check_reason(reason, t, books)) for t in times for reason in reasons]
        states = {r[1] for r in results}
        state = BAD if BAD in states else OK if states == {OK} else UNKNOWN
        detail = {}
        for reason, s, why in results:
            if reason not in detail or s == state:
                detail[reason] = f"{reason}: {s}, {why}"
        if not found:
            state, detail = UNKNOWN, {"": "no candle for its signal"}
        contradicted, unknown = contradicted or state == BAD, unknown or state == UNKNOWN
        lines.append(f"  refusal {state} signal {sid}: decision=COMPLETED execution=NOT PASSED; {len(times)} record(s) "
                     f"{times[0].isoformat()} to {times[-1].isoformat()}; " + "; ".join(detail.values()))
    audited = {sid for sid, _ in seen}
    for sid, reasons, at in books.decided:
        if sid in audited:
            continue
        if not place(sid, V._utc(at))[0]:
            outside += 1
            continue
        unknown = True
        lines.append(f"  refusal {UNKNOWN} signal {sid}: {reasons} has no audit record; execution=NOT PASSED")
    return lines, contradicted, unknown, outside


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True)
    ap.add_argument("--bot", default="dewako-eth-paper")
    ap.add_argument("--symbol", default="ETH/USDT")
    ap.add_argument("--opening-cash", type=float, required=True)
    ap.add_argument("--opening-at", required=True)
    ap.add_argument("--candles-json")
    ap.add_argument("--window-start")
    ap.add_argument("--window-end")
    ap.add_argument("--qualification", action="store_true")
    a = ap.parse_args(argv)
    bounds = (a.window_start, a.window_end)
    if a.qualification == any(bounds) or (not a.qualification and not all(bounds)):
        print("nothing verified: give either --qualification, or both --window-start and --window-end")
        return 2
    try:                                                # exit 1 means CONTRADICTED, so unusable input must end here with 2
        start, end = (V._utc(x) for x in (V.QUALIFICATION_WINDOW if a.qualification else bounds))
        since = V._utc(a.opening_at)
    except ValueError as e:
        print(f"nothing verified: a window bound or the opening time cannot be read: {e}")
        return 2
    if end <= start:
        print(f"nothing verified: the window does not end after it starts ({start.isoformat()} to {end.isoformat()})")
        return 2
    try:
        books = Records(a.db, a.bot)
        if a.candles_json:
            with open(a.candles_json, encoding="utf-8") as f:
                rows = json.load(f)
        else:
            first = min([V._utc(o[2]) for o in books.orders] + [V._utc(r[2]) for r in books.refusals] + [start])
            rows = V.fetch_binance(a.symbol.replace("/", ""), first - 20 * V.H4, dt.datetime.now(dt.timezone.utc))
        candles = V.to_candles(rows)
    except (OSError, ValueError, sqlite3.Error) as e:
        print(f"nothing verified: {e}")
        return 2
    by_signal = {sid: i for i, c in enumerate(candles) for sid in V.decision_ids(c, a.symbol)}

    def place(sid, written):
        i = by_signal.get(sid)
        if i is None:
            return start <= written <= end, False
        return V.closes_inside(candles[i].t, start, end), True

    mine = [o for o in books.orders if place(o[3], V._utc(o[2]))[0]]
    orders = [check_order(o, books, candles, by_signal, a.opening_cash, since) for o in mine]
    refusals, refusal_bad, refusal_unknown, refusals_out = check_refusals(books, place)
    outside = f"OUTSIDE THE WINDOW: {len(books.orders) - len(mine)} order(s), {refusals_out} refusal(s), not evaluated"
    if not orders and not refusals:
        print("nothing verified: no entry order and no risk refusal inside the window")
        print(outside)
        return 2
    bad = refusal_bad or any(o[1] for o in orders)
    unknown = refusal_unknown or any(o[2] for o in orders)
    print(f"risk check of bot {a.bot}: window {start.isoformat()} to {end.isoformat()}; opening cash {a.opening_cash:.2f} at "
          f"{since.isoformat()}")
    print(outside)
    print(f"ENTRY ORDERS: {len(orders)}")
    print("\n".join(o[0] for o in orders))
    print(f"RISK REFUSALS: {len(refusals)}. No refusal is cleared by this report.")
    print("\n".join(refusals))
    print("RESULT: " + ("CONTRADICTED - blocks automatic qualification" if bad else
                        "INDETERMINATE - blocks automatic qualification" if unknown else "NOTHING CONTRADICTED; not a pass")
          + ". This grants no qualification.")
    return 1 if bad else 3


if __name__ == "__main__":
    sys.exit(main())
