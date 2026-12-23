# Paper qualification baseline (approved 23 Dec 2026)

Status: **approved, start not yet recorded**. The start and end timestamps below are PENDING until the laptop writes the baseline file.
Live trading: LOCKED. This record changes no code, configuration, limit or state.

## Owner approval (23 Dec 2026, 15:44 Asia/Dubai, verbatim)
> I approve the qualification baseline under the existing Phase 5 rules, subject to the documented limitations.
> I accept the Chrome preflight warning, the two unexplained blue screens, the opening drawdown of approximately 1.14%, and the possibility of zero strategy trades.
> This approval is for operational paper qualification only. A zero-trade run must not be interpreted as validation of execution quality, profitability, or readiness for live trading.
> Preserve all existing accounting, risk state, strategy parameters and historical records.

## Qualification window
| Item | Value |
|---|---|
| Start (UTC, `recorded_at_utc` in the baseline file) | PENDING |
| End (start + 30 days, UTC) | PENDING |
| Baseline file | PENDING (`paper-state\qualification-baseline-<UTC>.json`) |
| Baseline file SHA-256 | PENDING |
| Commit recorded in the file | PENDING (expected `28720b8a9c2f6cde6c6191c30b4c250e17c3ae86`) |

## Evidence before the start (owner-pasted from `DESKTOP-SUCHEI6`, 23 Dec 2026, Asia/Dubai)
The cloud session cannot reach the laptop; these figures are as pasted by the owner.
- Preflight 15:42 (`preflight-20261223T114214524Z-6b4ab67b.json`): every check PASS except one WARNING, pending file operations left by
  Chrome's own update. Accepted by the owner. Both scheduled tasks enabled; startup `READY`; live trading disabled.
- Reconciliation 15:39: nothing open. The engine was restarted afterwards; the baseline step itself refuses on any open incident,
  raised flag or accounting mismatch.
- `verify` 15:43: 239 candles, 2026-11-13 12:00 to 2026-12-23 04:00 UTC: 235 MATCH, 1 NEAR, 3 MISSED, 0 MISMATCH. The three MISSED
  (27 Nov 16:00 and 20:00, 28 Nov 00:00 UTC) are the documented freeze, before this window.
- Ledger 15:43: accounting check OK (difference +0.0000); 110 orders, 110 trades, 55 positions, none open.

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

## Acceptance criteria (existing Phase 5 rules, unchanged)
1. No unexplained stop, and no gap over 255 minutes without a bot decision without an owner decision recorded here. A restart inside the
   window is recorded as an event; it does not reset the clock.
2. Every Dewako ETH 1.0 candle in the window is evaluated and matches the backtest: `-Action verify` shows only MATCH, NEAR, or MISSED /
   NOT_EVALUATED with an explanation recorded here. Any MISMATCH fails it. `verify` exits 0 when candles are MISSED, so read its rows.
3. The test-bot criteria in `PAPER_TEST_BOT.md`: criteria 1-3 are accepted as historical functional evidence (zero qualification days);
   Dewako ETH 1.0 unaffected is checked inside the window by criterion 2.

## Accepted limitations
- Two unexplained blue screens (17 Dec 2026).
- Zero strategy trades is possible. A run with no trades shows operation and "no setup" decisions only. It does **not** validate entries,
  exits, fills, stops or fees of Dewako ETH 1.0, profitability, or readiness for live trading.
- Windows Update is paused until 2027-01-27 10:58 UTC, a few days after the expected end.
- Preflight does not report a `READY_LIVE_BLOCKED` startup.

## During the window
No `-Action setup`, `git pull`, limit change, parameter change or balance reset on the laptop. Restarts, outages and interventions are
recorded in this file.
