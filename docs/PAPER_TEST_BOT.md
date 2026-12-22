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

## Running it (after `-Action setup` has updated the laptop to a `main` that contains #42-#45 and #47, merged 9 Dec 2026)
All from the repo's `scripts\windows` folder; `-Step report` is the default and is read-only.
1. `.\dewako_paper.ps1 -Action status`: the engine is healthy.
2. `.\dewako_paper.ps1 -Action testbot -Step start`: refuses if live trading is ENABLED, if the engine has no Plumbing Test 0.1 or no
   per-bot overrides, or if the strategy is not experimental. Sets the test bot's override FIRST (otherwise its first loss would pause it
   30 minutes and it would skip the next entry), verifies that no other limit changed, creates the bot only if it does not exist, refuses an
   existing `plumbing-test` with another configuration, enables it, and checks that the Dewako ETH 1.0 bot row is byte-for-byte unchanged
   (if not, it disables the test bot again and stops with FAILED). It never restarts the engine or resets a balance.
3. `.\dewako_paper.ps1 -Action preflight` (read-only, owner-approved 9 Dec 2026): each check PASS, WARNING or FAIL with the exact fix to
   apply yourself; exit code 1 when a critical check fails. AC power; sleep and hibernate on AC power; Windows Update pause and active hours
   (both ends must be valid hours; active hours only stop automatic restarts inside them); pending restart; engine process; engine readiness
   from the `/health` body (HTTP 200 alone is not healthy: it is also returned for `not_ready`); worker health and market-data freshness from
   the engine database (read-only: every critical worker HEALTHY; `market_data` and `price_refresh` succeeded within 10 minutes; both FAIL when no engine is running, since a killed engine leaves its last values behind); recent bot
   decision; database integrity; Binance endpoint reachability (reachability only, not market-data freshness); disk space. Each run writes a
   new report `paper-state\logs\preflight-<UTC with milliseconds>-<random>.json` and never replaces an earlier one. It changes no setting:
   the selftest proves from the parsed code that `Run-Preflight` and every function it calls run no command that writes, except the report
   writer. Passing it does not guarantee uninterrupted operation.
4. `.\dewako_paper.ps1 -Action testbot -Step baseline`: runs the preflight first and writes nothing if any check FAILs; writes `paper-state\qualification-baseline-<UTC>.json` (git commit, UTC time, bots,
   limits, health, runs.log tail, ledger and counts). Never overwrites. The 30-day count starts from this file's time.
5. `.\dewako_paper.ps1 -Action testbot` (report) at any time: both bots, round trips, open positions with stops, P&L before fees, fees, net,
   account daily P&L and drawdown against their limits, each bot's loss streak, and the accounting check.
6. Once, while a test position is open: restart the engine, then check the report shows the same position and stop, and that it closes.
7. After 3-4 days (40-50 round trips): `.\dewako_paper.ps1 -Action testbot -Step stop`. **Do not let it run 30 days**: each round trip costs
   about 2-3 USDT in fees and slippage on its ~1,000 USDT position (the 10% position cap), about 25-35 USDT a day from the shared wallet; in
   roughly 30-40 days that reaches the account-wide 10% drawdown limit, which would block Dewako ETH 1.0 too.

## Pass criteria for the test bot (decided before it runs)
1. At least 20 completed round trips.
2. The accounting check is OK when nothing is open: paper cash = 10,000 + sum(net result of closed positions), to the cent, and the
   report shows no `NOT_REPORTED` or reconstructed fee for any trade made after the upgrade.
3. At least one engine restart while a test position is open, with the position and its stop recovered and the position later closed.
4. Dewako ETH 1.0 unaffected: `-Action verify` shows only MATCH (or the known MISSED) for its candles; its loss streak is untouched by the
   test bot's losses.

**Owner clarification, 22 Dec 2026 (supersedes the order of steps 4 and 7 where they differ).** Criteria 1 to 3 were met before any
qualification baseline existed (55 round trips; restart with open position #49 recovered, and #49 later closed; its recorded exit reason is `UNSPECIFIED`) and are
accepted as historical functional evidence only. They count **zero days** toward the 30-day qualification and do not replace continuous
monitoring during it. No test-bot trading is required after the baseline only to repeat them; the test bot stays stopped unless the owner
decides otherwise. Criterion 4 is checked inside the qualification window. The test bot's fees stay in the shared PAPER account (cash
9,905.32, peak 10,019.21 at the time of audit) and the baseline is taken in place without a reset. #49's exit fill (SELL 0.58489 at
1536.67128) was verified from the laptop database on 22 Dec 2026.

## Fees in the engine's books (found 1 Dec 2026; PR #47 with migration 13; provenance and legacy handling: migration 14)
Before migration 13, `positions.realized_pnl` was before fees and `trades.fee` was always 0, while the paper wallet was charged 0.1% per
side, so a trade that won before fees but lost after them reset the loss streak. Now:
- `Order.fee` is the order's cumulative fee reported by the venue (`None` = not reported; the paper exchange reports it). Each update books
  only what is not booked yet: a new fill gets it on its trade row, an update without new quantity (a late or corrected fee) adds it to
  the order's last trade (`FEE_ADJUSTED` in the audit log), a repeated response books nothing, and a total below what is booked is never
  un-booked (`FEE_REPORT_DECREASED`).
- A reported total that is negative, NaN, infinite or not a number (a bool included) is not a fee: the fill is booked, its fee is booked
  as 0 with `INVALID_REPORT`, and the audit log records `FEE_REPORT_INVALID` with the value received. It does not change what is booked
  for the order, so the next valid total books exactly what is missing, once. An explicit 0 (or -0.0) is a real 0 (`REPORTED`). The
  position store refuses a fee that is not a finite number of at least 0 (a bool included), so a programming error cannot write one.
  A boolean fee never gets that far from a venue: the order model (`Order.fee`) rejects `true`/`false` with a validation error before
  numeric conversion, so the response is not booked at all and the order goes to reconciliation; once the venue's answer parses the
  fill is booked from the venue exactly once; the sanitised unparsable answer is kept as evidence (see PHASE5_STATUS, items 8 to 11).
  The ledger says how many such trades were later covered by a valid total of the same order and how many stay unknown.
- `trades.fee_source` (migration 14) says what a fee is: `REPORTED` (a 0 is a real 0), `NOT_REPORTED` (booked as 0, real fee unknown),
  `INVALID_REPORT` (see above), `LEGACY` (fee 0 written before migration 13 although the paper wallet was charged), `ZERO_UNVERIFIED`
  (fee 0 written after migration 13 and before 14, when a reported zero and a missing report were stored alike, on any position, including
  one opened before migration 13). "Before migration 13" means a trade `created_at` earlier than the `applied_at` of version 13 in
  `schema_version`, compared as instants: TIMESTAMPTZ on PostgreSQL; on SQLite `julianday()` (to the millisecond, any ISO form), with the
  exact text deciding within one millisecond. A time SQLite cannot read leaves the trade `LEGACY` (a fee is reconstructed: conservative).
- A position keeps its pending entry fees (`entry_fees`) and charges them, with each exit fee, to realised P&L as it is reduced;
  `fees_charged` says how much of its fees are inside `realized_pnl`, and `fee_basis` says how its books started: `NET` (opened after
  migration 13), `LEGACY` (before), `ADOPTED` (a LEGACY paper position whose pre-migration entry fee was reconstructed at the paper
  exchange's own rate at its first fill after migration 14, recorded as a `FEE_BASIS_ADOPTED` position event). No recorded fee or
  realised P&L is rewritten by a migration.
- The ledger report computes each closed position's net result as `realized_pnl - (its trades' fees - fees_charged)` and reconstructs a fee
  only for `LEGACY` trades.

## Not verified
Fee accounting is tested on fills made by the real Execution Engine and paper exchange, and on scripted venue reports (cumulative, late,
lower, missing), in test databases; migration 14 on a database built at migration 13 (`tests/test_fee_accounting.py`). None of it has run
on the laptop. The PowerShell `testbot` action is tested only by the CI selftest (its pure helpers) on Windows; its API calls run for the
first time on the laptop.
