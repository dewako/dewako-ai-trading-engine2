"""scripts/paper_ledger.py on a ledger written by the REAL Execution Engine and paper exchange (0.1% fee, 0.05% slippage):
since the fee fix (migration 13) the engine records every fee and books realised P&L after fees, so cash reconciles to the cent from the
engine's own books; older rows (fee 0, P&L before fees) are still reconciled by reconstructing their fees."""
import importlib.util
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

import dewako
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


def _rows(path, q, *a):
    import sqlite3
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    return [dict(r) for r in c.execute(q, a)]


def test_the_engine_records_fees_and_books_pnl_after_fees_to_the_cent():
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    trade(eng, ad, "s1", Side.SELL, 101.0)          # wins after fees too
    trade(eng, ad, "b2", Side.BUY, 100.0)
    trade(eng, ad, "s2", Side.SELL, 100.1)          # wins before fees, loses after them
    fees = [t["fee"] for t in _rows(path, "SELECT fee FROM trades ORDER BY id")]
    assert len(fees) == 4 and all(f > 0.099 for f in fees), fees            # 0.1% of ~100 on every fill
    pos = _rows(path, "SELECT realized_pnl, entry_fees, fees_included FROM positions ORDER BY id")
    assert [p["fees_included"] for p in pos] == [1, 1] and all(abs(p["entry_fees"]) < 1e-12 for p in pos)
    assert pos[0]["realized_pnl"] > 0 > pos[1]["realized_pnl"]
    assert abs(10_000 + sum(p["realized_pnl"] for p in pos) - ad.cash) < 1e-9, "engine books alone must explain paper cash"
    r = L.ledger(L.connect(path))
    b = r["bots"]["plumbing-test"]
    assert b["round_trips"] == 2 and b["fills"] == 4 and r["fee_sources"] == {"REPORTED": 4}
    assert r["accounting_check"]["result"] == "OK", r["accounting_check"]
    assert abs(b["fees"] - sum(fees)) < 1e-6 and abs(b["net"] - sum(p["realized_pnl"] for p in pos)) < 1e-6
    assert "every fee is as the venue reported it" in L.text(r)


def test_a_trade_that_loses_only_its_fees_counts_as_a_loss_for_the_streak():
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    trade(eng, ad, "s1", Side.SELL, 100.1)          # +0.1 before fees, about -0.2 after
    (st,) = _rows(path, "SELECT consecutive_losses FROM bot_risk_state WHERE bot_id='plumbing-test'")
    assert st["consecutive_losses"] == 1
    trade(eng, ad, "b2", Side.BUY, 100.0)
    trade(eng, ad, "s2", Side.SELL, 102.0)          # a real win resets it
    (st,) = _rows(path, "SELECT consecutive_losses FROM bot_risk_state WHERE bot_id='plumbing-test'")
    assert st["consecutive_losses"] == 0


def test_partial_exits_share_the_entry_fee_and_the_total_is_exact():
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0, qty=2.0)
    trade(eng, ad, "s1", Side.SELL, 101.0, qty=0.5)
    (p,) = _rows(path, "SELECT realized_pnl, entry_fees, status FROM positions")
    assert p["status"] != "CLOSED" and 0 < p["entry_fees"] < 2 * 100.05 * 0.001     # three quarters of the entry fee still to charge
    trade(eng, ad, "s2", Side.SELL, 99.0, qty=1.5)
    (p,) = _rows(path, "SELECT realized_pnl, entry_fees, status FROM positions")
    assert p["status"] == "CLOSED" and abs(p["entry_fees"]) < 1e-12
    assert abs(10_000 + p["realized_pnl"] - ad.cash) < 1e-9


def test_rows_from_before_the_fix_are_still_reconciled(tmp_path):
    """A database that spans the upgrade: a closed position booked the old way (fees not in P&L, trade fee 0)."""
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    trade(eng, ad, "s1", Side.SELL, 101.0)
    with db.tx() as c:                                # rewrite the books as the old engine wrote them
        gross = (101.0 * 0.9995 - 100.0 * 1.0005) * 1.0
        c.execute("UPDATE positions SET realized_pnl=?, fees_included=0, fee_basis='LEGACY', fees_charged=0", (gross,))
        c.execute("UPDATE trades SET fee=0, fee_source='LEGACY'")      # as migration 14 labels them
    r = L.ledger(L.connect(path))
    assert r["fee_sources"] == {"LEGACY": 2}
    assert r["accounting_check"]["result"] == "OK", r["accounting_check"]
    assert "reconstructed" in L.text(r)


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


def _incident(db, severity, status="OPEN"):
    with db.tx() as c:
        c.execute("INSERT INTO incidents(kind,severity,scope,detail,status,created_at) VALUES (?,?,?,?,?,?)",
                  ("ORDER_UNRESOLVED", severity, "PAPER:paper", "x", status, "2026-12-22T00:00:00+00:00"))


def _flag(db, state):
    with db.tx() as c:
        c.execute("INSERT INTO reconciliation_state(scope,state,reason,updated_at) VALUES (?,?,?,?)",
                  ("orders", state, "x", "2026-12-22T00:00:00+00:00"))


@pytest.mark.parametrize("block,expected", [
    (lambda db: _incident(db, "CRITICAL"), "CRITICAL ORDER_UNRESOLVED is open"),
    (lambda db: _incident(db, "HIGH"), "HIGH ORDER_UNRESOLVED is open"),
    (lambda db: _flag(db, "RECONCILIATION_REQUIRED"), "scope orders is RECONCILIATION_REQUIRED"),
    (lambda db: _flag(db, "FAILED"), "scope orders is FAILED"),
    (lambda db: _flag(db, "RECONCILING"), "scope orders is RECONCILING"),
])
def test_no_baseline_with_an_unresolved_reconciliation_issue(tmp_path, capsys, block, expected):
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    block(db)
    out = tmp_path / "baseline.json"
    assert L.main(["--db", path, "--write-baseline", str(out), "--sha", "abc123"]) == 2
    assert list(tmp_path.iterdir()) == [] and expected in capsys.readouterr().out      # no baseline and no partial file
    assert L.main(["--db", path]) == 0                                  # the read-only report still works


@pytest.mark.parametrize("allow", [lambda db: _incident(db, "HIGH", "RESOLVED"), lambda db: _incident(db, "CRITICAL", "RESOLVED"),
                                   lambda db: _flag(db, "HEALTHY")])
def test_a_baseline_is_still_written_without_an_open_issue(tmp_path, allow):
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    allow(db)
    out = tmp_path / "baseline.json"
    assert L.main(["--db", path, "--write-baseline", str(out), "--sha", "abc123"]) == 0 and out.exists()


def test_unreadable_reconciliation_state_blocks_the_baseline(tmp_path):
    db, path, ad, eng = setup_engine()
    with db.tx() as c:
        c.execute("DROP TABLE reconciliation_state")
    assert "could not be read" in L.baseline_blockers(L.connect(path))[0]


def test_the_preflight_database_probe_reports_incident_severity_and_raised_flags():
    """Runs the Python code embedded in the PowerShell preflight against a real schema; the verdict itself is in the ps1 self-test."""
    db, path, ad, eng = setup_engine()
    _incident(db, "CRITICAL")
    _flag(db, "RECONCILIATION_REQUIRED")
    src = (pathlib.Path(__file__).resolve().parents[2] / "scripts" / "windows" / "dewako_paper.ps1").read_text(encoding="utf-8-sig")
    block = src[src.index('$probe = "import sqlite3'):]
    code = "".join(re.findall(r'"([^"]*)"', block[:block.index("$out =")]))
    r = subprocess.run([sys.executable, "-I", "-c", code, path], capture_output=True, text=True, check=True)
    j = json.loads(r.stdout)
    assert [(i["severity"], i["kind"]) for i in j["incidents"]] == [("CRITICAL", "ORDER_UNRESOLVED")]
    assert j["scopes"] == [{"scope": "orders", "state": "RECONCILIATION_REQUIRED"}]


@pytest.mark.parametrize("open_position", [False, True])
@pytest.mark.parametrize("sql", [
    "UPDATE paper_accounts SET cash=cash+5",
    "UPDATE positions SET quantity=quantity+1",
    "UPDATE orders SET filled=filled/2",
    "UPDATE trades SET position_id=NULL",
    "DELETE FROM paper_accounts",
])
def test_no_baseline_on_any_accounting_mismatch(tmp_path, capsys, sql, open_position):
    """With a position open the ledger's own cash check is DEFERRED; the baseline must still be refused."""
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    if not open_position:
        trade(eng, ad, "s1", Side.SELL, 101.0)
    with db.tx() as c:
        c.execute(sql)
    out = tmp_path / "baseline.json"
    assert L.main(["--db", path, "--write-baseline", str(out), "--sha", "abc123"]) == 2
    assert list(tmp_path.iterdir()) == []
    assert "the qualification baseline was not written" in capsys.readouterr().out


def test_a_consistent_book_with_an_open_position_still_gets_a_baseline(tmp_path):
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    out = tmp_path / "baseline.json"
    assert L.main(["--db", path, "--write-baseline", str(out), "--sha", "abc123"]) == 0
    assert list(tmp_path.iterdir()) == [out]


@pytest.mark.parametrize("step", ["fsync", "link"])
def test_a_failed_write_leaves_no_baseline_and_no_partial_file(tmp_path, monkeypatch, step):
    def fail(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(L.os, step, fail)
    with pytest.raises(OSError):
        L.write_new(str(tmp_path / "baseline.json"), "{}")
    assert list(tmp_path.iterdir()) == []


def test_the_direct_command_works_in_a_fresh_interpreter(tmp_path):
    """The script finds the engine's consistency check by itself, as it must when the PowerShell script runs it.
    The repository layout (scripts/ next to backend/) is built here: the Docker test image keeps the backend elsewhere."""
    db, path, ad, eng = setup_engine()
    trade(eng, ad, "b1", Side.BUY, 100.0)
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    script = repo / "scripts" / "paper_ledger.py"
    shutil.copy(pathlib.Path(L.__file__), script)
    shutil.copytree(pathlib.Path(dewako.__file__).parent, repo / "backend" / "dewako", ignore=shutil.ignore_patterns("__pycache__"))
    out = tmp_path / "baseline.json"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    r = subprocess.run([sys.executable, str(script), "--db", path, "--write-baseline", str(out), "--sha", "abc123"],
                       capture_output=True, text=True, env=env, cwd=tmp_path)
    assert r.returncode == 0 and out.exists(), r.stdout + r.stderr
