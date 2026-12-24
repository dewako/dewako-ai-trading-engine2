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

## What is reported, and what exit code 0 means
STRATEGY (was the decision the rule's), EXECUTION (was a required exit and stop carried out), EVIDENCE (do the log and records agree),
COVERAGE and OWNER DECISION are reported apart. Exit 1: a MISMATCH. Exit 3: anything else open, including incomplete coverage and an
interim run. Exit 0: no open item in what the script checks. It never grants qualification: gaps between decisions, the test-bot criteria
and reconciliation are not checked here.

- `UNRESOLVED` replaces MATCH or NEAR when a required exit was refused, rejected, partly filled or not done, or a stop is not supported
  by the candles. The qualification criteria name neither UNRESOLVED nor INDETERMINATE; how they count is the owner's decision.
- Entry refusals, rejections and late fills keep MATCH (the decision was right) and are listed as owner decisions. No criterion says how
  they count. So does a re-entry attempt on a held candle that placed no order.

## Stops
- A stop level reached by a candle's low, with no filled stop exit recorded, is UNRESOLVED. So is a stop sale when the refetched candle
  does not show the level reached. The engine triggers on the bid and a candle shows traded prices, so either can be innocent.
- A candle does not say when its low happened. The candle in which a position was opened, or closed by a strategy exit, can be flagged
  for a low that came before the entry or after the exit. This is a known false alarm that needs a manual look.
- A monitor that was late but sold inside the same candle is not detected.

## Not verified at all
- Timing: a first decision or fill hours after the close is not flagged. No criterion or specification sets a limit per decision, and the
  255-minute rule about gaps is not checked by this script.
- Fill prices, slippage and fees (the ledger report covers the accounting).
- Whether the Risk Engine sized correctly. Only that no order exceeds what it approved.
- After a refused or rejected entry the bot and the backtest hold different positions. Later candles are judged against the bot's own
  records, so only the candle of the refusal is listed.
- Take-profit and time exits that should have happened (this strategy sets no take-profit, and the time stop is disabled).
- Incidents, profitability and readiness for live trading.

## Independence
The entry and exit rules are written twice (the strategy class and a copy in the script), by the same author from the same source.
