"""The 255-minute rule over a whole window: was there any interval longer than 255 minutes without a bot decision?

Read-only: it reads the engine logs and runs.log, nothing else. It does not use verify_decisions' candle matching, so a gap that hides
between two correctly matched candles is still seen.

A decision is a line NO_SIGNAL (not a strategy error or a rejected signal), EXECUTED, DUPLICATE or RISK_REJECTED. Every other line of the
bot (ERROR, BLOCKED, HALTED, FAILED, ...) does not count and is printed as operational evidence. A decision counted here is not evidence
of execution: a refused entry is a decision and not a trade.

  VERIFIED       every interval between decisions, window edges included, is at most 255 minutes
  FAILED         runs.log shows the engine stopped for more than 255 minutes inside the window
  INDETERMINATE  a longer interval between LOGGED decisions, no decision at all, log times running backwards, lines logged while runs.log
                 says the engine was stopped, or a runs.log line that cannot be read. The bot logs a decision only when it changes, so a
                 long interval does not prove that no decision was made, and it cannot be passed either
  PENDING        nothing wrong so far, but the window has not ended

Exit code: 0 VERIFIED, 1 FAILED, 3 INDETERMINATE or PENDING, 2 nothing verified.

--policy downtime-v3 applies the approved policy for FUTURE windows instead (scripts/gap_policy.py); it is refused for the window that
started on 23 December 2026. Without it the rule above is unchanged.

The window options are instants. verify_decisions.py's --since/--until are candle open times, which is why the names differ.

usage: verify_gaps.py --logs DIR --qualification          (the approved window)
       verify_gaps.py --logs DIR --window-start T --window-end T      [--bot NAME] [--log-utc-offset 4]
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gap_policy  # noqa: E402
import verify_decisions as V  # noqa: E402  (log line format and the approved window only)

LIMIT = dt.timedelta(minutes=255)           # the approved figure; deliberately not an option
UTC = dt.timezone.utc
SECOND = dt.timedelta(seconds=1)          # runs.log keeps whole seconds


def _local(text: str, offset: float | None) -> dt.datetime:
    t = dt.datetime.fromisoformat(text.replace(",", "."))
    if offset is not None:
        t = t.replace(tzinfo=dt.timezone(dt.timedelta(hours=offset)))
    return t.astimezone(UTC)


def read_logs(folder: str, bot: str, offset: float | None):
    """[(time, outcome, detail)] for this bot, the lines whose time runs backwards within their file, and those with no readable time."""
    lines, backwards, unreadable = [], [], []
    for path in sorted(glob.glob(os.path.join(folder, "engine*.log"))):
        last = None
        with open(path, encoding="utf-8", errors="replace") as f:
            for text in f:
                m = V.LINE.match(text.rstrip("\n"))
                if not m or m.group(2) != bot or m.group(3) == "-":
                    continue
                try:
                    at = _local(text[:23], offset)
                except ValueError:
                    unreadable.append(f"{os.path.basename(path)}: the time of a bot line cannot be read: {text[:23]!r}")
                    continue
                if last is not None and at < last:
                    backwards.append(f"{os.path.basename(path)}: {text[:23]} comes after a later time")
                last = at
                lines.append((at, m.group(4), m.group(5) or ""))
    return sorted(lines, key=lambda x: x[0]), backwards, unreadable


def recorded_stops(folder: str, offset: float | None) -> tuple[list[tuple[dt.datetime, dt.datetime | None]], list[str]]:
    """(exit, next start or None) from runs.log, and what cannot be relied on in it. A second exit with no start between ends the first
    pair: the engine must have run again, its start record is missing, and the second exit starts a stop of its own."""
    out, down, unreadable, last = [], None, [], None
    path = os.path.join(folder, "runs.log")
    if not os.path.isfile(path):
        return out, unreadable
    with open(path, encoding="utf-8", errors="replace") as f:
        for text in f:
            part = text.lstrip("\ufeff").split()
            if not part:
                continue
            try:
                if len(part) < 2 or part[1] not in ("start", "exit"):
                    raise ValueError
                at = _local(part[0], offset)
            except ValueError:
                unreadable.append(f"runs.log line cannot be read: {text.strip()[:80]!r}")
                continue
            if last is not None and at < last:
                unreadable.append(f"runs.log times out of order: {part[0][:40]} comes after a later time")
            last = at
            if part[1] == "exit":
                if down is not None and at > down:
                    out.append((down, at))
                    down = None
                down = down or at
            elif down is not None:
                out.append((down, at))
                down = None
    if down is not None:
        out.append((down, None))
    return out, unreadable


def _minutes(d: dt.timedelta) -> str:
    return f"{d.total_seconds() / 60:g} min"


def main(argv: list[str] | None = None, now: dt.datetime | None = None, report: dict | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--logs", required=True)
    ap.add_argument("--bot", default="dewako-eth-paper")
    ap.add_argument("--window-start")
    ap.add_argument("--window-end")
    ap.add_argument("--qualification", action="store_true")
    ap.add_argument("--log-utc-offset", type=float)
    ap.add_argument("--policy", choices=[gap_policy.NAME], help="for a window that started after that policy's approval")
    a = ap.parse_args(argv)
    bounds = (a.window_start, a.window_end)
    if a.qualification == any(bounds) or (not a.qualification and not all(bounds)):
        print("nothing verified: give either --qualification, or both --window-start and --window-end")
        return 2
    try:
        since, until = (V._utc(x) for x in (V.QUALIFICATION_WINDOW if a.qualification else bounds))
    except ValueError as e:
        print(f"nothing verified: a window bound cannot be read: {e}")
        return 2
    if a.log_utc_offset is not None and not -24 < a.log_utc_offset < 24:
        print(f"nothing verified: --log-utc-offset {a.log_utc_offset:g} is not an offset in hours")
        return 2
    now = now or dt.datetime.now(UTC)
    if a.policy and gap_policy.refusal(since):
        print(f"nothing verified: {gap_policy.refusal(since)}")
        return 2
    if until <= since:
        print(f"nothing verified: the window does not end after it starts ({since.isoformat()} to {until.isoformat()})")
        return 2
    if now <= since:
        print(f"nothing verified: the window has not started (it starts {since.isoformat()})")
        return 2
    if a.policy:
        return gap_policy.judge(a.logs, a.bot, since, until, a.log_utc_offset, now, report)
    if not gap_policy.refusal(since):               # a window the policy covers, judged by the old rule: say so
        print(f"THIS IS THE OLD RULE and NOT A QUALIFICATION RESULT for a window that started after policy {gap_policy.NAME} was "
              "approved. Use verify_qualification.py --baseline FILE.")
    end = min(until, now)
    lines, backwards, bad_lines = read_logs(a.logs, a.bot, a.log_utc_offset)
    inside = [x for x in lines if since <= x[0] <= end]
    decided = [(at, outcome) for at, outcome, detail in inside if V.is_decision(outcome, detail)]
    decisions = [at for at, _ in decided]
    other = [(at, outcome, detail) for at, outcome, detail in inside if not V.is_decision(outcome, detail)]
    edges = [since, *decisions, end]
    long_gaps = [(x, y) for x, y in zip(edges, edges[1:]) if y - x > LIMIT]
    down, cut_before = [], []
    stops, unreadable = recorded_stops(a.logs, a.log_utc_offset)
    unreadable += bad_lines
    for stop, start in stops:
        during = [at for at, _, _ in inside if stop + SECOND < at and (start is None or at < start)]
        if during:
            unreadable.append(f"log lines contradict runs.log: {len(during)} line(s) while the engine is recorded as stopped since "
                              f"{stop.isoformat()}")
        x = max(stop, since)
        # any later line, decision or not, shows the engine running: the recorded stop is established only up to it. That includes a
        # line before the window, which is evidence about the state at the window's start; no time before the window is counted
        later = next((at for at, _, _ in lines if stop + SECOND < at and (start is None or at < start)), None)
        if later is not None and later < since:
            cut_before.append(f"recorded stop of {stop.isoformat()}: a line before the window ({later.isoformat()}) shows the engine "
                              "running again; it is not carried into the window")
        y = min([t for t in (start, end, later) if t is not None] + [t for t in decisions if t > stop])
        if y - x > LIMIT:
            down.append((x, y))
    if not inside and not down:
        print(f"nothing verified: no log line of bot {a.bot} between {since.isoformat()} and {end.isoformat()}")
        return 2

    print(f"gap check of bot {a.bot}: {since.isoformat()} to {until.isoformat()} (UTC), checked up to {end.isoformat()}")
    kinds = ", ".join(f"{k} {n}" for k, n in sorted(collections.Counter(o for _, o in decided).items()))
    print(f"DECISIONS LOGGED: {len(decisions)}{f' ({kinds})' if kinds else ''}; a logged decision is not evidence of execution")
    for text in cut_before:
        print(f"  {text}")
    for x, y in down:
        print(f"  engine recorded as stopped {x.isoformat()} to {y.isoformat()}: {_minutes(y - x)}")
    for x, y in long_gaps:
        print(f"  no decision logged {x.isoformat()} to {y.isoformat()}: {_minutes(y - x)}")
    for text in backwards:
        print(f"  log times out of order: {text}")
    for text in unreadable:
        print(f"  {text}")
    print(f"OPERATIONAL EVIDENCE: {len(other)} line(s) that are not decisions")
    for at, outcome, detail in other:
        print(f"  {at.isoformat()} {outcome} ({detail})")
    if down:
        result, rc, why = "FAILED", 1, "the engine was recorded as stopped for more than 255 minutes"
    elif long_gaps or backwards or unreadable or not decisions:
        result, rc, why = "INDETERMINATE", 3, "it cannot be shown that no interval exceeded 255 minutes"
    elif now < until:
        result, rc, why = "PENDING", 3, "the window has not ended"
    else:
        result, rc, why = "VERIFIED", 0, "no interval longer than 255 minutes"
    print(f"RESULT: {result} ({why}). This is one criterion only and grants no qualification.")
    return rc


if __name__ == "__main__":
    sys.exit(main())
