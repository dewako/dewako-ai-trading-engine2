"""Combined gate for the downtime evidence of a FUTURE qualification window (docs/DOWNTIME_EVIDENCE_CLASSES.md, downtime-v3).

It is MET only if all of these hold:
  1. the baseline names the approved policy and its commit, and the window, in a commit dated before the window started;
  2. the gap rule is VERIFIED with no recorded interruption (verify_gaps.py --policy downtime-v3);
  3. every 4h candle closing in the window has a decision line, and no candle has a finding (verify_decisions.py --policy downtime-v3).

The baseline must hold exactly one line of each of these, alone on the line:
  Downtime-Policy: downtime-v3 @ <full commit id of the approved text>
  Qualification-Window: <start> to <end>          (ISO times with a UTC offset)
The window comes only from the baseline.

MET is not a qualification. The gate reads no explanation and no acceptance, grants no waiver, and does not check the other criteria.

usage: verify_qualification.py --baseline docs/PAPER_QUALIFICATION_BASELINE_<date>.md [--logs DIR] [--db FILE]
Exit code: 0 MET, 1 a candle MISMATCH, 3 NOT MET or PENDING, 2 nothing verified."""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gap_policy  # noqa: E402
import verify_decisions as V  # noqa: E402
import verify_gaps as G  # noqa: E402

POLICY_COMMIT = "54eb2db46a457199fb81757bb15ecfaff15158f7"      # the text the owner approved
KEYS = ("Downtime-Policy", "Qualification-Window")


class Refused(Exception):
    pass


def _reference(text: str) -> dict[str, str]:
    """The two lines of a baseline. Each must appear exactly once."""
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


def read_baseline(path: str) -> tuple[dt.datetime, dt.datetime, str]:
    """(start, end, commit that held the reference before the start), or Refused."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            current = _reference(f.read())
    except (OSError, UnicodeDecodeError) as e:
        raise Refused(f"the baseline cannot be read: {e}") from None
    approved = f"{gap_policy.NAME} @ {POLICY_COMMIT}"
    if current["Downtime-Policy"] != approved:
        raise Refused(f"the baseline names {current['Downtime-Policy']!r}; the approved policy is {approved!r}")
    bounds = current["Qualification-Window"].split(" to ")
    try:
        start, end = (dt.datetime.fromisoformat(x.strip()) for x in bounds)
    except ValueError:
        raise Refused(f"the window {current['Qualification-Window']!r} is not '<start> to <end>'") from None
    if start.tzinfo is None or end.tzinfo is None:
        raise Refused("each window bound needs a UTC offset")
    if end <= start:
        raise Refused("the window does not end after it starts")
    if gap_policy.refusal(start):
        raise Refused(gap_policy.refusal(start))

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
        raise Refused(f"the policy or window lines differ from those committed before the window started ({earlier[:12]})")
    return start, end, earlier


def main(argv: list[str] | None = None, now: dt.datetime | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    state = os.path.join(os.path.expanduser("~"), "Documents", "DEWAKO-AI", "paper-state")
    ap.add_argument("--baseline", required=True, help="the committed baseline document of the window")
    ap.add_argument("--logs", default=os.path.join(state, "logs"))
    ap.add_argument("--db", default=os.path.join(state, "dewako_trading.db"))
    ap.add_argument("--bot", default="dewako-eth-paper")
    ap.add_argument("--symbol", default="ETH/USDT")
    ap.add_argument("--log-utc-offset", type=float)
    ap.add_argument("--candles-json", help="Binance kline rows in a JSON file instead of fetching (offline use, tests)")
    a = ap.parse_args(argv)
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        start, end, commit = read_baseline(a.baseline)
    except Refused as e:
        print(f"GATE: NOTHING VERIFIED ({e})")
        return 2
    print(f"BASELINE: {a.baseline} named {gap_policy.NAME} @ {POLICY_COMMIT[:12]} and the window {start.isoformat()} to "
          f"{end.isoformat()} in commit {commit[:12]} (its date is what git recorded, which is not proof of when)")

    source = f"a file, {a.candles_json}, not fetched from Binance" if a.candles_json else "fetched from Binance"
    print(f"INPUTS: bot {a.bot}, logs {a.logs}, database {a.db}, candles {source}. The baseline does not fix these: check them.")

    window = ["--policy", gap_policy.NAME, "--window-start", start.isoformat(), "--window-end", end.isoformat()]
    common = ["--logs", a.logs, "--bot", a.bot]
    if a.log_utc_offset is not None:
        common += ["--log-utc-offset", str(a.log_utc_offset)]
    gap: dict = {}
    candle: dict = {}
    print("\n=== gap rule ===")
    G.main(common + window, now=now, report=gap)
    print("\n=== candle coverage ===")
    extra = ["--db", a.db, "--symbol", a.symbol] + (["--candles-json", a.candles_json] if a.candles_json else [])
    V.main(common + window + extra, now=now, report=candle)
    print()
    if not gap or not candle:           # a check that cannot run fills nothing in
        print("GATE: NOTHING VERIFIED (one of the two checks could not run; see above)")
        return 2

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
        verdict, code = "MET (downtime evidence only)", 0
    print(f"GATE: {verdict}" + (" - candles from a file" if a.candles_json else ""))
    print("THIS IS NOT QUALIFICATION. Still required, and not checked here: the owner's decisions, the risk, reconciliation and other "
          "criteria of the baseline, and the items verify_decisions.py lists as NOT CHECKED (no timing limit is approved).")
    return code


if __name__ == "__main__":
    sys.exit(main())
