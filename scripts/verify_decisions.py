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
  UNRESOLVED   the decision matches, but a required exit was refused, rejected or not done, or a stop is not supported by the candles
               (exit code 3): not a status the qualification criteria accept or reject by name
  NEAR         a MATCH where the close is within 0.05% of a threshold: a tiny data difference could have flipped it

Flat candles are compared with the entry rule. While the bot's records show a position, the exit rule (close below the previous 10-bar low
or below the 200-day average) is compared instead. Every recorded entry and exit, including a second decision on one candle, must be given
by the rule. Positions, orders and signals are read from the paper database, read-only. NOT verified: stop-loss, take-profit and time exits,
fill prices, and the candle data the bot saw at the time (candles are fetched again).

Five outcomes are reported apart for each candle that has something to report: strategy (was the decision the rule's), execution (was
the required trade carried out), risk (did the Risk Engine refuse), evidence (do the log and the records agree) and qualification.
Anything UNRESOLVED or INDETERMINATE blocks; there is no switch that waives it. No timing limit is approved, so decision and fill delays
are reported, not judged, and no run is automatically clean: the exit code is 1 (mismatch), 2 (nothing verified) or 3 (not established,
whether routine or with findings; the FINDINGS and EXIT lines say which). This script never grants qualification.

usage (on the laptop, from the repo folder):
  ..\\.venv\\Scripts\\python.exe scripts\\verify_decisions.py --logs "$HOME\\Documents\\DEWAKO-AI\\paper-state\\logs"
  --explanations FILE   JSON {"candle open time": "reason"} for MISSED / NOT_EVALUATED candles; shown, never changes a status
  --policy downtime-v3 --window-start T --window-end T
                        for a window that started after that policy's approval: every candle closing inside it needs a decision line,
                        explained or not (docs/DOWNTIME_EVIDENCE_CLASSES.md). Refused for the 23 December window.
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
REL_TOL = 1e-9                              # floating-point noise only, the same figure as dewako/risk/sizing.py; not an acceptance margin
# A log outcome after which the bot's order can have filled
REACHED_EXCHANGE = ("EXECUTED", "DUPLICATE", "UNRESOLVED", "FAILED")
# The approved rule for late decisions and fills. None: nothing is approved, so no run is automatically clean. Changing this needs the
# owner's approval of a policy; it is deliberately not a command-line option, and no threshold is applied to earlier evidence.
TIMING_POLICY = None
NOT_CHECKED = (
    "gaps: the pass rule of no gap over 255 minutes without a bot decision; see scripts/verify_gaps.py",
    "accounting reconciliation across the whole ledger: `-Action testbot` (report) compares cash with the trades; `-Action reconcile`",
    "risk sizing correctness: the stored approved quantity is the order quantity itself; see scripts/verify_risk.py",
    "unexplained stops of the engine, incidents, and the test-bot criteria",
)
# The paper exchange's bid is its last traded price x (1 - slippage); the exit monitor compares that bid with the stop and take-profit
# (paper_trading/paper_exchange.py, execution/exit_monitor.py). A test keeps this equal to the exchange's own value.
PAPER_SELL_SLIPPAGE = 0.0005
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

    def __init__(self, positions=None, orders=None, signals=None, problems=None, levels=None, links=None, risk=None, stops=None, filled_at=None):
        self.positions = list(positions or [])       # (id, opened_at, closed_at or None)
        self.orders = dict(orders or {})             # signal_id -> [dict(id, side, state, quantity, filled, at)]
        self.signals = dict(signals or {})           # signal_id -> strategy_id
        self.problems = list(problems or [])
        self.levels = dict(levels or {})             # position id -> (stop_loss, take_profit)
        self.links = dict(links or {})               # order id -> position id
        self.risk = dict(risk or {})                 # signal_id -> [reasons] of each refusal by the Risk Engine
        self.stops = dict(stops or {})               # signal_id -> the stop price stored with the signal
        self.filled_at = dict(filled_at or {})       # order id -> time of its last recorded trade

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


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= max(REL_TOL * max(abs(a), abs(b)), 1e-12)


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
            signals = c.execute("SELECT signal_id, strategy_id, stop_price, take_profit_price FROM signals WHERE bot_id=?", (bot,)).fetchall()
            approvals = dict(c.execute("SELECT o.id, r.quantity FROM orders o JOIN execution_intents i ON i.id=o.intent_id "
                                       "JOIN risk_decisions r ON r.risk_decision_id=i.risk_decision_id "
                                       "WHERE o.bot_id=? AND r.approved=1", (bot,)).fetchall())
            traded = dict(c.execute("SELECT t.order_id, SUM(t.quantity) FROM trades t JOIN orders o ON o.id=t.order_id "
                                    "WHERE o.bot_id=? GROUP BY t.order_id", (bot,)).fetchall())
            last_fill = dict(c.execute("SELECT t.order_id, MAX(t.created_at) FROM trades t JOIN orders o ON o.id=t.order_id "
                                       "WHERE o.bot_id=? GROUP BY t.order_id", (bot,)).fetchall())
            sizes = dict(c.execute("SELECT id, quantity FROM positions WHERE bot_id=? AND environment=?", (bot, environment)).fetchall())
            refusals = c.execute("SELECT signal_id, reasons FROM risk_decisions WHERE bot_id=? AND approved=0 ORDER BY decided_at",
                                 (bot,)).fetchall()
            events = c.execute("SELECT e.position_id, e.order_id FROM position_events e JOIN positions p ON p.id=e.position_id "
                               "WHERE p.bot_id=? AND p.environment=?", (bot, environment)).fetchall()
        finally:
            c.close()
    except sqlite3.Error as e:
        raise BooksUnreadable(f"the database could not be read ({e})") from None
    books = Books(signals={row[0]: row[1] for row in signals}, stops={row[0]: row[2] for row in signals})
    levels_of = {row[0]: (row[2], row[3]) for row in signals}
    books.filled_at = {oid: _utc(t) for oid, t in last_fill.items() if t}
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
    for oid, side, state, filled, intent, sid, quantity, created in orders:
        approved = approvals.get(oid)
        if approved is None:
            books.problems.append(f"order {oid} has no approval from the Risk Engine on record")
        elif quantity > approved * (1 + REL_TOL):
            books.problems.append(f"order {oid} is for {quantity:g}, more than the Risk Engine approved ({approved:g})")
        if not _same(traded.get(oid, 0.0), filled or 0.0):
            books.problems.append(f"order {oid} shows {filled or 0:g} filled but its trades add up to {traded.get(oid, 0.0):g}")
    for pid, status, opened, closed, stop, take in positions:
        mine = [o for o in orders if books.links.get(o[0]) == pid]
        left = sum((o[3] or 0.0) * (1 if o[1] == "BUY" else -1) for o in mine)
        if mine and not _same(sizes[pid], left):
            books.problems.append(f"position {pid} has quantity {sizes[pid]:g} but bought minus sold is {left:g}")
        for o in mine:
            if o[1] == "BUY" and levels_of.get(o[5]) is not None and (stop, take) != levels_of[o[5]]:
                books.problems.append(f"position {pid} has stop {stop} and take-profit {take}, but its entry signal recorded "
                                      f"{levels_of[o[5]][0]} and {levels_of[o[5]][1]}")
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


def strategy_stop(cs, symbol: str) -> float:
    """The stop the strategy class gives for an entry on this candle. Only call where it gives a signal."""
    from dewako.core.types import MarketState
    from dewako.strategies.dewako_eth import DewakoETH
    return DewakoETH().generate_signal(MarketState(symbol=symbol, as_of=cs[-1].t, candles=cs)).stop_price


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


def is_decision(outcome: str, detail: str) -> bool:
    """A completed decision: the strategy was evaluated and the bot settled what to do. It says nothing about whether a trade happened:
    a risk refusal is a completed decision and not an execution."""
    if outcome == "NO_SIGNAL":
        return not detail.startswith(("strategy error", "rejected:"))
    return outcome in ("EXECUTED", "DUPLICATE", "RISK_REJECTED")


def closes_inside(bar_open: dt.datetime, start: dt.datetime, end: dt.datetime) -> bool:
    """Whether what happens on a candle belongs to a window: the candle closes after its start and not after its end."""
    return start < bar_open + H4 <= end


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


def paper_bid(price: float) -> float:
    return price * (1 - PAPER_SELL_SLIPPAGE)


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
    every = orders["entry"] + orders["exit"]
    logged_outcomes = [outcome for _, outcome, _ in entries or []]
    contradictions = []
    if logged_outcomes.count("EXECUTED") > sum(1 for o in every if o["filled"] > 0):
        contradictions.append("a line says EXECUTED but no filled order is recorded for it")
    if "REJECTED" in logged_outcomes and not any(o["state"] == "REJECTED" for o in every):
        contradictions.append("a line says REJECTED but no rejected order is recorded")
    if "RISK_REJECTED" in logged_outcomes and not (books.risk.get(entry_id) or books.risk.get(exit_id)):
        contradictions.append("a line says RISK_REJECTED but no refusal is recorded")
    if entries and any(o["filled"] > 0 for o in every) and not any(x in REACHED_EXCHANGE for x in logged_outcomes):
        contradictions.append("an order filled but no line shows it reaching the exchange")
    if orders["entry"] and said_in and any(o["filled"] > 0 for o in orders["entry"]):
        rule_stop = strategy_stop(cs, symbol)
        stored = books.stops.get(entry_id)
        if stored is None or not _same(stored, rule_stop):
            contradictions.append(f"the stored stop {stored} differs from the strategy rule on the refetched candles ({rule_stop:.8g})")
    for text in contradictions:
        events.append(_event(bar, None, "records", "-", "RECORDS", text))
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
    elif unsure or contradictions:
        status, notes = "INDETERMINATE", unsure + contradictions + notes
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

    def candle_of(t):                                    # the candle in which the price moved, as for a missed stop
        return dt.datetime.fromtimestamp(int(t.timestamp()) // step * step, dt.timezone.utc)

    def bar_of(t):                                       # the latest candle closed at that moment: the one a position change follows from
        return candle_of(t) - H4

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
            bar = candle_of(o["at"])
            if not inside(bar):
                continue
            stop, take = books.levels.get(books.links.get(o["id"]), (None, None))
            candle = by_t.get(bar)
            level, reached = ((stop, candle and stop and paper_bid(candle.l) <= stop) if reason == "STOP"
                              else (take, candle and take and paper_bid(candle.h) >= take))
            if reason not in ("STOP", "TAKE_PROFIT"):
                check = "not checked against price"
            elif candle is None or level is None:
                check = "candle or level not available to check"
            else:
                check = f"level {level:.2f} {'reached' if reached else 'NOT reached'} by the refetched candle (low {candle.l:.2f}, high {candle.h:.2f})"
            out.append(_event(bar, o["at"], "exit monitor", reason, "EXECUTION" if o["state"] != "FILLED" else None,
                              f"order {o['id']} {o['state']}: {check}"))
    return out


def _item(bar, axis, text, *, state=None, due=None, decision=False, unresolves=False):
    """axis: EXECUTION, RISK or REENTRY. state: what happened to the trade. due: the trade the rule required. decision: the owner must
    say how it counts. unresolves: a MATCH on this candle becomes UNRESOLVED."""
    return dict(bar=bar, axis=axis, text=text, state=state, due=due, decision=decision, unresolves=unresolves)


def _decision_items(bar, entries, cs, symbol: str, books: Books, offset) -> list[dict]:
    """Open items for one closed candle: a required exit or entry that was not carried out, and every second entry on one candle."""
    close_at = bar + H4
    entry_id, exit_id = decision_ids(cs[-1], symbol)
    ind_in, ind_out = independent(cs), independent_exit(cs)
    if ind_in is None or ind_out is None:
        return []
    logged = [o for _, o, _ in entries or []]
    refusals = [o for o in logged if o in ("RISK_REJECTED", "REJECTED", "BLOCKED")]
    entry_orders = books.orders.get(entry_id, [])
    entered = any(o["state"] == "FILLED" for o in entry_orders)
    out = []

    def exit_item(text):
        out.append(_item(bar, "EXECUTION", text, state="NOT DONE", due="exit", unresolves=True))

    held = [p for p in books.positions if p[1] <= close_at and (p[2] is None or p[2] > close_at)]
    if held:
        if ind_out[0]:
            exits = books.orders.get(exit_id, [])
            unseen = not any(o not in NOT_EVALUATED for o in logged) and not any(o["state"] == "FILLED" for o in exits)
            if unseen or any(p[2] is None or p[2] >= close_at + H4 for p in held):
                exit_item("a required exit was not done by the strategy: the candle was not evaluated, or the position stayed open")
            if any(o["state"] != "FILLED" for o in exits) or (refusals and (exit_id in books.signals or not entries)):
                exit_item("a required exit was refused, rejected or only partly filled")
            elif refusals and entry_id not in books.signals:
                exit_item("a required exit was refused or could not be evaluated")
        if entry_id in books.signals:
            what = ("TRADED" if entered else "ATTEMPTED, order not filled" if entry_orders else "ATTEMPTED, no order")
            out.append(_item(bar, "REENTRY", f"{what}: a second entry on a candle at whose close a position was held "
                                             f"(log: {', '.join(logged) or 'no line'})"))
        return out
    if ind_in[0]:
        if not entered:
            if "RISK_REJECTED" in logged:
                out.append(_item(bar, "RISK", "the Risk Engine refused the entry; the backtest enters at the close and the bot holds nothing",
                                 state="NOT DONE", due="entry", decision=True))
            else:
                out.append(_item(bar, "EXECUTION", "the backtest enters on this candle and the bot holds nothing",
                                 state="NOT DONE", due="entry", decision=True))
        elif refusals or any(o["state"] != "FILLED" for o in entry_orders):
            out.append(_item(bar, "EXECUTION", "the entry was filled after a refusal or rejection; the backtest enters at the close",
                             state="FILLED AFTER REFUSAL", decision=True))
            if "RISK_REJECTED" in logged:
                out.append(_item(bar, "RISK", "the Risk Engine refused the entry before it was filled", decision=True))
    # Bought, stopped out, and the same candle's signal came again: the engine's duplicate guard placed nothing, but it was attempted
    opened = {books.links.get(o["id"]) for o in entry_orders if o["filled"] > 0}
    for sid, orders in books.orders.items():
        if books.signals.get(sid) != EXIT_MONITOR or sid.split(":")[2:3] != ["STOP"]:
            continue
        for sale in orders:
            if sale["state"] == "FILLED" and books.links.get(sale["id"]) in opened and any(
                    o == "DUPLICATE" and _log_time(at, offset) > sale["at"] for at, o, _ in entries or []):
                out.append(_item(bar, "REENTRY", "ATTEMPTED, no order: the same entry came again after a stop and the duplicate guard "
                                                 "refused it", decision=True))
    return out


def _stop_items(candles, books: Books, since, until, now, horizon=None) -> list[dict]:
    """Stops the candle evidence does not support: a level reached with no stop exit, or a stop or take-profit sale the candle does not
    reach. A candle's high and low do not show their order, so a candle the position was held for only partly cannot clear it."""
    step = int(H4.total_seconds())
    out, by_t = [], {c.t: c for c in candles}

    def inside(bar):
        return (since is None or bar >= since) and (until is None or bar <= until)

    stop_sales = {}                                                  # position id -> times of filled stop exits
    for sid, orders in books.orders.items():
        if books.signals.get(sid) != EXIT_MONITOR:
            continue
        reason = sid.split(":")[2] if sid.count(":") >= 3 else "EXIT"
        for o in orders:
            pid = books.links.get(o["id"])
            if pid is None:                                          # a sale that filled nothing has no position event
                pid = int(sid.split(":")[1])
            bar = dt.datetime.fromtimestamp(int(o["at"].timestamp()) // step * step, dt.timezone.utc)      # where the price moved
            if reason == "STOP" and o["state"] == "FILLED":
                stop_sales.setdefault(pid, []).append(o["at"])
            if not inside(bar):
                continue
            if o["state"] != "FILLED":
                out.append(_item(bar, "EXECUTION", f"{reason.lower()} exit order {o['id']} {o['state']}", state="NOT DONE", unresolves=True))
                continue
            stop, take = books.levels.get(pid, (None, None))
            candle = by_t.get(bar)
            level = stop if reason == "STOP" else take if reason == "TAKE_PROFIT" else None
            if reason not in ("STOP", "TAKE_PROFIT"):
                out.append(_item(bar, "EXECUTION", f"exit order {o['id']} ({reason}) cannot be checked against price",
                                 state="UNPROVEN", unresolves=True))
            elif candle is None or level is None or (paper_bid(candle.l) > level if reason == "STOP" else paper_bid(candle.h) < level):
                out.append(_item(bar, "EXECUTION", f"{reason.lower()} exit order {o['id']}: the refetched candle does not show the level reached (the bot's price "
                                 "source is not recorded)",
                                 state="UNPROVEN", unresolves=True))
    for pid, opened, closed in books.positions:
        stop = books.levels.get(pid, (None, None))[0]
        if stop is None:
            continue
        t = int(opened.timestamp()) // step * step
        while True:                                                  # every closed candle of the holding, present or not
            bar = dt.datetime.fromtimestamp(t, dt.timezone.utc)
            end, t = bar + H4, t + step
            if end > now or (closed is not None and bar >= closed):
                break
            if not inside(bar) or (closed is not None and any(bar <= x < end for x in stop_sales.get(pid, []))):
                continue
            c = by_t.get(bar)
            if c is None:
                if horizon is not None and bar > horizon:            # past the last candle this report covers
                    break
                out.append(_item(bar, "EXECUTION", f"stop {stop:.8g} of position {pid} cannot be checked: no candle for this time",
                                 state="UNPROVEN", unresolves=True))
                continue
            if paper_bid(c.l) > stop:
                continue
            held = ("the position was held for the whole candle" if opened <= bar and (closed is None or closed >= end) else
                    "it was held for only part of the candle, so whether the level was reached while held cannot be established")
            out.append(_item(bar, "EXECUTION", f"stop level {stop:.8g} reached by the candle (low {c.l:.8g}, bid {paper_bid(c.l):.8g}) and no "
                                               f"stop exit is recorded for position {pid}; {held}; a candle's range does not show that "
                                               "the monitor observed the crossing", state="UNPROVEN", unresolves=True))
    return out


def verify(logged, candles, symbol: str, since: dt.datetime | None = None, now: dt.datetime | None = None, *, books: Books,
           until: dt.datetime | None = None, log_utc_offset: float | None = None, events: list | None = None,
           items: list | None = None):
    """Rows of (bar, status, logged, expected, close, sma, high or low, note, holding) and counts. With `since` and `until`, exactly the
    closed candles of that interval are reported, whatever the log holds. `events`, if given, receives every decision; `items` the open
    execution and owner items."""
    now = now or dt.datetime.now(dt.timezone.utc)
    by_t = {c.t: i for i, c in enumerate(candles)}
    bars = sorted(b for b in logged if (since is None or b >= since) and (until is None or b <= until))
    rows, counts = [], {}
    found_items: list = []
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
        if cs is not None:
            found_items += _decision_items(bar, entries, cs, symbol, books, log_utc_offset)
        if events is not None:
            events.extend(found)
    found_items += _stop_items(candles, books, since, until, now, horizon=every[-1] if every else None)
    for n, row in enumerate(rows):
        open_here = [i["text"] for i in found_items if i["bar"] == row[0] and i["unresolves"]]
        if open_here and row[1] in ("MATCH", "NEAR"):               # other statuses are already not a clean match
            rows[n] = row[:1] + ("UNRESOLVED",) + row[2:7] + ("; ".join(open_here + ([row[7]] if row[7] else [])),) + row[8:]
    for row in rows:
        counts[row[1]] = counts.get(row[1], 0) + 1
    if items is not None:
        items.extend(found_items)
    if events is not None:
        events.extend(_transitions_and_monitor_exits(candles, books, since, until))
    return rows, counts


def candle_outcomes(row, items, candle, symbol: str, books: Books, explained: bool, entries=()) -> dict:
    """The six outcomes of one reported candle, kept apart. A correct decision (strategy OK) says nothing about the trade."""
    bar, status = row[0], row[1]
    here = [i for i in items if i["bar"] == bar]
    ids = decision_ids(candle, symbol) if candle is not None else ()
    strategy = "DIVERGENT" if status == "MISMATCH" else "NOT JUDGED" if status in ("INDETERMINATE", "MISSED", "NOT_EVALUATED") else "OK"
    states = [i["state"] for i in here if i["state"]]
    filled = any(o["filled"] > 0 for sid in ids for o in books.orders.get(sid, []))
    filled = filled or any(o["filled"] > 0 and bar <= o["at"] < bar + H4 for sid, orders in books.orders.items()
                           if books.signals.get(sid) == EXIT_MONITOR for o in orders)
    execution = next((x for x in ("NOT DONE", "UNPROVEN", "FILLED AFTER REFUSAL") if x in states), "FILLED" if filled else "NOTHING DUE")
    refused = any(books.risk.get(sid) for sid in ids) or any(i["axis"] == "RISK" for i in here)
    mine = [f"order {o['id']} " for sid in ids for o in books.orders.get(sid, [])]
    over = any("Risk Engine" in p and p.startswith(tuple(mine)) for p in books.problems) if mine else False
    risk = "APPROVAL VIOLATION" if over else "REFUSED" if refused else "NO REFUSAL"
    evidence = "CONTRADICTORY" if books.problems else "NOT CONCLUSIVE" if status == "INDETERMINATE" else "CONSISTENT"
    if status in ("MISMATCH", "INDETERMINATE", "UNRESOLVED") or here or (status in ("MISSED", "NOT_EVALUATED") and not explained):
        qualification = "BLOCKED"
    elif status in ("MISSED", "NOT_EVALUATED"):
        qualification = "EXPLANATION AWAITS THE OWNER"
    else:
        qualification = "NO FINDING"
    decided = "COMPLETED" if any(is_decision(o, d) for _, o, d in entries or ()) else "NOT COMPLETED"
    return dict(decision=decided, strategy=strategy, execution=execution, risk=risk, evidence=evidence, qualification=qualification)


def timing_lines(rows, logged, books: Books, candles_by_t, symbol: str, offset) -> list[str]:
    """Delays after the candle close, as facts. No threshold is applied."""
    out, lags = [], []
    for row in rows:
        bar = row[0]
        if bar in logged:
            lags.append(((_log_time(logged[bar][0][0], offset) - bar - H4).total_seconds() / 60, bar))
        if bar not in candles_by_t:
            continue
        for side, sid in zip(("entry", "exit"), decision_ids(candles_by_t[bar], symbol)):
            for o in books.orders.get(sid, []):
                fill = books.filled_at.get(o["id"])
                done = f"filled {(fill - bar - H4).total_seconds() / 60:.0f} min after the close" if fill else "not filled"
                out.append(f"{bar:%m-%d %H:%M} {side} order {o['id']}: placed {(o['at'] - bar - H4).total_seconds() / 60:.0f} min "
                           f"after the close, {done}")
    if lags:
        worst, bar = max(lags)
        out.insert(0, f"longest first decision: {worst:.0f} min after the close ({bar:%m-%d %H:%M})")
    return out


def load_explanations(path: str) -> dict[dt.datetime, str]:
    with open(path, encoding="utf-8-sig") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not all(isinstance(v, str) and v.strip() for v in data.values()):
        raise ValueError("it must be an object of candle open time -> reason")
    return {_utc(k): v.strip() for k, v in data.items()}


def main(argv=None, now: dt.datetime | None = None, report: dict | None = None) -> int:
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
    ap.add_argument("--explanations", help="JSON file of candle open time -> reason, for MISSED / NOT_EVALUATED candles")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--policy", choices=["downtime-v3"], help="candle coverage rule for a future window; needs --window-start/--window-end")
    ap.add_argument("--window-start", help="with --policy: the instant the window starts")
    ap.add_argument("--window-end", help="with --policy: the instant the window ends")
    a = ap.parse_args(argv)
    now = now or dt.datetime.now(dt.timezone.utc)
    try:                                                # exit 1 means MISMATCH, so unusable input must end here with 2
        since = _utc(a.since) if a.since is not None else None
        until = _utc(a.until) if a.until is not None else None
    except ValueError as e:
        print(f"nothing verified: a window bound cannot be read: {e}")
        return 2
    if a.policy or a.window_start or a.window_end:
        import gap_policy                               # here, not at the top: gap_policy imports this module
        if not (a.policy and a.window_start and a.window_end) or since or until or a.qualification:
            print("nothing verified: --policy takes --window-start and --window-end, and no other choice of interval")
            return 2
        try:
            start, end = _utc(a.window_start), _utc(a.window_end)
        except ValueError as e:
            print(f"nothing verified: a window bound cannot be read: {e}")
            return 2
        if gap_policy.refusal(start):
            print(f"nothing verified: {gap_policy.refusal(start)}")
            return 2
        step = int(H4.total_seconds())
        first_close, last_close = (int(start.timestamp()) // step + 1) * step, int(end.timestamp()) // step * step
        if last_close < first_close:
            print("nothing verified: no candle closes inside the window")
            return 2
        since, until = (dt.datetime.fromtimestamp(t, dt.timezone.utc) - H4 for t in (first_close, last_close))
    if since and until and until < since:
        print(f"nothing verified: the interval ends before it starts ({since.isoformat()} to {until.isoformat()})")
        return 2
    if a.log_utc_offset is not None and not -24 < a.log_utc_offset < 24:
        print(f"nothing verified: --log-utc-offset {a.log_utc_offset:g} is not an offset in hours")
        return 2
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
    try:
        explanations = load_explanations(a.explanations) if a.explanations else {}
    except (OSError, ValueError) as e:
        print(f"nothing verified: the explanations file could not be used ({e})")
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
    items: list = []
    out, counts = verify(logged, candles, a.symbol, since, now, books=books, until=until, log_utc_offset=a.log_utc_offset, events=events,
                         items=items)
    if wanted:
        pending = [t for t in wanted if t + H4 > now]
        with_line = sum(1 for r in out if r[0] in logged)
        missed = counts.get("MISSED", 0)
        complete = not pending and not missed and with_line == len(wanted)
        print(f"interval: expected {len(wanted)} distinct candles, {wanted[0]:%Y-%m-%d %H:%M} to {wanted[-1]:%Y-%m-%d %H:%M} UTC (open times)")
        print(f"coverage {'COMPLETE' if complete else 'INCOMPLETE'}: reported {len({r[0] for r in out})}, with a decision line {with_line}, "
              f"MISSED {missed}, not yet closed {len(pending)}")
        if a.policy:
            print(f"CANDLE COVERAGE RULE ({a.policy}): {'MET' if complete else 'NOT MET'} - with a decision line {with_line} of "
                  f"{len(wanted)}, MISSED {missed}, not yet closed {len(pending)}. An explanation does not count")
            print("CANDLE COVERAGE ALONE IS NOT A QUALIFICATION RESULT. Use verify_qualification.py --baseline FILE.")
            coverage_met = complete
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
    execution = [i for i in items if i["axis"] == "EXECUTION"]
    refused = [i for i in items if i["axis"] == "RISK"]
    reentries = [i for i in items if i["axis"] == "REENTRY"]
    decisions = [i for i in items if i["decision"]]
    complete = complete and not counts.get("MISSED") and not counts.get("NOT_EVALUATED")
    by_t = {c.t: c for c in candles}
    per_candle = {r[0]: candle_outcomes(r, items, by_t.get(r[0]), a.symbol, books, r[0] in explanations, logged.get(r[0]))
                  for r in out}
    if a.policy:                                        # a MISSED candle fails the coverage rule whether or not it is explained
        for r in out:
            if r[1] == "MISSED":
                per_candle[r[0]]["qualification"] = "BLOCKED"

    def listing(title, lines):
        print(title)
        for line in lines:
            print(f"  {line}")

    shown = [f"{bar:%m-%d %H:%M} " + " | ".join(f"{k}={v}" for k, v in o.items())
             for bar, o in per_candle.items() if a.verbose or o["qualification"] != "NO FINDING"]
    listing(f"OUTCOMES (candles with something to report: {len(shown)})", shown)
    listing(f"STRATEGY: {f'{bad} candle(s) MISMATCH' if bad else 'no divergence among the candles judged'}", [])
    listing(f"EXECUTION: {f'{len(execution)} open item(s)' if execution else 'no open item'}",
            [f"{i['bar']:%m-%d %H:%M} {i['text']}" for i in execution])
    violations = [p for p in books.problems if "Risk Engine" in p]
    listing(f"RISK: {len(refused)} refusal(s) of a required entry, {len(violations)} order(s) without or above the recorded approval (not independent: the "
            "approved quantity is overwritten with the order's own quantity)",
            [f"{i['bar']:%m-%d %H:%M} {i['text']}" for i in refused] + violations)
    held_bars = sum(1 for r in out if any(p[1] <= r[0] + 2 * H4 and (p[2] is None or p[2] > r[0] + H4) for p in books.positions))
    listing(f"STOP EVIDENCE: {held_bars} candle(s) with a position, not verified: the price source is not recorded and only Binance "
            "candles are fetched; no open item does not show that the stop could not trigger", [])
    listing(f"EVIDENCE: {f'{unsure} contradiction or unjudged item(s)' if unsure else 'no contradiction found'}", [])
    listing(f"RE-ENTRY: {len(reentries)} second entr(y/ies) on one candle, attempts and trades",
            [f"{i['bar']:%m-%d %H:%M} {i['text']}" for i in reentries])
    listing("TIMING (no timing limit is approved: reported, not judged)",
            timing_lines(out, logged, books, by_t, a.symbol, a.log_utc_offset))
    gaps = []
    for row in out:
        if row[1] in ("MISSED", "NOT_EVALUATED"):
            due = sorted({i["due"] for i in items if i["bar"] == row[0] and i["due"]})
            consequence = ("cannot be established" if row[0] not in by_t else
                           " and ".join(f"required {d} missed" for d in due) + " (an explanation does not excuse it)" if due else
                           "no entry or exit was due")
            gaps.append(f"{row[0]:%m-%d %H:%M} {row[1]} explanation: {explanations.get(row[0], 'none on record')} | "
                        f"consequence: {consequence}")
    listing(f"MISSED / NOT_EVALUATED: {len(gaps)}", gaps)
    for bar in sorted(set(explanations) - {r[0] for r in out if r[1] in ("MISSED", "NOT_EVALUATED")}):
        print(f"  explanation for {bar:%m-%d %H:%M} matches no MISSED or NOT_EVALUATED candle: ignored")
    print(f"COVERAGE: {'every requested candle evaluated' if complete else 'INCOMPLETE (missed, not evaluated or not yet closed)'}")
    if decisions:
        listing(f"OWNER DECISION required ({len(decisions)}): no approved rule says how these count",
                [f"{i['bar']:%m-%d %H:%M} {i['text']}" for i in decisions])
    listing("NOT CHECKED by this script (each still has to be shown for the qualification):", NOT_CHECKED)

    blocked = {bar for bar, o in per_candle.items() if o["qualification"] == "BLOCKED"} | {i["bar"] for i in items}
    findings = len(blocked) or (1 if books.problems else 0)
    if report is not None and a.policy:
        report.update(coverage_met=coverage_met, findings=findings, mismatch=bad)
    awaiting = sum(1 for o in per_candle.values() if o["qualification"] == "EXPLANATION AWAITS THE OWNER")
    print("RESULT: " + ("MISMATCH - the live bot did not decide what the backtest decides; send this output" if bad else
                        "INDETERMINATE - some candles cannot be judged from the records; this is not a pass" if unsure else
                        "UNRESOLVED - an exit or stop is not shown to have worked; this is not a pass" if any(i["unresolves"] for i in items) else
                        "trades required by the rule are not all shown as carried out; this is not a pass" if findings else
                        "no mismatch among the candles checked, but coverage is INCOMPLETE" if not complete else
                        "every evaluated candle matches the backtest"))
    print(f"FINDINGS: {f'{findings} candle(s) block qualification' if findings else 'none'}")
    clean = not findings and complete and TIMING_POLICY is not None
    if bad:
        print("EXIT 1: mismatch")
    elif findings:
        print("EXIT 3: findings that need review")
    elif not clean:
        pending = [t for t in wanted or [] if t + H4 > now]
        why = (["the timing policy is not approved"] if TIMING_POLICY is None else [])
        why += [f"{len(pending)} candle(s) not yet closed"] if pending else []
        why += [f"{awaiting} explanation(s) await the owner"] if awaiting else []
        print("EXIT 3: routine - no finding; not clean only because " + ", ".join(why or ["coverage is incomplete"]))
    print("ELIGIBILITY: " + ("BLOCKED. Automatic qualification is blocked by the findings; this script has no waiver." if findings else
                             "NOT ESTABLISHED. This script neither passes nor fails the qualification."))
    return 1 if bad else 0 if clean else 3


if __name__ == "__main__":
    sys.exit(main())
