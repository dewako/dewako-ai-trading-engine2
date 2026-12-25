"""The approved policy for FUTURE qualification windows: docs/DOWNTIME_EVIDENCE_CLASSES.md (version 3, approved text at 54eb2db).

It is asked for with `verify_gaps.py --policy downtime-v3` and `verify_decisions.py --policy downtime-v3`. Without that option both
scripts behave as before. It is refused for any window that did not start after its approval, so it cannot judge the window that started
on 23 December 2026. Read-only: it reads the engine logs and runs.log, and reads no explanation or acceptance.

What it can say: whether logged decisions were ever more than 255 minutes apart by their written timestamps, whether the records have a
fault or contradiction, and which interruptions runs.log shows. It never says FAILED: that is reserved for confirmed runner downtime,
which the existing records cannot establish (a lost record cannot be detected)."""
from __future__ import annotations

import datetime as dt
import glob
import os
import re

import verify_decisions as V

NAME = "downtime-v3"
APPROVED_AT = dt.datetime(2026, 12, 25, 13, 32, tzinfo=dt.timezone.utc)      # the owner's approval of the text, 17:32 in Dubai
LIMIT = dt.timedelta(minutes=255)
SECOND = dt.timedelta(seconds=1)          # runs.log keeps whole seconds
STAMP = re.compile(r"engine-(\d{8}-\d{6})(\.out)?\.log")


def refusal(since: dt.datetime) -> str | None:
    """Why this window may not be judged by the policy, or None."""
    if since <= APPROVED_AT:
        return (f"policy {NAME} applies only to a window that starts after its approval ({APPROVED_AT.isoformat()}); this one starts "
                f"{since.isoformat()}. It is never applied retroactively")
    return None


def _local(text: str, offset: float | None) -> dt.datetime:
    t = dt.datetime.fromisoformat(text.replace(",", "."))
    if offset is not None:
        t = t.replace(tzinfo=dt.timezone(dt.timedelta(hours=offset)))
    return t.astimezone(dt.timezone.utc)


def _base(name: str) -> str:
    """A run's .out.log belongs to the run that engine-<stamp>.log names."""
    return name[:-len(".out.log")] + ".log" if name.endswith(".out.log") else name


def _dated(name: str, offset: float | None) -> dt.datetime | None:
    m = STAMP.fullmatch(name)
    if not m:
        return None
    try:
        t = dt.datetime.strptime(m.group(1), "%Y%m%d-%H%M%S")
        return _local(t.isoformat(), offset)
    except ValueError:
        return None


class Fault:
    """A damaged or misordered record. `hi` is the latest time it could belong to; None: nothing later dates or recovers it. The fault
    is closed, and does not block, only if that is no later than the window start."""
    def __init__(self, text: str, hi: dt.datetime | None):
        self.text, self.hi = text, hi

    def closed(self, since: dt.datetime) -> bool:
        return self.hi is not None and self.hi <= since


def _faults(records: list[tuple[dt.datetime | None, str]]) -> list[Fault]:
    """records: (time or None when unreadable, description) in file order."""
    out, high = [], None
    for i, (at, what) in enumerate(records):
        later = (t for t, _ in records[i + 1:] if t is not None)
        if at is None:                            # up to the next readable time that does not itself run backwards
            out.append(Fault(f"{what} cannot be read", next((t for t in later if high is None or t >= high), None)))
        elif high is not None and at < high:      # up to the previous highest, if the sequence gets back to it
            out.append(Fault(f"{what} comes after a later time", high if any(t >= high for t in later) else None))
        if at is not None:
            high = at if high is None else max(high, at)
    return out


class Run:
    """A lifecycle: a readable start record and the log file it names."""
    def __init__(self, pid: int, start: dt.datetime, log: str):
        self.pid, self.start, self.log = pid, start, log
        self.exit: dt.datetime | None = None
        self.superseded: dt.datetime | None = None


def _records(folder: str, offset: float | None):
    """runs.log as ([("start", time, pid, log) | ("exit", time, pid)], faults)."""
    records, timed = [], []
    path = os.path.join(folder, "runs.log")
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            for text in f:
                part = text.lstrip("\ufeff").split()
                if not part:
                    continue
                try:
                    at = _local(part[0], offset)
                    if part[1] == "start" and part[2] == "pid" and part[4] == "log":
                        record = ("start", at, int(part[3]), os.path.basename(part[5]))
                    elif part[1] == "exit" and part[2] == "pid":
                        record = ("exit", at, int(part[3]))
                    else:
                        raise ValueError
                except (ValueError, IndexError):
                    timed.append((None, f"runs.log line {text.strip()[:80]!r}"))
                    continue
                records.append(record)
                timed.append((at, f"runs.log time {part[0][:40]}"))
    return records, _faults(timed)


def _logs(folder: str, bot: str, offset: float | None):
    """{file name: [(time, outcome, detail)]} for this bot, and the faults in the line times."""
    files, faults = {}, []
    for path in sorted(glob.glob(os.path.join(folder, "engine*.log"))):
        name = os.path.basename(path)
        lines, timed = [], []
        with open(path, encoding="utf-8", errors="replace") as f:
            for text in f:
                m = V.LINE.match(text.rstrip("\n"))
                if not m or m.group(2) != bot or m.group(3) == "-":
                    continue
                try:
                    at = _local(text[:23], offset)
                except ValueError:
                    timed.append((None, f"{name}: a bot line time {text[:23]!r}"))
                    continue
                timed.append((at, f"{name}: bot line time {text[:23]}"))
                lines.append((at, m.group(4), m.group(5) or ""))
        files[name] = lines
        faults += _faults(timed)
    return files, faults


def _lifecycles(records):
    """(runs, facts about each exit, unmatched exit times)."""
    runs, open_, exits, unmatched = [], [], [], []
    for index, record in enumerate(records):
        if record[0] == "start":
            _, at, pid, log = record
            for run in [r for r in open_ if r.pid == pid and r.start <= at]:
                run.superseded = at
                open_.remove(run)
            run = Run(pid, at, log)
            runs.append(run)
            open_.append(run)
        else:
            _, at, pid = record
            run = next((r for r in reversed(open_) if r.pid == pid and r.start <= at), None)
            if run is None:
                unmatched.append(at)
            else:
                run.exit = at
                open_.remove(run)
            following = next((r[1] for r in records[index + 1:] if r[0] == "start"), None)
            exits.append((at, bool(open_), following))
    return runs, exits, unmatched


def _interruptions(runs, exits, files, since, last) -> list[tuple[dt.datetime, str]]:
    out = []
    for at, others_open, following in exits:
        if since <= at <= last:
            out.append((at, "a run exited"))
        elif at < since and not others_open and (following is None or following > since):
            out.append((at, "nothing recorded as running at the window start, after this exit"))
    for before, run in zip(runs, runs[1:]):
        if before.exit is None and since <= run.start <= last and not any(
                at > run.start for name, lines in files.items() if _base(name) == before.log for at, _, _ in lines):
            out.append((run.start, "a start after a run that ended without an exit record"))
    return sorted(out)


def _blockers(runs, unmatched, files, record_faults, line_faults, offset, since, end, last) -> list[str]:
    """Why VERIFIED cannot be given, gaps apart."""
    out = [f.text for f in record_faults + line_faults if not f.closed(since)]
    named = {r.log for r in runs}
    for name, lines in files.items():
        inside = [at for at, _, _ in lines if since <= at <= last]
        if _base(name) not in named:
            born = _dated(name, offset)
            if born is None or since <= born <= end:
                out.append(f"{name}: no start record names this engine log, and it is not shown to be older than the window")
            if inside:
                out.append(f"{name}: {len(inside)} bot line(s) in the window from a log no start record names")
            continue
        mine = [r for r in runs if r.log == _base(name)]
        after = [at for at in inside for r in mine
                 if (r.exit is not None and at > r.exit + SECOND) or (r.superseded is not None and at > r.superseded + SECOND)]
        if after:
            out.append(f"{name}: {len(after)} line(s) after the records say its run had ended")
    out += [f"runs.log: an exit at {at.isoformat()} matches no start" for at in unmatched if since <= at <= last]
    return out


def judge(folder: str, bot: str, since: dt.datetime, until: dt.datetime, offset: float | None, now: dt.datetime,
          report: dict | None = None) -> int:
    """Print the report for one window. 0: VERIFIED and no interruption recorded; 3 otherwise; 2: nothing verified. Never 1."""
    end = min(until, now)
    records, record_faults = _records(folder, offset)
    files, line_faults = _logs(folder, bot, offset)
    runs, exits, unmatched = _lifecycles(records)
    inside = sorted((x for lines in files.values() for x in lines if since <= x[0] <= end), key=lambda x: x[0])
    decisions = [at for at, outcome, detail in inside if V.is_decision(outcome, detail)]
    interrupted = _interruptions(runs, exits, files, since, end)
    if not inside and not interrupted:
        print(f"nothing verified: no log line of bot {bot} between {since.isoformat()} and {end.isoformat()}")
        return 2
    blockers = _blockers(runs, unmatched, files, record_faults, line_faults, offset, since, until, end)
    edges = [since, *decisions, end]
    gaps = [(x, y) for x, y in zip(edges, edges[1:]) if y - x > LIMIT]

    print(f"gap check of bot {bot} under policy {NAME}: {since.isoformat()} to {until.isoformat()} (UTC), checked up to {end.isoformat()}")
    print(f"the window's baseline must have named this policy and its commit before {since.isoformat()}; this script cannot check that")
    print(f"DECISIONS LOGGED: {len(decisions)}; a logged decision is not evidence of execution")
    for x, y in gaps:
        print(f"  no decision logged {x.isoformat()} to {y.isoformat()}: {(y - x).total_seconds() / 60:g} min")
    for text in blockers:
        print(f"  {text}")
    for at, outcome, detail in inside:
        if not V.is_decision(outcome, detail):
            print(f"  not a decision: {at.isoformat()} {outcome} ({detail})")
    if interrupted:
        print(f"INTERRUPTIONS: {len(interrupted)} RECORDED (not assessed): each blocks until the owner ACCEPTS it in the acceptance report")
    else:
        print("INTERRUPTIONS: NONE RECORDED (this does not show that none happened)")
    for at, what in interrupted:
        print(f"  {at.isoformat()} {what}")
    if gaps or blockers or not decisions:
        result, why = "INDETERMINATE", "it cannot be shown that no interval exceeded 255 minutes"
    elif now < until:
        result, why = "PENDING", "the window has not ended"
    else:
        result, why = "VERIFIED", "no interval over 255 minutes between decision lines by their written timestamps"
    if report is not None:
        report.update(result=result, interruptions=len(interrupted))
    print(f"RESULT: {result} ({why}). This is one criterion only and grants no qualification.")
    print("THE GAP RULE ALONE IS NOT A QUALIFICATION RESULT, whatever the exit code. Use verify_qualification.py --baseline FILE.")
    print("NOT SHOWN by this result: it is not proof of continuous uptime; engine-wide availability is not measured; candle coverage is a "
          f"separate mandatory requirement (verify_decisions.py --policy {NAME} over the same window).")
    return 0 if result == "VERIFIED" and not interrupted else 3
