"""The 255-minute rule over a whole window: was there any interval longer than 255 minutes without a bot decision?

Read-only: it reads the engine logs and runs.log, nothing else. It does not use verify_decisions' candle matching, so a gap that hides
between two correctly matched candles is still seen.

A decision is a line NO_SIGNAL (not a strategy error or a rejected signal), EXECUTED, DUPLICATE or RISK_REJECTED. Every other line of the
bot (ERROR, BLOCKED, HALTED, FAILED, ...) does not count and is printed as operational evidence.

  VERIFIED       every interval between decisions, window edges included, is at most 255 minutes
  FAILED         runs.log shows the engine stopped for more than 255 minutes inside the window
  INDETERMINATE  a longer interval between LOGGED decisions, or log times running backwards. The bot logs a decision only when it
                 changes, so a long interval does not prove that no decision was made, and it cannot be passed either
  PENDING        nothing wrong so far, but the window has not ended

Exit code: 0 VERIFIED, 1 FAILED, 3 INDETERMINATE or PENDING, 2 nothing verified.

usage: verify_gaps.py --logs DIR --qualification          (the approved window)
       verify_gaps.py --logs DIR --since T --until T      [--bot NAME] [--log-utc-offset 4]
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import verify_decisions as V  # noqa: E402  (log line format and the approved window only)

LIMIT = dt.timedelta(minutes=255)           # the approved figure; deliberately not an option
UTC = dt.timezone.utc


def _local(text: str, offset: float | None) -> dt.datetime:
    t = dt.datetime.fromisoformat(text.replace(",", "."))
    if offset is not None:
        t = t.replace(tzinfo=dt.timezone(dt.timedelta(hours=offset)))
    return t.astimezone(UTC)


def is_decision(outcome: str, detail: str) -> bool:
    if outcome == "NO_SIGNAL":
        return not detail.startswith(("strategy error", "rejected:"))
    return outcome in ("EXECUTED", "DUPLICATE", "RISK_REJECTED")


def read_logs(folder: str, bot: str, offset: float | None):
    """[(time, outcome, detail)] for this bot, and the lines whose time runs backwards within their file."""
    lines, backwards = [], []
    for path in sorted(glob.glob(os.path.join(folder, "engine*.log"))):
        last = None
        with open(path, encoding="utf-8", errors="replace") as f:
            for text in f:
                m = V.LINE.match(text.rstrip("\n"))
                if not m or m.group(2) != bot or m.group(3) == "-":
                    continue
                at = _local(text[:23], offset)
                if last is not None and at < last:
                    backwards.append(f"{os.path.basename(path)}: {text[:23]} comes after a later time")
                last = at
                lines.append((at, m.group(4), m.group(5) or ""))
    return sorted(lines, key=lambda x: x[0]), backwards


def recorded_stops(folder: str, offset: float | None) -> list[tuple[dt.datetime, dt.datetime | None]]:
    """(exit, next start or None) from runs.log."""
    out, down = [], None
    path = os.path.join(folder, "runs.log")
    if not os.path.isfile(path):
        return out
    with open(path, encoding="utf-8", errors="replace") as f:
        for text in f:
            part = text.split()
            if len(part) < 2 or part[1] not in ("start", "exit"):
                continue
            at = _local(part[0].lstrip("\ufeff"), offset)
            if part[1] == "exit":
                down = down or at
            elif down is not None:
                out.append((down, at))
                down = None
    if down is not None:
        out.append((down, None))
    return out


def _minutes(d: dt.timedelta) -> str:
    return f"{d.total_seconds() / 60:g} min"


def main(argv: list[str] | None = None, now: dt.datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--logs", required=True)
    ap.add_argument("--bot", default="dewako-eth-paper")
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--qualification", action="store_true")
    ap.add_argument("--log-utc-offset", type=float)
    a = ap.parse_args(argv)
    if a.qualification == bool(a.since or a.until) or (not a.qualification and not (a.since and a.until)):
        print("nothing verified: give either --qualification, or both --since and --until")
        return 2
    since, until = (V._utc(x) for x in (V.QUALIFICATION_WINDOW if a.qualification else (a.since, a.until)))
    now = now or dt.datetime.now(UTC)
    end = min(until, now)
    lines, backwards = read_logs(a.logs, a.bot, a.log_utc_offset)
    inside = [x for x in lines if since <= x[0] <= end]
    if not inside:
        print(f"nothing verified: no log line of bot {a.bot} between {since.isoformat()} and {end.isoformat()}")
        return 2
    decisions = [at for at, outcome, detail in inside if is_decision(outcome, detail)]
    other = [(at, outcome, detail) for at, outcome, detail in inside if not is_decision(outcome, detail)]
    edges = [since, *decisions, end]
    long_gaps = [(x, y) for x, y in zip(edges, edges[1:]) if y - x > LIMIT]
    down = []
    for stop, start in recorded_stops(a.logs, a.log_utc_offset):
        x = max(stop, since)
        y = min([t for t in (start, end) if t is not None] + [t for t in decisions if t > stop])
        if y - x > LIMIT:
            down.append((x, y))

    print(f"gap check of bot {a.bot}: {since.isoformat()} to {until.isoformat()} (UTC), checked up to {end.isoformat()}")
    print(f"DECISIONS LOGGED: {len(decisions)}")
    for x, y in down:
        print(f"  engine recorded as stopped {x.isoformat()} to {y.isoformat()}: {_minutes(y - x)}")
    for x, y in long_gaps:
        print(f"  no decision logged {x.isoformat()} to {y.isoformat()}: {_minutes(y - x)}")
    for text in backwards:
        print(f"  log times out of order: {text}")
    print(f"OPERATIONAL EVIDENCE: {len(other)} line(s) that are not decisions")
    for at, outcome, detail in other:
        print(f"  {at.isoformat()} {outcome} ({detail})")
    if down:
        result, rc, why = "FAILED", 1, "the engine was recorded as stopped for more than 255 minutes"
    elif long_gaps or backwards:
        result, rc, why = "INDETERMINATE", 3, "an interval cannot be shown to be within 255 minutes"
    elif now < until:
        result, rc, why = "PENDING", 3, "the window has not ended"
    else:
        result, rc, why = "VERIFIED", 0, "no interval longer than 255 minutes"
    print(f"RESULT: {result} ({why}). This is one criterion only and grants no qualification.")
    return rc


if __name__ == "__main__":
    sys.exit(main())
