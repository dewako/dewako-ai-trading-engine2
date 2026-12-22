# Qualification readiness audit (read-only), 22 Dec 2026

Scope: evidence and analysis only. Nothing here starts the 30-day qualification, resets a balance, changes risk state or limits, changes any
code, test, threshold or workflow, or enables live trading (LOCKED). Baseline approval stays deferred pending the owner's review.
Reviewed commit: `main` at `f39197a78f30f6151c791789b92a5a89780e6b99` (code and docs read in the cloud clone). Laptop figures were
pasted by the owner from a read-only query run on `DESKTOP-SUCHEI6` on 22 Dec 2026 (14:48 Asia/Dubai); the cloud session could not reach that
machine and did not read its database. This is a self-review by the assistant, not independent assurance.

## Owner decisions recorded 22 Dec 2026 (message 15:24 Asia/Dubai)
These record decisions; they approve no baseline start and change no code, state or limit.
1. **Pre-baseline test-bot evidence:** accepted as historical *functional* evidence only (the 55 round trips and the restart recovery show the
   plumbing was exercised). It contributes **zero days** to the 30-day qualification, cannot substitute for continuous monitoring during
   it, and its financial impact stays in the existing PAPER account. No further test-bot trading is needed only to repeat what is already
   demonstrated. The test bot's pass criteria 1-3 (`PAPER_TEST_BOT.md`) are therefore treated as met by that history; criterion 4 (Dewako ETH
   1.0 unaffected, `-Action verify`) is a property of the qualification window and is still checked inside it. The wording in `PHASE5_STATUS.md`
   and `PAPER_TEST_BOT.md` is **not** edited by this PR; this section is the clarification of record until the owner asks for the text change.
2. **Baseline initialisation:** in place. All historical balances, peak equity and risk state are preserved; nothing is reset or edited.
   Preserved values at the time of audit: equity 9,905.316365, peak 10,019.207074, drawdown 1.1367%, headroom 888.03 USDT. The inherited
   account state is accepted under the documented criteria.
3. **Replay cost assumptions (section 5):** approved: fee floor 0.10% per side; separate spread reporting; separate slippage reporting;
   0.24% minimum round-trip floor. The 0.24% is a **minimum, not a realistic upper bound**, and six observed fills cannot calibrate slippage.
4. **Stress:** the existing 2x cost-stress gate is retained. The fixed-fee stress (spread and slippage scaled, fee held at 0.10%) is approved
   for *future* implementation; it is not implemented here. Any change to replay fee accounting needs a separate approval.
5. **#49's actual exit fill stays UNVERIFIED** until the laptop evidence (section 1) is collected and reviewed.

Authorization state: PR #54 merge pending (revised here); baseline start not approved; live trading locked.

## 1. Position #49 and the exit-protection incident

| Item | Evidence | Status |
|---|---|---|
| #49 row | `CLOSED`, quantity 0.0, realized P&L -7.354552, `fees_charged` 1.803119, opened 2026-12-20T21:00:07Z, closed 22:00:06Z | PASS (observed) |
| Close time vs engine log | log `02:00:06,355 ... bot plumbing-test bar 2026-12-20T21:00:00+00:00: EXECUTED` (Dubai time) = 22:00:06 UTC, 20 ms from the DB close | PASS (observed) |
| Counts | 110 orders, 110 trades, 55 positions, all 55 `CLOSED` (55 x 2 = 110): no duplicate or orphan | PASS (observed) |
| Incident | one row ever: id 1 `EXIT_PROTECTION_UNVERIFIED`, created 21:06:42Z, `RESOLVED` 21:06:53Z by `exit_monitor`, "2 consecutive cycles with every position verified" | PASS (observed) |
| #49's own exit fill and orders | **not displayed**: the pasted output held only the last six orders and trades | UNVERIFIED (direct); see below |

Inferred exit price (not observed). For the two closed positions whose exit fills were displayed, `(exit - entry) x quantity - fees_charged`
reproduces `realized_pnl` exactly (#55: -0.609745; #53: +0.078108). Applied to #49 (quantity 0.58489, entry 1546.162695) it gives an exit near
**1536.67**, above the stop 1514.88, which fits the scheduled time exit seen in the log and not a stop-out. This is arithmetic on stored
numbers, not an observation of the fill.

To observe #49's fill (read-only; `mode=ro` plus `query_only`), run on the laptop and paste the output:
```sql
select id, order_id, side, quantity, price, fee, fee_source, created_at from trades where position_id=49;
select * from orders where id in (select order_id from trades where position_id=49);
select * from execution_intents where id in (select intent_id from orders where id in (select order_id from trades where position_id=49));
select * from position_exits where position_id=49;      -- column name unverified; paste the error if it differs
select * from bot_risk_state;
```
Expected if consistent: two trades for #49 (a BUY of 0.58489 at 1546.162695 and a SELL of 0.58489), order ids 97 and 98, both `FILLED`.

## 2. Every use of `consecutive_losses`

There are two different counters. Only one decides anything.

| Where | What it does |
|---|---|
| `bot_risk_state.consecutive_losses` (per bot) | written by `record_trade_result` (`risk/state.py` 61-66): +1 on a loss (also sets `last_loss_at`), reset to 0 on a win, unchanged on exactly 0 |
| `RiskStateStore.context` (`risk/state.py` ~103, ~120) | reads **this bot's** row into `RiskContext.consecutive_losses` and `last_loss_at`; a bot with no row gets 0 and no last loss |
| `RiskEngine.evaluate` (`risk/engine.py` 189-196) | refuses a new entry with "maximum consecutive losses reached" when the bot's streak >= the limit (default 4; a PAPER `paper_bot_overrides` entry replaces it for that bot only), and with "cooldown after loss" inside the cooldown after `last_loss_at` |
| `risk_state.consecutive_losses` (scope row, PAPER) | still written (`risk/state.py` 68-70) but **read by nothing that decides**: `context` does not select it. Only `application.py` `_validate_risk_state` (must be >= 0), `scripts/paper_ledger.py` (reporting) and the replay's daily reset touch it. `docs/PAPER_TEST_BOT.md` already says so |
| Replay (`backtesting/replay.py` 264-268) | with `streak_reset="daily"` zeroes both tables at each UTC midnight; default `"never"` |
| Exits | the exit path does not consult the streak: an exit is never blocked by it |

Effect on the baseline. The scope value 2 seen on the laptop has **no effect** on any decision. The streak that would matter for Dewako ETH 1.0
is its own `bot_risk_state` row, which does not exist until that bot closes a trade. The test bot's streak and cooldown cannot block it.
**Correction to my 22 Dec report:** I listed `consecutive_losses` = 2 as inherited state that carries into the baseline. That was wrong for
decisions; it is only a displayed value. The account-wide limits (equity, daily loss, drawdown, open positions, exposure, correlated risk)
are shared, so the test bot's *fees* do carry over, as `PAPER_TEST_BOT.md` states.

Not seen: the laptop's `bot_risk_state` rows (the query above prints them). The test bot's override (streak 50, cooldown 0) stays in the
stored limits while the bot is disabled; it applies only to bot id `plumbing-test`.

## 3. Is inherited test-bot PAPER state permitted by the criteria?

Written criteria (`PHASE5_STATUS.md` "What paper qualification requires", `PAPER_TEST_BOT.md`):
* The 30 days start from the `qualification-baseline-<UTC>.json` time, after a passing preflight, with setup, status and the test bot verified.
* Pass needs: no unexplained stop and no gap over 255 minutes without a decision; every Dewako ETH 1.0 candle evaluated and matching the
  backtest; the test bot's criteria (>= 20 round trips, cash reconciled to the cent, one restart with an open test position recovered,
  Dewako ETH 1.0 unaffected).

Findings:
1. **Nothing requires a pristine account.** No criterion states a required starting equity, peak or drawdown. The documented flow itself
   starts the test bot before the baseline and says its fees count against the shared wallet's account-wide limits.
2. **The cash check is anchored to the history, not to a fresh balance:** `expected = initial_cash (10,000) + sum(net of all closed positions)`
   (`paper_ledger.py` ~108). A reset would break that reconciliation for every position closed before it. Today it holds:
   10,000 - 94.68 = 9,905.32.
3. **Ambiguity, now decided by the owner (see "Owner decisions"):** the test bot's criteria are listed inside the 30-day pass, while the 55 round
   trips and the restart test happened *before* any baseline file exists, and "the 30-day count starts from that file's time". The owner
   accepted the pre-baseline evidence as functional evidence only, with zero days counted toward the 30.
4. The documented 3-4 day test-bot run *after* the baseline is therefore not required.

State at the time of audit (from the laptop): equity 9,905.316365, peak 10,019.207074 (set by the test bot), drawdown 1.1367%, refusal level
(10% of peak) 9,017.286366, **headroom 888.03 USDT** (8.863 points), daily P&L 0 on 2026-12-22, test bot disabled.
Verdict: permitted by the written criteria. The inherited drawdown is 1.1367 percentage points of equity against the 10-point limit, i.e.
**about 11.37% of the permitted drawdown budget** (1.1367 / 10.0) is already consumed; 88.63% remains. It also fixes the opening peak. Both
need recording. (An earlier draft of this audit said "1.14% of the drawdown limit", which mixed the drawdown with the share of the budget;
corrected on the owner's review.)

## 4. Recommended baseline initialisation (not implemented)

Recommendation: **baseline in place, with the opening state recorded explicitly. No reset, no state edit.**

1. Preconditions, all read-only and re-run on the day of approval: `-Action preflight` all PASS; `-Action verify` (only MATCH, NEAR or explained
   MISSED); test bot confirmed disabled and flat; `-Action status` READY, not `READY_LIVE_BLOCKED`.
2. Run `-Action testbot -Step baseline` as written. It already records the commit, UTC time, bots, limits, health, preflight, ledger and counts,
   equity, `drawdown_pct` (3 decimals), and each bot's streak.
3. Record the opening state next to it (owner pastes, or a docs-only evidence note): exact `risk_state` row (the file keeps `drawdown_pct` but
   not the raw peak), `bot_risk_state` rows, cash, and the cumulative net of closed positions (-94.68), so that later reconciliation reads
   "cash = opening cash + net since baseline".
4. State in the baseline record, before it starts, the owner's decision on pre-baseline test-bot evidence (functional evidence only, zero
   qualification days) and the preserved opening state (about 11.37% of the drawdown budget consumed). The baseline is **not approved** yet.
5. Any change that would make a future baseline cleaner (for example writing the raw peak into the baseline file) is a code change and needs
   the owner's separate approval.

Rejected: resetting balances or `risk_state` (breaks the cash anchor, erases the test-bot evidence, and is forbidden by the standing rules
without explicit owner approval); editing the peak (no).

## 5. Replay cost assumptions (documentation only; nothing changed)

What the code does today:
| Cost | Treatment (file) |
|---|---|
| Fee | `SimConfig.fee_rate` = 0.1% of notional per fill, per side (`sim_adapter.py`). The promotion gate refuses a run with less (`thresholds.min_fee_rate` 0.001, `gate.py` 50-52) |
| Spread | separate: half-spread = max(0.01%, 5% x bar range), range scaled by sqrt(300 s / bar length); bid = mid x (1 - half), ask = mid x (1 + half) |
| Slippage | separate: 0.01% + 5% x bar range + 0.5 x (order quantity / bar volume); fills BUY at ask x (1 + slip), SELL at bid x (1 - slip); participation capped at 10% of bar volume |
| Stress | the gate needs net P&L > 0 at **2x** all costs; 1x, 2x and 3x are run. `scale_costs` multiplies fee, spread, slippage and impact together, and raises the quote guard's spread ceiling with it |

The open owner item ("replay fees") is **not** that the replay omits fees: the replay's metrics already include 0.1% per side. It is that the
simulated exchange does not report `Order.fee`, so replayed *positions and the replay's loss streak* are booked before fees while paper trading
books after fees (`PHASE5_STATUS.md` limitation 1).

Conservative non-zero assumptions. **Approved by the owner on 22 Dec 2026 as written below, with the 2x gate retained and the fixed-fee
stress approved for future implementation only; nothing is implemented by this PR:**
| Component | Proposed assumption | Reason |
|---|---|---|
| Fee | 0.10% per side as a floor, never lower: no maker rebate, no fee discount. Report it as its own line | owner rule (2026-11-07); matches the paper wallet's observed 0.1% per fill |
| Spread | keep the current formula as the 1x case; report half-spread cost separately from slippage per round trip | already separate in code; only the reporting is missing |
| Slippage | keep the current formula as the 1x case; never below the 0.01% floor per side; reported separately | same |
| Stress | keep 2x as the gate and 3x as information; add, as a follow-up needing approval, a stress that scales spread and slippage with the fee held at its exact 0.1%, so the report shows which component removes the edge | the current joint scaling also inflates the fee, which is contractual and exact |
| Round-trip floor | 0.20% fee + 2 x 0.01% half-spread floor + 2 x 0.01% slippage floor = **0.24%** before any range-based term | arithmetic from the defaults |

Indicative paper observation (six fills, not a calibration): the test bot's last six orders filled 0.00%, 0.05%, 0.05%, 0.07%, 0.22% and
0.30% away from the stored order price. The meaning of that stored price (signal-time quote or not) is unverified, and six fills prove
nothing about the distribution; it only shows the 0.01% floors are not conservative for every fill.

Booking the replay's fees on positions would change replay outcomes (loss-streak latches) and stored Stage 3 runs, so it stays an owner decision.

## 6. Still open
* #49's own exit fill and orders (query in section 1): UNVERIFIED until the laptop output is collected and reviewed; required before baseline approval.
* Changing replay fee accounting (booking fees on replayed positions and the replay's loss streak): separate owner approval.
* Implementing the fixed-fee stress and the separate spread/slippage reporting: future work, needs its own change and tests.
* Baseline approval (not given); a fresh preflight and `verify` on the day.
* The two unexplained blue screens (17 Dec) remain a documented operational risk.
