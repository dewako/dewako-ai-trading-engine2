# Strategy latency sensitivity: study plan

**Plan only. No results, no timing threshold, nothing approved.** The question: how much does Dewako ETH 1.0 change if its trades happen
later than the backtest assumes (the next 4h bar's open)?

## Why there are no results yet
The data available in this workspace is two months of ETH/USDT 5-minute candles (December 2019 and October 2026). The strategy needs
about 200 days (1,200 4h bars) before its first signal, and the market-data hosts are not reachable from here. Needed: continuous
ETH/USDT 1- or 5-minute candles from 2019 to the end of September 2026, with checksums recorded.

The study must use no data from the qualification window.

## Method (to be frozen before any run)
1. Signals, stops and exits from the unchanged strategy on 4h bars built from the fine data. The 4h bars are checked against Binance's.
2. Baseline: fill at the next 4h open, 0.1% fee per side, 0.05% slippage.
3. Delay entries only, then strategy exits only, then both. Grid of delays in minutes: 0, 5, 15, 30, 60, 120, 235. These are points to
   measure at, not proposed limits.
4. Reproduce the live guards on a delayed entry: size scaled down when the price is above the signal close, entry refused beyond the 1%
   deviation setting. A refused entry is a missed trade, counted and not dropped.
5. Delay the stop monitor separately: trigger seen on the first bar at or after the delay. A fine candle's low is not an observed bid, so
   report an optimistic and a pessimistic fill.

## What to report
- Per trade, delayed minus baseline, in price and in units of the initial risk (R).
- Trades missed or refused; change in net result, expectancy and drawdown.
- Bootstrap confidence intervals on the paired differences, and the number of trades behind each.
- Results by year. One untouched hold-out period, fixed before the first run.

## Limits of what it can settle
- A 4h breakout trades rarely, so the intervals may be too wide to separate neighbouring delays. Then the answer is "not determined".
- It measures the historical price path, not fill quality, liquidity or outages that coincide with fast markets.
- It says how sensitive the strategy is, not whether it is profitable or ready for live use.
- Choosing a limit from these results is a separate decision, applied only to runs that start after it is approved.
