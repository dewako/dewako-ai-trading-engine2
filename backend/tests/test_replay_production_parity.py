"""The historical replay must account and size like the paper runtime. One group per discrepancy found on 26 Dec 2026:
order fees were not reported (the loss streak counted before fees), positions were sized to the hard cap instead of the runtime's
sizing limits, and the loss streak must be the production rule: four losses latch, a new day does not reset them."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from dewako.backtesting.replay import ReplayConfig, replay  # noqa: E402
from dewako.core.types import Side, Signal  # noqa: E402
from dewako.persistence.db import Database  # noqa: E402
from dewako.risk.engine import RiskLimits  # noqa: E402
from dewako.risk.limits_store import RiskLimitsStore  # noqa: E402
from dewako.strategies import base  # noqa: E402
from test_stage3a_replay import CLEAN, M5, T0, bar, cfg, dataset, make_probe  # noqa: E402

FEE = 0.001


def rows(workdir, sql):
    db = Database(os.path.join(workdir, "replay.db"))
    try:
        with db.read() as c:
            return [dict(r) for r in c.execute(sql)]
    finally:
        db.close()


def make_repeat_probe(name, buy_at):
    """BUY whenever the number of closed candles is in `buy_at`; SELL (manage) two bars later."""

    class Repeat(base.Strategy):
        supported_timeframes = ["5m"]
        default_parameters = {}

        def generate_signal(self, state):
            if len(state.candles) not in buy_at:
                return None
            c = state.candles[-1].c
            return Signal(symbol=state.symbol, side=Side.BUY, confidence=0.9, strategy=self.name, strategy_version=self.version,
                          reason=["probe"], entry_price=c, stop_price=c * 0.98, take_profit_price=None)

        def manage_position(self, state, position):
            if len(state.candles) - 2 not in buy_at:
                return None
            return Signal(symbol=state.symbol, side=Side.SELL, confidence=0.9, strategy=self.name, strategy_version=self.version,
                          reason=["probe exit"], entry_price=state.candles[-1].c)

    Repeat.name, Repeat.version = name, "1.0"
    base.register(Repeat)


def round_trips(starts, exit_open, total):
    """Flat at 100; for each signal at `n` closed candles the exit (filled at bar n+2) opens at `exit_open`."""
    exits = {n + 2 for n in starts}
    return [bar(i, o=exit_open if i in exits else 100.0) for i in range(total)]


class OrderFees(unittest.TestCase):
    def run_round_trip(self, name, exit_open, workdir):
        make_repeat_probe(name, {5})
        return replay(dataset(round_trips({5}, exit_open, 12)), cfg(name, sim=dict(fee_rate=FEE)), workdir=workdir)

    def test_the_books_carry_the_fee_the_simulated_exchange_charged(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.run_round_trip("Parity Fee Books", 101.0, d)
            (t,) = r.trades
            booked = rows(d, "SELECT fee, fee_source FROM trades ORDER BY id")
            (pos,) = rows(d, "SELECT realized_pnl, fees_charged FROM positions")
        self.assertEqual({b["fee_source"] for b in booked}, {"REPORTED"})
        self.assertAlmostEqual(sum(b["fee"] for b in booked), sum(f.fee for f in r.fills), places=9)
        self.assertAlmostEqual(pos["fees_charged"], t.fees, places=9)
        self.assertAlmostEqual(pos["realized_pnl"], t.pnl, places=9)

    def test_a_gain_before_fees_that_is_a_loss_after_them_counts_as_a_loss(self):
        with tempfile.TemporaryDirectory() as d:
            r = self.run_round_trip("Parity Fee Streak", 100.1, d)
            (t,) = r.trades
            streak = rows(d, "SELECT consecutive_losses FROM bot_risk_state")
        self.assertGreater(t.pnl + t.fees, 0)                                              # the case: gross gain ...
        self.assertLess(t.pnl, 0)                                                          # ... net loss
        self.assertEqual(streak, [{"consecutive_losses": 1}])

    def test_an_order_filled_in_parts_books_each_fee_once(self):
        make_probe("Parity Fee Parts", buy_at=5, tp_pct=0.5, stop_pct=0.3)
        flat = [bar(i) for i in range(12)]
        q = [f for f in replay(dataset(flat), cfg("Parity Fee Parts", sim=dict(fee_rate=FEE))).fills if f.side == "BUY"][0].quantity
        thin = [bar(i, v=q * 4) for i in range(12)]
        with tempfile.TemporaryDirectory() as d:
            r = replay(dataset(thin), cfg("Parity Fee Parts", sim=dict(fee_rate=FEE, max_participation=0.1)), workdir=d)
            booked = rows(d, "SELECT fee FROM trades ORDER BY id")
        self.assertGreaterEqual(len(r.fills), 3)
        self.assertEqual(len(booked), len(r.fills))
        for b, f in zip(booked, r.fills):
            self.assertAlmostEqual(b["fee"], f.fee, places=9)


class Sizing(unittest.TestCase):
    """Stop 2 % away and 0.5 % risk would ask for 25 % of equity, so the position cap decides the size."""

    def notional_share(self, name, **kw):
        make_probe(name, buy_at=5, tp_pct=0.5)
        r = replay(dataset([bar(i) for i in range(10)]), cfg(name, **kw))
        (buy,) = [f for f in r.fills if f.side == "BUY"]
        return buy.quantity * 100.0 / 10_000.0 * 100.0                                     # per cent of equity at the signal price

    def expected_share(self, limits=None):
        """The runtime's sizing cap, then the engine's own trim for the ask (100.01): the loss at the 98 stop must not grow."""
        return self.production_cap(limits) * (100.0 - 98.0) / (100.0 * (1 + CLEAN["min_half_spread"]) - 98.0)

    def production_cap(self, limits=None):
        with tempfile.TemporaryDirectory() as d:
            db = Database(os.path.join(d, "live.db"))
            try:
                store = RiskLimitsStore(db)
                if limits is not None:
                    store.set(limits, actor={"username": "test"})
                return store.sizing_limits().max_position_pct
            finally:
                db.close()

    def test_the_default_position_is_sized_like_the_runtime_sizes_it(self):
        self.assertAlmostEqual(self.notional_share("Parity Size Default"), self.expected_share(), places=3)

    def test_stated_limits_are_sized_the_same_way(self):
        limits = RiskLimits(max_position_pct=20.0)
        self.assertAlmostEqual(self.notional_share("Parity Size Stated", limits=limits), self.expected_share(limits), places=3)


class NoResetLossStreak(unittest.TestCase):
    STARTS = (5, 20, 35, 50, 320, 340)                                                     # the last two are on the next UTC day

    def run_case(self, name, exit_open, workdir):
        make_repeat_probe(name, set(self.STARTS))
        self.assertNotEqual(T0.date(), (T0 + M5 * 320).date())
        return replay(dataset(round_trips(self.STARTS, exit_open, 360)),
                      cfg(name, sim=dict(fee_rate=FEE), lookback=1000), workdir=workdir)

    def check_latched(self, r, workdir):
        self.assertEqual(r.config["streak_reset"], "never")                                # the default, not passed in
        self.assertEqual(len(r.trades), 4)
        self.assertTrue(all(t.pnl < 0 for t in r.trades))
        self.assertEqual(r.ticks.get("RISK_REJECTED"), 2)
        self.assertEqual(rows(workdir, "SELECT consecutive_losses FROM bot_risk_state"), [{"consecutive_losses": 4}])

    def test_four_losses_latch_and_a_new_day_does_not_release_them(self):
        with tempfile.TemporaryDirectory() as d:
            self.check_latched(self.run_case("Parity Latch", 99.0, d), d)

    def test_four_losses_that_are_losses_only_after_fees_latch_too(self):
        with tempfile.TemporaryDirectory() as d:
            self.check_latched(self.run_case("Parity Latch Fees", 100.1, d), d)


class CorrectedRunsAreMarked(unittest.TestCase):
    def test_a_stored_run_says_which_accounting_it_used(self):
        make_probe("Parity Marked", buy_at=999)
        r = replay(dataset([bar(i) for i in range(6)]), ReplayConfig(strategy="Parity Marked", version="1.0", symbol="BTC/USDT",
                                                                       timeframe="5m", state_source="candles_only"))
        self.assertEqual(r.config["replay_model"], 2)


if __name__ == "__main__":
    unittest.main()
