"""Plumbing Test 0.1: NOT A STRATEGY. It exists to exercise the live paper path (signal, risk check, order, fill, position, stop, exit,
fees, restart with an open position) on real prices, because Dewako ETH 1.0 may not signal for weeks (owner decision, 1 Dec 2026).

Rule: on ETH/USDT 1h, buy on every candle whose open hour (UTC) is a multiple of `every_hours`, with an ATR stop; sell on the next candle
that is not an entry candle. It has no edge and is expected to lose roughly its fees. Experimental: never live, never selected, never
evidence about any strategy. Its losses count in the shared paper wallet (daily loss, drawdown) but its loss streak and cooldown are its own.
"""
from __future__ import annotations

from typing import Any, Optional

from dewako.core.types import MarketState, Side, Signal
from dewako.strategies.base import Strategy, register
from dewako.strategies.helpers import make_exit, make_signal


@register
class PlumbingTest(Strategy):
    name = "Plumbing Test"
    version = "0.1"
    description = ("NOT A STRATEGY: a paper-only test that buys ETH on a fixed schedule (every 2 hours) and sells an hour later, to exercise "
                   "orders, fills, stops, exits and fees on live prices. No edge; expected to lose about its fees. Never live.")
    supported_markets = ["ETH/USDT"]
    supported_timeframes = ["1h"]
    risk_profile = "Low"
    experimental = True
    default_parameters = {"every_hours": 2, "atr_stop": 2.0}
    parameter_ranges = {"every_hours": (2, 24), "atr_stop": (0.5, 10)}

    def _entry_candle(self, state: MarketState) -> bool:
        return state.candles[-1].t.hour % int(self.parameters["every_hours"]) == 0

    def generate_signal(self, state: MarketState) -> Optional[Signal]:
        if len(state.candles) < 15 or not self._entry_candle(state):     # ATR(14) needs 15 candles
            return None
        return make_signal(self, state, Side.BUY, ["schedule: plumbing test entry (not a trade idea)"], self.parameters["atr_stop"])

    def manage_position(self, state: MarketState, position: dict[str, Any]) -> Optional[Signal]:
        if len(state.candles) < 15 or self._entry_candle(state):
            return None
        return make_exit(self, state, "schedule: plumbing test exit")
