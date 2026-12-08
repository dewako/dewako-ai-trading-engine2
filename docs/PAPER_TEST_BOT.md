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

## Running it (after #42, #43 and #44 are merged and `-Action setup` has updated the laptop)
All from the repo's `scripts\windows` folder; `-Step report` is the default and is read-only.
1. `.\dewako_paper.ps1 -Action status`: the engine is healthy.
2. `.\dewako_paper.ps1 -Action testbot -Step start`: refuses if live trading is ENABLED, if the engine has no Plumbing Test 0.1 or no
   per-bot overrides, or if the strategy is not experimental. Sets the test bot's override FIRST (otherwise its first loss would pause it
   30 minutes and it would skip the next entry), verifies that no other limit changed, creates the bot only if it does not exist, refuses an
   existing `plumbing-test` with another configuration, enables it, and checks that the Dewako ETH 1.0 bot row is byte-for-byte unchanged
   (if not, it disables the test bot again and stops with FAILED). It never restarts the engine or resets a balance.
3. `.\dewako_paper.ps1 -Action testbot -Step baseline`: writes `paper-state\qualification-baseline-<UTC>.json` (git commit, UTC time, bots,
   limits, health, runs.log tail, ledger and counts). Never overwrites. The 30-day count starts from this file's time.
4. `.\dewako_paper.ps1 -Action testbot` (report) at any time: both bots, round trips, open positions with stops, P&L before fees, fees, net,
   account daily P&L and drawdown against their limits, each bot's loss streak, and the accounting check.
5. Once, while a test position is open: restart the engine, then check the report shows the same position and stop, and that it closes.
6. After 3-4 days (40-50 round trips): `.\dewako_paper.ps1 -Action testbot -Step stop`. **Do not let it run 30 days**: each round trip costs
   about 2-3 USDT in fees and slippage on its ~1,000 USDT position (the 10% position cap), about 25-35 USDT a day from the shared wallet; in
   roughly 30-40 days that reaches the account-wide 10% drawdown limit, which would block Dewako ETH 1.0 too.

## Pass criteria for the test bot (decided before it runs)
1. At least 20 completed round trips.
2. The accounting check is OK when nothing is open: paper cash = 10,000 + sum(net realised P&L of closed positions, as the engine books
   it), to the cent, with no reconstructed fees for trades made after the upgrade.
3. At least one engine restart while a test position is open, with the position and its stop recovered and the position later closed.
4. Dewako ETH 1.0 unaffected: `-Action verify` shows only MATCH (or the known MISSED) for its candles; its loss streak is untouched by the
   test bot's losses.

## Fees in the engine's books (found 1 Dec 2026, fixed by migration 13, PR #46)
Before the fix, `positions.realized_pnl` was (exit - entry) x quantity before fees and `trades.fee` was always 0, while the paper wallet was
charged 0.1% per side, so a trade that won before fees but lost after them reset the loss streak. Now:
- every trade row carries the fee the venue reports for that fill (`Order.fee`, total for the order; the paper exchange reports it);
- a position keeps its entry fees (`entry_fees`) and charges them, with each exit fill's fee, to realised P&L as it is reduced, so a closed
  position's `realized_pnl` is after every fee (`fees_included = 1`), and the loss streak sees the net result;
- positions and trades from before the fix keep the old arithmetic (`fees_included = 0`); the ledger report reconstructs their fees.
- A venue that does not report fees (`Order.fee` None) is booked with fee 0. No live adapter exists; one must report fees before it is used.

## Not verified
The ledger report is tested on fills made by the real Execution Engine and paper exchange in a test database; the PowerShell `testbot`
action only by the CI selftest (its pure helpers) on Windows. Its API calls run for the first time on the laptop.
