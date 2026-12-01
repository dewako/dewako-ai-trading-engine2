"""Decision matching for the paper run: did the live bot decide, on every 4h candle, what the backtest code decides on the same candles?

Read-only. It never talks to the engine and never places anything: it reads the engine logs (one "dewako.bots: bot <id> bar <open time>:
<OUTCOME> (<detail>)" line per evaluated candle), fetches the same closed candles from Binance's public market data (no key), runs them
through the same strategy class the bot uses (Dewako ETH 1.0) AND through an independent re-implementation of the rule, and prints one
row per candle:

  MATCH        the bot's decision equals the backtest decision
  MISMATCH     they differ (exit code 1): data, timing or code differ between the live bot and the backtest
  MISSED       a closed candle in the covered period that the bot never logged (engine down or frozen)
  NOT_EVALUATED the bot logged it but could not evaluate it (ERROR / BLOCKED: no or bad market data); not a mismatch
  POSITION     the bot held a position; exits are not compared yet (only entries are)
  NEAR         a MATCH where the close is within 0.05% of a threshold: a tiny data difference could have flipped it

usage (on the laptop, from the repo folder):
  ..\\.venv\\Scripts\\python.exe scripts\\verify_decisions.py --logs "$HOME\\Documents\\DEWAKO-AI\\paper-state\\logs"
  options: --bot dewako-eth-paper  --since 2026-11-13  --candles-json FILE (offline, for tests)  --verbose (every row, not only problems)
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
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


def classify(entries: list[tuple[str, str, str]]) -> tuple[str, str, str]:
    """From every line logged for one bar, the decision that counts: the first that evaluated the strategy.
    Returns (kind, outcome, detail) with kind in 'flat', 'signal', 'position', 'not_evaluated'."""
    for logged_at, outcome, detail in entries:
        if outcome in NOT_EVALUATED:
            continue
        if outcome == "NO_SIGNAL" and detail == "no setup":
            return "flat", outcome, detail
        if outcome == "NO_SIGNAL" and detail.startswith("position open"):
            return "position", outcome, detail
        if outcome == "NO_SIGNAL":            # rejected / strategy error / exit-side reasons: the strategy did not give a clean answer
            return "signal_rejected", outcome, detail
        return "signal", outcome, detail      # EXECUTED, RISK_REJECTED, ... : the strategy produced an entry
    last = entries[-1]
    return "not_evaluated", last[1], last[2]


def verify(logged, candles, symbol: str, since: dt.datetime | None = None, now: dt.datetime | None = None):
    """Rows of (bar, status, logged, expected, close, sma, high, note) and counts."""
    now = now or dt.datetime.now(dt.timezone.utc)
    by_t = {c.t: i for i, c in enumerate(candles)}
    bars = sorted(b for b in logged if since is None or b >= since)
    rows, counts = [], {}
    if not bars:
        return rows, counts
    b, last = bars[0], bars[-1]
    every = []
    while b <= last:
        every.append(b)
        b += H4
    for bar in every:
        if bar not in logged:
            status, got, exp, ind, note = "MISSED", "-", "-", None, "no log line for this closed candle"
        else:
            kind, outcome, detail = classify(logged[bar])
            got = f"{outcome} ({detail})" if detail else outcome
            i = by_t.get(bar)
            if i is None:
                status, exp, ind, note = "MISMATCH", "-", None, "candle not found in the Binance data"
            else:
                cs = candles[max(0, i - 1209): i + 1]          # the bot evaluates the last ~1210 closed candles ending at this bar
                said, ind = strategy_says(cs, symbol), independent(cs)
                if said is None or ind is None:
                    status, exp, note = "MISMATCH", "-", "fewer than 1,200 candles of history"
                else:
                    exp = "signal" if said else "no setup"
                    note = "" if said == ind[0] else "the strategy class and the independent rule disagree"
                    if kind == "not_evaluated":
                        status = "NOT_EVALUATED"
                    elif kind == "position":
                        status = "POSITION"
                    elif note:
                        status = "MISMATCH"
                    else:
                        ok = (kind == "flat" and not said) or (kind == "signal" and said)
                        status = "MATCH" if ok else "MISMATCH"
                        if status == "MATCH":
                            close, avg, hi = ind[1], ind[2], ind[3]
                            gap = min(abs(close - avg) / avg, abs(close - hi) / hi) * 100
                            if gap < NEAR_PCT:
                                status, note = "NEAR", f"close within {gap:.3f}% of a threshold"
        close = avg = hi = None
        if bar in by_t and bar in logged and ind:
            close, avg, hi = ind[1], ind[2], ind[3]
        rows.append((bar, status, got, exp, close, avg, hi, note))
        counts[status] = counts.get(status, 0) + 1
    return rows, counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--logs", default=os.path.join(os.path.expanduser("~"), "Documents", "DEWAKO-AI", "paper-state", "logs"))
    ap.add_argument("--bot", default="dewako-eth-paper")
    ap.add_argument("--symbol", default="ETH/USDT")
    ap.add_argument("--since", help="first bar date to check, e.g. 2026-11-13")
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
    since = dt.datetime.fromisoformat(a.since).replace(tzinfo=dt.timezone.utc) if a.since else None
    first, last = min(logged), max(logged)
    if a.candles_json:
        with open(a.candles_json) as f:
            rows = json.load(f)
    else:
        rows = fetch_binance(a.symbol.replace("/", ""), first - 1215 * H4, last + H4)
    candles = [c for c in to_candles(rows)]
    out, counts = verify(logged, candles, a.symbol, since)
    print(f"bot {a.bot}: {len(out)} candles from {out[0][0]:%Y-%m-%d %H:%M} to {out[-1][0]:%Y-%m-%d %H:%M} UTC "
          f"(bar = candle open time; Dubai = UTC+4, logged 4h later at the close)")
    for bar, status, got, exp, close, avg, hi, note in out:
        if a.verbose or status not in ("MATCH",):
            nums = f" close {close:.2f} | 200d avg {avg:.2f} | 20-bar high {hi:.2f}" if close is not None else ""
            print(f"  {bar:%m-%d %H:%M} {status:<13} bot: {got:<28} backtest: {exp:<9}{nums}{('  ' + note) if note else ''}")
    print("summary: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    bad = counts.get("MISMATCH", 0)
    print("RESULT: " + ("MISMATCH - the live bot did not decide what the backtest decides; send this output" if bad else
                        "every evaluated candle matches the backtest"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
