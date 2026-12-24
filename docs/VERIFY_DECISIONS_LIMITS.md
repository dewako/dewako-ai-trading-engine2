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
- Records that contradict each other (fills without a position, a closed position without a closing order, overlapping positions,
  signals no candle explains) give INDETERMINATE. Records that are wrong but consistent are not detectable.
- Log lines carry local time without a zone, to the second here. A decision in the same second as a position change is INDETERMINATE.
  Run the verifier in the time zone the log was written in, or give `--log-utc-offset`.
- A decision identical to the previous one is not logged again, so the report lists changes of outcome, not every worker tick.

## Not verified at all
- Stop-loss, take-profit and time exits. The report shows whether the refetched candle's range reaches the level; that is information
  only. The engine triggers on the bid price, the candle shows traded prices.
- Fill prices, slippage and fees (the ledger report covers the accounting).
- Gaps between decisions, incidents, profitability and readiness for live trading.

## Independence
The entry and exit rules are written twice (the strategy class and a copy in the script), by the same author from the same source.
