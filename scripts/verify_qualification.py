"""Combined gate for the downtime evidence of a FUTURE qualification window (docs/DOWNTIME_EVIDENCE_CLASSES.md, downtime-v3).

IT CANNOT PASS A WINDOW YET. Git records whatever commit date the committing computer is told, so nothing here proves that the baseline
was approved before the window started (see docs/BASELINE_PROVENANCE_PROPOSAL.md). With every other rule satisfied it says NOT
ESTABLISHED. The git checks below can only refuse a baseline; they never establish one.

Rules checked:
  1. the baseline names the approved policy and its commit, a window of exactly 30 days, and every input, each on one line alone;
     the lines are unchanged since a commit dated before the window started (a consistency check, not proof);
  2. the database holds the named bot, as PAPER, with the named symbol and creation time, on 4h;
  3. the gap rule is VERIFIED with no recorded interruption (verify_gaps.py --policy downtime-v3);
  4. every 4h candle closing in the window has a decision line, and no candle has a finding (verify_decisions.py --policy downtime-v3).

Baseline lines:
  Downtime-Policy: downtime-v3 @ <full commit id of the approved text>
  Qualification-Window: <start> to <end>          (ISO times with a UTC offset, 30 days apart)
  Bot: <bot id>
  Bot-Created: <bots.created_at, exactly as stored>
  Symbol: <BASE/QUOTE>
  Database: <absolute path>
  Log-Directory: <absolute path>
  Log-UTC-Offset: <hours the log's local time is ahead of UTC>

The command line names the baseline and nothing that it fixes. --offline-candles is a rehearsal and is never qualification evidence.
The gate reads no explanation and no acceptance, grants no waiver, and does not check the other criteria of the baseline.

usage: verify_qualification.py --baseline docs/PAPER_QUALIFICATION_BASELINE_<date>.md
Exit code: 1 a candle MISMATCH; 2 nothing verified; 3 NOT MET, PENDING or NOT ESTABLISHED; 4 offline rehearsal. There is no 0."""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import sqlite3
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gap_policy  # noqa: E402
import verify_decisions as V  # noqa: E402
import verify_gaps as G  # noqa: E402

POLICY_COMMIT = "54eb2db46a457199fb81757bb15ecfaff15158f7"      # the text the owner approved
KEYS = ("Downtime-Policy", "Qualification-Window", "Bot", "Bot-Created", "Symbol", "Database", "Log-Directory", "Log-UTC-Offset")
LENGTH = dt.timedelta(days=30)


class Refused(Exception):
    pass


def _reference(text: str) -> dict[str, str]:
    """The input lines of a baseline. Each must appear exactly once."""
    out = {}
    for key in KEYS:
        found = [m.strip() for m in re.findall(rf"^{key}:(.*)$", text, re.MULTILINE)]
        if len(found) != 1:
            raise Refused(f"the baseline must hold exactly one {key} line; it holds {len(found)}")
        out[key] = found[0]
    return out


def _git(folder: str, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", folder, *args], check=True, capture_output=True, encoding="utf-8").stdout
    except (OSError, subprocess.CalledProcessError, UnicodeDecodeError) as e:
        said = (getattr(e, "stderr", "") or str(e)).strip().splitlines()
        raise Refused("git cannot show that the reference was committed before the window started: " + (said[-1] if said else "")) from None


def _inputs(lines: dict[str, str]) -> dict:
    """The baseline's values, checked and converted, or Refused."""
    approved = f"{gap_policy.NAME} @ {POLICY_COMMIT}"
    if lines["Downtime-Policy"] != approved:
        raise Refused(f"the baseline names {lines['Downtime-Policy']!r}; the approved policy is {approved!r}")
    try:
        start, end = (dt.datetime.fromisoformat(x.strip()) for x in lines["Qualification-Window"].split(" to "))
    except ValueError:
        raise Refused(f"the window {lines['Qualification-Window']!r} is not '<start> to <end>'") from None
    if start.tzinfo is None or end.tzinfo is None:
        raise Refused("each window bound needs a UTC offset")
    if gap_policy.refusal(start):
        raise Refused(gap_policy.refusal(start))
    if end - start != LENGTH:
        raise Refused(f"a qualification window is exactly 30 days; this one is {end - start}")
    if not re.fullmatch(r"[A-Z0-9]+/[A-Z0-9]+", lines["Symbol"]):
        raise Refused(f"the symbol {lines['Symbol']!r} is not BASE/QUOTE")
    for key in ("Database", "Log-Directory"):
        if not os.path.isabs(lines[key]):
            raise Refused(f"{key} must be an absolute path, so that where the gate is run from cannot change it")
    try:
        offset = float(lines["Log-UTC-Offset"])
        dt.timezone(dt.timedelta(hours=offset))
    except (ValueError, OverflowError):
        raise Refused(f"Log-UTC-Offset {lines['Log-UTC-Offset']!r} is not an offset in hours") from None
    if not lines["Bot"] or not lines["Bot-Created"]:
        raise Refused("Bot and Bot-Created need a value")
    return dict(start=start, end=end, offset=offset, bot=lines["Bot"], created=lines["Bot-Created"], symbol=lines["Symbol"],
                db=lines["Database"], logs=lines["Log-Directory"])


def check_sources(inputs: dict) -> None:
    """The database and log folder the baseline names are there, and the database is the one holding that bot."""
    if not os.path.isdir(inputs["logs"]):
        raise Refused(f"there is no log folder at {inputs['logs']}")
    if not os.path.isfile(inputs["db"]):
        raise Refused(f"there is no database at {inputs['db']}")
    try:
        c = V.connect_read_only(inputs["db"])
        try:
            row = c.execute("SELECT symbol, timeframe, environment, created_at FROM bots WHERE bot_id=?", (inputs["bot"],)).fetchone()
        finally:
            c.close()
    except sqlite3.Error as e:
        raise Refused(f"the database could not be read ({e})") from None
    if row is None:
        raise Refused(f"the database {inputs['db']} holds no bot {inputs['bot']!r}")
    symbol, timeframe, environment, created = row
    if (symbol, timeframe, environment) != (inputs["symbol"], "4h", "PAPER"):
        raise Refused(f"the database's bot is {environment} {symbol} {timeframe}; the baseline needs PAPER, symbol {inputs['symbol']}, 4h")
    if created != inputs["created"]:
        raise Refused(f"the database's bot was created {created}; the baseline names {inputs['created']}")


def read_baseline(path: str) -> tuple[dict, str]:
    """(inputs, commit that held the same lines and is dated before the start), or Refused."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            current = _reference(f.read())
    except (OSError, UnicodeDecodeError) as e:
        raise Refused(f"the baseline cannot be read: {e}") from None
    inputs = _inputs(current)
    start = inputs["start"]

    folder, name = os.path.split(os.path.abspath(path))
    history = [x.split() for x in _git(folder, "log", "--format=%H %ct", "--", name).splitlines()]
    earlier = next((rev for rev, at in history if int(at) < start.timestamp()), None)     # newest first
    if earlier is None:
        raise Refused("the baseline was not committed before the window started")
    then = _git(folder, "show", f"{earlier}:./{name}")
    try:
        frozen = _reference(then.lstrip("\ufeff"))
    except Refused:
        frozen = None
    if frozen != current:
        raise Refused(f"the baseline's input lines differ from those committed before the window started ({earlier[:12]})")
    return inputs, earlier


def main(argv: list[str] | None = None, now: dt.datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], allow_abbrev=False)
    ap.add_argument("--baseline", required=True, help="the committed baseline document of the window; it fixes every input")
    ap.add_argument("--offline-candles", help="REHEARSAL ONLY: Binance kline rows from a file; never qualification evidence")
    a = ap.parse_args(argv)
    now = now or dt.datetime.now(dt.timezone.utc)
    offline = a.offline_candles is not None
    if offline:
        print("OFFLINE REHEARSAL, NOT QUALIFICATION EVIDENCE: the candles come from a file. No line below is a pass of any window.")

    def nothing(why: str) -> int:
        print(f"GATE: NOTHING VERIFIED ({why})")
        return 2

    try:
        inputs, commit = read_baseline(a.baseline)
        check_sources(inputs)
    except Refused as e:
        return nothing(str(e))
    start, end = inputs["start"], inputs["end"]
    print(f"BASELINE: {a.baseline}: {gap_policy.NAME} @ {POLICY_COMMIT[:12]}, window {start.isoformat()} to {end.isoformat()}; same "
          f"lines in commit {commit[:12]}, dated before the start. A git date is not proof of when anything was approved.")
    source = f"a file, {a.offline_candles}, not fetched from Binance" if offline else "fetched from Binance"
    print(f"INPUTS (all from the baseline): bot {inputs['bot']}, symbol {inputs['symbol']}, logs {inputs['logs']}, database "
          f"{inputs['db']}, log UTC offset {inputs['offset']:g}; candles {source}")

    window = ["--policy", gap_policy.NAME, "--window-start", start.isoformat(), "--window-end", end.isoformat()]
    common = ["--logs", inputs["logs"], "--bot", inputs["bot"], "--log-utc-offset", str(inputs["offset"])]
    extra = ["--db", inputs["db"], "--symbol", inputs["symbol"]] + (["--candles-json", a.offline_candles] if offline else [])
    gap: dict = {}
    candle: dict = {}
    try:
        print("\n=== gap rule ===")
        G.main(common + window, now=now, report=gap)
        print("\n=== candle coverage ===")
        V.main(common + window + extra, now=now, report=candle)
    except (OSError, ValueError) as e:          # an uncaught error would leave exit code 1, which means MISMATCH
        return nothing(f"a check failed: {e}")
    print()
    if not gap or not candle:                   # a check that cannot run fills nothing in
        return nothing("one of the two checks could not run; see above")

    print(f"gap rule: {gap['result']}, {gap['interruptions']} interruption(s) recorded")
    print(f"candle coverage: {'MET' if candle['coverage_met'] else 'NOT MET'}, candle findings: {candle['findings']}")
    reasons = []
    if gap["result"] != "VERIFIED":
        reasons.append(f"the gap rule is {gap['result']}")
    if gap["interruptions"]:
        reasons.append(f"{gap['interruptions']} interruption(s) recorded and not assessed; only the owner's recorded acceptance, outside "
                       "this tool, can clear one")
    if not candle["coverage_met"]:
        reasons.append("candle coverage is not met")
    if candle["findings"]:
        reasons.append(f"{candle['findings']} candle(s) or record(s) have findings")
    if candle["mismatch"]:
        verdict, code = "NOT MET (a candle MISMATCH)", 1
    elif now < end:
        verdict, code = "PENDING (the window has not ended)", 3
    elif reasons:
        verdict, code = "NOT MET (" + "; ".join(reasons) + ")", 3
    else:
        verdict, code = "NOT ESTABLISHED (the other rules are satisfied, but the baseline's prior approval is not verified)", 3
    if offline:
        print(f"rehearsal outcome on this data: {verdict}")
        verdict, code = "OFFLINE REHEARSAL, NOT QUALIFICATION EVIDENCE", 4
    print(f"GATE: {verdict}")
    print("THIS IS NOT QUALIFICATION. Also required, and not checked here: the owner's decisions, the risk, reconciliation and other "
          "criteria of the baseline, and the items verify_decisions.py lists as NOT CHECKED (no timing limit is approved).")
    return code


if __name__ == "__main__":
    sys.exit(main())
