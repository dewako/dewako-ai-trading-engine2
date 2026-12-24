"""Drives the REAL bot (BotRunner, ExecutionEngine, ExitMonitor, TickMonitor, Dewako ETH 1.0) over synthetic candles so that
test_verify_decisions_integration checks scripts/verify_decisions.py against log lines and records the bot itself wrote.
Only the prices are made up. The exchange is the replay's simulated one and the clock is virtual; SQLite, as on the paper laptop."""
import asyncio
import dataclasses
import datetime as dt
import importlib.util
import logging
import os
import sqlite3
import time
from contextlib import contextmanager

from dewako.backtesting import replay as R
from dewako.backtesting.datasets import Dataset
from dewako.core import timesource
from dewako.risk.engine import RiskEngine
from dewako.runtime.bot_runner import BotRunner, TickMonitor
from dewako.strategies.dewako_eth import DewakoETH

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
spec = importlib.util.spec_from_file_location("verify_decisions", os.path.join(ROOT, "scripts", "verify_decisions.py"))
V = importlib.util.module_from_spec(spec)
spec.loader.exec_module(V)

UTC = dt.timezone.utc
H4 = dt.timedelta(hours=4)
T0 = dt.datetime(2025, 1, 1, tzinfo=UTC)
E = 1255                                              # index of the entry candle
BOT = "replay"


def kline(i, o, c, h=None, l=None):
    h = max(o, c, max(o, c) + 5 if h is None else h)                     # a candle must be valid, or the bot refuses it
    l = min(o, c, min(o, c) - 5 if l is None else l)
    return [int((T0 + i * H4).timestamp() * 1000), str(o), str(h), str(l), str(c), "100"]


class Rows:
    """A slow uptrend (close above the 1,200-bar average, no breakout), then one breakout candle at index E."""

    def __init__(self):
        self.rows = [kline(i, 1000 + i * 0.1, 1000 + i * 0.1) for i in range(E)]
        self.add(self.close + 50)

    @property
    def close(self):
        return float(self.rows[-1][4])

    def add(self, c, h=None, l=None):
        self.rows.append(kline(len(self.rows), self.close, c, h, l))
        return len(self.rows) - 1

    def up(self, n):                                  # each one a fresh 20-bar breakout
        return [self.add(self.close + 12) for _ in range(n)]

    def flat(self, n, c=None):                        # no breakout, no exit
        c = self.close if c is None else c
        return [self.add(c, c + 5, c - 5) for _ in range(n)]


class Rig:
    def __init__(self, tmp_path, rows: Rows, clock_of_log=time.gmtime, sim=None, limits=None, kill_switch=False):
        self.dir = tmp_path
        self.rows = rows.rows
        self.candles = tuple(V.to_candles(self.rows))
        self.db_path = str(tmp_path / "books.db")
        self.log_path = str(tmp_path / "engine-synthetic.log")
        self.clock = R.VirtualClock(self.candles[0].t)
        ds = Dataset.__new__(Dataset)
        for k, v in dict(symbol="ETH/USDT", timeframe="4h", candles=self.candles).items():
            object.__setattr__(ds, k, v)
        extra = {} if sim is None else {"sim": sim}
        cfg = R.ReplayConfig(strategy=DewakoETH.name, version="1.0", symbol="ETH/USDT", timeframe="4h", lookback=1210, **extra)
        self.log = logging.getLogger("dewako.bots")
        self.handler = logging.FileHandler(self.log_path)
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        fmt.converter = clock_of_log
        self.handler.setFormatter(fmt)
        self.handler.addFilter(lambda rec: setattr(rec, "created", self.clock().timestamp()) or True)
        self.kill = kill_switch
        with self._time():
            self.db = R.Database(self.db_path)
            self.x = R._Run(ds, cfg, self.db, self.clock)
        self.limits = limits
        self.monitor = TickMonitor()
        self.j = -1

    @contextmanager
    def _time(self):
        old_level = self.log.level
        self.log.setLevel(logging.INFO)
        self.log.addHandler(self.handler)
        try:
            with timesource.virtual_time(self.clock):
                yield
        finally:
            self.log.removeHandler(self.handler)
            self.log.setLevel(old_level)

    def _market(self, price):
        self.x.sim.set_market("ETH/USDT", price, self.clock(), self.candles[self.j])

    def _risk(self):
        risk = self.x.runner.risk if self.limits is None else RiskEngine(self.limits)
        return RiskEngine(risk.limits, kill_switch_active=lambda: True) if self.kill else risk

    async def _tick(self, n):
        for _ in range(n):                            # like application.py: a new BotRunner on every worker tick
            runner = BotRunner(self.x.engine, self._risk(), self.x.risk_state, self.x._state, clock=self.clock)
            res = await runner.tick(self.x.bot)
            assert res.outcome != "ERROR", f"the rig fed the bot data it could not use: {res.detail}"
            self.monitor.observe(BOT, res)

    def at_close(self, j, delay=dt.timedelta(seconds=30), ticks=3):
        """Candle j has just closed and the bot evaluates it `delay` later."""
        with self._time():
            self.j, self.x._i = j, j + 1
            self.clock.set(self.candles[j].t + H4 + delay)
            self._market(self.candles[j].c)
            if ticks:
                asyncio.run(self._tick(ticks))

    def monitor_at(self, price, after=dt.timedelta(hours=1)):
        """The exit monitor runs at `price`, inside the candle after the last closed one."""
        with self._time():
            self.clock.set(self.candles[self.j].t + H4 + after)
            self._market(price)
            return asyncio.run(self.x.monitor.run_once()).exits

    def tick_again(self, after, price=None):
        with self._time():
            self.clock.set(self.candles[self.j].t + H4 + after)
            self._market(self.candles[self.j].c if price is None else price)
            asyncio.run(self._tick(2))

    def run(self, first, last):
        for j in range(first, last + 1):
            self.at_close(j)

    def restart(self):
        self.monitor = TickMonitor()

    def sql(self, *statements):
        c = sqlite3.connect(self.db_path)
        with c:
            for s in statements:
                c.execute(s)
        c.close()

    def rows_of(self, query):
        c = sqlite3.connect(self.db_path)
        out = c.execute(query).fetchall()
        c.close()
        return out

    def verify(self, **kw):
        """{candle index: (status, note)} and the counts."""
        self.db.close_all_idle()
        logged = V.parse_logs([self.log_path], BOT)
        out, counts = V.verify(logged, list(self.candles), "ETH/USDT", books=V.load_books(self.db_path, BOT), log_utc_offset=0, **kw)
        by = {int((r[0] - T0) / H4): (r[1], r[7]) for r in out}
        return by, counts


def never_sell(sim_config):
    return dataclasses.replace(sim_config, reject_rate=1.0)
