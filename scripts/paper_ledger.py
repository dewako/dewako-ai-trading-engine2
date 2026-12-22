"""Paper ledger report and qualification baseline. READ-ONLY: opens the engine database in read-only mode and never writes to it.

Per bot: completed round trips (closed positions), open positions with their stops, realised P&L before fees, fees and the net result.
Fees are the ones the engine records per trade. Only trades marked fee_source LEGACY (written before migration 13 with fee 0 although
the paper wallet was charged) get a reconstructed fee (quantity x price x fee rate per side); a recorded 0 is otherwise a real 0. Account: paper cash, equity, daily P&L and drawdown from the risk state, each
bot's own loss streak.

Accounting check (the test bot's pass criterion 2), only when nothing is open (cash then holds everything):
    paper cash == initial cash + sum(net result of closed positions)                to the cent
    net result of a position = realized_pnl - (its trades' fees - fees_charged)
With open positions the check is DEFERRED, never passed.

FEE GAP (found 1 Dec 2026; PR #47, migration 13; provenance and legacy handling: migration 14). Before migration 13
positions.realized_pnl was before fees and trades.fee was 0.

usage:
  python scripts/paper_ledger.py --db <paper-state>/dewako_trading.db [--json]
  python scripts/paper_ledger.py --db ... --write-baseline FILE --sha <git sha> [--extra-json FILE]   (refuses to overwrite)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import sys

FEE_RATE = 0.001
CENT = 0.01


def connect(path: str) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{path.replace(os.sep, '/')}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def _has_column(c, table: str, col: str) -> bool:
    return any(r[1] == col for r in c.execute(f"PRAGMA table_info({table})"))


# A fee-0 trade written at or after migration 13 was applied is not LEGACY: the same rule as migration 14 on SQLite
# (dewako.persistence.migrations.AFTER_13_SQLITE; a test keeps the two identical). This script imports nothing from the engine.
_APPLIED_13 = "(SELECT applied_at FROM schema_version WHERE version = 13)"
AFTER_13_SQLITE = (f"(julianday({{col}}) > julianday({_APPLIED_13}) OR "
                   f"(julianday({{col}}) = julianday({_APPLIED_13}) AND {{col}} >= {_APPLIED_13}))")


def ledger(c: sqlite3.Connection, initial_cash: float = 10_000.0, fee_rate: float = FEE_RATE, environment: str = "PAPER") -> dict:
    """Per bot and per position. A trade's fee is the recorded one, whatever its amount (a recorded 0 is a real 0), except a trade
    whose fee_source is LEGACY (written before migration 13 with fee 0 although the paper wallet was charged): only that one gets a
    reconstructed fee, quantity x price x fee_rate. A closed position's net result is
        realized_pnl - (its trades' fees - fees_charged)
    where fees_charged is what the engine already put inside realized_pnl, so the formula holds for NET, ADOPTED and LEGACY books.
    A database from before migration 14 has no fee_source / fees_charged: they are derived from fees_included as migration 14 does."""
    bots = {r["bot_id"]: dict(r) for r in c.execute("SELECT * FROM bots ORDER BY bot_id")}
    has13 = _has_column(c, "positions", "fees_included")
    has14 = _has_column(c, "trades", "fee_source")
    if has14:
        src = "t.fee_source"
    elif has13:
        src = ("CASE WHEN t.fee > 0 THEN 'REPORTED' WHEN (SELECT fees_included FROM positions WHERE id=t.position_id) = 1 "
               "THEN 'ZERO_UNVERIFIED' WHEN " + AFTER_13_SQLITE.format(col="t.created_at") + " "
               "THEN 'ZERO_UNVERIFIED' ELSE 'LEGACY' END")
    else:
        src = "CASE WHEN t.fee > 0 THEN 'REPORTED' ELSE 'LEGACY' END"
    eff = f"CASE WHEN ({src}) = 'LEGACY' THEN t.quantity*t.price*? ELSE t.fee END"
    charged = ("p.fees_charged" if has14 else
               "CASE WHEN p.fees_included = 1 THEN (SELECT COALESCE(SUM(t2.fee),0) FROM trades t2 WHERE t2.position_id=p.id) - p.entry_fees ELSE 0 END"
               if has13 else "0")
    basis = "p.fee_basis" if has14 else ("CASE WHEN p.fees_included = 1 THEN 'NET' ELSE 'LEGACY' END" if has13 else "'LEGACY'")
    per: dict[str, dict] = {}
    sources: dict[str, int] = {}
    for r in c.execute(f"SELECT ({src}) AS s, COUNT(*) AS n FROM trades t WHERE t.environment=? GROUP BY 1", (environment,)):
        sources[r["s"] or "NONE"] = r["n"]
    for bot_id in sorted(set(bots) | {r[0] for r in c.execute("SELECT DISTINCT bot_id FROM positions WHERE environment=?", (environment,))}):
        pos = [dict(r) for r in c.execute(
            f"SELECT p.id, p.symbol, p.side, p.quantity, p.average_price, p.stop_loss, p.status, p.opened_at, p.realized_pnl, "
            f"({basis}) AS fee_basis, ({charged}) AS fees_charged, "
            f"(SELECT COALESCE(SUM({eff}),0) FROM trades t WHERE t.position_id=p.id) AS fees "
            "FROM positions p WHERE p.bot_id=? AND p.environment=? ORDER BY p.id", (fee_rate, bot_id, environment))]
        closed = [p for p in pos if p["status"] == "CLOSED"]
        open_rows = [{k: v for k, v in p.items() if k not in ("fees", "fees_charged")} for p in pos if p["status"] != "CLOSED"]
        net_closed = sum(p["realized_pnl"] - (p["fees"] - p["fees_charged"]) for p in closed)
        fees_closed = sum(p["fees"] for p in closed)
        fills = c.execute("SELECT COUNT(*) FROM trades t JOIN orders o ON o.id=t.order_id WHERE o.bot_id=? AND t.environment=?",
                          (bot_id, environment)).fetchone()[0]
        per[bot_id] = dict(
            strategy=f"{bots[bot_id]['strategy_id']} {bots[bot_id]['strategy_version']}" if bot_id in bots else "?",
            enabled=bool(bots[bot_id]["enabled"]) if bot_id in bots else None,
            timeframe=bots.get(bot_id, {}).get("timeframe"), environment=bots.get(bot_id, {}).get("environment"),
            round_trips=len(closed), fills=fills, open_positions=open_rows,
            realized_before_fees=round(net_closed + fees_closed, 6), fees=round(fees_closed, 6), net=round(net_closed, 6),
            fee_bases=sorted({p["fee_basis"] for p in pos}))
    streaks = {r["bot_id"]: dict(consecutive_losses=r["consecutive_losses"], last_loss_at=r["last_loss_at"])
               for r in _rows(c, "SELECT * FROM bot_risk_state")}
    cash_row = c.execute("SELECT cash, updated_at, bot_id FROM paper_accounts ORDER BY updated_at DESC LIMIT 1").fetchone()
    cash = cash_row["cash"] if cash_row else initial_cash
    rs = c.execute("SELECT * FROM risk_state WHERE scope=?", (environment,)).fetchone()
    account = dict(cash=round(cash, 6), cash_updated_at=cash_row["updated_at"] if cash_row else None)
    if rs:
        account.update(equity=rs["current_equity"], day=rs["day"],
                       daily_pnl_pct=round(100 * (rs["current_equity"] - rs["day_start_equity"]) / rs["day_start_equity"], 3),
                       drawdown_pct=round(100 * (rs["peak_equity"] - rs["current_equity"]) / rs["peak_equity"], 3))
    any_open = any(b["open_positions"] for b in per.values())
    expected = initial_cash + sum(b["net"] for b in per.values())
    if any_open:
        check = dict(result="DEFERRED", why="positions are open: cash does not hold their value yet")
    else:
        diff = cash - expected
        check = dict(result="OK" if abs(diff) < CENT else "MISMATCH", cash=round(cash, 6), expected=round(expected, 6), difference=round(diff, 6))
    counts = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("orders", "trades", "positions")}
    notes = []
    if sources.get("LEGACY"):
        notes.append(f"{sources['LEGACY']} trade(s) from before migration 13: fee reconstructed at {fee_rate:.4f} per side")
    for src_name, what in (("NOT_REPORTED", "reported no fee"), ("INVALID_REPORT", "reported a negative, NaN, infinite or non-numeric fee")):
        if sources.get(src_name):
            notes.append(f"{sources[src_name]} trade(s) whose venue {what}: booked as 0" + _covered(c, src_name, environment, has14))
    if sources.get("ZERO_UNVERIFIED"):
        notes.append(f"{sources['ZERO_UNVERIFIED']} trade(s) with fee 0 recorded after migration 13 and before 14: a reported zero or a missing report")
    note = "; ".join(notes) or "every fee is as the venue reported it"
    return dict(bots=per, loss_streaks=streaks, account=account, accounting_check=check, counts=counts, fee_sources=sources, fee_gap=note)


def baseline_blockers(c: sqlite3.Connection) -> list[str]:
    """Why a qualification baseline may not be written: any open incident, or a reconciliation scope that is not HEALTHY. The preflight
    says the same; this stops a direct --write-baseline as well. Unreadable state blocks too."""
    try:
        out = [f"incident {r['id']} {r['severity']} {r['kind']} is open"
               for r in c.execute("SELECT id, kind, severity FROM incidents WHERE status='OPEN' ORDER BY id")]
        out += [f"reconciliation scope {r['scope']} is {r['state']}"
                for r in c.execute("SELECT scope, state FROM reconciliation_state WHERE state<>'HEALTHY' ORDER BY scope")]
    except sqlite3.OperationalError as e:
        return [f"incidents and reconciliation state could not be read ({e})"]
    return out


def accounting_blockers(c: sqlite3.Connection, report: dict, initial_cash: float, fee_rate: float = FEE_RATE) -> list[str]:
    """Why the books do not allow a baseline. The cash check above is DEFERRED while a position is open, so the engine's full
    consistency check (orders, trades, positions, reservations, cash) runs as well. A check that cannot run blocks."""
    ch = report["accounting_check"]
    out = [f"accounting check MISMATCH (difference {ch['difference']:+.4f})"] if ch["result"] == "MISMATCH" else []
    try:
        backend = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend")
        if backend not in sys.path:
            sys.path.insert(0, backend)
        from dewako.reconciliation.manual import accounting_problems
        out += accounting_problems(c, initial_cash=initial_cash, fee_rate=fee_rate)
    except Exception as e:
        out.append(f"the books could not be checked ({type(e).__name__}: {e})")
    return out


def write_new(path: str, content: str) -> None:
    """Create `path` with all of `content` or not at all; an existing file is never replaced."""
    tmp = f"{path}.{os.getpid()}.partial"
    try:
        with open(tmp, "x", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, path)          # fails if `path` exists
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _covered(c: sqlite3.Connection, src_name: str, environment: str, has14: bool) -> str:
    """The venue reports an order's cumulative fee: a later valid report for the same order books what was not booked, on a later fill.
    Such a trade's fee is then known (it is inside the order's total); only the others are really unknown."""
    if not has14:
        return ", real fee unknown"
    known = c.execute("SELECT COUNT(*) FROM trades t WHERE t.environment=? AND t.fee_source=? AND EXISTS (SELECT 1 FROM trades u "
                      "WHERE u.order_id=t.order_id AND u.id>t.id AND u.fee_source='REPORTED')", (environment, src_name)).fetchone()[0]
    total = c.execute("SELECT COUNT(*) FROM trades WHERE environment=? AND fee_source=?", (environment, src_name)).fetchone()[0]
    if known == 0:
        return ", real fee unknown"
    return f"; {known} of them inside a later valid total of the same order, booked on a later fill; {total - known} real fee unknown"


def _rows(c, q):
    try:
        return list(c.execute(q))
    except sqlite3.OperationalError:        # a database from before migration 12 has no bot_risk_state
        return []


def text(r: dict) -> str:
    out = []
    a = r["account"]
    out.append(f"account: cash {a['cash']:.2f}" + (f" | equity {a['equity']:.2f} | today {a['daily_pnl_pct']:+.2f}% (limit -3%) | "
                                                     f"drawdown {a['drawdown_pct']:.2f}% (limit 10%)" if "equity" in a else ""))
    for bot_id, b in r["bots"].items():
        s = r["loss_streaks"].get(bot_id, {})
        out.append(f"bot {bot_id}: {b['strategy']} {b['timeframe']} {b['environment']} enabled={b['enabled']} | round trips {b['round_trips']} | "
                   f"fills {b['fills']} | P&L before fees {b['realized_before_fees']:+.2f}, fees {b['fees']:.2f}, net {b['net']:+.2f} | "
                   f"loss streak {s.get('consecutive_losses', 0)}")
        for p in b["open_positions"]:
            out.append(f"    open: #{p['id']} {p['side']} {p['quantity']:g} {p['symbol']} @ {p['average_price']} stop {p['stop_loss']} ({p['status']}, since {p['opened_at']})")
            if p["stop_loss"] is None:
                out.append("    !! an open position without a stop")
    ch = r["accounting_check"]
    out.append("accounting check: " + (f"{ch['result']} (cash {ch['cash']:.2f}, expected {ch['expected']:.2f}, difference {ch['difference']:+.4f})"
                                       if ch["result"] != "DEFERRED" else f"DEFERRED ({ch['why']})"))
    out.append(f"counts: {r['counts']}")
    out.append(f"note: {r['fee_gap']}")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Read-only paper ledger report and qualification baseline")
    ap.add_argument("--db", required=True)
    ap.add_argument("--initial-cash", type=float, default=10_000.0)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--write-baseline")
    ap.add_argument("--sha", default="")
    ap.add_argument("--extra-json", help="a JSON file whose content is stored under 'extra' in the baseline (bots, limits, health from the API)")
    a = ap.parse_args(argv)
    if not os.path.exists(a.db):
        print(f"FAILED: no database at {a.db}")
        return 2
    c = connect(a.db)
    r = ledger(c, a.initial_cash)
    if a.write_baseline:
        blockers = baseline_blockers(c) + accounting_blockers(c, r, a.initial_cash)
        if blockers:
            print("FAILED: the qualification baseline was not written: " + "; ".join(blockers))
            return 2
        if os.path.exists(a.write_baseline):
            print(f"FAILED: {a.write_baseline} exists; a baseline is never overwritten")
            return 2
        if not a.sha:
            print("FAILED: --sha is required for a baseline")
            return 2
        extra = json.load(open(a.extra_json, encoding="utf-8-sig")) if a.extra_json else None
        base = dict(recorded_at_utc=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), git_sha=a.sha, ledger=r, extra=extra)
        write_new(a.write_baseline, json.dumps(base, indent=1, default=str))
        print(f"baseline written: {a.write_baseline}")
    print(json.dumps(r, indent=1, default=str) if a.json else text(r))
    return 1 if r["accounting_check"]["result"] == "MISMATCH" else 0


if __name__ == "__main__":
    sys.exit(main())
