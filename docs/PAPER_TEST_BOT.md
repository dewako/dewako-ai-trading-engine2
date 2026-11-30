# Paper test bot ("Plumbing Test 0.1") and per-bot loss streak

Owner decisions, 1 Dec 2026.

## Why
Dewako ETH 1.0 may not signal for weeks (ETH far below its 200-day average), so a paper run can pass on stability while the order path
(signal, risk check, order, fill, position, stop, exit, fees, restart with an open position) never runs on live prices. Plumbing Test 0.1
exercises that path on a fixed schedule. It is **not a strategy**: no edge, expected to lose about its fees, experimental (never live,
never selected), and its results are never evidence about any strategy.

## Risk Engine change (narrow, owner-chosen)
- **Per bot:** the loss streak (max consecutive losses) and the cooldown after a loss (`bot_risk_state`, migration 12). One bot's losses no
  longer latch or pause another bot. Before this, 4 losing round trips of the test bot would have blocked every Dewako ETH 1.0 entry until a
  win that could then never happen.
- **Unchanged, account-wide:** equity, daily loss, drawdown, open positions, exposure, correlated risk, position size, stop required. The test
  bot's losses still count in the one paper wallet.
- **Owner overrides (PAPER only, audited):** `paper_bot_overrides` in the risk limits sets one bot's own streak limit and cooldown, nothing
  else. Never applied to LIVE.
- The scope-level streak columns in `risk_state` are still written but no longer decide anything.

## Running it (after the PR is merged and `-Action setup` has updated the laptop)
1. Create the bot (PAPER, ETH/USDT, 1h) through the API, as setup does for Dewako ETH 1.0:
   `{"bot_id": "plumbing-test", "strategy": "Plumbing Test", "version": "0.1", "symbol": "ETH/USDT", "timeframe": "1h", "exchange": "paper", "environment": "PAPER"}`
2. Owner sets its own limits (PUT /risk/limits with the current limits plus):
   `"paper_bot_overrides": {"plumbing-test": {"max_consecutive_losses": 50, "cooldown_minutes": 0}}`
3. Enable it. Expect about 12 round trips a day (entry on even UTC hours, exit an hour later).
4. Stop after at least 20 round trips and one restart while it holds a position; then disable it.

## Pass criteria for the test bot (decided before it runs)
1. At least 20 completed round trips.
2. Paper cash change equals the sum of realised P&L of all closed positions, fees included, to the cent.
3. At least one engine restart while a test position is open, with the position recovered and later closed.
4. Dewako ETH 1.0 decisions unaffected: `scripts/verify_decisions.py` still shows only MATCH (or known MISSED) for its candles.

## Not verified
Only unit tests on synthetic data so far; the first real run is on the laptop.
