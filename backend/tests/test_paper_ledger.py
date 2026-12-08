"""scripts/paper_ledger.py on a ledger written by the REAL Execution Engine and paper exchange (0.1% fee, 0.05% slippage):
the reconstructed fees make cash reconcile to the cent; the engine's own P&L is before fees (the FEE GAP the report documents)."""
import importlib.util
import json
import os

import pytest

from dewako.core.types import Side
from dewako.paper_trading.paper_exchange import PaperAdapter
import tempfile

from dewako.persistence.db import Database
from hardening_helpers import decision, engine_for, run

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
spec = importlib.util.spec_from_file_location("paper_ledger", os.path.join(ROOT, "scripts", "paper_ledger.py"))
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)



def trade(eng, ad, sid, side, price, qty=1.0, bot="plumbing-test"):
    ad.set_price("ETH/USDT", price)
    ask = price * 1.0005
    d = decision(sid, side=side, qty=qty, symbol="ETH/USDT", strategy="Plumbing Test", version="0.1", entry_price=ask if side is Side.BUY else price)
    r = run(eng.execute(d, bot_id=bot, environment="PAPER", exchange="paper", intent="ENTRY" if side is Side.BUY else "EXIT"))
    assert r.outcome == "EXECUTED", r


def setup_engine():
    path = os.path.join(tempfile.mkdtemp(), "t.db")     # always SQLite, also in the PostgreSQL CI jobs: the report reads the laptop's SQLite file
    db = Database(path)
    from dewako.risk.state import RiskStateStore
    RiskStateStore(db).init_scope("PAPER", 10_000.0)
    ad = PaperAdapter()
    eng, _ = engine_for(db, ad, exchange="paper")
    return db, path, ad, eng


def test_round_trips_reconcile_to_the_cent_and_the_engine_pnl_is_before_fees():
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    trade(eng, ad, "s1", Side.SELL, 101.0)          # wins before fees
    trade(eng, ad, "b2", Side.BUY, 100.0)
    trade(eng, ad, "s2", Side.SELL, 100.1)          # wins before fees, loses after them
    r = L.ledger(L.connect(path))
    b = r["bots"]["plumbing-test"]
    assert b["round_trips"] == 2 and b["fills"] == 4 and b["open_positions"] == []
    assert r["accounting_check"]["result"] == "OK", r["accounting_check"]
    assert abs(r["accounting_check"]["cash"] - ad.cash) < 1e-5            # the report rounds to 6 decimals
    assert b["fees"] > 0.39 and b["realized_before_fees"] > b["net"]       # the gap: about 0.1% x 4 fills of ~100
    assert abs((10_000 + b["net"]) - ad.cash) < 0.01


def test_open_position_defers_the_check_and_shows_the_stop():
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    r = L.ledger(L.connect(path))
    assert r["accounting_check"]["result"] == "DEFERRED"
    (p,) = r["bots"]["plumbing-test"]["open_positions"]
    assert p["stop_loss"] == 95.0 and p["status"] == "OPEN"
    assert "stop 95.0" in L.text(r)


def test_a_cash_change_the_ledger_cannot_explain_is_a_mismatch(tmp_path):
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    trade(eng, ad, "s1", Side.SELL, 101.0)
    with db.tx() as c:
        c.execute("UPDATE paper_accounts SET cash=cash+5")       # money from nowhere
    r = L.ledger(L.connect(path))
    assert r["accounting_check"]["result"] == "MISMATCH" and round(r["accounting_check"]["difference"], 2) == 5.0
    assert L.main(["--db", path]) == 1


def test_the_report_never_writes_to_the_database():
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    c = L.connect(path)
    with pytest.raises(Exception):
        c.execute("UPDATE paper_accounts SET cash=0")


def test_baseline_is_written_once_and_never_overwritten(tmp_path):
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    extra = tmp_path / "api.json"
    extra.write_text(json.dumps({"bots": [{"bot_id": "plumbing-test"}]}))
    out = tmp_path / "baseline.json"
    assert L.main(["--db", path, "--write-baseline", str(out), "--sha", "abc123", "--extra-json", str(extra)]) == 0
    b = json.loads(out.read_text())
    assert b["git_sha"] == "abc123" and b["extra"]["bots"][0]["bot_id"] == "plumbing-test" and b["recorded_at_utc"].endswith("+00:00")
    assert b["ledger"]["counts"]["trades"] == 1
    before = out.read_text()
    assert L.main(["--db", path, "--write-baseline", str(out), "--sha", "abc123"]) == 2
    assert out.read_text() == before
    assert L.main(["--db", path, "--write-baseline", str(tmp_path / "b2.json")]) == 2          # no SHA, no baseline
