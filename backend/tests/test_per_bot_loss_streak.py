"""Per-bot loss streak and cooldown (owner decision, 1 Dec 2026).

The case it exists for: a paper test bot that trades on a schedule loses its fees on most round trips. With one account-wide streak, its
4th loss in a row would latch every entry of every bot (only a win resets it) and every loss would pause all bots for 30 minutes, so it could
block a real Dewako ETH 1.0 signal. Now each bot's streak and cooldown are its own; every account-wide limit is unchanged."""
from datetime import datetime, timedelta, timezone

import pytest

from dewako.persistence.db import Database
from dewako.risk.engine import BotRiskOverride, RiskContext, RiskEngine, RiskLimits
from dewako.risk.state import RiskStateStore
from hardening_helpers import decision, tmp_db

T0 = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)


def store():
    db, path = tmp_db()
    rs = RiskStateStore(db)
    rs.init_scope("PAPER", 10_000.0)
    return rs, path


def test_another_bots_losses_do_not_latch_or_pause_this_bot():
    rs, _ = store()
    for i in range(5):                                            # the test bot: five small losses in a row
        rs.record_trade_result("PAPER", -2.0, 10_000.0 - 2 * (i + 1), T0, bot_id="plumbing-test")
    eng = RiskEngine(RiskLimits())
    eth = rs.context("PAPER", "dewako-eth-paper", "PAPER", T0 + timedelta(minutes=1))
    assert (eth.consecutive_losses, eth.last_loss_at) == (0, None)
    assert eng.evaluate(decision().signal, eth).approved, "a real signal must not be blocked by the test bot's losses"
    test = rs.context("PAPER", "plumbing-test", "PAPER", T0 + timedelta(minutes=1))
    reasons = eng.evaluate(decision().signal, test).reasons
    assert test.consecutive_losses == 5
    assert "maximum consecutive losses reached" in reasons and "cooldown after loss" in reasons    # the losing bot itself is still stopped


def test_account_wide_limits_still_see_every_bots_losses():
    rs, _ = store()
    rs.record_trade_result("PAPER", -400.0, 9_600.0, T0, bot_id="plumbing-test")     # 4% of the shared wallet
    eth = rs.context("PAPER", "dewako-eth-paper", "PAPER", T0)
    assert round(eth.daily_pnl_pct, 1) == -4.0 and round(eth.drawdown_pct, 1) == 4.0
    assert "daily loss limit reached" in RiskEngine(RiskLimits()).evaluate(decision().signal, eth).reasons


def test_a_win_resets_only_that_bots_streak_and_it_survives_a_restart():
    rs, path = store()
    for _ in range(3):
        rs.record_trade_result("PAPER", -1.0, 9_999.0, T0, bot_id="a")
        rs.record_trade_result("PAPER", -1.0, 9_999.0, T0, bot_id="b")
    rs.record_trade_result("PAPER", 5.0, 10_000.0, T0, bot_id="a")
    fresh = RiskStateStore(Database(path))                         # a restart: a new process reads the same file
    assert fresh.context("PAPER", "a", "PAPER", T0).consecutive_losses == 0
    assert fresh.context("PAPER", "b", "PAPER", T0).consecutive_losses == 3
    assert fresh.context("PAPER", "b", "PAPER", T0 + timedelta(days=2)).consecutive_losses == 3   # a new day does not reset it


def test_recording_a_result_without_the_bot_is_refused():
    rs, _ = store()
    with pytest.raises(ValueError):
        rs.record_trade_result("PAPER", -1.0, 9_999.0, T0, bot_id="")
    with pytest.raises(TypeError):
        rs.record_trade_result("PAPER", -1.0, 9_999.0, T0)            # bot_id is keyword-only and required


def ctx(bot, env, losses, minutes_since_loss):
    return RiskContext(equity=10_000.0, consecutive_losses=losses, last_loss_at=T0, now=T0 + timedelta(minutes=minutes_since_loss),
                       bot_id=bot, environment=env)


def test_owner_override_applies_to_that_paper_bot_only():
    lim = RiskLimits(paper_bot_overrides={"plumbing-test": BotRiskOverride(max_consecutive_losses=50, cooldown_minutes=0)})
    eng = RiskEngine(lim)
    assert eng.evaluate(decision().signal, ctx("plumbing-test", "PAPER", 10, 0)).approved
    others = eng.evaluate(decision().signal, ctx("dewako-eth-paper", "PAPER", 4, 1)).reasons
    assert "maximum consecutive losses reached" in others and "cooldown after loss" in others      # defaults for everyone else


def test_override_is_never_applied_live():
    lim = RiskLimits(paper_bot_overrides={"plumbing-test": BotRiskOverride(max_consecutive_losses=50, cooldown_minutes=0)})
    reasons = RiskEngine(lim).evaluate(decision().signal, ctx("plumbing-test", "LIVE", 4, 1)).reasons
    assert "maximum consecutive losses reached" in reasons and "cooldown after loss" in reasons


def test_override_cannot_carry_account_wide_limits():
    with pytest.raises(Exception):
        BotRiskOverride(max_consecutive_losses=50, cooldown_minutes=0, max_daily_loss_pct=100)
    with pytest.raises(Exception):
        BotRiskOverride(max_consecutive_losses=0, cooldown_minutes=0)


def test_override_round_trips_through_the_audited_limits_store():
    from dewako.risk.limits_store import RiskLimitsStore
    db, _ = tmp_db()
    st = RiskLimitsStore(db)
    st.set({**RiskLimits().model_dump(), "paper_bot_overrides": {"plumbing-test": {"max_consecutive_losses": 50, "cooldown_minutes": 0}}},
           actor={"username": "owner", "role": "admin"}, reason="paper test bot: keep cycling")
    lim, meta = st.current()
    assert meta["source"] == "STORED"
    assert lim.paper_bot_overrides["plumbing-test"] == BotRiskOverride(max_consecutive_losses=50, cooldown_minutes=0)
    assert lim.max_consecutive_losses == 4 and lim.cooldown_minutes == 30
