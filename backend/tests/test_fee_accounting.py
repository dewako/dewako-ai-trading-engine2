"""Phase 5 accounting review (Dec 2026): fee provenance, legacy positions across migrations 13/14, cumulative and late fee reports.

Every scenario runs through the real Execution Engine (paper exchange, or the scriptable LIVE fake for venue fee reports) and checks
the books against cash where the venue is paper:   paper cash == 10,000 + sum(net result of closed positions)   to the cent.
"""
import importlib.util
import os
import sqlite3
import tempfile

import pytest

from dewako.core.types import OrderStatus, Side
from dewako.execution.positions import PositionStore
from dewako.execution.state_machine import OrderState as S
from dewako.paper_trading.paper_exchange import PaperAdapter
from dewako.persistence import db as dbmod
from dewako.persistence.db import Database, now_iso
from dewako.risk.state import RiskStateStore
from hardening_helpers import FAKE_LIVE_ASK, FakeLive, decision, engine_for, make_live_ready, run, tmp_db

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
_spec = importlib.util.spec_from_file_location("paper_ledger", os.path.join(ROOT, "scripts", "paper_ledger.py"))
L = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(L)

BOT = "plumbing-test"


# ------------------------------------------------------------------------------------------------ helpers
def paper(fee_rate=0.001):
    """Always SQLite (also in the PostgreSQL CI jobs): the ledger report reads the laptop's SQLite file."""
    path = os.path.join(tempfile.mkdtemp(), "t.db")
    db = Database(path)
    RiskStateStore(db).init_scope("PAPER", 10_000.0)
    ad = PaperAdapter(fee_rate=fee_rate)
    eng, _ = engine_for(db, ad, exchange="paper")
    return db, path, ad, eng


def trade(eng, ad, sid, side, price, qty=1.0):
    ad.set_price("ETH/USDT", price)
    d = decision(sid, side=side, qty=qty, symbol="ETH/USDT", strategy="Plumbing Test", version="0.1",
                 entry_price=price * 1.0005 if side is Side.BUY else price)
    r = run(eng.execute(d, bot_id=BOT, environment="PAPER", exchange="paper", intent="ENTRY" if side is Side.BUY else "EXIT"))
    assert r.outcome == "EXECUTED", r


def rows(path, q, *a):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    return [dict(r) for r in c.execute(q, a)]


def one(path, q, *a):
    (r,) = rows(path, q, *a)
    return r


def as_pre_migration_13(db):
    """Turn what is in the books into exactly what the engine before migration 13 wrote, as migration 14 then labels it: trade fee 0
    (fee_source LEGACY), realised P&L before fees, no entry fees, basis LEGACY. The paper wallet was charged in both engines alike."""
    with db.tx() as c:
        for p in c.execute("SELECT id, realized_pnl FROM positions").fetchall():
            gross = c.execute("SELECT COALESCE(SUM(CASE WHEN side='SELL' THEN quantity*price ELSE 0 END),0) - "
                              "COALESCE(SUM(CASE WHEN side='BUY' THEN quantity*price ELSE 0 END),0) FROM trades WHERE position_id=?",
                              (p["id"],)).fetchone()[0]
            status = c.execute("SELECT status FROM positions WHERE id=?", (p["id"],)).fetchone()[0]
            c.execute("UPDATE positions SET realized_pnl=?, entry_fees=0, fees_charged=0, fees_included=0, fee_basis='LEGACY' WHERE id=?",
                      (gross if status == "CLOSED" else 0.0, p["id"]))
        c.execute("UPDATE trades SET fee=0, fee_source='LEGACY'")


def reconciled(path, ad):
    r = L.ledger(L.connect(path))
    assert r["accounting_check"]["result"] == "OK", r["accounting_check"]
    assert abs(r["accounting_check"]["cash"] - ad.cash) < 1e-5
    return r


def streak(path):
    r = rows(path, "SELECT consecutive_losses FROM bot_risk_state WHERE bot_id=?", BOT)
    return r[0]["consecutive_losses"] if r else 0


# ------------------------------------------------------------------------------------------------ Work 1: provenance
def test_zero_fee_venue_records_a_real_zero_and_nothing_is_reconstructed():
    db, path, ad, eng = paper(fee_rate=0.0)
    trade(eng, ad, "b1", Side.BUY, 100.0)
    trade(eng, ad, "s1", Side.SELL, 101.0)
    assert {(t["fee"], t["fee_source"]) for t in rows(path, "SELECT fee, fee_source FROM trades")} == {(0.0, "REPORTED")}
    r = reconciled(path, ad)
    assert r["bots"][BOT]["fees"] == 0.0 and r["fee_sources"] == {"REPORTED": 2}
    assert "reconstructed" not in r["fee_gap"]


def test_a_paper_fill_is_reported_and_its_pnl_is_net_of_fees():
    db, path, ad, eng = paper()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    trade(eng, ad, "s1", Side.SELL, 101.0)
    assert all(t["fee_source"] == "REPORTED" and t["fee"] > 0.099 for t in rows(path, "SELECT fee, fee_source FROM trades"))
    p = one(path, "SELECT realized_pnl, fees_charged, fee_basis, entry_fees FROM positions")
    fees = sum(t["fee"] for t in rows(path, "SELECT fee FROM trades"))
    assert p["fee_basis"] == "NET" and abs(p["fees_charged"] - fees) < 1e-12 and abs(p["entry_fees"]) < 1e-12
    assert abs(10_000 + p["realized_pnl"] - ad.cash) < 1e-9
    reconciled(path, ad)


def test_fee_only_loss_counts_as_a_loss_and_a_real_win_resets_it():
    db, path, ad, eng = paper()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    trade(eng, ad, "s1", Side.SELL, 100.15)      # +0.05 before fees (after slippage), about -0.15 after them
    assert one(path, "SELECT realized_pnl FROM positions")["realized_pnl"] < 0 and streak(path) == 1
    trade(eng, ad, "b2", Side.BUY, 100.0)
    trade(eng, ad, "s2", Side.SELL, 103.0)
    assert streak(path) == 0
    reconciled(path, ad)


def test_daily_realised_pnl_equals_the_net_results():
    db, path, ad, eng = paper()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    trade(eng, ad, "s1", Side.SELL, 100.15)
    trade(eng, ad, "b2", Side.BUY, 100.0)
    trade(eng, ad, "s2", Side.SELL, 102.0)
    net = sum(p["realized_pnl"] for p in rows(path, "SELECT realized_pnl FROM positions"))
    assert abs(one(path, "SELECT daily_realized_pnl FROM risk_state WHERE scope='PAPER'")["daily_realized_pnl"] - net) < 1e-9


# ------------------------------------------------------------------------------------------------ Work 2: legacy positions
def test_legacy_closed_position_reconciles_with_its_fees_reconstructed():
    db, path, ad, eng = paper()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    trade(eng, ad, "s1", Side.SELL, 101.0)
    as_pre_migration_13(db)
    r = reconciled(path, ad)
    assert r["fee_sources"] == {"LEGACY": 2} and "reconstructed" in r["fee_gap"]
    assert r["bots"][BOT]["fee_bases"] == ["LEGACY"]


def test_legacy_open_position_partially_then_fully_closed_after_the_migration():
    db, path, ad, eng = paper()
    trade(eng, ad, "b1", Side.BUY, 100.0, qty=2.0)
    as_pre_migration_13(db)                      # open across the migration
    trade(eng, ad, "s1", Side.SELL, 101.0, qty=0.5)
    p = one(path, "SELECT * FROM positions")
    assert p["fee_basis"] == "ADOPTED" and p["status"] != "CLOSED"
    entry_fee = 2 * 100.0 * 1.0005 * 0.001
    assert abs(p["entry_fees"] - entry_fee * 1.5 / 2) < 1e-9                       # the quarter closed is charged already
    ev = one(path, "SELECT price FROM position_events WHERE event_type='FEE_BASIS_ADOPTED'")
    assert abs(ev["price"] - entry_fee) < 1e-9
    trade(eng, ad, "s2", Side.SELL, 99.0, qty=1.5)
    p = one(path, "SELECT * FROM positions")
    assert p["status"] == "CLOSED" and abs(p["entry_fees"]) < 1e-12
    assert abs(10_000 + p["realized_pnl"] - ad.cash) < 1e-9, "after adoption the engine's books alone explain cash"
    r = reconciled(path, ad)
    assert r["fee_sources"] == {"LEGACY": 1, "REPORTED": 2}
    assert streak(path) == 1                                                       # net loss of the whole trade reached the streak


def test_legacy_open_position_fee_only_loss_is_a_loss_after_adoption():
    db, path, ad, eng = paper()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    as_pre_migration_13(db)
    trade(eng, ad, "s1", Side.SELL, 100.15)      # wins before fees only
    assert one(path, "SELECT realized_pnl FROM positions")["realized_pnl"] < 0 and streak(path) == 1
    reconciled(path, ad)


def test_legacy_position_partially_closed_before_the_migration_keeps_history_and_reconciles():
    db, path, ad, eng = paper()
    trade(eng, ad, "b1", Side.BUY, 100.0, qty=2.0)
    trade(eng, ad, "s1", Side.SELL, 101.0, qty=1.0)
    as_pre_migration_13(db)                      # history: one legacy entry and one legacy exit, realized 0 while open
    with db.tx() as c:                           # the old engine had booked the closed half's gross result
        c.execute("UPDATE positions SET realized_pnl=?", (101.0 * 0.9995 - 100.0 * 1.0005,))
    before = one(path, "SELECT realized_pnl FROM positions")["realized_pnl"]
    trade(eng, ad, "s2", Side.SELL, 102.0, qty=1.0)
    p = one(path, "SELECT * FROM positions")
    assert p["status"] == "CLOSED" and p["fee_basis"] == "ADOPTED"
    legacy_exit_fee = 101.0 * 0.9995 * 0.001
    first_half_entry_fee = 100.0 * 1.0005 * 0.001
    assert abs((p["realized_pnl"] - before) - (102.0 * 0.9995 - 100.0 * 1.0005 - 102.0 * 0.9995 * 0.001 - first_half_entry_fee)) < 1e-9
    assert abs(10_000 + p["realized_pnl"] - legacy_exit_fee - first_half_entry_fee - ad.cash) < 1e-9   # those stay outside realized_pnl
    reconciled(path, ad)


def test_legacy_position_without_a_paper_rate_stays_legacy_and_charges_its_new_fees():
    db, _ = tmp_db()
    ps = PositionStore(db)
    with db.tx() as c:
        pid = ps.open_or_add(c, bot_id="b", exchange="fake", environment="LIVE", symbol="ETH/USDT", side="BUY", quantity=1.0, price=100.0,
                             stop_loss=95.0, fee=0.1)
        c.execute("UPDATE positions SET entry_fees=0, fees_included=0, fee_basis='LEGACY' WHERE id=?", (pid,))
        _, pnl, closed = ps.reduce(c, bot_id="b", exchange="fake", environment="LIVE", symbol="ETH/USDT", quantity=1.0, price=101.0,
                                   exchange_confirmed=True, fee=0.2, legacy_fee_rate=None)
        p = c.execute("SELECT fee_basis, fees_charged FROM positions WHERE id=?", (pid,)).fetchone()
    assert closed and abs(pnl - (1.0 - 0.2)) < 1e-12 and p["fee_basis"] == "LEGACY" and abs(p["fees_charged"] - 0.2) < 1e-12


# ------------------------------------------------------------------------------------------------ migration 14 itself
def _db_at(version, path):
    keep = dbmod.MIGRATIONS
    dbmod.MIGRATIONS = [m for m in keep if m[0] <= version]
    try:
        Database(path)
    finally:
        dbmod.MIGRATIONS = keep


def test_migration_14_labels_existing_rows_and_changes_no_recorded_amount():
    path = os.path.join(tempfile.mkdtemp(), "m.db")
    _db_at(13, path)
    c = sqlite3.connect(path)                    # raw writes as the migration-13 engine left them (foreign keys off on a raw connection)
    ts = now_iso()
    pos = [  # id, status, quantity, realized, entry_fees, fees_included
        (1, "CLOSED", 0.0, 0.8, 0.0, 0),         # closed before 13: legacy
        (2, "CLOSED", 0.0, 0.6, 0.0, 1),         # closed after 13: NET, fees 0.1 + 0.1 charged
        (3, "OPEN", 1.0, 0.0, 0.1, 1),           # open after 13: NET, entry fee pending
        (4, "CLOSED", 0.0, 0.7, 0.0, 1),         # NET with a fee-0 fill
        (5, "OPEN", 1.0, 0.9, 0.0, 0),           # legacy, partly closed after 13 with a reported exit fee
    ]
    for pid, st, q, rp, ef, fi in pos:
        c.execute("INSERT INTO positions(id,bot_id,exchange,environment,symbol,side,quantity,average_price,status,realized_pnl,entry_fees,"
                  "fees_included,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (pid, "b", "paper", "PAPER", f"S{pid}", "BUY", q, 100.0, st, rp, ef, fi, ts))
    trades = [(1, "BUY", 0.0), (1, "SELL", 0.0), (2, "BUY", 0.1), (2, "SELL", 0.1), (3, "BUY", 0.1), (4, "BUY", 0.1), (4, "SELL", 0.0),
              (5, "BUY", 0.0), (5, "SELL", 0.1)]
    for i, (pid, side, fee) in enumerate(trades):
        c.execute("INSERT INTO trades(order_id,environment,symbol,side,quantity,price,fee,exchange_trade_id,correlation_id,created_at,position_id) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (i + 1, "PAPER", f"S{pid}", side, 1.0, 100.0, fee, f"x{i}", "c", ts, pid))
    c.commit()
    before = (c.execute("SELECT id, realized_pnl, entry_fees, quantity FROM positions ORDER BY id").fetchall(),
              c.execute("SELECT id, fee, quantity, price FROM trades ORDER BY id").fetchall())
    c.close()
    Database(path)                               # opening it applies migration 14 (checked below by the schema version)
    c = sqlite3.connect(path)
    assert (c.execute("SELECT id, realized_pnl, entry_fees, quantity FROM positions ORDER BY id").fetchall(),
            c.execute("SELECT id, fee, quantity, price FROM trades ORDER BY id").fetchall()) == before
    assert c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] >= 14
    basis = dict(c.execute("SELECT id, fee_basis FROM positions"))
    charged = dict(c.execute("SELECT id, fees_charged FROM positions"))
    src = [r[0] for r in c.execute("SELECT fee_source FROM trades ORDER BY id")]
    assert basis == {1: "LEGACY", 2: "NET", 3: "NET", 4: "NET", 5: "LEGACY"}
    assert charged[1] == 0 and abs(charged[2] - 0.2) < 1e-12 and abs(charged[3]) < 1e-12 and abs(charged[4] - 0.1) < 1e-12 and charged[5] == 0
    assert src == ["LEGACY", "LEGACY", "REPORTED", "REPORTED", "REPORTED", "REPORTED", "ZERO_UNVERIFIED", "LEGACY", "REPORTED"]
    r = L.ledger(L.connect(path))
    assert r["fee_sources"] == {"LEGACY": 3, "REPORTED": 5, "ZERO_UNVERIFIED": 1}
    # position 4's fee-0 fill is not reconstructed: its books stay as recorded
    assert abs(r["bots"]["b"]["net"] - ((0.8 - 0.2) + 0.6 + 0.7)) < 1e-9


# ------------------------------------------------------------------------------------------------ Work 3: venue fee reports
class FeeLive(FakeLive):
    """The LIVE fake, with the order's cumulative fee: `fee_of(order) -> total fee or None`."""
    def __init__(self, mode, fee_of):
        super().__init__(mode)
        self.fee_of = fee_of

    def _order(self, req, status=OrderStatus.FILLED, filled=None):
        o = super()._order(req, status, filled)
        return o.model_copy(update={"fee": self.fee_of(o)})


def live(fee_of, mode="partial", sqlite=False):
    """sqlite=True: always a SQLite file, also in the PostgreSQL CI jobs (for the ledger report, which reads the laptop's SQLite file)."""
    db = Database(os.path.join(tempfile.mkdtemp(), "live.db")) if sqlite else tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    ad = FeeLive(mode, fee_of)
    eng, safety = engine_for(db, ad)
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    return db, ad, eng


def report(db, eng, ad, oid, **upd):
    """Deliver one more exchange update for the order through the legal reconciliation path."""
    cid = eng.orders.get(oid)["client_order_id"]
    ad.store[cid] = ad.store[cid].model_copy(update=upd)
    st = eng.orders.get(oid)["state"]
    if st not in ("UNKNOWN", "RECONCILING"):
        eng.orders.transition(oid, S(st), S.UNKNOWN, "TEST_UPDATE")
    return run(eng.reconcile_order(oid))


def booked(db):
    with db.read() as c:
        return [(r["quantity"], round(r["fee"], 12), r["fee_source"]) for r in c.execute("SELECT quantity, fee, fee_source FROM trades ORDER BY id")]


def audits(db, action):
    with db.read() as c:
        return c.execute("SELECT COUNT(*) FROM audit_log WHERE action=?", (action,)).fetchone()[0]


def test_cumulative_fee_over_partial_fills_and_repeated_responses_is_booked_exactly_once():
    db, ad, eng = live(lambda o: 0.1 * o.filled)
    r = run(eng.execute(decision(qty=2.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert r.state == "PARTIALLY_FILLED" and booked(db) == [(1.0, 0.1, "REPORTED")]
    report(db, eng, ad, r.order_id)                                  # the same response again
    report(db, eng, ad, r.order_id)
    assert booked(db) == [(1.0, 0.1, "REPORTED")]
    report(db, eng, ad, r.order_id, status=OrderStatus.FILLED, filled=2.0, fee=0.2)
    assert booked(db) == [(1.0, 0.1, "REPORTED"), (1.0, 0.1, "REPORTED")]
    with db.read() as c:
        assert abs(c.execute("SELECT entry_fees FROM positions").fetchone()[0] - 0.2) < 1e-12


def test_a_fee_reported_after_its_fill_is_added_once_to_that_fill():
    db, ad, eng = live(lambda o: 0.1 * o.filled)
    r = run(eng.execute(decision(qty=2.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    report(db, eng, ad, r.order_id, fee=0.15)                        # same quantity, corrected total
    report(db, eng, ad, r.order_id, fee=0.15)                        # and the correction repeated
    assert booked(db) == [(1.0, 0.15, "REPORTED")] and audits(db, "FEE_ADJUSTED") == 1
    with db.read() as c:
        assert abs(c.execute("SELECT entry_fees FROM positions").fetchone()[0] - 0.15) < 1e-12


def test_a_late_exit_fee_lowers_realised_pnl_and_daily_pnl():
    db, ad, eng = live(lambda o: 0.1 * o.filled, mode="ok")
    run(eng.execute(decision("buy", qty=2.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    ad.mode = "partial"
    s = run(eng.execute(decision("sell", side=Side.SELL, qty=2.0), bot_id="bot", environment="LIVE", exchange="fake", intent="EXIT"))
    with db.read() as c:
        rp0 = c.execute("SELECT realized_pnl FROM positions").fetchone()[0]
        d0 = c.execute("SELECT daily_realized_pnl FROM risk_state WHERE scope='LIVE'").fetchone()[0]
    report(db, eng, ad, s.order_id, fee=0.13)                        # 0.03 more on the exit fill already booked
    with db.read() as c:
        p = c.execute("SELECT realized_pnl, fees_charged FROM positions").fetchone()
        d1 = c.execute("SELECT daily_realized_pnl FROM risk_state WHERE scope='LIVE'").fetchone()[0]
    assert abs((rp0 - p["realized_pnl"]) - 0.03) < 1e-12 and abs((d0 - d1) - 0.03) < 1e-12


def test_a_lower_total_than_booked_is_audited_and_never_unbooked():
    db, ad, eng = live(lambda o: 0.1 * o.filled)
    r = run(eng.execute(decision(qty=2.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    report(db, eng, ad, r.order_id, fee=0.05)
    assert booked(db) == [(1.0, 0.1, "REPORTED")] and audits(db, "FEE_REPORT_DECREASED") == 1
    report(db, eng, ad, r.order_id, status=OrderStatus.FILLED, filled=2.0, fee=0.2)
    assert booked(db) == [(1.0, 0.1, "REPORTED"), (1.0, 0.1, "REPORTED")]


def test_missing_fee_then_reported_total_books_the_whole_total_on_the_next_fill():
    db, ad, eng = live(lambda o: None)
    r = run(eng.execute(decision(qty=2.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert booked(db) == [(1.0, 0.0, "NOT_REPORTED")]
    report(db, eng, ad, r.order_id, status=OrderStatus.FILLED, filled=2.0, fee=0.2)
    assert booked(db) == [(1.0, 0.0, "NOT_REPORTED"), (1.0, 0.2, "REPORTED")]


def test_ledger_names_unreported_fees_instead_of_inventing_them():
    db, ad, eng = live(lambda o: None, mode="ok", sqlite=True)
    run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert not db.is_pg
    r = L.ledger(L.connect(db.path), environment="LIVE")
    assert r["fee_sources"] == {"NOT_REPORTED": 1} and "reported no fee" in r["fee_gap"]
