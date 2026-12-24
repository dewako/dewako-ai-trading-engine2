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
- A stop level reached by a candle's low, with no filled stop exit recorded, is UNRESOLVED. So is a stop sale when the refetched candle
  does not show the level reached. The engine triggers on the bid and a candle shows traded prices, so either can be innocent.
- A candle does not say when its low happened. Where the position was held for only part of the candle (opened in it, or closed by a
  strategy exit), the report says it cannot be established. This includes the candle after an exit sold below the stop level, seconds
  into that candle. It is a known false alarm that needs a manual look.
- A monitor that was late but sold inside the same candle is not detected.

## Timing
Delays of the first decision and of each strategy fill after the close are printed. None is judged: no approved limit exists for one
decision, and none is applied to earlier evidence.

## Qualification checks outside this script
Each must be shown separately. A run of this script shows none of them.

| Check | Where it can be seen | Gap |
|---|---|---|
| No gap over 255 minutes without a bot decision | the watchdog acts at run time and writes ALERT in `watchdog.log` | no script checks the rule over the whole window |
| Accounting reconciliation | `-Action testbot` (cash against trades), `-Action reconcile`, the preflight reconciliation check | run by hand |
| Risk sizing correctness | nothing | the approved size is never recomputed; equity at decision time is not stored with the decision |
| No unexplained stop of the engine | `runs.log`, `watchdog.log`, incidents | read by hand |
| Test-bot criteria | PAPER_TEST_BOT.md | read by hand |

## Not verified at all
- Fill prices, slippage and fees (the ledger report covers the accounting).
- Whether the Risk Engine sized correctly. Only that no order exceeds what it approved.
- After a refused or rejected entry the bot and the backtest hold different positions. Later candles are judged against the bot's own
  records, so only the candle of the refusal is listed.
- Take-profit and time exits that should have happened (this strategy sets no take-profit, and the time stop is disabled).
- Incidents, profitability and readiness for live trading.

## Independence
The entry and exit rules are written twice (the strategy class and a copy in the script), by the same author from the same source.
