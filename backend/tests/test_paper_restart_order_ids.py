"""Paper exchange order ids are an in-memory counter, so they restart at P1 with every process (docs/PAPER_ORDER_ID_REUSE_2026-12-22.md).
An order left unfinished by a crash must be looked up by its client order id only, never captured by a newer order with the same P<n>.
The crash is simulated deterministically: the process "dies" after the exchange acknowledgement is committed and before the fill is."""
import pytest

from dewako.core.types import OrderRequest, OrderType
from dewako.exchanges.base import OrderNotFound
from dewako.paper_trading.paper_exchange import PaperAdapter
from dewako.runtime.application import Application
from hardening_helpers import *


class Died(BaseException):
    pass


def _paper():
    ad = PaperAdapter()
    ad.set_price("BTC/USDT", 100.0)
    ad.set_price("ETH/USDT", 100.0)
    return ad


def _start(db):
    """A new engine process on the same database: an empty paper exchange, cash and holdings restored as at application startup."""
    ad = _paper()
    Application._restore_paper_state(db, ad)
    eng, _ = engine_for(db, ad, exchange="paper")
    return eng, ad


def _send(eng, signal_id, symbol, bot, side=Side.BUY):
    return run(eng.execute(decision(signal_id, side=side, symbol=symbol, entry_price=PAPER_ASK if side is Side.BUY else 100.0),
                           bot_id=bot, environment="PAPER", exchange="paper", intent="ENTRY" if side is Side.BUY else "EXIT"))


def _die_before_fill(eng, *send_args, **send_kwargs):
    def die(*a, **k):
        raise Died()
    eng._apply_exchange_order = die
    with pytest.raises(Died):
        _send(eng, *send_args, **send_kwargs)


def _q(db, sql, *args):
    with db.read() as c:
        return [dict(r) for r in c.execute(sql, args)]


def _order(db, oid):
    return _q(db, "SELECT state, exchange_order_id, filled FROM orders WHERE id=?", oid)[0]


def _count(db, table):
    return _q(db, f"SELECT COUNT(*) AS n FROM {table}")[0]["n"]


def test_paper_get_order_matches_the_client_id_and_never_falls_back_to_the_exchange_id():
    ad = _paper()
    o = run(ad.create_order(OrderRequest(symbol="BTC/USDT", side=Side.BUY, type=OrderType.MARKET, quantity=1.0,
                                         client_order_id="mine", bot_id="a")))
    assert o.exchange_order_id == "P1"
    assert run(ad.get_order("BTC/USDT", order_id="P1", client_order_id="mine")) is o
    assert run(ad.get_order("BTC/USDT", order_id="P999", client_order_id="mine")) is o      # the client id wins
    with pytest.raises(OrderNotFound):
        run(ad.get_order("BTC/USDT", order_id="P1", client_order_id="someone-else"))        # same P1, different order
    with pytest.raises(OrderNotFound):
        run(ad.get_order("BTC/USDT", order_id="P1", client_order_id=""))                    # supplied, so still no fallback
    assert run(ad.get_order("BTC/USDT", order_id="P1")) is o                                # no client id: the exchange id is the key


@pytest.mark.parametrize("new_order_before_recovery", [False, True])
def test_paper_entry_left_by_a_crash_is_failed_without_a_fill_even_if_its_id_is_reused(new_order_before_recovery):
    db, _ = tmp_db()
    eng, _ad = _start(db)
    _die_before_fill(eng, "old", "BTC/USDT", "a")
    assert _order(db, 1) == {"state": "SUBMITTED", "exchange_order_id": "P1", "filled": 0.0}

    eng, ad = _start(db)
    if new_order_before_recovery:
        assert _send(eng, "new", "ETH/USDT", "b").outcome == "EXECUTED"
        assert _order(db, 2)["exchange_order_id"] == "P1"                                   # the reuse really happened
    cash = ad.cash
    run(eng.recover())
    run(eng.recover())

    assert _order(db, 1) == {"state": "FAILED", "exchange_order_id": "P1", "filled": 0.0}
    assert _count(db, "trades") == (1 if new_order_before_recovery else 0)
    assert _count(db, "positions") == (1 if new_order_before_recovery else 0)
    assert ad.cash == cash
    assert _q(db, "SELECT status FROM risk_reservations WHERE order_id=1") == [{"status": "RELEASED"}]
    assert _q(db, "SELECT 1 AS x FROM incidents WHERE kind='SYNC_RESPONSE_UNTRUSTED'") == []
    assert len(_q(db, "SELECT 1 AS x FROM incidents WHERE kind='ACTIVE_ORDER_MISSING_ON_EXCHANGE'")) == 1     # still visible


def test_paper_exit_left_by_a_crash_does_not_stay_stuck_when_its_id_is_reused():
    db, _ = tmp_db()
    eng, _ad = _start(db)
    assert _send(eng, "entry", "BTC/USDT", "a").outcome == "EXECUTED"                        # P1
    _die_before_fill(eng, "exit-1", "BTC/USDT", "a", side=Side.SELL)                         # P2
    assert _order(db, 2)["state"] == "SUBMITTED"

    eng, _ad = _start(db)
    run(eng.recover())                                                                       # startup recovery
    assert _send(eng, "other-1", "ETH/USDT", "b").outcome == "EXECUTED"
    assert _send(eng, "other-2", "ETH/USDT", "c").outcome == "EXECUTED"
    assert _order(db, 4)["exchange_order_id"] == "P2"                                        # same id as the unfinished exit
    run(eng.recover())                                                                       # periodic recovery
    assert _order(db, 2)["state"] == "FAILED"

    assert _send(eng, "exit-2", "BTC/USDT", "a", side=Side.SELL).outcome == "EXECUTED"       # the position can be exited again
    assert _q(db, "SELECT status, quantity FROM positions WHERE bot_id='a'") == [{"status": "CLOSED", "quantity": 0.0}]
    assert _q(db, "SELECT COUNT(*) AS n FROM trades WHERE symbol='BTC/USDT'") == [{"n": 2}]   # one buy, one sell: never sold twice


def test_paper_filled_order_is_not_booked_again_after_restart():
    db, _ = tmp_db()
    eng, ad = _start(db)
    assert _send(eng, "entry", "BTC/USDT", "a").outcome == "EXECUTED"
    cash = ad.cash
    eng, ad = _start(db)
    run(eng.recover())
    assert _order(db, 1)["state"] == "FILLED" and _count(db, "trades") == 1 and ad.cash == cash
    assert ad.holdings["BTC/USDT"] == 1.0
    assert _send(eng, "entry", "BTC/USDT", "a").outcome == "DUPLICATE"
