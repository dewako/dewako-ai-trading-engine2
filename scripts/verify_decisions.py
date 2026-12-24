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
           --candles-json FILE (offline, for tests)  --verbose (every row, not only problems)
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


class BooksUnreadable(Exception):
    pass


class Books:
    """The bot's own position, order and signal records. `problems` lists contradictions; with any, nothing is reported as a match.
    (A plain class: tests load this script by path, where dataclass cannot resolve the module.)"""

    def __init__(self, positions=None, orders=None, signals=None, problems=None):
        self.positions = list(positions or [])       # (id, opened_at, closed_at or None)
        self.orders = dict(orders or {})             # signal_id -> [(order id, state)]
        self.signals = dict(signals or {})           # signal_id -> strategy_id
        self.problems = list(problems or [])

    def held_at(self, t: dt.datetime) -> bool:
        return any(o <= t and (c is None or c > t) for _, o, c in self.positions)

    def notes(self) -> list[str]:
        return [f"order {oid} ({state}): stop, take-profit or time exit; its price and timing are not verified"
                for sid, orders in self.orders.items() if self.signals.get(sid) == EXIT_MONITOR for oid, state in orders]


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
            positions = c.execute("SELECT id, status, opened_at, closed_at FROM positions WHERE bot_id=? AND environment=? ORDER BY id",
                                  (bot, environment)).fetchall()
            orders = c.execute("SELECT o.id, o.side, o.state, o.filled, i.intent, i.signal_id FROM orders o "
                               "JOIN execution_intents i ON i.id=o.intent_id WHERE o.bot_id=? AND o.environment=? ORDER BY o.id",
                               (bot, environment)).fetchall()
            signals = c.execute("SELECT signal_id, strategy_id FROM signals WHERE bot_id=?", (bot,)).fetchall()
            events = c.execute("SELECT e.position_id, e.order_id FROM position_events e JOIN positions p ON p.id=e.position_id "
                               "WHERE p.bot_id=? AND p.environment=?", (bot, environment)).fetchall()
        finally:
            c.close()
    except sqlite3.Error as e:
        raise BooksUnreadable(f"the database could not be read ({e})") from None
    books = Books(signals={sid: strategy for sid, strategy in signals})
    for oid, side, state, filled, intent, sid in orders:
        books.orders.setdefault(sid, []).append((oid, state))
        if sid not in books.signals:
            books.problems.append(f"order {oid} has no signal record")
        if (side, intent) not in (("BUY", "ENTRY"), ("SELL", "EXIT")):
            books.problems.append(f"order {oid} is a {side} with intent {intent}")
    linked = {o for _, o in events if o is not None}
    for oid, side, state, filled, intent, sid in orders:
        if filled and filled > 0 and oid not in linked:
            books.problems.append(f"order {oid} has fills but no position")
    buys = {o[0] for o in orders if o[1] == "BUY"}
    for pid, status, opened, closed in positions:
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


def _judge(bar, entries, cs, symbol, books: Books, offset):
    """(status, expected, numbers or None, note, held) for one candle that has a log line or a record."""
    close_at = bar + H4
    entry_id, exit_id = decision_ids(cs[-1], symbol)
    entry_sig, exit_sig = entry_id in books.signals, exit_id in books.signals
    said_in, said_out = strategy_says(cs, symbol), strategy_exit_says(cs, symbol)
    ind_in, ind_out = independent(cs), independent_exit(cs)
    if said_in is None or ind_in is None or said_out is None or ind_out is None:
        return "MISMATCH", "-", None, "fewer than 1,200 candles of history", False
    held_close = books.held_at(close_at)
    held, unsure = held_close, ""
    kind = classify(entries)[0] if entries else None
    if kind == "quiet" and books.positions:                 # with no position ever, when the line was written cannot matter
        at = _log_time(classify(entries)[3], offset)
        held = books.held_at(at)
        if at < close_at - dt.timedelta(seconds=1):
            unsure = "logged before the candle closed: check --log-utc-offset"
        elif held != books.held_at(at + dt.timedelta(seconds=1)):
            unsure = "a position opened or closed in the same second as the decision"
    elif kind == "action":
        if not (entry_sig or exit_sig):
            unsure = "the log shows a decision but there is no signal record for this candle"
        elif entry_sig != exit_sig:
            held = exit_sig
    if not unsure and held != held_close:
        unsure = "the position changed between the candle close and the decision"
    holding = held_close
    due, said, ind = (ind_out[0], said_out, ind_out) if holding else (ind_in[0], said_in, ind_in)
    expected = ("exit" if said else "hold") if holding else ("signal" if said else "no setup")
    side = "holding" if holding else "flat"
    wrong = []
    if said_in != ind_in[0] or said_out != ind_out[0]:
        wrong.append("the strategy class and the independent rule disagree")
    if entry_sig and not ind_in[0]:
        wrong.append("an entry was decided that the entry rule does not give")
    elif entry_sig and held_close:
        wrong.append("an entry was decided on a candle at whose close a position was held")
    if exit_sig and not ind_out[0]:
        wrong.append("an exit was decided that the exit rule does not give")
    elif exit_sig and not held_close:
        wrong.append("an exit was decided on a candle at whose close nothing was held")
    if kind == "quiet" and due and not unsure:
        wrong.append(f"the {'exit' if holding else 'entry'} rule was met while {side} and the bot did nothing")
    if kind == "signal_rejected":
        wrong.append("the strategy gave no clean answer")
    if kind == "action" and not (entry_sig or exit_sig) and not (ind_in[0] or ind_out[0]):
        wrong.append("the bot decided something that neither rule gives")
    notes = [f"{what} order {state}" for sid, what in ((entry_id, "entry"), (exit_id, "exit"))
             for _, state in books.orders.get(sid, []) if state != "FILLED"]
    if wrong:
        status, notes = "MISMATCH", wrong + notes
    elif unsure:
        status, notes = "INDETERMINATE", [unsure] + notes
    elif kind == "not_evaluated":
        status = "NOT_EVALUATED"
    elif kind is None:
        status, notes = "INDETERMINATE", ["a signal record exists but there is no log line"] + notes
    else:
        status = "MATCH"
        gap = min(abs(ind[1] - ind[2]) / ind[2], abs(ind[1] - ind[3]) / ind[3]) * 100
        if gap < NEAR_PCT:
            status, notes = "NEAR", [f"close within {gap:.3f}% of a threshold"] + notes
    if books.problems and status in ("MATCH", "NEAR"):
        status, notes = "INDETERMINATE", [f"records are inconsistent: {books.problems[0]}"] + notes
    return status, expected, ind, "; ".join(notes), holding


def verify(logged, candles, symbol: str, since: dt.datetime | None = None, now: dt.datetime | None = None, *, books: Books,
           until: dt.datetime | None = None, log_utc_offset: float | None = None):
    """Rows of (bar, status, logged, expected, close, sma, high or low, note, holding) and counts. With `until`, closed candles up to it
    are required even if the log stops earlier."""
    now = now or dt.datetime.now(dt.timezone.utc)
    by_t = {c.t: i for i, c in enumerate(candles)}
    bars = sorted(b for b in logged if (since is None or b >= since) and (until is None or b <= until))
    rows, counts = [], {}
    if not bars:
        return rows, counts
    b, last = bars[0], bars[-1]
    if since is not None:                                  # leading candles are required too: round `since` up to a 4h open time
        step = int(H4.total_seconds())
        b = dt.datetime.fromtimestamp(-(-int(since.timestamp()) // step) * step, dt.timezone.utc)
    if until is not None:
        while last + H4 <= until and last + 2 * H4 <= now:
            last += H4
    every = []
    while b <= last:
        every.append(b)
        b += H4
    known = {sid for c in candles for sid in decision_ids(c, symbol)}
    stray = [f"signal {sid} belongs to no candle" for sid, strategy in books.signals.items() if sid not in known and strategy != EXIT_MONITOR]
    if stray:
        books.problems.extend(x for x in stray if x not in books.problems)      # reported by main() as well
    for bar in every:
        i = by_t.get(bar)
        cs = None if i is None else candles[max(0, i - 1209): i + 1]   # the bot evaluates the last ~1210 closed candles ending at this bar
        entries = logged.get(bar)
        recorded = cs is not None and any(sid in books.signals for sid in decision_ids(cs[-1], symbol))
        ind, holding = None, books.held_at(bar + H4)
        got = "-"
        if entries:
            _, outcome, detail, _ = classify(entries)
            got = f"{outcome} ({detail})" if detail else outcome
        if not entries and not recorded:
            status, exp, note = "MISSED", "-", "no log line for this closed candle"
        elif cs is None:
            status, exp, note = "MISMATCH", "-", "candle not found in the Binance data"
        else:
            status, exp, ind, note, holding = _judge(bar, entries, cs, symbol, books, log_utc_offset)
        close, avg, level = (ind[1], ind[2], ind[3]) if ind else (None, None, None)
        rows.append((bar, status, got, exp, close, avg, level, note, holding))
        counts[status] = counts.get(status, 0) + 1
    return rows, counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--logs", default=os.path.join(os.path.expanduser("~"), "Documents", "DEWAKO-AI", "paper-state", "logs"))
    ap.add_argument("--bot", default="dewako-eth-paper")
    ap.add_argument("--symbol", default="ETH/USDT")
    ap.add_argument("--since", help="first bar date to check, e.g. 2026-11-13")
    ap.add_argument("--until", help="last candle (open time, UTC) that must be covered, e.g. 2027-01-22T04:00")
    ap.add_argument("--db", default=os.path.join(os.path.expanduser("~"), "Documents", "DEWAKO-AI", "paper-state", "dewako_trading.db"),
                    help="the paper database, opened read-only: positions, orders and signals")
    ap.add_argument("--log-utc-offset", type=float, help="hours the log's local time is ahead of UTC (default: this computer's zone)")
    ap.add_argument("--candles-json", help="Binance kline rows in a JSON file instead of fetching (offline use, tests)")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args(argv)
    paths = [p for p in glob.glob(os.path.join(a.logs, "engine-*.log")) if not p.endswith(".out.log")]
    if not paths:
        print(f"no engine logs in {a.logs}")
        return 2
    logged = parse_logs(paths, a.bot)
    if not logged:
        print(f"no decisions of bot {a.bot} in {len(paths)} log file(s)")
        return 2
    try:
        books = load_books(a.db, a.bot)
    except BooksUnreadable as e:
        print(f"nothing verified: {e}. Held positions cannot be known without the records.")
        return 2
    since = dt.datetime.fromisoformat(a.since).replace(tzinfo=dt.timezone.utc) if a.since else None
    until = dt.datetime.fromisoformat(a.until).replace(tzinfo=dt.timezone.utc) if a.until else None
    first, last = min(logged), max(max(logged), until or max(logged))
    if a.candles_json:
        with open(a.candles_json) as f:
            rows = json.load(f)
    else:
        rows = fetch_binance(a.symbol.replace("/", ""), first - 1215 * H4, last + H4)
    candles = [c for c in to_candles(rows)]
    out, counts = verify(logged, candles, a.symbol, since, books=books, until=until, log_utc_offset=a.log_utc_offset)
    if not out:
        print("nothing verified: no logged candle in the requested range")
        return 2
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
    print("summary: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    bad, unsure = counts.get("MISMATCH", 0), counts.get("INDETERMINATE", 0) + len(books.problems)
    print("RESULT: " + ("MISMATCH - the live bot did not decide what the backtest decides; send this output" if bad else
                        "INDETERMINATE - some candles cannot be judged from the records; this is not a pass" if unsure else
                        "every evaluated candle matches the backtest"))
    return 1 if bad else 3 if unsure else 0


if __name__ == "__main__":
    sys.exit(main())
