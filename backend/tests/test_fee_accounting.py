"""Phase 5 accounting review (Dec 2026): fee provenance, legacy positions across migrations 13/14, cumulative and late fee reports.

Every scenario runs through the real Execution Engine (paper exchange, or the scriptable LIVE fake for venue fee reports) and checks
the books against cash where the venue is paper:   paper cash == 10,000 + sum(net result of closed positions)   to the cent.
"""
import importlib.util
import json
import math
import os
import re
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone

import pytest

from pydantic import ValidationError

from dewako.core.types import Order, OrderStatus, Side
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


def _adoptions(path):
    return rows(path, "SELECT price FROM position_events WHERE event_type='FEE_BASIS_ADOPTED'")


def _last_trade(path):
    return one(path, "SELECT MAX(id) AS m FROM trades")["m"]


def _entry_fees_charged(path, history_until):
    """Entry fees charged against realised P&L by the fills after `history_until` (a trade id): fees_charged minus their exit fees."""
    p = one(path, "SELECT fees_charged FROM positions")
    exit_fees = sum(t["fee"] for t in rows(path, "SELECT fee FROM trades WHERE side='SELL' AND id > ?", history_until))
    return p["fees_charged"] - exit_fees


def test_adoption_after_legacy_partial_exits_charges_only_the_remaining_share_once():
    """Case 2 of the owner's 14 Dec review: entry fees of quantity already sold before migration 13 are never charged again, however
    many fills follow the adoption."""
    db, path, ad, eng = paper()
    trade(eng, ad, "b1", Side.BUY, 100.0, qty=3.0)
    trade(eng, ad, "s1", Side.SELL, 101.0, qty=1.0)
    trade(eng, ad, "s2", Side.SELL, 102.0, qty=1.0)
    buy = one(path, "SELECT price FROM trades WHERE side='BUY'")["price"]
    sold_gross = sum((t["price"] - buy) * t["quantity"] for t in rows(path, "SELECT price, quantity FROM trades WHERE side='SELL'"))
    as_pre_migration_13(db)                      # two legacy partial exits; 1 of 3 units still open
    with db.tx() as c:                           # the old engine had booked the closed units' gross result
        c.execute("UPDATE positions SET realized_pnl=?", (sold_gross,))
    history = _last_trade(path)
    legacy_entry_fee = 3 * buy * 0.001
    trade(eng, ad, "b2", Side.BUY, 104.0, qty=1.0)                      # the adoption happens on this add
    (ev,) = _adoptions(path)
    assert abs(ev["price"] - legacy_entry_fee / 3) < 1e-12, "only the open unit's share of the legacy entry fee is adopted"
    add_fee = one(path, "SELECT fee FROM trades WHERE id=?", history + 1)["fee"]
    assert abs(one(path, "SELECT entry_fees FROM positions")["entry_fees"] - (legacy_entry_fee / 3 + add_fee)) < 1e-12
    pending = legacy_entry_fee / 3 + add_fee                             # entry fees of the 2 units open after the add
    for sid, price, qty, left in (("s3", 105.0, 0.5, 1.5), ("s4", 99.0, 0.5, 1.0), ("s5", 103.0, 1.0, 0.0)):
        trade(eng, ad, sid, Side.SELL, price, qty=qty)
        assert len(_adoptions(path)) == 1, f"adopted again on {sid}"
        assert abs(_entry_fees_charged(path, history) - pending * (2 - left) / 2) < 1e-9, f"{sid} charges its own share only"
    p = one(path, "SELECT * FROM positions")
    assert p["status"] == "CLOSED" and p["fee_basis"] == "ADOPTED" and abs(p["entry_fees"]) < 1e-12
    assert abs(_entry_fees_charged(path, history) - (legacy_entry_fee / 3 + add_fee)) < 1e-9, "no entry fee is charged twice or left out"
    r = reconciled(path, ad)
    assert r["fee_sources"] == {"LEGACY": 3, "REPORTED": 4}


def test_legacy_partial_exit_between_migrations_13_and_14_is_not_charged_again():
    """Case 2, second form: the migration-13 engine on main closed part of a legacy position gross (no entry share, exit fee only on the
    trade). Adoption after migration 14 must charge the open quantity's share of the legacy entry fee and nothing for the part sold."""
    db, path, ad, eng = paper()
    trade(eng, ad, "b1", Side.BUY, 100.0, qty=2.0)
    as_pre_migration_13(db)
    buy = one(path, "SELECT price FROM trades WHERE side='BUY'")["price"]
    trade(eng, ad, "s1", Side.SELL, 101.0, qty=0.5)
    with db.tx() as c:                           # rewrite this exit to what main's engine wrote for a legacy position (positions.py on
        s = c.execute("SELECT price FROM trades WHERE side='SELL'").fetchone()[0]          # main: gross P&L, entry_fees untouched)
        c.execute("UPDATE positions SET realized_pnl=?, entry_fees=0, fees_charged=0, fees_included=0, fee_basis='LEGACY'",
                  ((s - buy) * 0.5,))
        c.execute("DELETE FROM position_events WHERE event_type='FEE_BASIS_ADOPTED'")
        assert c.execute("SELECT fee_source FROM trades WHERE side='SELL'").fetchone()[0] == "REPORTED"   # as migration 14 labels it
    assert _adoptions(path) == []
    history = _last_trade(path)              # the exit between the migrations is history: main's engine charged nothing for it
    legacy_entry_fee = 2 * buy * 0.001
    trade(eng, ad, "s2", Side.SELL, 103.0, qty=0.5)                      # adoption happens here
    (ev,) = _adoptions(path)
    assert abs(ev["price"] - legacy_entry_fee * 1.5 / 2) < 1e-12, "the quarter sold between the migrations is not charged again"
    trade(eng, ad, "b2", Side.BUY, 98.0, qty=1.0)
    add_fee = one(path, "SELECT fee FROM trades WHERE side='BUY' ORDER BY id DESC LIMIT 1")["fee"]
    trade(eng, ad, "s3", Side.SELL, 99.0, qty=2.0)
    p = one(path, "SELECT * FROM positions")
    assert p["status"] == "CLOSED" and len(_adoptions(path)) == 1 and abs(p["entry_fees"]) < 1e-12
    assert abs(_entry_fees_charged(path, history) - (legacy_entry_fee * 1.5 / 2 + add_fee)) < 1e-9
    r = reconciled(path, ad)
    assert r["fee_sources"] == {"LEGACY": 1, "REPORTED": 4}


def test_an_add_between_migrations_13_and_14_is_not_adopted_as_legacy():
    """Case 2, third form: main's engine added a legacy position's later entry fee to entry_fees (positions.py on main: an add does
    entry_fees+=fee whatever fees_included says; an exit is gross and leaves entry_fees alone). Adoption counts only the LEGACY entries;
    the add's fee is already in entry_fees and must not be charged a second time."""
    db, path, ad, eng = paper()
    trade(eng, ad, "b1", Side.BUY, 100.0, qty=2.0)
    trade(eng, ad, "b2", Side.BUY, 104.0, qty=1.0)
    trade(eng, ad, "s1", Side.SELL, 101.0, qty=1.0)
    t = rows(path, "SELECT id, side, quantity, price, fee FROM trades ORDER BY id")
    avg = (t[0]["quantity"] * t[0]["price"] + t[1]["quantity"] * t[1]["price"]) / 3
    with db.tx() as c:                           # the books as main's engine left them: b1 before migration 13, b2 and s1 after it
        c.execute("UPDATE trades SET fee=0, fee_source='LEGACY' WHERE id=?", (t[0]["id"],))
        c.execute("UPDATE positions SET realized_pnl=?, entry_fees=?, fees_charged=0, fees_included=0, fee_basis='LEGACY'",
                  ((t[2]["price"] - avg) * 1.0, t[1]["fee"]))
    history = _last_trade(path)
    legacy_entry_fee = t[0]["quantity"] * t[0]["price"] * 0.001
    trade(eng, ad, "s2", Side.SELL, 102.0, qty=1.0)                      # adoption happens here, with 2 of 3 entry units open
    (ev,) = _adoptions(path)
    assert abs(ev["price"] - legacy_entry_fee * 2 / 3) < 1e-12, "the add bought after migration 13 is not legacy"
    trade(eng, ad, "s3", Side.SELL, 99.0, qty=1.0)
    p = one(path, "SELECT * FROM positions")
    assert p["status"] == "CLOSED" and len(_adoptions(path)) == 1 and abs(p["entry_fees"]) < 1e-12
    assert abs(_entry_fees_charged(path, history) - (legacy_entry_fee * 2 / 3 + t[1]["fee"])) < 1e-9, "the add's fee is charged once"
    r = reconciled(path, ad)
    assert r["fee_sources"] == {"LEGACY": 1, "REPORTED": 4}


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
    c = sqlite3.connect(path)                    # raw writes as the engines left them (foreign keys off on a raw connection)
    new = now_iso()                              # after migration 13 was applied
    old = "2026-11-01T00:00:00+00:00"            # before it
    assert old < c.execute("SELECT applied_at FROM schema_version WHERE version=13").fetchone()[0] <= new
    pos = [  # id, status, quantity, realized, entry_fees, fees_included
        (1, "CLOSED", 0.0, 0.8, 0.0, 0),         # closed before 13: legacy
        (2, "CLOSED", 0.0, 0.6, 0.0, 1),         # closed after 13: NET, fees 0.1 + 0.1 charged
        (3, "OPEN", 1.0, 0.0, 0.1, 1),           # open after 13: NET, entry fee pending
        (4, "CLOSED", 0.0, 0.7, 0.0, 1),         # NET with a fee-0 fill
        (5, "OPEN", 1.0, 0.9, 0.0, 0),           # legacy, partly closed after 13 with a reported exit fee
        (6, "CLOSED", 0.0, 0.5, 0.0, 0),         # legacy, closed after 13 by a fill recorded with fee 0 (zero-fee or unreported)
    ]
    for pid, st, q, rp, ef, fi in pos:
        c.execute("INSERT INTO positions(id,bot_id,exchange,environment,symbol,side,quantity,average_price,status,realized_pnl,entry_fees,"
                  "fees_included,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (pid, "b", "paper", "PAPER", f"S{pid}", "BUY", q, 100.0, st, rp, ef, fi, new))
    trades = [(1, "BUY", 0.0, old), (1, "SELL", 0.0, old), (2, "BUY", 0.1, new), (2, "SELL", 0.1, new), (3, "BUY", 0.1, new),
              (4, "BUY", 0.1, new), (4, "SELL", 0.0, new), (5, "BUY", 0.0, old), (5, "SELL", 0.1, new), (6, "BUY", 0.0, old), (6, "SELL", 0.0, new)]
    for i, (pid, side, fee, when) in enumerate(trades):
        c.execute("INSERT INTO trades(order_id,environment,symbol,side,quantity,price,fee,exchange_trade_id,correlation_id,created_at,position_id) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (i + 1, "PAPER", f"S{pid}", side, 1.0, 100.0, fee, f"x{i}", "c", when, pid))
    c.commit()
    before = (c.execute("SELECT id, realized_pnl, entry_fees, quantity FROM positions ORDER BY id").fetchall(),
              c.execute("SELECT id, fee, quantity, price FROM trades ORDER BY id").fetchall())
    c.close()
    expected_sources = {"LEGACY": 4, "REPORTED": 5, "ZERO_UNVERIFIED": 2}
    expected_net = (0.8 - 0.2) + 0.6 + 0.7 + (0.5 - 0.1)       # position 6: only its pre-13 entry fee is reconstructed
    pre = L.ledger(L.connect(path))                             # the ledger on the migration-13 database (its fallback rule)
    assert pre["fee_sources"] == expected_sources and abs(pre["bots"]["b"]["net"] - expected_net) < 1e-9
    Database(path)                               # opening it applies migration 14 (checked below by the schema version)
    c = sqlite3.connect(path)
    assert (c.execute("SELECT id, realized_pnl, entry_fees, quantity FROM positions ORDER BY id").fetchall(),
            c.execute("SELECT id, fee, quantity, price FROM trades ORDER BY id").fetchall()) == before
    assert c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0] >= 14
    basis = dict(c.execute("SELECT id, fee_basis FROM positions"))
    charged = dict(c.execute("SELECT id, fees_charged FROM positions"))
    src = [r[0] for r in c.execute("SELECT fee_source FROM trades ORDER BY id")]
    assert basis == {1: "LEGACY", 2: "NET", 3: "NET", 4: "NET", 5: "LEGACY", 6: "LEGACY"}
    assert charged[1] == 0 and abs(charged[2] - 0.2) < 1e-12 and abs(charged[3]) < 1e-12 and abs(charged[4] - 0.1) < 1e-12
    assert charged[5] == 0 and charged[6] == 0
    assert src == ["LEGACY", "LEGACY", "REPORTED", "REPORTED", "REPORTED", "REPORTED", "ZERO_UNVERIFIED", "LEGACY", "REPORTED",
                   "LEGACY", "ZERO_UNVERIFIED"]
    r = L.ledger(L.connect(path))
    assert r["fee_sources"] == expected_sources
    # the fee-0 fills recorded after migration 13 (positions 4 and 6) are not given an invented fee
    assert abs(r["bots"]["b"]["net"] - expected_net) < 1e-9


def test_a_zero_fee_fill_after_migration_13_on_a_legacy_position_keeps_its_zero():
    """Case 1 of the owner's 14 Dec review, through the migration: a legacy position closed after migration 13 by a zero-fee fill."""
    path = os.path.join(tempfile.mkdtemp(), "z.db")
    _db_at(13, path)
    c = sqlite3.connect(path)
    c.execute("INSERT INTO positions(id,bot_id,exchange,environment,symbol,side,quantity,average_price,status,realized_pnl,entry_fees,"
              "fees_included,updated_at) VALUES (1,'b','paper','PAPER','S','BUY',0,100.0,'CLOSED',1.0,0,0,?)", (now_iso(),))
    for i, (side, when) in enumerate((("BUY", "2026-11-01T00:00:00+00:00"), ("SELL", now_iso()))):
        c.execute("INSERT INTO trades(order_id,environment,symbol,side,quantity,price,fee,exchange_trade_id,correlation_id,created_at,position_id) "
                  "VALUES (?,?,'S',?,1.0,100.0,0,?,?,?,1)", (i + 1, "PAPER", side, f"z{i}", "c", when))
    c.commit()
    c.close()
    Database(path)
    src = [r[0] for r in sqlite3.connect(path).execute("SELECT fee_source FROM trades ORDER BY id")]
    assert src == ["LEGACY", "ZERO_UNVERIFIED"]
    r = L.ledger(L.connect(path))
    assert abs(r["bots"]["b"]["net"] - (1.0 - 100.0 * 0.001)) < 1e-12   # only the pre-13 entry fee is reconstructed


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


# ------------------------------------------------------------------------------------------------ invalid fee reports (14 Dec review, case 3)
@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings")   # a str fee pushed past validation, on purpose
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), -0.1, -1e-12, True, False, "0.1"])
def test_an_invalid_fee_report_books_the_fill_and_no_fee(bad):
    db, ad, eng = live(lambda o: bad, mode="ok")
    r = run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert r.outcome == "EXECUTED" and r.state == "FILLED"
    assert booked(db) == [(1.0, 0.0, "INVALID_REPORT")] and audits(db, "FEE_REPORT_INVALID") == 1
    assert audits(db, "FEE_REPORT_DECREASED") == 0
    with db.read() as c:
        p = c.execute("SELECT quantity, entry_fees FROM positions").fetchone()
    assert p["quantity"] == 1.0 and p["entry_fees"] == 0.0


def test_an_explicit_zero_fee_is_a_reported_zero():
    db, ad, eng = live(lambda o: 0.0, mode="ok")
    run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert booked(db) == [(1.0, 0.0, "REPORTED")] and audits(db, "FEE_REPORT_INVALID") == 0


def test_an_invalid_late_report_changes_nothing_and_a_valid_total_after_it_is_booked_whole():
    db, ad, eng = live(lambda o: 0.1 * o.filled)
    r = run(eng.execute(decision(qty=2.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    for bad in (float("nan"), float("inf"), -5.0):
        report(db, eng, ad, r.order_id, fee=bad)                     # no new quantity: would have been a late fee
    assert booked(db) == [(1.0, 0.1, "REPORTED")] and audits(db, "FEE_REPORT_INVALID") == 3
    assert audits(db, "FEE_ADJUSTED") == 0 and audits(db, "FEE_REPORT_DECREASED") == 0
    with db.read() as c:
        assert abs(c.execute("SELECT entry_fees FROM positions").fetchone()[0] - 0.1) < 1e-12
    report(db, eng, ad, r.order_id, status=OrderStatus.FILLED, filled=2.0, fee=0.2)
    assert booked(db) == [(1.0, 0.1, "REPORTED"), (1.0, 0.1, "REPORTED")]


def test_an_invalid_report_on_a_new_fill_then_a_valid_total_books_the_whole_total():
    fees = iter([float("nan")])
    db, ad, eng = live(lambda o: next(fees, None))
    r = run(eng.execute(decision(qty=2.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert booked(db) == [(1.0, 0.0, "INVALID_REPORT")]
    report(db, eng, ad, r.order_id, status=OrderStatus.FILLED, filled=2.0, fee=0.2)
    assert booked(db) == [(1.0, 0.0, "INVALID_REPORT"), (1.0, 0.2, "REPORTED")]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -0.01, None, "0.1", True, False])
def test_the_position_store_refuses_an_invalid_fee(bad):
    db, _ = tmp_db()
    ps = PositionStore(db)
    kw = dict(bot_id="b", exchange="fake", environment="LIVE", symbol="ETH/USDT")
    with db.tx() as c:
        pid = ps.open_or_add(c, side="BUY", quantity=1.0, price=100.0, stop_loss=95.0, fee=0.0, **kw)    # explicit zero is accepted
        with pytest.raises(ValueError):
            ps.open_or_add(c, side="BUY", quantity=1.0, price=100.0, stop_loss=95.0, fee=bad, **kw)
        with pytest.raises(ValueError):
            ps.reduce(c, quantity=0.5, price=101.0, exchange_confirmed=True, fee=bad, **kw)
        p = c.execute("SELECT quantity, entry_fees, realized_pnl FROM positions WHERE id=?", (pid,)).fetchone()
    assert (p["quantity"], p["entry_fees"], p["realized_pnl"]) == (1.0, 0.0, 0.0)


def test_ledger_names_invalid_fee_reports():
    db, ad, eng = live(lambda o: float("nan"), mode="ok", sqlite=True)
    run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    r = L.ledger(L.connect(db.path), environment="LIVE")
    assert r["fee_sources"] == {"INVALID_REPORT": 1}
    assert "negative, NaN, infinite or non-numeric fee: booked as 0, real fee unknown" in r["fee_gap"], r["fee_gap"]


# ------------------------------------------------------------------------------------------------ 14 Dec review, second round
def _fees(db):
    with db.read() as c:
        return c.execute("SELECT COALESCE(SUM(fee),0) FROM trades").fetchone()[0]


def test_audit_keeps_the_invalid_value_as_received():
    db, ad, eng = live(lambda o: True, mode="ok")
    run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    with db.read() as c:
        meta = c.execute("SELECT metadata FROM audit_log WHERE action='FEE_REPORT_INVALID'").fetchone()[0]
    assert "True" in str(meta) and booked(db) == [(1.0, 0.0, "INVALID_REPORT")]


def test_an_explicit_negative_zero_is_booked_as_a_plain_zero():
    db, ad, eng = live(lambda o: -0.0, mode="ok")
    run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    with db.read() as c:
        fee, src = c.execute("SELECT fee, fee_source FROM trades").fetchone()
    assert (fee, src) == (0.0, "REPORTED") and math.copysign(1.0, fee) == 1.0


@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings")   # a str fee pushed past validation, on purpose
def test_invalid_reports_between_valid_ones_leave_the_cumulative_total_intact():
    """Case 1: valid 0.1 on fill 1, an invalid total with fill 2, then the valid total 0.2 without new quantity: the missing 0.1 is booked
    once (on fill 2); repeating it or sending invalid ones changes nothing; the final fill books only its own part of the total."""
    db, ad, eng = live(lambda o: 0.1 * o.filled)
    r = run(eng.execute(decision(qty=4.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert booked(db) == [(2.0, 0.2, "REPORTED")]
    report(db, eng, ad, r.order_id, filled=3.0, fee=float("nan"))                  # fill 2 arrives with a NaN total
    assert booked(db) == [(2.0, 0.2, "REPORTED"), (1.0, 0.0, "INVALID_REPORT")]
    report(db, eng, ad, r.order_id, fee=0.3)                                         # the valid total, no new quantity
    assert booked(db) == [(2.0, 0.2, "REPORTED"), (1.0, 0.1, "REPORTED")] and audits(db, "FEE_ADJUSTED") == 1
    for again in (0.3, float("inf"), True, -1.0, "0.3", 0.3):
        report(db, eng, ad, r.order_id, fee=again)
    assert booked(db) == [(2.0, 0.2, "REPORTED"), (1.0, 0.1, "REPORTED")] and audits(db, "FEE_ADJUSTED") == 1
    assert audits(db, "FEE_REPORT_INVALID") == 5 and audits(db, "FEE_REPORT_DECREASED") == 0
    report(db, eng, ad, r.order_id, status=OrderStatus.FILLED, filled=4.0, fee=0.4)
    assert booked(db) == [(2.0, 0.2, "REPORTED"), (1.0, 0.1, "REPORTED"), (1.0, 0.1, "REPORTED")]
    with db.read() as c:
        assert abs(c.execute("SELECT entry_fees FROM positions").fetchone()[0] - 0.4) < 1e-12


def test_an_invalid_report_is_not_taken_as_the_new_total():
    """Case 1: after invalid reports the comparison base is still what is booked, so a lower valid total is a decrease (audited, not
    un-booked) and an equal one books nothing."""
    db, ad, eng = live(lambda o: 0.1 * o.filled)
    r = run(eng.execute(decision(qty=2.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    for bad in (float("nan"), -0.1, float("-inf")):
        report(db, eng, ad, r.order_id, fee=bad)
    report(db, eng, ad, r.order_id, fee=0.1)
    assert booked(db) == [(1.0, 0.1, "REPORTED")] and audits(db, "FEE_ADJUSTED") == 0
    report(db, eng, ad, r.order_id, fee=0.05)
    assert booked(db) == [(1.0, 0.1, "REPORTED")] and audits(db, "FEE_REPORT_DECREASED") == 1


def test_invalid_reports_on_every_fill_then_one_valid_total_books_it_once():
    db, ad, eng = live(lambda o: float("nan"))
    r = run(eng.execute(decision(qty=4.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    report(db, eng, ad, r.order_id, filled=3.0, fee=float("inf"))
    assert booked(db) == [(2.0, 0.0, "INVALID_REPORT"), (1.0, 0.0, "INVALID_REPORT")] and _fees(db) == 0
    report(db, eng, ad, r.order_id, fee=0.3)                                         # the whole total, late: onto the last fill
    report(db, eng, ad, r.order_id, fee=0.3)
    assert booked(db) == [(2.0, 0.0, "INVALID_REPORT"), (1.0, 0.3, "REPORTED")] and abs(_fees(db) - 0.3) < 1e-12
    report(db, eng, ad, r.order_id, status=OrderStatus.FILLED, filled=4.0, fee=0.4)
    assert booked(db)[-1] == (1.0, 0.1, "REPORTED") and abs(_fees(db) - 0.4) < 1e-12


def test_an_invalid_exit_report_then_a_valid_total_lowers_pnl_once():
    """The exit's fill 1 comes with a NaN total, a -inf report follows, and the valid total of both fills comes with fill 2: realised P&L
    is the gross result minus every fee exactly once. (LIVE has no equity source, so the engine blocks trading after a LIVE close
    instead of recording daily P&L: by design, unrelated to fees; the paper tests check daily P&L.)"""
    db, ad, eng = live(lambda o: 0.1 * o.filled, mode="ok")
    run(eng.execute(decision("buy", qty=2.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    ad.mode, ad.fee_of = "partial", (lambda o: float("nan"))
    s = run(eng.execute(decision("sell", side=Side.SELL, qty=2.0), bot_id="bot", environment="LIVE", exchange="fake", intent="EXIT"))
    report(db, eng, ad, s.order_id, fee=float("-inf"))
    report(db, eng, ad, s.order_id, status=OrderStatus.FILLED, filled=2.0, fee=0.26)     # fill 2 with the valid total of both
    with db.read() as c:
        p = c.execute("SELECT realized_pnl, fees_charged, entry_fees, status FROM positions").fetchone()
        sells = [tuple(r) for r in c.execute("SELECT fee, fee_source FROM trades WHERE side='SELL' ORDER BY id")]
        gross = c.execute("SELECT SUM(CASE WHEN side='SELL' THEN quantity*price ELSE -quantity*price END) FROM trades").fetchone()[0]
    assert sells == [(0.0, "INVALID_REPORT"), (0.26, "REPORTED")] and p["status"] == "CLOSED" and abs(p["entry_fees"]) < 1e-12
    assert abs(p["realized_pnl"] - (gross - 0.2 - 0.26)) < 1e-9 and abs(p["fees_charged"] - 0.46) < 1e-12
    assert abs(_fees(db) - 0.46) < 1e-12 and audits(db, "FEE_REPORT_INVALID") == 2


def test_ledger_tells_covered_invalid_fills_from_unknown_ones():
    db, ad, eng = live(lambda o: float("nan"), sqlite=True)
    a = run(eng.execute(decision("a", qty=2.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    report(db, eng, ad, a.order_id, status=OrderStatus.FILLED, filled=2.0, fee=0.2)  # covered: the valid total 0.2 comes on fill 2
    ad.mode = "ok"
    run(eng.execute(decision("b", qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))  # not covered
    r = L.ledger(L.connect(db.path), environment="LIVE")
    assert r["fee_sources"] == {"INVALID_REPORT": 2, "REPORTED": 1}
    assert "2 trade(s) whose venue reported a negative, NaN, infinite or non-numeric fee: booked as 0; 1 of them inside a later valid " \
           "total of the same order, booked on a later fill; 1 real fee unknown" in r["fee_gap"], r["fee_gap"]


# ------------------------------------------------------------------------------------------------ INVALID_REPORT and the schema
def test_invalid_report_is_stored_on_this_database_without_any_constraint_in_the_way():
    """Runs on PostgreSQL in the PostgreSQL CI jobs (tmp_db): the value goes through the real schema there."""
    db, ad, eng = live(lambda o: float("nan"), mode="ok")
    run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert booked(db) == [(1.0, 0.0, "INVALID_REPORT")]
    with db.read() as c:
        if db.is_pg:
            checks = [r[0] for r in c.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'trades'::regclass")]
        else:
            checks = [c.execute("SELECT sql FROM sqlite_master WHERE name='trades'").fetchone()[0]]
    assert checks and not any(re.search(r"CHECK\s*\([^)]*fee_source", x, re.I) for x in checks), checks


def test_migration_14_never_writes_invalid_report_and_keeps_the_ledger_rule_in_step():
    import inspect
    from dewako.persistence import migrations as M
    (sql,) = [m[2] for m in M.MIGRATIONS if m[0] == 14]
    assert "INVALID_REPORT" not in sql and not any("INVALID_REPORT" in x for v in M.MIGRATION_EXTRA[14].values() for x in v)
    assert L.AFTER_13_SQLITE == M.AFTER_13_SQLITE
    assert "INVALID_REPORT" in inspect.getsource(L.ledger)


# ------------------------------------------------------------------------------------------------ migration 13's applied_at
def test_migration_13_applied_at_is_a_utc_instant_on_this_database():
    db, _ = tmp_db()
    with db.read() as c:
        if db.is_pg:                      # TIMESTAMPTZ: PostgreSQL itself says it is an instant within minutes of now, kept to microseconds
            typ, age, us = c.execute(
                "SELECT pg_typeof(applied_at)::text, EXTRACT(EPOCH FROM (now() - applied_at)), "
                "EXTRACT(MICROSECONDS FROM applied_at)::bigint % 1000000 FROM schema_version WHERE version = 13").fetchone()
            assert typ == "timestamp with time zone" and abs(float(age)) < 600, (typ, age)
            assert c.execute("SELECT data_type FROM information_schema.columns WHERE table_schema=current_schema() "
                             "AND table_name='trades' AND column_name='created_at'").fetchone()[0] == "timestamp with time zone"
        else:                             # text from now_iso(): UTC, microseconds
            v = c.execute("SELECT applied_at FROM schema_version WHERE version = 13").fetchone()[0]
            assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{6})?\+00:00", v), v
            t = datetime.fromisoformat(v)
            assert t.utcoffset() == timedelta(0) and abs((datetime.now(timezone.utc) - t).total_seconds()) < 600


A13 = "2026-12-13T20:23:09.188085+00:00"
# (created_at, label after migration 14) on both databases: microsecond neighbours, the exact instant, offsets that sort the wrong way as text
BOTH = [("2026-12-13T20:23:09.188084+00:00", "LEGACY"), (A13, "ZERO_UNVERIFIED"), ("2026-12-13T20:23:09.188086+00:00", "ZERO_UNVERIFIED"),
        ("2026-12-13T22:00:00+04:00", "LEGACY"),          # 18:00 UTC: after A13 as text, before it in time
        ("2026-12-14T01:00:00+04:00", "ZERO_UNVERIFIED")]
# text forms that only SQLite can hold
SQLITE_ONLY = [("2026-12-13 21:00:00", "ZERO_UNVERIFIED"),     # space form: before A13 as text, after it in time
               ("2026-12-13T20:23:09.5Z", "ZERO_UNVERIFIED"),
               ("2026-12-13T20:23:09+00:00", "LEGACY"),        # no fraction
               ("2026-12-13T20:23:09.1877+00:00", "LEGACY"),   # same millisecond, earlier: julianday() alone would call it later
               ("not a date", "LEGACY")]                       # unreadable: the conservative side


def test_the_after_migration_13_rule_on_this_database():
    """The exact statement migration 14 runs on this database (SQLite locally, PostgreSQL in the PostgreSQL CI jobs), on real trade rows."""
    from dewako.persistence import migrations as M
    db, ad, eng = live(lambda o: 0.0)
    cases = BOTH + ([] if db.is_pg else SQLITE_ONLY)
    k = len(cases) - 1                    # the fake fills half the order first, then each report adds 1: k + 1 trades
    r = run(eng.execute(decision(qty=2.0 * k, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    for n in range(k + 1, 2 * k + 1):
        report(db, eng, ad, r.order_id, filled=float(n))
    with db.tx() as c:
        ids = [x[0] for x in c.execute("SELECT id FROM trades ORDER BY id")]
        assert len(ids) == len(cases)
        c.execute("UPDATE schema_version SET applied_at=? WHERE version=13", (A13,))
        for tid, (when, _) in zip(ids, cases):
            c.execute("UPDATE trades SET created_at=?, fee=0, fee_source='LEGACY' WHERE id=?", (when, tid))
        for stmt in M.MIGRATION_EXTRA[14]["postgres" if db.is_pg else "sqlite"]:
            c.execute(stmt)
        got = [x[0] for x in c.execute("SELECT fee_source FROM trades ORDER BY id")]
    assert got == [label for _, label in cases], list(zip(cases, got))


def test_ledger_fallback_applies_the_same_rule_to_a_migration_13_database():
    path = os.path.join(tempfile.mkdtemp(), "f.db")
    _db_at(13, path)
    c = sqlite3.connect(path)
    c.execute("UPDATE schema_version SET applied_at=? WHERE version=13", (A13,))
    c.execute("INSERT INTO positions(id,bot_id,exchange,environment,symbol,side,quantity,average_price,status,realized_pnl,entry_fees,"
              "fees_included,updated_at) VALUES (1,'b','paper','PAPER','S','BUY',0,100.0,'CLOSED',0,0,0,?)", (A13,))
    cases = BOTH + SQLITE_ONLY
    for i, (when, _) in enumerate(cases):
        c.execute("INSERT INTO trades(order_id,environment,symbol,side,quantity,price,fee,exchange_trade_id,correlation_id,created_at,position_id) "
                  "VALUES (?,'PAPER','S','BUY',1.0,100.0,0,?,'c',?,1)", (i + 1, f"x{i}", when))
    c.commit()
    c.close()
    want = {}
    for _, label in cases:
        want[label] = want.get(label, 0) + 1
    assert L.ledger(L.connect(path))["fee_sources"] == want


def test_ledger_net_does_not_invent_a_fee_for_an_invalid_report():
    """INVALID_REPORT is booked as 0 and not reconstructed: for a closed position the ledger's net is the engine's realised P&L."""
    db, ad, eng = live(lambda o: 0.1 * o.filled, mode="ok", sqlite=True)
    run(eng.execute(decision("buy", qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    ad.fee_of = lambda o: float("nan")
    run(eng.execute(decision("sell", side=Side.SELL, qty=1.0), bot_id="bot", environment="LIVE", exchange="fake", intent="EXIT"))
    with db.read() as c:
        p = c.execute("SELECT realized_pnl, fees_charged, status FROM positions").fetchone()
    assert p["status"] == "CLOSED" and abs(p["fees_charged"] - 0.1) < 1e-12
    r = L.ledger(L.connect(db.path), environment="LIVE")
    assert r["fee_sources"] == {"INVALID_REPORT": 1, "REPORTED": 1}
    assert abs(r["bots"]["bot"]["net"] - p["realized_pnl"]) < 1e-12 and abs(r["bots"]["bot"]["fees"] - 0.1) < 1e-12


# ------------------------------------------------------------------------------------------------ Order.fee: booleans (owner decision, 14 Dec)
_ORDER = dict(exchange_order_id="x", client_order_id="c", symbol="ETH/USDT", side="BUY", type="MARKET", quantity=1.0, status="FILLED")


@pytest.mark.parametrize("v", [True, False])
def test_the_order_model_rejects_a_boolean_fee_before_numeric_conversion(v):
    with pytest.raises(ValidationError) as e:
        Order(**_ORDER, fee=v)
    (err,) = e.value.errors()
    assert err["loc"] == ("fee",) and "not a boolean" in err["msg"] and err["input"] is v
    with pytest.raises(ValidationError, match="not a boolean"):                       # the same from a venue's JSON
        Order.model_validate_json(json.dumps({**_ORDER, "fee": v}))


@pytest.mark.parametrize("v, want", [(0, 0.0), (0.0, 0.0), ("0", 0.0), (0.1, 0.1), ("0.25", 0.25), (3, 3.0), (None, None)])
def test_the_order_model_still_accepts_numeric_fees_and_null(v, want):
    assert Order(**_ORDER, fee=v).fee == want
    assert Order.model_validate_json(json.dumps({**_ORDER, "fee": v})).fee == want


@pytest.mark.parametrize("v", [float("nan"), float("inf"), -0.1])
def test_numeric_but_invalid_fees_pass_the_model_and_are_left_to_the_engine(v):
    """Kept on purpose: the engine books these as INVALID_REPORT and audits them (tested above), with the fill."""
    f = Order(**_ORDER, fee=v).fee
    assert f == v or (f != f and v != v)


class BoolFeeVenue(FeeLive):
    """A venue whose response carries a boolean fee, parsed the real way (model validation, not model_copy)."""
    def _order(self, req, status=OrderStatus.FILLED, filled=None):
        o = super()._order(req, status, filled)
        return Order.model_validate({**o.model_dump(), "fee": True})


@pytest.mark.parametrize("mode", ["ok", "partial"])
def test_a_boolean_fee_from_a_venue_books_nothing_and_blocks_trading(mode):
    db = tmp_db()[0]
    RiskStateStore(db).init_scope("LIVE", 100_000.0)
    ad = BoolFeeVenue(mode, lambda o: 0.1)
    eng, safety = engine_for(db, ad)
    eng.exchange_ids["fake"] = make_live_ready(db, safety)
    r = run(eng.execute(decision(qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert r.outcome == "FAILED"
    with db.read() as c:
        assert c.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == 0
        why = c.execute("SELECT metadata FROM audit_log WHERE action='ORDER_UNKNOWN'").fetchone()[0]
    assert "fee must be a number or null, not a boolean" in str(why)                  # the reason is in the audit log
    assert audits(db, "RECONCILIATION_FAILED") == 1
    r2 = run(eng.execute(decision("next", qty=1.0, entry_price=FAKE_LIVE_ASK), bot_id="bot", environment="LIVE", exchange="fake"))
    assert r2.outcome == "BLOCKED"                                                      # until a human reconciles the order
