# What `verify_decisions.py` can and cannot show

A reporting tool for the paper run. It does not change any pass or fail criterion.

## Candles are fetched again, not recorded
The bot does not store the candles it decided on. The verifier downloads them from Binance when it runs.

- A candle Binance corrected later is judged on the corrected value. A MATCH or MISMATCH near a threshold can therefore differ from what
  the bot saw. `NEAR` flags a close within 0.05% of a threshold on an otherwise matching candle only.
- The bot's own market data checks, delays and retries at the time are not reproduced.
- A gap or disorder inside the 1,210-candle history gives INDETERMINATE. A wrong value that keeps the spacing is not detectable.
- Keeping the output with a hash of the candle file (`--candles-json`) records what was judged, not what the bot saw.

## Positions are reconstructed from today's records
- "Held at time T" comes from `opened_at` and `closed_at` of each position row. These are the final values: the tables are not a
  point-in-time history, and a later repair or manual reconciliation changes what the reconstruction says about the past.
- Quantities over time are not rebuilt. A partly closed position counts as held.
- Records that contradict each other or the log give INDETERMINATE: fills without a position, a closed position without a closing order,
  overlapping positions, signals no candle explains, EXECUTED / REJECTED / RISK_REJECTED with no matching record, an order above the
  approved quantity or without an approval, fills that do not add up to the trades or the position, a stored stop that differs from the
  signal or the strategy rule. Records that are wrong but consistent are not detectable.
- With only one log line on a candle, a lost line leaves nothing to compare. Order event history is not cross-checked.
- Log lines carry local time without a zone, to the second here. A decision in the same second as a position change is INDETERMINATE.
  Run the verifier in the time zone the log was written in, or give `--log-utc-offset`.
- A decision identical to the previous one is not logged again, so the report lists changes of outcome, not every worker tick.

## What is reported
For each candle with something to report: strategy, execution, risk, evidence and qualification, printed apart. A correct strategy
decision does not say the trade happened. `MATCH` and `NEAR` are about the decision only.

- `UNRESOLVED` (a required exit or stop is not shown to have worked) and `INDETERMINATE` (records or log contradict) block
  qualification. Neither is turned into MATCH and the script has no waiver.
- A required entry or exit that was refused, rejected, not done, or filled only after a refusal blocks. Where no approved rule says how it
  counts, it is also listed as an owner decision.
- A second entry attempt on one candle is listed with or without an order, including one the duplicate guard stopped after a stop-out.
- `--explanations FILE` (JSON: candle open time to reason) is printed beside a MISSED or NOT_EVALUATED candle. It never changes a
  status and never excuses a required trade that was missed. Without an explanation the candle blocks.

## Exit codes
- 1: a MISMATCH. 2: nothing could be verified.
- 3: everything else. `EXIT 3: routine` with `FINDINGS: none` means no finding; `EXIT 3: findings that need review` means there are some.
- 0: cannot occur now. No timing limit is approved, so no run is automatically clean (`TIMING_POLICY` in the script; not an option).
- `-Action verify` on Windows does not pass `--qualification`, so it also reports candles before the window. Judge the window with
  `--qualification`.

## Stops
- The paper exchange quotes the bid as price x (1 - 0.0005) and the exit monitor triggers when that bid is at or below the stop. The
  verifier applies the same factor to the candle's low (and to the high for a take-profit). If the slippage setting changes, this is wrong.
- A stop level reached that way, with no filled stop exit recorded, is UNRESOLVED. So is a stop sale when the refetched candle does not
  show the level reached.
- A candle's range does not show that the monitor observed the crossing. The bot polls a price every few seconds and does not store what
  it saw. The provider of that price (Binance, or a fallback) is not recorded either, and the candle is Binance's.
- A candle does not say when its low happened. Where the position was held for only part of the candle, the report says it cannot be
  established. This includes the candle after an exit sold below the stop level. It is a known false alarm that needs a manual look.
- A candle that is missing while a position was held is reported as unchecked. Without `--since`/`--until`, candles after the last one the
  report covers are not checked.
- A clear candle is not proof either: the fallback provider's price could have differed. `STOP EVIDENCE` counts the candles with a
  position that are not verified.
- A monitor that was late but sold inside the same candle is not detected.
- No automatic way to resolve a stop false alarm exists. Finer candles (for example 1-minute) show traded prices, not the bid the bot
  saw, so they cannot settle it.

## Timing
Delays of the first decision and of each strategy fill after the close are printed. None is judged: no approved limit exists for one
decision, and none is applied to earlier evidence.

## Qualification checks outside this script
Each must be shown separately. A run of `verify_decisions.py` shows none of them.

| Check | Where it can be seen | Gap |
|---|---|---|
| No gap over 255 minutes without a bot decision | `scripts/verify_gaps.py` | logs only; a decision is logged only when it changes, so a long interval is INDETERMINATE, not proof of a gap |
| Accounting reconciliation | `-Action testbot` (cash against trades), `-Action reconcile`, the preflight reconciliation check | run by hand |
| Risk sizing and refusals | `scripts/verify_risk.py` | limits below; it never returns a pass |
| No unexplained stop of the engine | `runs.log`, `watchdog.log`, incidents | read by hand |
| Test-bot criteria | PAPER_TEST_BOT.md | read by hand |

## One window boundary
- An event on a candle (decision, order, refusal, stop sale, missed stop) belongs to the window when that candle closes after the window's
  start and not after its end. It belongs to the candle of its signal, or for a stop to the candle in which the price moved, not to the
  time it was written. `--qualification` gives the same 180 candles in `verify_decisions.py` and `verify_risk.py`.
- The ends are not symmetrical. The first candle (08:00 to 12:00 UTC on 23 December) is inside whole, so a stop touched in it before
  the 11:46 start is included. The candle open at the end is outside whole, so 08:00 to 11:46 UTC on 22 January has no candle check.
- The gap rule is about time, not candles: `verify_gaps.py` uses the two instants. Its options are `--window-start`/`--window-end`;
  `verify_decisions.py --since/--until` are candle open times.
- Record contradictions in `verify_decisions.py` are not limited to the window: any of them, at any date, still blocks.
- The position OPENED and CLOSED lines of its event list are filed on the latest closed candle (the one the decision was made on).

## Decision and execution are separate
Each reported candle shows `decision` (the bot completed an evaluation) apart from `execution`. A refused entry is `decision=COMPLETED`,
`execution=NOT DONE` and blocks. A reproduced refusal does not change that.

## Gap check (`verify_gaps.py`)
- Counts as a decision: NO_SIGNAL (not a strategy error or rejected signal), EXECUTED, DUPLICATE, RISK_REJECTED. ERROR, BLOCKED and every
  other line do not count and are printed as operational evidence.
- VERIFIED rests on the log being complete and genuine. Times are local, without a zone; give `--log-utc-offset` elsewhere. A wrong
  offset shifts every time and cannot be detected.
- A recorded stop is counted only up to the first line the bot logs after it, of any kind, including a line before the window: that line
  shows the engine was running. No time before the window is counted. A second `exit` with no `start` between also ends the first stop.
- FAILED only when `runs.log` shows the engine stopped for more than 255 minutes. A crash without an exit line gives INDETERMINATE.
- No decision at all, an unreadable `runs.log` line or bot-line time, `runs.log` entries out of order (anywhere in the file), or lines
  logged in the window while `runs.log` says stopped give INDETERMINATE. FAILED still takes precedence over these.
- Missing restart record with no line of any kind after the exit: the stop is counted to the next `start` or the window's end (B1).
- Only the engine's own lines are read; a line from a second, manually started engine would end a stop in the same way (B2).
- Unreadable or impossible window bounds and UTC offsets exit 2, "nothing verified". The same holds in `verify_decisions.py` and
  `verify_risk.py`, where exit 1 is a verdict (MISMATCH, CONTRADICTED). Other unexpected errors, such as a damaged candle file in
  `verify_decisions.py`, can still end with a traceback and exit 1.
- A gap that begins before the window is counted only from the window's start (proposal A6).

## Sizing and refusal check (`verify_risk.py`)
- The stored approved quantity is overwritten with the order's own quantity before it is recorded, so comparing the two shows nothing. The
  pre-scaling quantity survives only as audit metadata, written by the same process.
- Limits come only from the stored version in force at that moment. No stored version yet, a missing version number, an incomplete or
  unreadable row, versions out of time order, or an audit record that disagrees: INDETERMINATE. A deleted newest version with its audit
  record also removed cannot be detected.
- Equity is not stored per decision. It is rebuilt as opening cash plus trade flows, and only when no other position was open; otherwise
  INDETERMINATE. A later fee correction, a cash reset or a wrong opening figure makes the rebuild wrong.
- `limit=VERIFIED` says the quantity is inside a range (price from the close to 1% above it, the paper script's deviation setting, which is
  not stored in the database). It does not say the quantity was right for the real quote. Above the range is CONTRADICTED; below it is
  INDETERMINATE, because a wider setting would allow it.
- `exact=MATCHES RECORDED PRICE` uses the reservation's price, which the bot wrote itself. Consistency, not proof.
- Refusals: only the kill switch, loss streak, cooldown and open-position count can be rebuilt; the rest are INDETERMINATE. REPRODUCED
  clears nothing. Entries stopped later by the execution engine (BLOCKED) are not refusals and are not examined here.

## Not verified at all
- Fill prices, slippage and fees (the ledger report covers the accounting).
- Whether the Risk Engine sized correctly from the real quote and equity (see the sizing check above).
- After a refused or rejected entry the bot and the backtest hold different positions. Later candles are judged against the bot's own
  records, so only the candle of the refusal is listed.
- Take-profit and time exits that should have happened (this strategy sets no take-profit, and the time stop is disabled).
- Incidents, profitability and readiness for live trading.

## Independence
The entry and exit rules are written twice (the strategy class and a copy in the script), by the same author from the same source.
