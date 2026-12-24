# Phase 5 status (paper trading qualification)

Written 9 Dec 2026 against `main` = `9d54295` (PRs #42-#45 and #47 merged) plus the accounting review branch `phase5-accounting-review`.
Live trading: LOCKED. Testnet: not enabled. Phase 6: not started. Nothing here is evidence that any strategy is profitable.

## Roadmap position (the 10-phase roadmap is unchanged)
- **Phase 4 (Backtesting):** `PHASE5_2_STAGE3_IMPLEMENTATION_PLAN.md` section 0 merged the Phase 4 re-qualification into Phase 5.2 Stage 3,
  so Stage 3A and 3B (`PHASE5_2_STAGE3A_FINAL_AUDIT.md`, `PHASE5_2_STAGE3B_FINAL_AUDIT.md`, both "PASSED, research foundation only") are its
  evidence. The paragraph after section 0 in that plan still describes Phase 4 as a separate milestone "after Stage 3, before Phase 6": that is
  the earlier draft. **Owner decision, 21 Dec 2026: the Phase 4 re-qualification is accepted as PHASE 4 RE-QUALIFIED (research foundation
  only), with the documented limitations and no claim of independent assurance.** The F1-F7 evidence mapping and the exact CI commit references
  are in `PHASE4_REQUALIFICATION_DECISION.md`.
- **Phase 5 (Paper trading):** Stage 3 research foundation passed. Operational paper qualification (below) was **approved on 23 Dec 2026**;
  it is **in progress** from 23 Dec 2026 to 22 Jan 2027 (`PAPER_QUALIFICATION_BASELINE_2026-12-23.md`).

## What paper qualification requires (owner-approved, 1 Dec 2026)
The 30 days start only after a successful read-only `-Action preflight` (owner-approved 9 Dec 2026; the baseline step runs it again and refuses on any FAIL) and when `-Action testbot -Step baseline` has written `paper-state\qualification-baseline-<UTC>.json` after `-Action setup`,
`-Action status` and `-Action testbot -Step start` were verified; a restart inside the 30 days is an event recorded in the period, not a
reason to reset the clock. Pass needs: no unexplained stop and no gap over 255 minutes without a bot decision; every Dewako ETH 1.0 candle
evaluated and matching the backtest (`-Action verify`: only MATCH, NEAR or explained MISSED/NOT_EVALUATED); the test bot's criteria in
`PAPER_TEST_BOT.md` (at least 20 round trips, cash reconciled to the cent, one restart with an open test position recovered, Dewako ETH 1.0
unaffected).

**Owner clarification, 22 Dec 2026 (see `QUALIFICATION_READINESS_AUDIT_2026-12-22.md`):** the test bot's first three criteria (at least 20 round
trips, cash reconciled to the cent, one restart with an open test position recovered) were met before any baseline file existed (55 round
trips, restart recovery of position #49) and are accepted as **historical functional evidence only**. They contribute **zero days** to the
30-day count, cannot substitute for continuous monitoring during it, and no further test-bot trading is needed only to repeat them. The
fourth criterion (Dewako ETH 1.0 unaffected, checked with `-Action verify`) is a property of the qualification window and is still checked
inside it. The baseline is taken in place: historical balances, peak equity and risk state are preserved, not reset. This clarifies the
wording only and did not itself approve the baseline; the owner approved it on 23 Dec 2026.

## Evidence held (and what it is not)
The table below is as written on 9 Dec 2026 and is not updated row by row. Since then the owner has run `-Action setup`, the test bot and
the ledger report on the laptop; that later evidence is in `PAPER_QUALIFICATION_BASELINE_2026-12-23.md`.

| Item | Evidence | Not shown |
|---|---|---|
| Old-code paper run 13 Nov - 9 Dec on the owner's laptop | owner-pasted logs: candles on time, outages recovered by themselves; 25 Nov external kill (9 min); 27-28 Nov freeze (18 h, 3 candles never evaluated, no alarm) | it ran code before #42-#47, so it does not count toward qualification |
| Decision matching, 13 Nov - 1 Dec | owner-pasted `verify_decisions.py` output: 106 MATCH, 3 MISSED (the freeze), 1 NEAR, 0 MISMATCH | only "no setup" decisions; no live entry signal has occurred yet |
| Worker freeze fix (#42) | regression tests reproduce the 27 Nov freeze and pass with the fix; CI | never run on the laptop |
| Windows decision-age watchdog (#42) | its decision rules in the Windows CI selftest (PowerShell 5.1 and 7) | it has never restarted a real engine |
| Per-bot streak, Plumbing Test, `testbot`, ledger, fee accounting (#44, #45, #47, this review) | unit and integration tests on the real Execution Engine and paper exchange; mutation checks; CI | none of it has run on the laptop; `testbot`'s API calls have never run against a real engine |
| Laptop upgrade to `9d54295` | none received | whether `-Action setup` has run |

## Operational review (Work 5)
- **Worker recovery:** a failed health write is logged and the worker retries; a task that ends outside `stop()` is logged CRITICAL. Still
  open: the trigger of the 27 Nov database error is unknown (the old code did not log its message; the new code does).
- **Windows watchdog:** restarts an engine with no bot decision for over 255 min (one 4h candle + 15 min), or with no engine process. A freeze is
  therefore detected after 255-260 min, not at once. It reads the engine log: a bot that stops logging decisions for any reason is restarted.
- **Linux watchdog:** none on `main`, by owner decision (deferred, see below). The Linux script is in unmerged PR #40.
- **Decision matching:** compares entries only (exits, stops and position management are not compared). It does not recognise a held position
  (found 24 Dec 2026): after an entry its rows can show a false MISMATCH or a false MATCH until the verifier is fixed. It needs Binance public data from the
  machine that runs it; it covers the Dewako ETH 1.0 bot only; NEAR marks a close within 0.05% of a threshold.
- **Plumbing Test 0.1:** experimental (no LIVE bot, no selector, no live switch); PAPER, ETH/USDT 1h only; its own loss streak and cooldown;
  its fees count against the shared wallet's account-wide limits, so it runs 3-4 days, not 30 (at about 25-35 USDT a day it would reach the
  10% drawdown limit, which blocks Dewako ETH 1.0, in roughly 30-40 days).

## Owner decision: Linux deployment (9 Dec 2026): DEFERRED, conditional future approval
Windows (the local laptop) is the approved development and paper-qualification environment. Linux deployment is not authorised, PR #40
stays unmerged and Linux watchdog work is deferred. Linux may be reconsidered only after all of: (1) Phase 5 paper qualification completed;
(2) profitability demonstrated after all trading costs; (3) out-of-sample performance independently evaluated; (4) operational reliability
and recovery evidence documented; (5) no unresolved critical accounting or risk-control defects. This decision is not Phase 5 acceptance and
does not authorise live trading, which stays LOCKED.

## Remaining limitations
1. **Replay fees (owner decision):** the simulated exchange used by the historical replay does not report `Order.fee`, so replayed positions
   and the replay's loss streak are booked before fees, while paper trading now books after fees. The replay's own metrics include fees.
   Making the simulated exchange report fees would change replay outcomes (loss-streak latches) and stored Stage 3 runs, so it is not done
   without the owner's approval.
2. A fee reported after its fill is booked once and lowers realised P&L and daily realised P&L, but the loss streak, already decided for that
   trade, is not re-decided.
3. A venue that reports no fee books 0 (`NOT_REPORTED`), and one that reports a negative, NaN or infinite total books 0
   (`INVALID_REPORT`, audited as `FEE_REPORT_INVALID`); in both the real fee is unknown. No live adapter exists, and one must report valid
   fees before it is used.
4. A LEGACY position on a non-paper venue cannot be adopted (no known rate): its fees recorded after migration 14 are charged, its
   pre-migration entry fee is not.
5. `ZERO_UNVERIFIED` rows (fee 0 written between migrations 13 and 14) cannot be told apart; they are kept as recorded, never reconstructed.
   Migration 14 separates them from `LEGACY` rows by time: a trade `created_at` at or after the `applied_at` of migration 13, compared as
   instants on both databases (tested to the microsecond, across UTC offsets, `Z` and space forms). Both times come from the engine's own
   clock on the same machine; if that clock was moved back across the upgrade, a row could fall on the wrong side. On the paper venue
   (fee rate 0.1%) a fee 0 written after migration 13 does not occur, so this matters only for a zero-fee venue.
6. The ledger report reads the latest `paper_accounts` row as the one shared paper wallet.
7. A fee report that arrives after an order is FILLED is never read: the engine does not reconcile a FILLED order again. Fees must come
   with the fills (the paper venue's do). This predates the accounting review.
8. **Boolean fees (owner decision, 14 Dec 2026: reject in the order model).** `Order.fee` refuses `true` and `false` before pydantic's
   numeric conversion (which would have made them 1.0 and 0.0): a clear validation error naming the field. A venue response carrying one
   therefore fails to parse: nothing is booked (no trade, fee or position), the error text is kept in the `ORDER_UNKNOWN` audit entry,
   reconciliation fails and trading is blocked until a human reconciles the order. If the venue had in fact filled it, that fill is
   not in the books until then: the cost of refusing to guess. Numbers, numeric strings, 0 and null are accepted as before; negative,
   NaN and infinite totals still reach the engine, which books the fill with fee 0 (`INVALID_REPORT`) and audits them.
   **Recovery, verified end to end** (`backend/tests/test_bool_fee_recovery.py`, a venue that really filled the order, full and partial,
   SQLite and PostgreSQL): the engine keeps the client order id it chose before sending, never marks the order absent, books nothing
   and blocks trading while the venue's answers cannot be parsed; after a CRITICAL `ORDER_UNRESOLVED` incident (3 attempts) it keeps
   asking by client id at every recovery. Once an answer parses, the fill is booked from the venue exactly once (restart, duplicate and
   concurrent reconciliation, a crash mid-booking, never resent), position and cash match the venue exactly, and trading resumes only
   after a clean reconciliation run, an ADMIN closing the incident in writing, and an ADMIN re-enabling live if a failed run blocked it.
9. **A venue that never stops sending a boolean fee (owner decision, 14 Dec 2026: keep the adapter-fix approach; no manual ADMIN
   booking of fills or fees).** The order stays `RECONCILING` and trading stays blocked: no path books that fill (reconciliation records
   the venue's quantities as findings but never books; retry is blocked). The remedy is fixing the adapter, after which recovery is
   automatic and exact (item 8).
10. **Balance baseline (fixed 14 Dec 2026).** While DEWAKO's books are known to lag the exchange (an order in SUBMITTING / UNKNOWN /
    RECONCILING, venue fills not booked yet, or a venue `filled` above ours) a reconciliation run does not compare balances and does not
    store its snapshot as the baseline; it records `balance_check_deferred` (the reasons and the venue's balances; not human-only, it
    clears by itself) and still checks the venue's own figures add up. The next settled run compares against the last settled
    baseline, so the late booking is not reported as unexplained and a change the books do not explain (e.g. a withdrawal during the
    period) is still reported. Remaining: (a) a fill that lands on the venue between the open-orders read and the balance read of the
    same run is not seen as a lag and can still raise a false `balance_unexplained` (a narrow race, pre-existing); (b) for an adapter
    without fill history, only unresolved orders and open orders' `filled` show a lag.
11. **Unparsable answers (fixed 14 Dec 2026, evidence by allowlist).** The engine stores evidence with the order event
    (`OUTCOME_UNKNOWN`, `RECONCILE_INCONCLUSIVE`, `CANCEL_OUTCOME_UNKNOWN`, `SYNC_UNTRUSTED_RESPONSE`) and in an
    `EXCHANGE_RESPONSE_INVALID` audit entry, labelled `INVALID_RESPONSE (<call>)`; reconciliation records `exchange_response_invalid`
    instead of `exchange_unreachable`. Nothing the exchange sent, and nothing a validator wrote, is stored as it is:
    - validation failures (`contract.validation_details`): location parts only if numeric, a DEWAKO model field name or a pydantic
      tag (else `<key>`); error type only if a pydantic built-in type or DEWAKO's own (else `custom_error`); a message from DEWAKO's
      own table for that type (never pydantic's or a validator's text, which can carry the input, transformed or not); the input's
      type. The boolean fee is DEWAKO's own error type `fee_is_boolean`, so it keeps its specific message;
    - order answers (`contract.order_evidence`): `client_order_id` only in DEWAKO's own `DW` + 30-hex form; `side` / `type` /
      `status` only known values; `quantity` / `filled` / `price` / `fee` only finite numbers within |x| <= 10^12, at most 24
      significant digits, |exponent| <= 30, numeric text at most 32 ASCII characters (booleans, NaN, infinity and anything larger are
      withheld; null stays null); `timestamp` only epoch seconds / milliseconds within [2009, 2100) UTC (integers compared as
      integers, so any size is safe) or ISO-8601 text / a datetime, converted to UTC first and kept as UTC ISO-8601 within the same
      range (a NAIVE value - no tzinfo, or a utcoffset() of None - is defined as UTC; a conversion that fails is withheld); `exchange_order_id`
      only if the adapter documents a format (`EXCHANGE_ORDER_ID_FORMATS`: paper `P<n>`, sim `S<n>`; none for Binance, which has no
      order support, or test doubles), the value matches it AND it equals the id already recorded for the order - otherwise withheld
      with `id_check` (`no_documented_format`, `format_mismatch`, `format_ok_unconfirmed`, `differs_from_order`); `symbol` always
      withheld; anything else `{"withheld": <type>}`; other fields only counted. Location integers are kept only as list positions
      0..9999. Evidence, details and operation names an adapter builds by hand are re-checked the same way. Only exact built-in types
      are read (a `str` subclass or an object of a type with a hostile metaclass is withheld, never hashed or compared); dicts are read
      with `dict.items()` and only exact-`str` keys are used, so keys whose `__hash__` / `__eq__` raise or lie are only counted; malformed
      or unhashable values never raise, and each public sanitizer also has a never-raise guard as a last line of defence.
    - `parse_order(fields, operation=, exchange=, known_exchange_order_id=)`: `exchange` is required; no production adapter calls it
      yet (paper and sim build `Order` directly; Binance has no order support). Any failure inside validation, not only a
      ValidationError, becomes `InvalidExchangeResponse` (`unparsable_input`), raised with no chained exception.
    Tested on SQLite and PostgreSQL with fake keys, secrets, signatures, tokens and passwords under `fee`, `price`, `quantity`,
    `exchange_order_id` and extra fields, as strings, bytes, numbers, 60-deep nesting, 500 values and 300 keys, as dict keys, error
    type names and discriminator tags, and in validators that base64-, hex-, ROT13-, URL-, JSON-encode, reverse, upper-case, space out
    or slice the input: no fragment of any form reaches any table or the logs. Kept on purpose: numbers within the bounds above under
    numeric fields (a numeric credential of that size placed there would be stored).

## Phase 5 acceptance
**NOT ACCEPTED.** The baseline was approved on 23 Dec 2026; acceptance can only be assessed after the 30-day window (see
`PAPER_QUALIFICATION_BASELINE_2026-12-23.md`). Owner decisions: (1) the Phase 4 re-qualification
evidence was ACCEPTED on 21 Dec 2026 (research foundation only; see `PHASE4_REQUALIFICATION_DECISION.md`); (2) replay fee accounting
(limitation 1) is **separately deferred and is not a baseline blocker** (22 Dec 2026); changing it needs its own approval. Linux: decided 9 Dec 2026 (deferred).
