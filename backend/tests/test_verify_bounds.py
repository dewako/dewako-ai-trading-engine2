"""A window bound or offset that cannot be used is "nothing verified" (exit 2). Exit 1 means a verdict in both tools (MISMATCH,
CONTRADICTED), so a typing error must never produce it."""
import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import verify_decisions as V  # noqa: E402
import verify_risk as K  # noqa: E402

NOW = dt.datetime(2030, 2, 1, tzinfo=dt.timezone.utc)


def refused(capsys, main, argv, *words, **kw):
    rc = main(argv, **kw)
    out = capsys.readouterr().out
    assert rc == 2 and "nothing verified" in out and all(w in out for w in words), (rc, out)


def decisions(tmp_path, *extra):
    return ["--logs", str(tmp_path), "--db", str(tmp_path / "none.db"), *extra]


def risk(tmp_path, *extra, opening="2030-01-01T00:00:00+00:00"):
    return ["--db", str(tmp_path / "none.db"), "--opening-cash", "1000", "--opening-at", opening, *extra]


@pytest.mark.parametrize("option", ["--since", "--until"])
@pytest.mark.parametrize("text", ["nonsense", "2030-13-01", ""])
def test_decisions_unreadable_bound(tmp_path, capsys, option, text):
    refused(capsys, V.main, decisions(tmp_path, f"{option}={text}"), "bound", now=NOW)


def test_decisions_reversed_interval(tmp_path, capsys):
    argv = decisions(tmp_path, "--since", "2030-01-02", "--until", "2030-01-01")
    refused(capsys, V.main, argv, "ends before it starts", now=NOW)


@pytest.mark.parametrize("offset", ["99", "-24", "nan", "inf"])
def test_decisions_impossible_offset(tmp_path, capsys, offset):
    (tmp_path / "engine-1.log").write_text("2030-01-01 04:00:01,000 INFO dewako.bots: bot dewako-eth-paper bar "
                                           "2030-01-01T00:00:00+00:00: NO_SIGNAL (no setup)\n")
    refused(capsys, V.main, decisions(tmp_path, f"--log-utc-offset={offset}"), "offset", now=NOW)


@pytest.mark.parametrize("start, end", [("nonsense", "2030-01-02"), ("2030-01-01", "2030-13-01")])
def test_risk_unreadable_bound(tmp_path, capsys, start, end):
    refused(capsys, K.main, risk(tmp_path, "--window-start", start, "--window-end", end), "bound")


def test_risk_unreadable_opening_time(tmp_path, capsys):
    argv = risk(tmp_path, "--window-start", "2030-01-01", "--window-end", "2030-01-02", opening="nonsense")
    refused(capsys, K.main, argv, "bound")


@pytest.mark.parametrize("end", ["2030-01-02", "2030-01-01"])
def test_risk_window_that_does_not_end_after_it_starts(tmp_path, capsys, end):
    argv = risk(tmp_path, "--window-start", "2030-01-02", "--window-end", end)
    refused(capsys, K.main, argv, "does not end after it starts")
