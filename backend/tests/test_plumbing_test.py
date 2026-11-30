"""Plumbing Test 0.1: a paper-only schedule that exercises the live order path. Not a strategy; must never be live or selectable."""
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(__file__))

import dewako.strategies.library  # noqa: E402,F401
from dewako.core.types import Candle, MarketState, Side  # noqa: E402
from dewako.runtime.bot_service import BotError, BotService  # noqa: E402
from dewako.strategies import base  # noqa: E402

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)          # 00:00 UTC: an even hour


def _state(n, start=T0):
    cs = [Candle(t=start + timedelta(hours=i), o=2000.0 + i, h=2005.0 + i, l=1995.0 + i, c=2001.0 + i, v=1.0) for i in range(n)]
    return MarketState(symbol="ETH/USDT", as_of=cs[-1].t + timedelta(hours=1), candles=cs)


def _p():
    return base.get("Plumbing Test", "0.1")()


def test_is_experimental_eth_1h_long_only_and_never_live():
    cls = base.get("Plumbing Test", "0.1")
    assert cls.experimental is True and cls.supported_markets == ["ETH/USDT"] and cls.supported_timeframes == ["1h"]
    assert cls.describe(cls())["directions"] == ["LONG"]
    assert "NOT A STRATEGY" in cls.description


def test_buys_on_even_hour_candles_with_a_stop_below_and_not_on_odd_ones():
    even = _state(17)                                     # last candle opens 16:00 UTC
    s = _p().generate_signal(even)
    assert s is not None and s.side is Side.BUY and 0 < s.stop_price < s.entry_price == even.candles[-1].c
    assert s.confidence >= 0.5                             # the Risk Engine's minimum, or every entry would be refused
    assert _p().generate_signal(_state(18)) is None        # last candle opens 17:00 UTC
    assert _p().generate_signal(_state(9)) is None         # fewer than 15 candles: no ATR, no entry (fail closed)


def test_sells_on_the_next_non_entry_candle_and_holds_on_entry_candles():
    pos = {"side": "BUY", "quantity": 0.5, "entry_price": 2016.0}
    s = _p().manage_position(_state(18), pos)
    assert s is not None and s.side is Side.SELL and "plumbing test exit" in s.reason[0]
    assert _p().manage_position(_state(17), pos) is None


def test_a_live_bot_cannot_be_created_and_a_paper_bot_only_on_eth_1h():
    svc = BotService(None, {}, None, None)
    for kw, msg in ((dict(symbol="ETH/USDT", timeframe="1h", environment="LIVE"), "LIVE|live|paper"),
                    (dict(symbol="BTC/USDT", timeframe="1h", environment="PAPER"), "does not support BTC/USDT"),
                    (dict(symbol="ETH/USDT", timeframe="4h", environment="PAPER"), "does not support timeframe 4h")):
        with pytest.raises(BotError, match=msg):
            asyncio.run(svc.create(bot_id="p1", strategy="Plumbing Test", version="0.1", exchange="paper", **kw))


def test_switching_refuses_to_take_it_live():
    from dewako.strategies.switching import SwitchBlocked
    import dewako.strategies.switching as sw
    src = open(sw.__file__).read()
    assert 'mode == "LIVE" and cls.experimental' in src and SwitchBlocked     # the generic experimental guard covers this strategy
