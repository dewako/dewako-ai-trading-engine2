"""Paper ledger report and qualification baseline. READ-ONLY: opens the engine database in read-only mode and never writes to it.

Per bot: completed round trips (closed positions), open positions with their stops, realised P&L before fees, fees and the net result.
Fees are the ones the engine records per trade (since the fee fix, migration 13); trades from an older engine have fee 0 and get a
reconstructed fee (quantity x price x fee rate per side), so a database that spans the upgrade still reconciles. Account: paper cash, equity, daily P&L and drawdown from the risk state, each
bot's own loss streak.

Accounting check (the test bot's pass criterion 2), only when nothing is open (cash then holds everything):
    paper cash == initial cash + sum(net realised P&L of closed positions)          to the cent
With open positions the check is DEFERRED, never passed.

FEE GAP (found 1 Dec 2026, fixed by migration 13): before the fix positions.realized_pnl was before fees and trades.fee was 0.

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


def ledger(c: sqlite3.Connection, initial_cash: float = 10_000.0, fee_rate: float = FEE_RATE, environment: str = "PAPER") -> dict:
    """Per bot and per position. A trade's fee is the recorded one (migration 13 on); a trade recorded with fee 0 by an older engine gets
    a reconstructed fee (quantity x price x fee_rate). A position with fees_included has its realized_pnl after fees already; an older one
    is before fees, and its trades' fees are subtracted here."""
    bots = {r["bot_id"]: dict(r) for r in c.execute("SELECT * FROM bots ORDER BY bot_id")}
    new_books = _has_column(c, "positions", "fees_included")
    fi = "p.fees_included" if new_books else "0"
    fee_sql = "CASE WHEN t.fee > 0 THEN t.fee ELSE t.quantity*t.price*? END"
    per: dict[str, dict] = {}
    for bot_id in sorted(set(bots) | {r[0] for r in c.execute("SELECT DISTINCT bot_id FROM positions WHERE environment=?", (environment,))}):
        pos = [dict(r) for r in c.execute(
            f"SELECT p.id, p.symbol, p.side, p.quantity, p.average_price, p.stop_loss, p.status, p.opened_at, p.realized_pnl, {fi} AS fees_included, "
            f"(SELECT COALESCE(SUM({fee_sql}),0) FROM trades t WHERE t.position_id=p.id) AS fees, "
            f"(SELECT COUNT(*) FROM trades t WHERE t.position_id=p.id AND t.fee = 0) AS fees_reconstructed "
            "FROM positions p WHERE p.bot_id=? AND p.environment=? ORDER BY p.id", (fee_rate, bot_id, environment))]
        closed = [p for p in pos if p["status"] == "CLOSED"]
        open_rows = [{k: v for k, v in p.items() if k not in ("fees", "fees_included", "fees_reconstructed")} for p in pos if p["status"] != "CLOSED"]
        net_closed = sum(p["realized_pnl"] if p["fees_included"] else p["realized_pnl"] - p["fees"] for p in closed)
        fees_closed = sum(p["fees"] for p in closed)
        fills = c.execute("SELECT COUNT(*) FROM trades t JOIN orders o ON o.id=t.order_id WHERE o.bot_id=? AND t.environment=?",
                          (bot_id, environment)).fetchone()[0]
        per[bot_id] = dict(
            strategy=f"{bots[bot_id]['strategy_id']} {bots[bot_id]['strategy_version']}" if bot_id in bots else "?",
            enabled=bool(bots[bot_id]["enabled"]) if bot_id in bots else None,
            timeframe=bots.get(bot_id, {}).get("timeframe"), environment=bots.get(bot_id, {}).get("environment"),
            round_trips=len(closed), fills=fills, open_positions=open_rows,
            realized_before_fees=round(net_closed + fees_closed, 6), fees=round(fees_closed, 6), net=round(net_closed, 6),
            fees_reconstructed=sum(p["fees_reconstructed"] for p in pos))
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
    recon = sum(b["fees_reconstructed"] for b in per.values())
    note = ("every fee is as the engine recorded it" if not recon else
            f"{recon} trade(s) from before the fee fix have fee 0: their fees are reconstructed at {fee_rate:.4f} per side")
    return dict(bots=per, loss_streaks=streaks, account=account, accounting_check=check, counts=counts, fee_gap=note)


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
    r = ledger(connect(a.db), a.initial_cash)
    if a.write_baseline:
        if os.path.exists(a.write_baseline):
            print(f"FAILED: {a.write_baseline} exists; a baseline is never overwritten")
            return 2
        if not a.sha:
            print("FAILED: --sha is required for a baseline")
            return 2
        extra = json.load(open(a.extra_json, encoding="utf-8-sig")) if a.extra_json else None
        base = dict(recorded_at_utc=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), git_sha=a.sha, ledger=r, extra=extra)
        with open(a.write_baseline, "x", encoding="utf-8") as f:
            json.dump(base, f, indent=1, default=str)
        print(f"baseline written: {a.write_baseline}")
    print(json.dumps(r, indent=1, default=str) if a.json else text(r))
    return 1 if r["accounting_check"]["result"] == "MISMATCH" else 0


if __name__ == "__main__":
    sys.exit(main())
