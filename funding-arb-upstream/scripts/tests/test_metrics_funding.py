#!/usr/bin/env python3
"""§13.2 metrics completion tests — funding PnL, fee deviation, stale-book
rate — plus the new §13.3 alerts (adverse intent resolution, fail-closed
kill switch)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import core.funding_pnl as fp  # noqa: E402
import core.kill_switch as ks  # noqa: E402
import core.persistence as pers  # noqa: E402
import execution.intent_journal as ij  # noqa: E402
import market.spread_signal as sig  # noqa: E402
from market.spread_signal import books_fresh  # noqa: E402


# ── funding PnL ─────────────────────────────────────────────────────────────

def _pos(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "p1", "base": "DOOD", "long_venue": "bybit", "short_venue": "aster",
        "opened_at_ms": 1_700_000_000_000, "closed_at_ms": 1_700_000_000_000 + 9 * 3600 * 1000,
        "qty": 10.0, "long_price": 100.0, "short_price": 110.0,
    }
    base.update(over)
    return base


def _fake_fetch(rows_by_venue: dict[str, list[dict[str, Any]]], calls: list | None = None):
    def fetch(venue, base, quote, start_ms, end_ms, cache=None):
        if calls is not None:
            calls.append((venue, base))
        return rows_by_venue.get(venue, [])

    return fetch


def test_funding_pnl_signs_and_window() -> None:
    t0 = 1_700_000_000_000
    rows = {
        # positive rate: long pays, short (bigger notional) receives → net +
        "bybit": [{"ts_ms": t0, "rate": 0.0001},          # at open → included
                  {"ts_ms": t0 + 8 * 3600 * 1000, "rate": 0.0002}],
        "aster": [{"ts_ms": t0 + 9 * 3600 * 1000, "rate": 0.0003},  # at close → included
                  {"ts_ms": t0 + 20 * 3600 * 1000, "rate": 9.0}],   # outside → excluded
    }
    r = fp.funding_pnl_for_position(
        _pos(), fetch=_fake_fetch(rows))
    assert r is not None
    # v_long=1000, v_short=1100 → per settlement: rate*(1100-1000) = rate*100
    expected = 0.0001 * 100 + 0.0002 * 100 + 0.0003 * 100
    assert r["funding_pnl_usd"] == pytest.approx(expected, abs=1e-9)
    assert r["settlements"] == 3


def test_funding_pnl_negative_rate_negative_pnl() -> None:
    t0 = 1_700_000_000_000
    rows = {"bybit": [{"ts_ms": t0, "rate": -0.0001}], "aster": []}
    r = fp.funding_pnl_for_position(_pos(), fetch=_fake_fetch(rows))
    assert r is not None and r["funding_pnl_usd"] == pytest.approx(-0.01, abs=1e-9)


def test_funding_pnl_unsupported_venue_and_missing_data() -> None:
    with pytest.raises(fp.UnsupportedVenueError):
        fp.funding_pnl_for_position(
            _pos(short_venue="hyperliquid"), fetch=_fake_fetch({}))
    assert fp.funding_pnl_for_position(_pos(qty=0), fetch=_fake_fetch({})) is None
    assert fp.funding_pnl_for_position(
        _pos(closed_at_ms=None), fetch=_fake_fetch({})) is None


def test_funding_pnl_summary_aggregates_and_reports_unsupported() -> None:
    t0 = 1_700_000_000_000
    rows = {"bybit": [{"ts_ms": t0, "rate": 0.0001}], "aster": []}
    positions = [_pos(id="a"), _pos(id="b", long_venue="hyperliquid")]
    summ = fp.funding_pnl_summary(positions, fetch=_fake_fetch(rows))
    assert summ["n"] == 1 and summ["unsupported"] == ["hyperliquid"]
    assert summ["total_usd"] == pytest.approx(0.01, abs=1e-9)


def test_funding_pnl_fetch_cache_one_call_per_venue_base(monkeypatch) -> None:
    # the in-memory cache lives inside fetch_funding_history: patch the venue
    # fetchers and verify one network call per (venue, base) per cache dict
    calls: list = []

    def fake_bybit(symbol, start_ms, end_ms):
        calls.append(("bybit", symbol))
        return []

    def fake_aster(symbol, start_ms, end_ms):
        calls.append(("aster", symbol))
        return []

    monkeypatch.setitem(fp._FETCHERS, "bybit", fake_bybit)
    monkeypatch.setitem(fp._FETCHERS, "aster", fake_aster)
    cache: dict = {}
    for _ in range(2):  # two positions on the same pair
        for venue in ("bybit", "aster"):
            fp.fetch_funding_history(venue, "DOOD", "USDT", 0, 1, cache=cache)
    assert len(calls) == 2


# ── fee deviation (compute_metrics from the SQLite mirror) ─────────────────

def _insert_order(conn, *, venue="bybit", fee=1.0, qty=100.0, px=50.0, state="filled") -> None:
    conn.execute(
        "INSERT INTO orders (ts_ms, venue, base, trade_type, state, requested_qty,"
        " executed_qty, average_price, fee) VALUES (?,?,?,?,?,?,?,?,?)",
        (int(time.time() * 1000), venue, "DOOD", "open_long", state, qty, qty, px, fee),
    )


def test_fee_deviation_ratio_from_mirror(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pers, "_db_file", tmp_path / "state.db")
    from core.fee_providers import DEFAULT_TAKER_PCT, FUTURES_TAKER_FEE_PCT

    with pers._connect() as conn:
        pers._ensure_schema(conn)
        _insert_order(conn)                                # fee 1.0 on notional 5000
        _insert_order(conn, fee=0.0)                       # excluded (no real fee)
        _insert_order(conn, fee=None)                      # excluded
    m = pers.compute_metrics()
    fee = m.get("fee_deviation")
    assert fee is not None and fee["n_orders"] == 1
    rate = FUTURES_TAKER_FEE_PCT.get("bybit", DEFAULT_TAKER_PCT.get("bybit", 0.06))
    assert fee["estimated_usd"] == pytest.approx(5000 * rate / 100.0, abs=1e-6)
    assert fee["actual_usd"] == pytest.approx(1.0, abs=1e-9)
    assert fee["ratio"] == pytest.approx(1.0 / (5000 * rate / 100.0), rel=1e-3)


def test_fee_deviation_absent_without_real_fees(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pers, "_db_file", tmp_path / "state.db")
    with pers._connect() as conn:
        pers._ensure_schema(conn)
        _insert_order(conn, fee=0.0)
    m = pers.compute_metrics()
    assert "fee_deviation" not in m


# ── stale-book counters ─────────────────────────────────────────────────────

def _book(age_sec: float, exch_age: float | None = None) -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    entry: dict[str, Any] = {
        "book": {"bids": [[1, 1]], "asks": [[1, 1]]},
        "fetched_at_ms": now_ms - int(age_sec * 1000),
    }
    if exch_age is not None:
        entry["exchange_ts"] = now_ms - int(exch_age * 1000)
    return entry


def test_books_fresh_counters(tmp_path, monkeypatch) -> None:
    counter = tmp_path / "book_freshness.json"
    monkeypatch.setattr(sig, "BOOK_FRESHNESS_PATH", counter)
    ok, _ = books_fresh({"bybit": _book(0.1)}, max_age_sec=3.0)
    assert ok
    bad, why = books_fresh({"bybit": _book(10.0)}, max_age_sec=3.0)
    assert not bad and "stale" in why
    # exchange-side staleness also counts
    bad2, why2 = books_fresh(
        {"bybit": _book(0.1, exch_age=10.0)}, max_age_sec=3.0)
    assert not bad2 and "exchange" in why2
    stats = json.loads(counter.read_text(encoding="utf-8"))
    assert stats["fresh"] == 1 and stats["stale"] == 2


def test_books_fresh_record_false_skips_counter(tmp_path, monkeypatch) -> None:
    counter = tmp_path / "book_freshness.json"
    monkeypatch.setattr(sig, "BOOK_FRESHNESS_PATH", counter)
    books_fresh({"bybit": _book(0.1)}, max_age_sec=3.0, record=False)
    assert not counter.exists()


# ── §13.3 alerts ────────────────────────────────────────────────────────────

def test_resolve_intent_adverse_alerts(tmp_path, monkeypatch) -> None:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "core.notify.send_notification",
        lambda t, b, c=None, **k: sent.append((t, b)) or True,
    )
    ij.resolve_intent("int-1", "position_exists", detail="venue row found")
    assert sent and "position_exists" in sent[0][1] and "int-1" in sent[0][1]
    sent.clear()
    ij.resolve_intent("int-2", "filled")
    ij.resolve_intent("int-3", "failed")
    assert sent == []  # clean outcomes never alert


def test_kill_switch_fail_closed_alerts(tmp_path, monkeypatch) -> None:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "core.notify.send_notification",
        lambda t, b, c=None, **k: sent.append((t, b)) or True,
    )
    unreadable = tmp_path / "killswitch_dir"
    unreadable.mkdir()  # IsADirectoryError → not FileNotFoundError
    monkeypatch.setattr(ks, "KILL_SWITCH_PATH", unreadable)
    halt = ks.is_halted()
    assert halt is not None and halt.get("synthetic") is True
    assert sent and "UNREADABLE" in sent[0][0]
