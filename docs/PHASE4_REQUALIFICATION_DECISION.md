# Phase 4 re-qualification: owner decision and evidence mapping

Live trading: LOCKED. Testnet: not enabled. Nothing here is evidence that any strategy is profitable or ready for testnet or live trading.

## Decision
On **21 Dec 2026** (owner message, 15:42 Asia/Dubai) the owner accepted the Phase 4 re-qualification as
**PHASE 4 RE-QUALIFIED (research foundation only)**, with the documented limitations below and **no claim of independent assurance**.

This decision does not:
- approve the Phase 5 paper-qualification baseline, start the 30-day count, or change its pass criteria (`PHASE5_STATUS.md`, `PAPER_TEST_BOT.md`);
- change any risk limit, promotion threshold, strategy state, balance, or the live-trading lock;
- add or enable any exchange adapter.

## How this evidence was produced
The review was done on 21 Dec 2026 by the AI assistant that also wrote the Stage 3A and 3B audits. It is therefore a **self-review**. No
independent audit of Stage 3 is recorded in the repository (the plan, `PHASE5_2_STAGE3_IMPLEMENTATION_PLAN.md` section 8.3 item 4, says the same
of Stage 2: the recorded status is the assistant's own assessment). The owner accepts the re-qualification without claiming independent assurance.

Reviewed commit: `main` = `f9b050471260fefb9c4dffe379ba004f7437b50a`, tree `08eaaba4ba24c962fff4f767cc8adc45c892026d`
(the review checkout had the identical tree). Stage 3 entered `main` as PR #6, merge commit `9172eb2af4127baaa599af6edf1808b24f4f8ca5`
(base `d650bb87435ffbacd4371316ae427ae1f1d4510d`, head `da950cb10664eb1a3a2c4306dd0e70cadec51a4d`; 220 files, 66 commits).

### Hosted CI references (GitHub Actions, checked through the API on 21 Dec 2026)
| Commit | Run | Event | Result |
|---|---|---|---|
| `baa120faeef1a4bb94ed9a938f4220923a8e829c` (Stage 3A) | 42010671559 | ci | attempts 1, 2, 3: success |
| `6705b4d48231e19b366a7ab4b5513d0eb5e65e54` (Stage 3B audit SHA) | 42165684897 | ci | attempts 1, 2, 3: success |
| `da950cb10664eb1a3a2c4306dd0e70cadec51a4d` (PR #6 head, final Stage 3 code) | 43299863383 | push | attempts 1, 2, 3: success; jobs crash-repeat, sqlite (3.12), sqlite (3.13), windows-crash (3.13), windows-crash (3.14), e2e-real-app, static, postgres16, docker |
| same head | 43299961176 | pull_request | attempt 1: success |
| `9172eb2af4127baaa599af6edf1808b24f4f8ca5` (merge commit) | 43308413738 | push | attempt 1: success |
| `f9b050471260fefb9c4dffe379ba004f7437b50a` (`main` at review) | 50038848998 | push | attempt 1: success |

The Stage 3A and 3B audits cite `baa120f` and `6705b4d`. The final Stage 3 code is `da950cb` (53 commits after `6705b4d`, including changes to
`replay.py`, `sim_adapter.py`, `gate.py`, `thresholds.py` and `validation.py`), and it has its own three green attempts above;
`GITHUB_CI_IMPROVEMENT_PLAN.md` already records "three green runs of `da950cb`" for the merge.

### Tests run locally on 21 Dec 2026 (Python 3.13, checkout identical to `f9b0504`)
| Files | Result |
|---|---|
| `test_stage3a_datasets.py`, `test_stage3a_replay.py`, `test_stage3b_metrics.py`, `test_stage3b_validation.py`, `test_stage3b_gate.py`, `test_stage3b_regimes.py` | 122 passed, 43 subtests passed |
| `test_strategy_packages.py`, `test_live_activation.py`, `test_stage3b_cli.py` | 40 passed |
| `test_stage3a_sim_adapter.py`, `test_cost_scaling.py` | 36 passed |

Not run in that session: the full suite, PostgreSQL 16, e2e and docker. Hosted CI above covers them.

## Findings F1-F7 (plan section 1) mapped to code and tests
Paths are under `backend/`; test ids are `tests/<file>::<class>::<test>`.

| # | Finding | Closed by | Tests |
|---|---|---|---|
| F1 | Stop filled at the stop price even when the bar opens below it | `dewako/backtesting/sim_adapter.py` (a gap through a stop fills at the gapped quote) and `replay.py` | `test_stage3a_replay.py::IntrabarExits::test_a_gap_through_the_stop_fills_at_the_gapped_price_not_at_the_stop`; `::IntrabarExits::test_a_stop_crossed_inside_a_bar_fills_near_the_stop_not_at_the_bar_low`; `::IntrabarExits::test_when_one_bar_could_hit_both_the_stop_comes_first`; `test_stage3a_sim_adapter.py::Fills::test_a_gap_through_a_stop_is_filled_at_the_gapped_quote_not_at_the_stop_price` |
| F2 | Equity changed only when a trade closed | `replay.py` marks equity to market at the bid after every bar close and records it in the risk state; `metrics.py` | `test_stage3a_replay.py::MoneyAndTime::test_equity_is_marked_to_market_at_the_bid_while_a_position_is_open`; `::MoneyAndTime::test_the_marked_equity_is_what_the_risk_state_sees`; `test_stage3b_metrics.py::DrawdownAndReturn::test_max_drawdown_is_peak_to_trough_in_money_and_percent_of_the_peak` |
| F3 | Own sizing, no Risk Engine, no take-profit or time stop, no spread, no partial fills | `replay.py` runs the real `RiskEngine`, `ExecutionEngine`, `ExitMonitor`, `BotRunner`, `SafetyController` and `build_market_state` against `SimulatedExchange` | `test_stage3a_replay.py::RealPipeline::test_a_probe_buy_goes_through_risk_and_execution_and_fills_at_the_next_open_not_the_close_it_saw`; `::RealMarketState::test_the_strategy_sees_exactly_what_the_live_state_builder_computes_from_the_closed_candles`; `::IdleShortcutIsOnlyASpeedUp::test_identical_results_for_stops_targets_gaps_strategy_exits_and_split_entries`; `::IdleShortcutIsOnlyASpeedUp::test_identical_results_for_every_built_in_strategy`; `::IntrabarExits::test_a_time_stop_follows_the_virtual_clock_not_the_wall_clock` |
| F4 | Fixed slippage percentage, no spread, no size effect | `sim_adapter.py`: half-spread from the bar range with a floor; slippage = base + range factor + impact by size over volume; participation cap with partial fills; latency; fee on every fill | `test_stage3a_sim_adapter.py::Quote::test_bid_is_below_mid_ask_above_and_the_spread_widens_with_the_bar_range`; `::Quote::test_the_minimum_half_spread_applies_to_a_flat_bar`; `::Fills::test_range_slippage_alone_makes_a_wild_bar_cost_more_by_exactly_the_configured_amount`; `::Fills::test_fees_are_charged_on_every_fill_including_partial_ones`; `::PartialFillsAndVolume::test_an_order_larger_than_the_participation_cap_fills_in_parts_over_later_bars`; `::Latency::test_an_order_cannot_fill_before_the_latency_has_passed_and_fills_at_the_later_price`; `test_stage3a_replay.py::MoneyAndTime::test_fees_and_costs_reduce_the_result_by_what_they_cost` |
| F5 | Overfitting check was four rules of thumb | `validation.py`: out-of-sample hold-out, equal periods, cost stress at 1x/2x/3x, trade-order Monte Carlo, `VariantLedger`; `thresholds.py` checklist. **Explicitly adjudicated, not closed:** no walk-forward or optimisation (3B audit, limit 3) | `test_stage3b_validation.py::Windows::test_in_sample_and_out_of_sample_do_not_overlap_and_together_cover_the_data`; `::Costs::test_the_same_strategy_that_wins_at_one_times_costs_loses_at_two`; `::MonteCarlo::test_a_known_two_trade_case`; `::Variants::test_trying_more_than_one_variant_is_a_warning_and_duplicates_are_not_counted_twice`; `::Checklist::test_a_missing_stress_run_fails_rather_than_passes` |
| F6 | Not wired to the point-in-time candle store; no dataset identity | `datasets.py` reads `CandleStore` as of a fixed time, records a content hash, and refuses a missing candle unless the caller explains it | `test_stage3a_datasets.py::CleanData::test_the_same_data_gives_the_same_hash_and_any_change_gives_another`; `::RefusedData::test_a_missing_candle_is_refused_with_its_position_and_run_length`; `::RefusedData::test_a_missing_candle_the_caller_explains_is_accepted_and_recorded`; `::RefusedData::test_explaining_a_gap_that_does_not_exist_is_refused`. The as-of behaviour is stated in the `datasets.py` docstring; the tests cited cover the hash and the gap rules, not a separate as-of rerun |
| F7 | The ladder checked a permission, not evidence | `dewako/strategy_packages/manager.py`: promotion to `PAPER_ELIGIBLE` or `TESTNET_ELIGIBLE` calls `backtesting/gate.py`, which re-evaluates stored metrics (newest run only, current fingerprint, fee floor 0.1%, real market state, history of at least 365 days, hold-out of at least 25%); `review_existing` only demotes and is human-triggered | `test_stage3b_gate.py::test_promotion_is_refused_without_evidence_audited_with_reasons_and_allowed_with_it`; `::test_the_gate_recomputes_and_ignores_a_verdict_recorded_under_lax_thresholds`; `::test_only_the_newest_run_counts_a_later_failure_replaces_an_earlier_pass`; `::test_changed_rules_invalidate_the_evidence`; `::test_a_run_that_charged_less_than_the_required_fee_is_not_evidence`; `::test_existing_promoted_packages_without_evidence_are_demoted_only_by_a_human_and_only_one_step_to_backtest` |

## Remaining plan section 5 requirements
| Requirement | Evidence |
|---|---|
| Replay uses the real pipeline | F3 row; `test_stage3a_replay.py::VirtualTimeIsContained::test_the_live_application_never_imports_virtual_time_or_the_replay` |
| Results reproducible | `test_stage3a_replay.py::MoneyAndTime::test_the_same_inputs_give_the_same_digest_and_a_changed_cost_changes_it`; the dataset hash test in F6 |
| Promotion gate enforced in code | F7 row |
| SQLite and PG16 suites green; hosted CI green three times on one SHA | Hosted CI table above, head `da950cb`, run 43299863383, attempts 1-3 |
| No live capability added | PR #6 changed no file under `backend/dewako/exchanges/`. Its edits to `execution/engine.py`, `safety/controller.py`, `core/types.py` and `persistence/db.py` replace `datetime.now` with `core/timesource.now()`, which is the wall clock unless a replay enters `virtual_time`. Its API changes are read-only routes (`/backtests/runs`, `/backtests/runs/{id}`, `/strategy-packages/{id}/evidence`) and `POST /strategy-packages/review-existing` (human-triggered, demotion only). `exchanges/binance.py` has `connect`, `signed_url` and `get_api_permissions` and no order submission. `tests/test_live_activation.py` passed |

## Documented limitations carried with this decision
From `PHASE5_2_STAGE3B_FINAL_AUDIT.md` ("Known limits") and the plan:
1. Evidence is paper-only simulation; the cost model is assumed, not calibrated. Candles cannot show real spreads or order-book depth, so results overstate.
2. The thresholds are the owner-approved values of 2026-11-05 (and the 0.1% fee floor of 2026-11-07).
3. In-sample versus out-of-sample is a consistency check. There is no walk-forward and no optimisation test; the variant ledger counts only what was declared.
4. The CLI creates evidence as `cli:<user>` with the ANALYST role: anyone with shell or database access can create evidence. The gate checks evidence, not who produced it.
5. The TESTNET gate checks backtest evidence only; there is no forward paper-period gate.
6. XAUUSD data is not implemented.
7. Real exchange download is untested; the real FastAPI routes and e2e run are verified by hosted CI.
8. Replay speed is about 12-14 ms per bar; the idle-shortcut resting-orders clause is defensive and unproven.
9. `core/timesource` touches production paths. Reviewed on 21 Dec 2026: behaviour is unchanged unless `virtual_time` is entered, and a test pins that the live application never imports it.
10. The Windows 3.14 hang was unexplained when audited.
11. BTC/USDT alone gives a narrow range of market conditions, and backtest success is not evidence for live trading.

Found during the 21 Dec 2026 review, not new acceptance requirements: the commit message of `bfb3ea1` says the Dewako 1.0 ETH result "rests on 1-3 trades", and the message of `97443a9` says Dewako ETH 1.0 was added on owner decision "pending built-in gate re-run". No re-run is recorded in the documentation at `f9b0504`. The Phase 5 qualification tests decision matching against the backtest code, not profitability.
