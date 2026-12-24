# Paper qualification baseline (approved 23 Dec 2026)

Status: **in progress** since 23 Dec 2026 15:46:08 Asia/Dubai. Not passed: acceptance is assessed after the window ends.
Live trading: LOCKED. This record changes no code, configuration, limit or state.

## Owner approval (23 Dec 2026, 15:44 Asia/Dubai, full message)
> I approve the qualification baseline under the existing Phase 5 rules, subject to the documented limitations.
> I accept the Chrome preflight warning, the two unexplained blue screens, the opening drawdown of approximately 1.14%, and the possibility of zero strategy trades.
> This approval is for operational paper qualification only. A zero-trade run must not be interpreted as validation of execution quality, profitability, or readiness for live trading.
> Preserve all existing accounting, risk state, strategy parameters and historical records.
> Before starting, rerun preflight, verify and reconciliation if the evidence is no longer current.
> Prepare the documentation-only baseline PR and report the exact opening state, qualification start and end timestamps, and acceptance criteria.
> Do not merge the PR or enable live trading without separate approval.

## Qualification window
| Item | Value |
|---|---|
| Start (UTC, `recorded_at_utc` in the baseline file) | 2026-12-23T11:46:08+00:00 (15:46:08 Dubai) |
| End (start + 30 days, UTC) | 2027-01-22T11:46:08+00:00 (15:46:08 Dubai) |
| Baseline file | `paper-state\qualification-baseline-20261223T114608Z.json` |
| Baseline file SHA-256 | `BD53879978DF8B59A3C5BF2F13F85EE511DFCEBAAA003D24F86FB2B339C1C54A` |
| Commit recorded in the file | `28720b8a9c2f6cde6c6191c30b4c250e17c3ae86` |
| 4h candles closing inside the window (UTC) | 180: from 2026-12-23 12:00 to 2027-01-22 08:00 (`verify` rows 12-23 08:00 to 01-22 04:00, by open time) |

## Evidence before the start (owner-pasted from `DESKTOP-SUCHEI6`, 23 Dec 2026, Asia/Dubai)
The cloud session cannot reach the laptop; these figures are as pasted by the owner.
- Preflight 15:42 (`preflight-20261223T114214524Z-6b4ab67b.json`): every check PASS except one WARNING, pending file operations left by
  Chrome's own update. Accepted by the owner. Both scheduled tasks enabled; startup `READY`; live trading disabled.
- Reconciliation 15:39: nothing open. The engine was restarted afterwards; the baseline step itself refuses on any open incident,
  raised flag or accounting mismatch.
- `verify` 15:43: 239 candles, 2026-11-13 12:00 to 2026-12-23 04:00 UTC: 235 MATCH, 1 NEAR, 3 MISSED, 0 MISMATCH. The three MISSED
  (27 Nov 16:00 and 20:00, 28 Nov 00:00 UTC) are the documented freeze, before this window.
- Ledger 15:43: accounting check OK (difference +0.0000); 110 orders, 110 trades, 55 positions, none open.

## Checks at the start
- Reconciliation immediately before: no open incident, no flag, no unresolved order, no accounting problem.
- `verify` immediately before: 235 MATCH, 1 NEAR, 3 MISSED (the November freeze), 0 MISMATCH.
- Preflight run by the baseline step (`preflight-20261223T114605733Z-9506dcbe.json`): all PASS except the accepted pending-file WARNING.

## Opening state (preserved in place, nothing reset)
| Item | Value |
|---|---|
| Cash and equity | 9,905.316365 USDT |
| Peak equity | 10,019.207074 USDT |
| Drawdown | 1.1367% of the 10% limit; 888.03 USDT before the 9,017.29 floor |
| Account row | day 2026-12-23, day start 9,905.316365, daily realised P&L 0, consecutive_losses 2 (display only) |
| `bot_risk_state` | `plumbing-test`: 2 losses, last 2026-12-21 10:00:05 UTC. No row for `dewako-eth-paper` |
| `dewako-eth-paper` | Dewako ETH 1.0, ETH/USDT 4h, enabled, 0 round trips, 0 fills, net 0.00 |
| `plumbing-test` | disabled, 55 round trips, 110 fills, before fees +6.20, fees 100.89, net -94.68 |

Risk limits at the start (stored version 1, changed by `dewako`, 2026-12-16T21:34:27Z): risk per trade 0.5%, max position 10%, max
exposure 70%, max open positions 5, max correlated risk 8%, max daily loss 3%, max drawdown 10%, max consecutive losses 4, cooldown
30 min, min confidence 0.5, stop loss required. PAPER override for the disabled `plumbing-test` only: 50 losses, 0 cooldown.
Fees: all 110 trades `REPORTED`.

## Acceptance criteria (existing Phase 5 rules, quoted; this record changes none)
From `PHASE5_STATUS.md` (owner-approved 1 Dec 2026):

> Pass needs: no unexplained stop and no gap over 255 minutes without a bot decision; every Dewako ETH 1.0 candle
> evaluated and matching the backtest (`-Action verify`: only MATCH, NEAR or explained MISSED/NOT_EVALUATED); the test bot's criteria in
> `PAPER_TEST_BOT.md` (at least 20 round trips, cash reconciled to the cent, one restart with an open test position recovered, Dewako ETH 1.0
> unaffected).

The same paragraph says a restart inside the 30 days is an event recorded in the period, not a reason to reset the clock. The owner
clarification of 22 Dec 2026 (same file) accepts the first three test-bot criteria as historical functional evidence only (zero
qualification days). The fourth, Dewako ETH 1.0 unaffected, is checked inside the window. `PAPER_TEST_BOT.md` words it as: `-Action verify`
shows only MATCH (or the known MISSED) for its candles; its loss streak is untouched by the test bot's losses.

## Accepted limitations
- Two unexplained blue screens (17 Dec 2026).
- Zero strategy trades is possible. A run with no trades shows operation and "no setup" decisions only. It does **not** validate entries,
  exits, fills, stops or fees of Dewako ETH 1.0, profitability, or readiness for live trading.
- Windows Update is paused until 2027-01-27 10:58 UTC, a few days after the expected end.
- Preflight passes a `READY_LIVE_BLOCKED` startup without a warning; the state appears only in the text of that PASS line.
- The high-impact news blackout is `NOT_ENFORCED` (no event calendar source); the time stop is disabled by configuration.

## Open verification limits (not criteria and not waivers; no rule is changed)
The owner's approval above predates this list, so it does not record acceptance of these points.
- **Correction, 24 Dec 2026: `verify` does not handle a held position.** An earlier version of this list said that `verify` reports such a
  candle as POSITION. The running bot does not write the log line that status depends on. While it holds with no exit signal it logs
  `NO_SIGNAL (no setup)`, which `verify` compares with the entry rule. A strategy exit logs the order outcome, which `verify` reads as an
  entry. A correct trade can therefore show MISMATCH, and a missed exit can show MATCH. Reproduced with synthetic candles. Owner output
  of 24 Dec 2026 15:43 Dubai showed no Dewako ETH 1.0 trade, so no result up to then is affected.
- **Exits are not compared.** `verify` does not apply the exit rule, stops or position management. Until this is fixed, its rows for candles
  while a position is held, and for the exit candle, are not evidence either way. This changes no pass or fail criterion.
- **A trailing outage can be missed.** `verify` checks from the first to the last logged candle. Candles missing after the last logged one
  are not reported as MISSED.
- **End-of-window coverage must be checked by hand.** The rule covers every candle, so the final `verify` rows must reach the candle that
  opens 2027-01-22 04:00 UTC (closes 08:00 UTC). Its summary line does not show this. `verify` also exits 0 when candles are MISSED.
- **No final accounting reconciliation.** The cash criterion was met before the window. The existing rules require no new reconciliation at
  the end, so a pass does not show that the accounts still reconcile then.
- **Zero trades.** A run with no trades shows operation and "no setup" decisions only.
- **MISSED wording differs.** `PHASE5_STATUS.md` allows explained MISSED/NOT_EVALUATED; `PAPER_TEST_BOT.md` says the known MISSED. Neither
  says who decides that something is explained.

## During the window
No `-Action setup`, `git pull`, limit change, parameter change or balance reset on the laptop. Restarts, outages and interventions are
recorded in this file.
