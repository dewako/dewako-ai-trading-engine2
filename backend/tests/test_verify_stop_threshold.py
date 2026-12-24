"""The verifier's stop and take-profit test must use the paper exchange's own price: the monitor sells when bid = last x (1 - slippage)
reaches the level. Real PaperAdapter, ExecutionEngine and ExitMonitor on temporary databases; synthetic prices and candles only."""
import datetime as dt
import os
import tempfile

from dewako.core.types import Candle
from dewako.paper_trading.paper_exchange import PaperAdapter
from test_stage1_p0_exits import buy, make, monitor, position, run
from test_verify_decisions_counterexamples import cli, round_trip
from verify_rig import E, H4, V

STEP = int(H4.total_seconds())


def floor4h(t):
    return dt.datetime.fromtimestamp(int(t.timestamp()) // STEP * STEP, dt.timezone.utc)


def candle(t, low=99.0, high=101.0):
    return Candle(t=t, o=100.0, h=max(high, 100.0), l=min(low, 100.0), c=100.0, v=1.0)


def held(last=None, opened=None):
    """A position with stop 95 and take-profit 110; if `last` is given the real monitor runs once at that last-traded price."""
    # SQLite in every run, as on the paper laptop: the verifier reads that database file (verify_rig does the same).
    db, target, pa, eng = make(db_target=os.path.join(tempfile.mkdtemp(), "books.db"))
    assert buy(eng).outcome == "EXECUTED"
    sold = None
    if last is not None:
        pa.set_price("BTC/USDT", last)
        sold = bool(run(monitor(eng).run_once()).exits)
    # The records are stamped inside BAR: with the wall clock, a run that crosses a 4h boundary files the sale in the next candle.
    bought, sale = (BAR + dt.timedelta(minutes=1)).isoformat(), (BAR + dt.timedelta(minutes=2)).isoformat()
    with db.tx() as c:
        c.execute("UPDATE orders SET created_at=CASE WHEN side='BUY' THEN ? ELSE ? END", (bought, sale))
        c.execute("UPDATE trades SET created_at=CASE WHEN order_id IN (SELECT id FROM orders WHERE side='BUY') THEN ? ELSE ? END",
                  (bought, sale))
        c.execute("UPDATE positions SET opened_at=?", (opened.isoformat() if opened is not None else bought,))
        c.execute("UPDATE positions SET closed_at=? WHERE closed_at IS NOT NULL", (sale,))
    path = str(db.path)
    return V.load_books(path, "b1"), sold, position(db)


def items(books, candles, now):
    return V._stop_items(candles, books, None, None, now)


def texts(found):
    return " | ".join(i["text"] for i in found)


NOW = dt.datetime.now(dt.timezone.utc)
BAR = floor4h(NOW)


def test_the_verifier_uses_the_paper_exchange_slippage():
    assert V.PAPER_SELL_SLIPPAGE == PaperAdapter().slippage


def test_a_stop_sale_triggered_by_a_last_price_just_above_the_stop_is_not_flagged():
    books, sold, _ = held(last=95.04)                                # bid 94.99248: the real monitor sells
    assert sold
    assert items(books, [candle(BAR, low=95.04)], BAR + H4) == []


def test_a_missed_trigger_between_the_stop_and_the_old_threshold_is_flagged():
    books, _, _ = held(opened=BAR - 2 * H4)
    found = items(books, [candle(BAR - 2 * H4), candle(BAR - H4, low=95.04), candle(BAR)], BAR + H4)
    assert any(i["bar"] == BAR - H4 and i["unresolves"] for i in found), texts(found)


def test_a_last_price_that_cannot_trigger_is_not_flagged():
    books, sold, _ = held(last=95.05)                                # bid 95.002: the real monitor does not sell
    assert not sold
    books, _, _ = held(opened=BAR - H4)
    assert items(books, [candle(BAR - H4, low=95.05), candle(BAR, low=95.05)], BAR + H4) == []


def test_a_take_profit_sale_needs_the_bid_to_reach_the_level():
    books, sold, _ = held(last=110.06)                               # bid 110.005
    assert sold
    assert items(books, [candle(BAR, high=110.06)], BAR + H4) == []
    found = items(books, [candle(BAR, high=110.02)], BAR + H4)       # bid 109.965: this candle does not support the sale
    assert found and "take_profit" in texts(found)


def test_a_reached_level_is_not_reported_as_observed_by_the_monitor():
    books, _, _ = held(opened=BAR - H4)
    found = items(books, [candle(BAR - H4, low=90.0), candle(BAR)], BAR + H4)
    assert found[0]["state"] == "UNPROVEN" and "does not show that the monitor observed" in found[0]["text"]


def test_a_candle_in_which_the_position_opened_cannot_be_judged():
    books, _, _ = held(opened=BAR - H4 + dt.timedelta(hours=1))
    found = items(books, [candle(BAR - H4, low=90.0), candle(BAR)], BAR + H4)
    assert "held for only part of the candle" in texts(found) and found[0]["unresolves"]


def test_a_missing_candle_while_holding_is_not_silently_passed():
    books, _, _ = held(opened=BAR - 3 * H4)
    found = items(books, [candle(BAR - 3 * H4), candle(BAR - H4)], BAR)
    assert any(i["bar"] == BAR - 2 * H4 and "no candle" in i["text"] and i["unresolves"] for i in found), texts(found)


def test_candles_that_stop_before_now_are_not_silently_passed():
    books, _, _ = held(opened=BAR - 3 * H4)
    found = items(books, [candle(BAR - 3 * H4)], BAR)
    assert {i["bar"] for i in found} == {BAR - 2 * H4, BAR - H4}, texts(found)


def test_the_report_says_the_price_source_is_not_recorded(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    _, out = cli(rig)
    line = next(x for x in out.splitlines() if x.startswith("STOP EVIDENCE"))
    assert "not verified" in line and "price source is not recorded" in line


def test_the_report_does_not_present_the_approval_comparison_as_independent(tmp_path):
    rig, out_i, after = round_trip(tmp_path)
    rig.run(E - 5, after[-1])
    _, out = cli(rig)
    assert "approved quantity is overwritten" in out


def test_a_stop_sale_and_a_missed_stop_in_one_candle_fall_in_the_same_window():
    books, sold, _ = held(last=95.04)                      # sold now, inside the candle BAR
    assert sold
    found = V._stop_items([candle(BAR, low=99.0)], books, BAR, BAR, NOW + H4)
    assert [i["bar"] for i in found] == [BAR] and "does not show the level reached" in texts(found), texts(found)


def test_the_monitor_event_list_uses_the_same_price_and_the_same_candle():
    books, sold, _ = held(last=95.04)
    assert sold
    events = V._transitions_and_monitor_exits([candle(BAR, low=95.04)], books, BAR, BAR)
    mine = [e for e in events if e["source"] == "exit monitor"]
    assert [e["bar"] for e in mine] == [BAR] and " reached by the refetched candle" in mine[0]["detail"] \
        and "NOT reached" not in mine[0]["detail"], mine
