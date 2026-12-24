# Known issue: the paper bot can buy again on a candle after a stop-loss (found 24 Dec 2026)

**Evidence: synthetic only.** Reproduced with the real bot code on made-up prices, a simulated exchange and a virtual clock. It has not
been observed in the paper run: owner output of 24 Dec 2026 15:43 Dubai showed no Dewako ETH 1.0 trade. It is not fixed, and this
document changes no qualification criterion.

## What happens
1. The bot holds a position. A 4h candle closes as a new breakout; the bot evaluates it as holding, so it records no entry signal for it.
2. Inside the next candle the exit monitor sells at the stop.
3. The bot's next tick sees no position, evaluates the same closed candle again, finds the entry rule met and may buy.

The backtest decides once for each candle, so it never makes this second buy.

## Conditions, all needed
- The entry rule is met at that candle's close and no entry signal was recorded for it yet. A stop inside the candle right after the
  entry candle's own close does not re-buy: the signal is the same one and the order is refused as a duplicate.
- The cooldown after a loss (30 minutes by default) ends while that candle is still the newest closed one. The laptop's actual limits
  were not re-read for this record.
- The price is back within the configured distance of the candle close: 1.0% on the paper laptop (`DEWAKO_MAX_PRICE_DEVIATION_PCT`).
  Further away, the engine blocks the order. With a stop two ATR below entry, this limit makes the second buy less likely, not impossible.
- Spread, risk limits and other checks allow the order.

## A related case
An entry refused at the close (risk limit, kill switch, quote check) is tried again on later ticks while the same candle is the newest.
If the refusal clears, the order is filled later than the backtest's decision. This also was reproduced with synthetic data only.

## How it appears in the verifier (PR #61, not merged)
- Second buy after a stop: MISMATCH, listed as strategy divergence, also when the order is refused.
- Fill after an earlier refusal: MATCH, listed as execution divergence.

The verifier on `main` does not report either one correctly.

## Open decisions (owner)
Whether this behaviour is intended; whether to change the engine (not during the running window without a separate decision); and how an
occurrence counts in the qualification. Until decided, record any occurrence with its logs and apply the existing criteria.
