"""Decision matching for the paper run: did the live bot decide, on every 4h candle, what the backtest code decides on the same candles?

Read-only. It never talks to the engine and never places anything: it reads the engine logs (one "dewako.bots: bot <id> bar <open time>:
<OUTCOME> (<detail>)" line per evaluated candle), fetches the same closed candles from Binance's public market data (no key), runs them
through the same strategy class the bot uses (Dewako ETH 1.0) AND through an independent re-implementation of the rule, and prints one
row per candle:

  MATCH        the bot's decision equals the backtest decision
  MISMATCH     they differ (exit code 1): data, timing or code differ between the live bot and the backtest
  MISSED       a closed candle in the covered period that the bot never logged (engine down or frozen)
  NOT_EVALUATED the bot logged it but could not evaluate it (ERROR / BLOCKED: no or bad market data); not a mismatch
  INDETERMINATE the records contradict each other or the log, or the position changed between the candle close and the decision
               (exit code 3): it cannot be judged, so it is not a match
  NEAR         a MATCH where the close is within 0.05% of a threshold: a tiny data difference could have flipped it

Flat candles are compared with the entry rule. While the bot's records show a position, the exit rule (close below the previous 10-bar low
or below the 200-day average) is compared instead. Every recorded entry and exit, including a second decision on one candle, must be given
by the rule. Positions, orders and signals are read from the paper database, read-only. NOT verified: stop-loss, take-profit and time exits,
fill prices, and the candle data the bot saw at the time (candles are fetched again).

usage (on the laptop, from the repo folder):
  ..\\.venv\\Scripts\\python.exe scripts\\verify_decisions.py --logs "$HOME\\Documents\\DEWAKO-AI\\paper-state\\logs"
  options: --db FILE  --bot dewako-eth-paper  --since 2026-12-23T08:00  --until 2027-01-22T04:00  --log-utc-offset 4
           --qualification (the approved window: exactly 180 candles)  --expect N
           --candles-json FILE (offline, for tests)  --verbose (every row, not only problems)

After the rows come the position changes and exit-monitor orders, then every finding by kind: strategy divergence, risk rejection, execution
divergence, record contradiction, data. The kinds only report; MATCH / MISMATCH and the exit code follow the same rules as the rows.
Known limits: docs/VERIFY_DECISIONS_LIMITS.md.
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import pathlib
import re
import sqlite3
import sys
import urllib.request

for _b in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend"),             # inside the repo
           os.path.join(os.path.expanduser("~"), "Documents", "DEWAKO-AI", "dewako-ai-trading-engine2", "backend")):  # the laptop's copy
    if os.path.isdir(os.path.join(_b, "dewako")):
        sys.path.insert(0, _b)
        break

H4 = dt.timedelta(hours=4)
LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \S+ dewako\.bots: bot (\S+) bar (\S+): ([A-Z_]+)(?: \((.*)\))?\s*$")
NOT_EVALUATED = {"ERROR", "BLOCKED", "HALTED"}
SIGNAL_OUTCOMES_FLAT = {"NO_SIGNAL"}        # with detail "no setup": the strategy saw no entry
NEAR_PCT = 0.05
EXIT_MONITOR = "ExitMonitor"                # stop / take-profit / time exits: not strategy decisions, so not compared here
# The approved paper qualification (docs/PAPER_QUALIFICATION_BASELINE_2026-12-23.md). Its candles are those closing inside it.
QUALIFICATION_WINDOW = ("2026-12-23T11:46:08+00:00", "2027-01-22T11:46:08+00:00")
CATEGORIES = (("STRATEGY", "Strategy divergence (the decision differs from the rule, or from the one decision per candle of the backtest)"),
              ("RISK", "Risk rejections (the Risk Engine refused; not by itself a divergence)"),
              ("EXECUTION", "Execution divergence (refused, rejected, repeated, partly filled or delayed orders)"),
              ("RECORDS", "Records that contradict each other or the log"),
              ("DATA", "Candles the bot could not evaluate (data or safety state)"))


class BooksUnreadable(Exception):
    pass


class Books:
    """The bot's own position, order and signal records. `problems` lists contradictions; with any, nothing is reported as a match.
    (A plain class: tests load this script by path, where dataclass cannot resolve the module.)"""

    def __init__(self, positions=None, orders=None, signals=None, problems=None, levels=None, links=None, risk=None):
        self.positions = list(positions or [])       # (id, opened_at, closed_at or None)
        self.orders = dict(orders or {})             # signal_id -> [dict(id, side, state, quantity, filled, at)]
        self.signals = dict(signals or {})           # signal_id -> strategy_id
        self.problems = list(problems or [])
        self.levels = dict(levels or {})             # position id -> (stop_loss, take_profit)
        self.links = dict(links or {})               # order id -> position id
        self.risk = dict(risk or {})                 # signal_id -> [reasons] of each refusal by the Risk Engine

    def held_at(self, t: dt.datetime) -> bool:
        return any(o <= t and (c is None or c > t) for _, o, c in self.positions)

    def notes(self) -> list[str]:
        return [f"order {o['id']} ({o['state']}): stop, take-profit or time exit; its price and timing are not verified"
                for sid, orders in self.orders.items() if self.signals.get(sid) == EXIT_MONITOR for o in orders]


def connect_read_only(path: str) -> sqlite3.Connection:
    return sqlite3.connect(pathlib.Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)


def _utc(text: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(text)
    return (t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)).astimezone(dt.timezone.utc)


def load_books(path: str, bot: str, environment: str = "PAPER") -> Books:
    """Read the records with a read-only connection. Raises BooksUnreadable rather than assume the bot held nothing."""
    if not os.path.isfile(path):
        raise BooksUnreadable(f"no database at {path}")
    try:
        c = connect_read_only(path)
        try:
            c.execute("BEGIN")                                  # one snapshot, while the engine may be writing
            positions = c.execute("SELECT id, status, opened_at, closed_at, stop_loss, take_profit FROM positions WHERE bot_id=? AND environment=? ORDER BY id",
                                  (bot, environment)).fetchall()
            orders = c.execute("SELECT o.id, o.side, o.state, o.filled, i.intent, i.signal_id, o.quantity, o.created_at FROM orders o "
                               "JOIN execution_intents i ON i.id=o.intent_id WHERE o.bot_id=? AND o.environment=? ORDER BY o.id",
                               (bot, environment)).fetchall()
            signals = c.execute("SELECT signal_id, strategy_id FROM signals WHERE bot_id=?", (bot,)).fetchall()
            refusals = c.execute("SELECT signal_id, reasons FROM risk_decisions WHERE bot_id=? AND approved=0 ORDER BY decided_at",
                                 (bot,)).fetchall()
            events = c.execute("SELECT e.position_id, e.order_id FROM position_events e JOIN positions p ON p.id=e.position_id "
                               "WHERE p.bot_id=? AND p.environment=?", (bot, environment)).fetchall()
        finally:
            c.close()
    except sqlite3.Error as e:
        raise BooksUnreadable(f"the database could not be read ({e})") from None
    books = Books(signals={sid: strategy for sid, strategy in signals})
    for sid, reasons in refusals:
        books.risk.setdefault(sid, []).append(", ".join(json.loads(reasons)))
    for oid, side, state, filled, intent, sid, quantity, created in orders:
        books.orders.setdefault(sid, []).append(dict(id=oid, side=side, state=state, quantity=quantity, filled=filled or 0.0, at=_utc(created)))
        if sid not in books.signals:
            books.problems.append(f"order {oid} has no signal record")
        if (side, intent) not in (("BUY", "ENTRY"), ("SELL", "EXIT")):
            books.problems.append(f"order {oid} is a {side} with intent {intent}")
    linked = {o for _, o in events if o is not None}
    books.links = {o: p for p, o in events if o is not None}
    for oid, side, state, filled, intent, sid, quantity, created in orders:
        if filled and filled > 0 and oid not in linked:
            books.problems.append(f"order {oid} has fills but no position")
    buys = {o[0] for o in orders if o[1] == "BUY"}
    sells = {o[0] for o in orders if o[1] == "SELL"}
    for pid, status, opened, closed, stop, take in positions:
        books.levels[pid] = (stop, take)
        if status == "CLOSED" and not any(p == pid and o in sells for p, o in events):
            books.problems.append(f"position {pid} is CLOSED without a closing order")
        if not opened or (status == "CLOSED") != bool(closed):
            books.problems.append(f"position {pid} is {status} with opened_at={opened} closed_at={closed}")
        if not any(p == pid and o in buys for p, o in events):
            books.problems.append(f"position {pid} has no opening order")
        if opened:
            books.positions.append((pid, _utc(opened), _utc(closed) if closed else None))
    spans = sorted(books.positions, key=lambda p: p[1])
    for a, b in zip(spans, spans[1:]):
        if a[2] is None or a[2] > b[1]:
            books.problems.append(f"positions {a[0]} and {b[0]} overlap")
    return books


def parse_logs(paths: list[str], bot: str) -> dict[dt.datetime, list[tuple[str, str, str]]]:
    """bar open time (UTC) -> [(logged at, outcome, detail), ...] in log order. Re-logs after an error or a restart are kept."""
    out: dict[dt.datetime, list[tuple[str, str, str]]] = {}
    for p in sorted(paths):
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = LINE.match(line.rstrip("\n"))
                if not m or m.group(2) != bot or m.group(3) == "-":
                    continue
                bar = dt.datetime.fromisoformat(m.group(3)).astimezone(dt.timezone.utc)
                out.setdefault(bar, []).append((m.group(1), m.group(4), m.group(5) or ""))
    return out


def fetch_binance(symbol: str, start: dt.datetime, end: dt.datetime) -> list[list]:
    """Closed and open 4h klines from Binance spot public data, start..end (open times), paginated."""
    rows, t = [], int(start.timestamp() * 1000)
    stop = int(end.timestamp() * 1000)
    while t <= stop:
        url = f"https://api.binance.com/api/v3/klines?symbol={symbol}&interval=4h&startTime={t}&limit=1000"
        with urllib.request.urlopen(url, timeout=30) as r:
            batch = json.loads(r.read())
        if not batch:
            break
        rows += batch
        t = batch[-1][0] + 1
    return rows


def to_candles(rows: list[list]):
    from dewako.core.types import Candle
    return [Candle(t=dt.datetime.fromtimestamp(r[0] / 1000, dt.timezone.utc), o=float(r[1]), h=float(r[2]), l=float(r[3]),
                   c=float(r[4]), v=float(r[5])) for r in rows]


def independent(cs, regime=1200, entry=20):
    """The rule written out again, without the strategy code: close > mean of the last `regime` closes and > max high of the
    `entry` candles before the last one. Returns (signal, close, sma, prior high) or None with too little history."""
    if len(cs) < max(regime, entry + 1):
        return None
    close = cs[-1].c
    avg = sum(c.c for c in cs[-regime:]) / regime
    hi = max(c.h for c in cs[-entry - 1:-1])
    return close > avg and close > hi, close, avg, hi


def strategy_says(cs, symbol: str) -> bool | None:
    from dewako.core.types import MarketState
    from dewako.strategies.dewako_eth import DewakoETH
    s = DewakoETH()
    if not s._ready(cs):
        return None
    return s.generate_signal(MarketState(symbol=symbol, as_of=cs[-1].t, candles=cs)) is not None


def independent_exit(cs, regime=1200, exit_bars=10):
    """The exit rule written out again: close < min low of the `exit_bars` candles before the last one, or close < mean of the last
    `regime` closes. Returns (exit, close, sma, prior low) or None with too little history."""
    if len(cs) < max(regime, exit_bars + 1):
        return None
    close = cs[-1].c
    avg = sum(c.c for c in cs[-regime:]) / regime
    low = min(c.l for c in cs[-exit_bars - 1:-1])
    return close < low or close < avg, close, avg, low


def strategy_exit_says(cs, symbol: str) -> bool | None:
    from dewako.core.types import MarketState
    from dewako.strategies.dewako_eth import DewakoETH
    s = DewakoETH()
    if not s._ready(cs):
        return None
    state = MarketState(symbol=symbol, as_of=cs[-1].t, candles=cs)
    return s.manage_position(state, {"side": "BUY", "quantity": 1.0, "entry_price": cs[-1].c}) is not None


def decision_ids(candle, symbol: str) -> tuple[str, str]:
    """The signal ids the bot itself gives an entry and an exit decided on this candle (SignalEngine._id), so records are matched to
    candles by identity, not by guessing from timestamps."""
    from dewako.core.types import MarketState, Side
    from dewako.strategies.dewako_eth import DewakoETH
    from dewako.strategies.signal_engine import SignalEngine
    s = DewakoETH()
    state = MarketState(symbol=symbol, as_of=candle.t, candles=[candle])
    return SignalEngine._id(s, state, Side.BUY, "ENTRY"), SignalEngine._id(s, state, Side.SELL, "MANAGE")


def classify(entries: list[tuple[str, str, str]]) -> tuple[str, str, str, str]:
    """From every line logged for one bar, the first that evaluated the strategy: (kind, outcome, detail, logged at), with kind in
    'quiet' (no setup, whether flat or holding), 'action', 'signal_rejected', 'not_evaluated'. Later decisions on the same bar are
    checked through the records."""
    for logged_at, outcome, detail in entries:
        if outcome in NOT_EVALUATED:
            continue
        if outcome == "NO_SIGNAL" and detail == "no setup":
            return "quiet", outcome, detail, logged_at
        if outcome == "NO_SIGNAL":            # rejected / strategy error: the strategy did not give a clean answer
            return "signal_rejected", outcome, detail, logged_at
        return "action", outcome, detail, logged_at      # EXECUTED, RISK_REJECTED, ... : the strategy produced a signal
    last = entries[-1]
    return "not_evaluated", last[1], last[2], last[0]


def _log_time(logged_at: str, offset_hours: float | None) -> dt.datetime:
    """Engine logs carry local time without a zone: the given offset, else this computer's zone (right on the computer that wrote them)."""
    t = dt.datetime.strptime(logged_at, "%Y-%m-%d %H:%M:%S")
    if offset_hours is not None:
        t = t.replace(tzinfo=dt.timezone(dt.timedelta(hours=offset_hours)))
    return t.astimezone(dt.timezone.utc)


def qualification_interval() -> tuple[dt.datetime, dt.datetime]:
    """First and last candle open time of the approved window: the candles that close after its start and not after its end."""
    start, end = (_utc(x) for x in QUALIFICATION_WINDOW)
    step = int(H4.total_seconds())
    first_close = (int(start.timestamp()) // step + 1) * step
    last_close = int(end.timestamp()) // step * step
    return tuple(dt.datetime.fromtimestamp(t, dt.timezone.utc) - H4 for t in (first_close, last_close))


def expected_candles(since: dt.datetime, until: dt.datetime) -> list[dt.datetime]:
    """Every 4h candle open time from `since` to `until`, both included."""
    step = int(H4.total_seconds())
    t = -(-int(since.timestamp()) // step) * step
    return [dt.datetime.fromtimestamp(x, dt.timezone.utc) for x in range(t, int(until.timestamp()) + 1, step)]


def _event(bar, at, source, outcome, category, detail):
    return dict(bar=bar, at=at, source=source, outcome=outcome, category=category, detail=detail)


def _judge(bar, entries, cs, symbol, books: Books, offset):
    """(status, expected, numbers or None, note, held, events) for one candle. Every log line, order and risk refusal of the candle is
    judged on its own; the status is the worst of them."""
    close_at = bar + H4
    entry_id, exit_id = decision_ids(cs[-1], symbol)
    entry_sig, exit_sig = entry_id in books.signals, exit_id in books.signals
    said_in, said_out = strategy_says(cs, symbol), strategy_exit_says(cs, symbol)
    ind_in, ind_out = independent(cs), independent_exit(cs)
    if said_in is None or ind_in is None or said_out is None or ind_out is None:
        return "MISMATCH", "-", None, "fewer than 1,200 candles of history", False, []
    holding = books.held_at(close_at)
    due, said, ind = (ind_out[0], said_out, ind_out) if holding else (ind_in[0], said_in, ind_in)
    expected = ("exit" if said else "hold") if holding else ("signal" if said else "no setup")
    wrong, unsure, events = [], [], []

    def flag(into, text):
        if text not in into:
            into.append(text)

    if said_in != ind_in[0] or said_out != ind_out[0]:
        flag(wrong, "the strategy class and the independent rule disagree")
    if entry_sig and not ind_in[0]:
        flag(wrong, "an entry was decided that the entry rule does not give")
    elif entry_sig and holding:
        flag(wrong, "an entry was decided on a candle at whose close a position was held")
    if exit_sig and not ind_out[0]:
        flag(wrong, "an exit was decided that the exit rule does not give")
    elif exit_sig and not holding:
        flag(wrong, "an exit was decided on a candle at whose close nothing was held")
    for text in wrong:
        events.append(_event(bar, None, "records", "-", "STRATEGY", text))

    orders = {"entry": books.orders.get(entry_id, []), "exit": books.orders.get(exit_id, [])}
    primary = classify(entries) if entries else None
    refused_before, action_lines, first = False, 0, True
    for logged_at, outcome, detail in entries or []:
        at = _log_time(logged_at, offset) if books.positions or any(orders.values()) else None   # only needed against records
        label = f"{outcome} ({detail})" if detail else outcome
        category, note = None, ""
        is_first = first and outcome not in NOT_EVALUATED
        if outcome in NOT_EVALUATED:
            category = "EXECUTION" if outcome == "BLOCKED" and (entry_sig or exit_sig) else "DATA"
            note = "the engine refused the order" if category == "EXECUTION" else "not evaluated"
            refused_before = refused_before or category == "EXECUTION"
        elif outcome == "NO_SIGNAL" and detail == "no setup":
            held = books.held_at(at) if books.positions else False
            if books.positions and at < close_at - dt.timedelta(seconds=1):
                flag(unsure, "logged before the candle closed: check --log-utc-offset")
                category, note = "RECORDS", unsure[-1]
            elif books.positions and held != books.held_at(at + dt.timedelta(seconds=1)):
                flag(unsure, "a position opened or closed in the same second as the decision")
                category, note = "RECORDS", unsure[-1]
            elif is_first and held != holding:
                flag(unsure, "the position changed between the candle close and the decision")
                category, note = "RECORDS", unsure[-1]
            elif (ind_out if held else ind_in)[0]:
                text = f"the {'exit' if held else 'entry'} rule was met while {'holding' if held else 'flat'} and the bot did nothing"
                if held and books.problems:      # "it was holding" rests on records that contradict each other: not proof either way
                    flag(unsure, "the holding state at this decision cannot be established from the records")
                    category, note = "RECORDS", unsure[-1]
                else:
                    flag(wrong, text)
                    category, note = "STRATEGY", text
        elif outcome == "NO_SIGNAL":
            flag(wrong, "the strategy gave no clean answer")
            category, note = "STRATEGY", wrong[-1]
        else:
            action_lines += 1
            if not (entry_sig or exit_sig):
                flag(unsure, "the log shows a decision but there is no signal record for this candle")
                category, note = "RECORDS", unsure[-1]
                if not (ind_in[0] or ind_out[0]):
                    flag(wrong, "the bot decided something that neither rule gives")
                    category, note = "STRATEGY", wrong[-1]
            else:
                side = "exit" if exit_sig and not entry_sig else "entry"
                if entry_sig and exit_sig and orders["exit"]:
                    side = min(("entry", "exit"), key=lambda k: min((abs((o["at"] - at).total_seconds()) for o in orders[k]), default=1e12))
                if outcome == "RISK_REJECTED":
                    category, note = "RISK", f"the Risk Engine refused the {side}"
                    refused_before = True
                elif outcome != "EXECUTED":
                    category = "EXECUTION"
                    note = f"repeat of an {side} already recorded; no new order" if outcome == "DUPLICATE" else f"{side} order not completed"
                    refused_before = refused_before or outcome == "REJECTED"
                elif refused_before:
                    category, note = "EXECUTION", f"{side} filled after an earlier refusal on this candle; the backtest decides once, at the close"
                if is_first and (exit_sig and not entry_sig) != holding and not wrong:
                    flag(unsure, "the position changed between the candle close and the decision")
        events.append(_event(bar, at, "log", outcome, category, f"{label}: {note}" if note else label))
        first = first and outcome in NOT_EVALUATED

    for side, sid in (("entry", entry_id), ("exit", exit_id)):
        for reasons in books.risk.get(sid, []):
            events.append(_event(bar, None, "risk", "REFUSED", "RISK", f"{side}: {reasons}"))
        for o in orders[side]:
            problem = o["state"] != "FILLED" or o["filled"] < o["quantity"] - 1e-9
            late = (o["at"] - close_at).total_seconds() / 60
            events.append(_event(bar, o["at"], "order", o["state"], "EXECUTION" if problem else None,
                                 f"{side} order {o['id']} {o['state']}, filled {o['filled']:g} of {o['quantity']:g}, {late:.0f} min after the close"))
    if (orders["entry"] or orders["exit"]) and entries and not action_lines:
        flag(unsure, "an order is recorded but no log line shows that decision")
        events.append(_event(bar, None, "records", "-", "RECORDS", unsure[-1]))
    if not entries:
        flag(unsure, "a signal record exists but there is no log line")
        events.append(_event(bar, None, "records", "-", "RECORDS", unsure[-1]))

    notes = [f"{side} order {o['state']}" for side in ("entry", "exit") for o in orders[side] if o["state"] != "FILLED"]
    if wrong:
        status, notes = "MISMATCH", wrong + notes
    elif unsure:
        status, notes = "INDETERMINATE", unsure + notes
    elif primary and primary[0] == "not_evaluated":
        status = "NOT_EVALUATED"
    else:
        status = "MATCH"
        gap = min(abs(ind[1] - ind[2]) / ind[2], abs(ind[1] - ind[3]) / ind[3]) * 100
        if gap < NEAR_PCT:
            status, notes = "NEAR", [f"close within {gap:.3f}% of a threshold"] + notes
    if books.problems and status in ("MATCH", "NEAR"):
        status, notes = "INDETERMINATE", [f"records are inconsistent: {books.problems[0]}"] + notes
    return status, expected, ind, "; ".join(notes), holding, events


def _transitions_and_monitor_exits(candles, books: Books, since, until) -> list[dict]:
    """Position openings and closings, and every exit-monitor order, each on the candle that was the latest closed one at that moment.
    Stop and take-profit are compared with the refetched candle in which they happened; that is shown, never scored."""
    step = int(H4.total_seconds())

    def bar_of(t):
        return dt.datetime.fromtimestamp(int(t.timestamp()) // step * step, dt.timezone.utc) - H4

    def inside(bar):
        return (since is None or bar >= since) and (until is None or bar <= until)

    out, by_t = [], {c.t: c for c in candles}
    for pid, opened, closed in books.positions:
        for t, what in ((opened, "OPENED"), (closed, "CLOSED")):
            if t is not None and inside(bar_of(t)):
                out.append(_event(bar_of(t), t, "position", what, None, f"position {pid} {what.lower()}"))
    for sid, orders in books.orders.items():
        if books.signals.get(sid) != EXIT_MONITOR:
            continue
        reason = sid.split(":")[2] if sid.count(":") >= 3 else "EXIT"
        for o in orders:
            bar = bar_of(o["at"])
            if not inside(bar):
                continue
            stop, take = books.levels.get(books.links.get(o["id"]), (None, None))
            candle = by_t.get(bar + H4)
            level, reached = (stop, candle and stop and candle.l <= stop) if reason == "STOP" else (take, candle and take and candle.h >= take)
            if reason not in ("STOP", "TAKE_PROFIT"):
                check = "not checked against price"
            elif candle is None or level is None:
                check = "candle or level not available to check"
            else:
                check = f"level {level:.2f} {'reached' if reached else 'NOT reached'} by the refetched candle (low {candle.l:.2f}, high {candle.h:.2f})"
            out.append(_event(bar, o["at"], "exit monitor", reason, "EXECUTION" if o["state"] != "FILLED" else None,
                              f"order {o['id']} {o['state']}: {check}"))
    return out


def verify(logged, candles, symbol: str, since: dt.datetime | None = None, now: dt.datetime | None = None, *, books: Books,
           until: dt.datetime | None = None, log_utc_offset: float | None = None, events: list | None = None):
    """Rows of (bar, status, logged, expected, close, sma, high or low, note, holding) and counts. With `since` and `until`, exactly the
    closed candles of that interval are reported, whatever the log holds. `events`, if given, receives every decision."""
    now = now or dt.datetime.now(dt.timezone.utc)
    by_t = {c.t: i for i, c in enumerate(candles)}
    bars = sorted(b for b in logged if (since is None or b >= since) and (until is None or b <= until))
    rows, counts = [], {}
    if since is not None and until is not None:
        every = [b for b in expected_candles(since, until) if b + H4 <= now]
    elif not bars:
        return rows, counts
    else:
        start = bars[0] if since is None else expected_candles(since, since + H4)[0]
        last = bars[-1]
        while until is not None and last + H4 <= until and last + 2 * H4 <= now:
            last += H4
        every = expected_candles(start, last)
    known = {sid for c in candles for sid in decision_ids(c, symbol)}
    stray = [f"signal {sid} belongs to no candle" for sid, strategy in books.signals.items() if sid not in known and strategy != EXIT_MONITOR]
    books.problems.extend(x for x in stray if x not in books.problems)       # reported by main() as well
    for bar in every:
        i = by_t.get(bar)
        cs = None if i is None else candles[max(0, i - 1209): i + 1]   # the bot evaluates the last ~1210 closed candles ending at this bar
        entries = logged.get(bar)
        recorded = cs is not None and any(sid in books.signals for sid in decision_ids(cs[-1], symbol))
        ind, holding, found = None, books.held_at(bar + H4), []
        got = "-"
        if entries:
            _, outcome, detail, _ = classify(entries)
            got = f"{outcome} ({detail})" if detail else outcome
        if not entries and not recorded:
            status, exp, note = "MISSED", "-", "no log line for this closed candle"
        elif cs is None:
            status, exp, note = "MISMATCH", "-", "candle not found in the Binance data"
        elif any(b.t - a.t != H4 for a, b in zip(cs, cs[1:])):
            status, exp, note = "INDETERMINATE", "-", "the refetched candle history has a gap or is out of order"
        else:
            status, exp, ind, note, holding, found = _judge(bar, entries, cs, symbol, books, log_utc_offset)
        close, avg, level = (ind[1], ind[2], ind[3]) if ind else (None, None, None)
        rows.append((bar, status, got, exp, close, avg, level, note, holding))
        counts[status] = counts.get(status, 0) + 1
        if events is not None:
            events.extend(found)
    if events is not None:
        events.extend(_transitions_and_monitor_exits(candles, books, since, until))
    return rows, counts


def main(argv=None, now: dt.datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--logs", default=os.path.join(os.path.expanduser("~"), "Documents", "DEWAKO-AI", "paper-state", "logs"))
    ap.add_argument("--bot", default="dewako-eth-paper")
    ap.add_argument("--symbol", default="ETH/USDT")
    ap.add_argument("--since", help="first bar date to check, e.g. 2026-11-13")
    ap.add_argument("--until", help="last candle (open time, UTC) that must be covered, e.g. 2027-01-22T04:00")
    ap.add_argument("--db", default=os.path.join(os.path.expanduser("~"), "Documents", "DEWAKO-AI", "paper-state", "dewako_trading.db"),
                    help="the paper database, opened read-only: positions, orders and signals")
    ap.add_argument("--qualification", action="store_true",
                    help="report exactly the candles of the approved 30-day window (cannot be combined with --since/--until)")
    ap.add_argument("--expect", type=int, help="stop unless the requested interval has exactly this many distinct candles")
    ap.add_argument("--log-utc-offset", type=float, help="hours the log's local time is ahead of UTC (default: this computer's zone)")
    ap.add_argument("--candles-json", help="Binance kline rows in a JSON file instead of fetching (offline use, tests)")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args(argv)
    now = now or dt.datetime.now(dt.timezone.utc)
    since = _utc(a.since) if a.since else None
    until = _utc(a.until) if a.until else None
    if a.qualification:
        if since or until:
            print("nothing verified: --qualification sets the interval; do not give --since or --until with it")
            return 2
        since, until = qualification_interval()
        a.expect = a.expect or len(expected_candles(since, until))
        if a.expect != 180:
            print(f"nothing verified: the qualification window has 180 candles, not {a.expect}")
            return 2
    wanted = expected_candles(since, until) if since and until else None
    if a.expect is not None and (wanted is None or len(set(wanted)) != a.expect):
        print(f"nothing verified: the interval has {len(set(wanted or []))} distinct candles, not {a.expect}")
        return 2
    paths = [p for p in glob.glob(os.path.join(a.logs, "engine-*.log")) if not p.endswith(".out.log")]
    logged = parse_logs(paths, a.bot)
    if not logged and not wanted:                           # with an interval, an empty log still gets every candle reported
        print(f"no decisions of bot {a.bot} in {len(paths)} log file(s) in {a.logs}")
        return 2
    try:
        books = load_books(a.db, a.bot)
    except BooksUnreadable as e:
        print(f"nothing verified: {e}. Held positions cannot be known without the records.")
        return 2
    first = min(list(logged) + ([since] if since else []))
    last = max(list(logged) + ([until] if until else []))
    if a.candles_json:
        with open(a.candles_json) as f:
            rows = json.load(f)
    else:
        rows = fetch_binance(a.symbol.replace("/", ""), first - 1215 * H4, min(last + 2 * H4, now))
    candles = to_candles(rows)
    if len({c.t for c in candles}) != len(candles):
        print("nothing verified: the candle data contains duplicate candles")
        return 2
    events: list = []
    out, counts = verify(logged, candles, a.symbol, since, now, books=books, until=until, log_utc_offset=a.log_utc_offset, events=events)
    if wanted:
        pending = [t for t in wanted if t + H4 > now]
        with_line = sum(1 for r in out if r[0] in logged)
        missed = counts.get("MISSED", 0)
        complete = not pending and not missed and with_line == len(wanted)
        print(f"interval: expected {len(wanted)} distinct candles, {wanted[0]:%Y-%m-%d %H:%M} to {wanted[-1]:%Y-%m-%d %H:%M} UTC (open times)")
        print(f"coverage {'COMPLETE' if complete else 'INCOMPLETE'}: reported {len({r[0] for r in out})}, with a decision line {with_line}, "
              f"MISSED {missed}, not yet closed {len(pending)}")
    else:
        complete, with_line = True, len(out)
    if out:
        print(f"bot {a.bot}: {len(out)} candles from {out[0][0]:%Y-%m-%d %H:%M} to {out[-1][0]:%Y-%m-%d %H:%M} UTC "
              f"(bar = candle open time; Dubai = UTC+4, logged 4h later at the close)")
    for bar, status, got, exp, close, avg, level, note, holding in out:
        if a.verbose or status != "MATCH" or note:
            name = "10-bar low" if holding else "20-bar high"
            nums = f" close {close:.2f} | 200d avg {avg:.2f} | {name} {level:.2f}" if close is not None else ""
            print(f"  {bar:%m-%d %H:%M} {status:<13} {'held' if holding else 'flat'} bot: {got:<28} backtest: {exp:<9}{nums}{('  ' + note) if note else ''}")
    for text in books.problems:
        print(f"  RECORDS: {text}")
    for text in books.notes():
        print(f"  NOT VERIFIED: {text}")
    trail = [e for e in events if e["source"] in ("position", "exit monitor")]
    print(f"Position changes and exit-monitor orders: {len(trail)}")
    for e in sorted(trail, key=lambda e: e["at"]):
        print(f"  {e['bar']:%m-%d %H:%M} {e['at']:%m-%d %H:%M:%S} {e['source']}: {e['outcome']}: {e['detail']}")
    for key, title in CATEGORIES:
        found = [e for e in events if e["category"] == key]
        print(f"{title}: {len(found)}")
        for e in found:
            print(f"  {e['bar']:%m-%d %H:%M} [{e['source']}] {e['detail']}")
    print("summary: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "no closed candle"))
    if not with_line:
        print("RESULT: nothing verified - no decision line in the requested interval")
        return 2
    bad, unsure = counts.get("MISMATCH", 0), counts.get("INDETERMINATE", 0) + len(books.problems)
    print("RESULT: " + ("MISMATCH - the live bot did not decide what the backtest decides; send this output" if bad else
                        "INDETERMINATE - some candles cannot be judged from the records; this is not a pass" if unsure else
                        "no mismatch among the candles checked, but coverage is INCOMPLETE" if not complete else
                        "every evaluated candle matches the backtest"))
    return 1 if bad else 3 if unsure else 0


if __name__ == "__main__":
    sys.exit(main())
