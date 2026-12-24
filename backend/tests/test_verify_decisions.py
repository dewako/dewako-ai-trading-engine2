"""scripts/verify_decisions.py: decision matching between the live paper bot's log and the backtest code, on synthetic candles.
The log lines below use the exact format of the owner's engine logs (copied from the 13-29 Nov 2026 paper run)."""
import datetime as dt
import importlib.util
import json
import os

from dewako.persistence.db import Database

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
spec = importlib.util.spec_from_file_location("verify_decisions", os.path.join(ROOT, "scripts", "verify_decisions.py"))
V = importlib.util.module_from_spec(spec)
spec.loader.exec_module(V)

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 1, 1, tzinfo=UTC)
H4 = dt.timedelta(hours=4)


def rows_flat_then_breakout(n=1300, breakout_at=None):
    """Kline rows: a slow uptrend (so close > 1200-bar average), flat highs, then one breakout candle at index `breakout_at`."""
    out = []
    for i in range(n):
        px = 1000 + i * 0.1
        h, c = px + 5, px
        if breakout_at is not None and i == breakout_at:
            c, h = px + 50, px + 60
        out.append([int((T0 + i * H4).timestamp() * 1000), str(px), str(h), str(px - 5), str(c), "1"])
    return out


def line(bar, outcome, detail="no setup", at="2026-11-29 20:00:17,176"):
    d = f" ({detail})" if detail else ""
    return f"{at} INFO dewako.bots: bot dewako-eth-paper bar {bar.isoformat()}: {outcome}{d}\n"


def write_log(tmp_path, lines, name="engine-20261128-154459.log"):
    p = tmp_path / name
    p.write_text("".join(lines))
    return str(p)


def test_parses_the_real_log_format(tmp_path):
    real = ("2026-11-29 20:00:17,176 INFO dewako.bots: bot dewako-eth-paper bar 2026-11-29T12:00:00+00:00: NO_SIGNAL (no setup)\n"
            "2026-11-27 21:50:17,569 ERROR dewako.workers: worker bot_runner failed (OperationalError), consecutive failures 1\n"
            "2026-11-25 00:14:43,983 INFO dewako.bots: bot other-bot bar 2026-11-24T16:00:00+00:00: NO_SIGNAL (no setup)\n")
    got = V.parse_logs([write_log(tmp_path, [real])], "dewako-eth-paper")
    assert list(got) == [dt.datetime(2026, 11, 29, 12, tzinfo=UTC)]
    assert got[dt.datetime(2026, 11, 29, 12, tzinfo=UTC)] == [("2026-11-29 20:00:17", "NO_SIGNAL", "no setup")]


def test_every_flat_candle_matches():
    rows = rows_flat_then_breakout()
    cs = V.to_candles(rows)
    logged = {cs[i].t: [("x", "NO_SIGNAL", "no setup")] for i in range(1250, 1260)}
    out, counts = V.verify(logged, cs, "ETH/USDT", books=V.Books())
    assert counts == {"MATCH": 10}


def test_a_breakout_the_bot_traded_matches_and_one_it_missed_is_a_mismatch():
    rows = rows_flat_then_breakout(breakout_at=1255)
    cs = V.to_candles(rows)
    assert V.strategy_says(cs[:1256], "ETH/USDT") is True and V.independent(cs[:1256])[0] is True
    traded = {cs[i].t: [("2025-01-01 00:00:00", "EXECUTED" if i == 1255 else "NO_SIGNAL", "" if i == 1255 else "no setup")] for i in range(1250, 1258)}
    sid = V.decision_ids(cs[1255], "ETH/USDT")[0]                      # the bot records every signal, its stop and its order
    order = dict(id=1, side="BUY", state="FILLED", quantity=1.0, filled=1.0, at=cs[1255].t + V.H4)
    record = V.Books(signals={sid: "Dewako ETH"}, orders={sid: [order]}, stops={sid: V.strategy_stop(cs[46:1256], "ETH/USDT")})
    assert V.verify(traded, cs, "ETH/USDT", books=record)[1] == {"MATCH": 8}
    ignored = {cs[i].t: [("x", "NO_SIGNAL", "no setup")] for i in range(1250, 1258)}
    out, counts = V.verify(ignored, cs, "ETH/USDT", books=V.Books())
    assert counts == {"MATCH": 7, "MISMATCH": 1}
    assert [r[0] for r in out if r[1] == "MISMATCH"] == [cs[1255].t]


def test_a_signal_the_backtest_does_not_see_is_a_mismatch():
    cs = V.to_candles(rows_flat_then_breakout())
    logged = {cs[1252].t: [("x", "RISK_REJECTED", "daily loss limit")]}
    assert V.verify(logged, cs, "ETH/USDT", books=V.Books())[1] == {"MISMATCH": 1}


def test_missing_candles_are_reported_as_missed():
    """The 27-28 Nov freeze: four closed candles were never logged."""
    cs = V.to_candles(rows_flat_then_breakout())
    logged = {cs[i].t: [("x", "NO_SIGNAL", "no setup")] for i in (1250, 1251, 1256, 1257)}
    out, counts = V.verify(logged, cs, "ETH/USDT", books=V.Books())
    assert counts == {"MATCH": 4, "MISSED": 4}


def test_errors_are_not_evaluated_and_a_later_relog_counts():
    cs = V.to_candles(rows_flat_then_breakout())
    logged = {cs[1250].t: [("a", "ERROR", "ConnectError")],
              cs[1251].t: [("a", "ERROR", "ConnectError"), ("b", "NO_SIGNAL", "no setup")]}
    assert V.verify(logged, cs, "ETH/USDT", books=V.Books())[1] == {"NOT_EVALUATED": 1, "MATCH": 1}


def test_an_open_position_is_compared_with_the_exit_rule():
    """Replaces a test that fed "position open; entries are not stacked", a line the bot never writes while holding."""
    cs = V.to_candles(rows_flat_then_breakout())
    bought = V.Books(positions=[(1, cs[1251].t, None)])
    at = (cs[1252].t + H4 + dt.timedelta(seconds=17)).strftime("%Y-%m-%d %H:%M:%S")
    rows, counts = V.verify({cs[1252].t: [(at, "NO_SIGNAL", "no setup")]}, cs, "ETH/USDT", books=bought, log_utc_offset=0)
    assert counts == {"MATCH": 1} and rows[0][3] == "hold" and rows[0][8] is True


def test_too_little_history_is_a_mismatch_not_a_match():
    cs = V.to_candles(rows_flat_then_breakout(n=1100))
    logged = {cs[1050].t: [("x", "NO_SIGNAL", "no setup")]}
    assert V.verify(logged, cs, "ETH/USDT", books=V.Books())[1] == {"MISMATCH": 1}


def test_main_end_to_end_offline(tmp_path, capsys):
    rows = rows_flat_then_breakout(breakout_at=1255)
    cs = V.to_candles(rows)
    lines = [line(cs[i].t, "NO_SIGNAL") for i in range(1250, 1255)] + [line(cs[1255].t, "NO_SIGNAL")]
    write_log(tmp_path, lines)
    (tmp_path / "engine-x.out.log").write_text("ignored\n")
    kj = tmp_path / "k.json"
    kj.write_text(json.dumps(rows))
    Database(str(tmp_path / "books.db"))                              # the schema, with no positions, orders or signals
    Database.close_all_idle()
    rc = V.main(["--logs", str(tmp_path), "--candles-json", str(kj), "--db", str(tmp_path / "books.db")])
    out = capsys.readouterr().out
    assert rc == 1 and "MISMATCH" in out and "summary: MATCH 5, MISMATCH 1" in out
