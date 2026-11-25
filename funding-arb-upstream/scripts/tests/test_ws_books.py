#!/usr/bin/env python3
"""Tests for the WebSocket live book cache (market/ws_books.py).

Covers the socket-free logic: snapshot/delta book maintenance, per-venue
message parsing (bybit/binance/aster/okx/bitget/hyperliquid), sequence-gap
detection, staleness gating, the fetch_books() WS→REST fallback and the
config-driven startup helper.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from market import ws_books, spread_signal
from market.ws_books import BookState, WsQuoteStream, _VenueWorker


# ── BookState: snapshot / delta / readout ─────────────────────────────────


def test_snapshot_replaces_book():
    st = BookState()
    st.apply_snapshot([(100.0, 2.0), (99.0, 1.0)], [(101.0, 3.0)])
    book = st.to_book()
    assert book["bids"] == [(100.0, 2.0), (99.0, 1.0)]  # descending
    assert book["asks"] == [(101.0, 3.0)]


def test_delta_updates_and_deletes_levels():
    st = BookState()
    st.apply_snapshot([(100.0, 2.0)], [(101.0, 3.0), (102.0, 1.0)])
    st.apply_delta([(100.0, 5.0), (99.5, 1.0)], [(101.0, 0.0)])
    book = st.to_book()
    assert book["bids"] == [(100.0, 5.0), (99.5, 1.0)]
    assert book["asks"] == [(102.0, 1.0)]  # qty 0 → level removed


def test_delta_before_snapshot_is_ignored_and_gap_detected():
    st = BookState()
    st.apply_delta([(100.0, 1.0)], [])
    assert st.to_book() is None  # never synced → not served
    st.apply_snapshot([(100.0, 2.0)], [(101.0, 2.0)])
    st.gap = True
    assert st.to_book() is not None  # gap does not invalidate the last book
    # get_book() (the consumer gate) is what hides gap books — worker test below


def test_to_book_none_when_empty_sides():
    st = BookState()
    st.apply_snapshot([(100.0, 2.0)], [])
    assert st.to_book() is None  # empty asks → unusable for signals


# ── Per-venue workers (no sockets, handle_message only) ──────────────────


def _worker(venue: str, bases: set[str], quote: str = "USDT") -> _VenueWorker:
    return _VenueWorker(venue, bases, quote)  # thread NOT started


def test_bybit_snapshot_then_delta_chain():
    w = _worker("bybit", {"ERA"})
    w.handle_message(json.dumps({
        "topic": "orderbook.50.ERAUSDT", "type": "snapshot",
        "data": {"s": "ERAUSDT", "u": 100,
                 "b": [["1.00", "10"]], "a": [["1.02", "5"], ["1.03", "3"]]},
    }))
    book = w.get_book("ERA", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 10.0)]
    w.handle_message(json.dumps({
        "topic": "orderbook.50.ERAUSDT", "type": "delta",
        "data": {"s": "ERAUSDT", "u": 101, "b": [["1.00", "7"]], "a": [["1.02", "0"]]},
    }))
    book = w.get_book("ERA", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 7.0)]
    assert book["asks"] == [(1.03, 3.0)]  # qty 0 level removed, rest intact


def test_bybit_sequence_gap_flags_resync_and_hides_book():
    w = _worker("bybit", {"ERA"})
    w.handle_message(json.dumps({
        "topic": "orderbook.50.ERAUSDT", "type": "snapshot",
        "data": {"s": "ERAUSDT", "u": 100, "b": [["1.00", "10"]], "a": [["1.02", "5"]]},
    }))
    w.handle_message(json.dumps({
        "topic": "orderbook.50.ERAUSDT", "type": "delta",
        "data": {"s": "ERAUSDT", "u": 105, "b": [["1.00", "1"]], "a": []},  # u jump
    }))
    assert w.states["ERA"].gap is True
    assert w._needs_resync() is True
    # stale-free but gap-hidden: get_book must not serve a broken book
    assert w.get_book("ERA", ws_books._now_ms(), 10_000) is None


def test_bybit_delta_before_snapshot_ignored():
    w = _worker("bybit", {"ERA"})
    w.handle_message(json.dumps({
        "topic": "orderbook.50.ERAUSDT", "type": "delta",
        "data": {"s": "ERAUSDT", "u": 50, "b": [["1.00", "1"]], "a": []},
    }))
    assert w.states["ERA"].synced is False
    assert w._needs_resync() is False  # not a gap — still waiting for snapshot


def test_binance_seed_and_pu_chain(monkeypatch):
    w = _worker("binance", {"ERA"})
    calls = []

    def fake_snapshot(base):
        calls.append(base)
        return [(1.0, 10.0)], [(1.02, 5.0)], {"lastUpdateId": 500}

    monkeypatch.setattr(w, "_rest_snapshot", fake_snapshot)
    # first event straddles lastUpdateId → seeds from REST snapshot, then the
    # straddling event itself is applied on top (its delta covers id 501)
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "ERAUSDT", "U": 400, "u": 501, "pu": 499,
        "b": [["1.00", "9"]], "a": [["1.02", "4"]],
    }))
    assert calls == ["ERA"]
    book = w.get_book("ERA", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 9.0)]
    # next event chains by pu == prev_u
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "ERAUSDT", "U": 502, "u": 503, "pu": 501,
        "b": [["0.99", "2"]], "a": [],
    }))
    book = w.get_book("ERA", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 9.0), (0.99, 2.0)]


def test_binance_broken_chain_hides_book_and_reseeds(monkeypatch):
    w = _worker("binance", {"ERA"})
    n = {"snapshots": 0}

    def fake_snapshot(base):
        n["snapshots"] += 1
        return [(1.0, 10.0)], [(1.02, 5.0)], {"lastUpdateId": 500}

    monkeypatch.setattr(w, "_rest_snapshot", fake_snapshot)
    monkeypatch.setattr(ws_books, "RESYNC_MIN_INTERVAL_SEC", 0.0)
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "ERAUSDT", "U": 400, "u": 501, "pu": 499,
        "b": [], "a": [],
    }))
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "ERAUSDT", "U": 900, "u": 901, "pu": 899,  # pu gap
        "b": [["1.0", "9"]], "a": [],
    }))
    # broken chain → book hidden immediately (must not serve stale data)
    assert w.states["ERA"].synced is False
    assert w.get_book("ERA", ws_books._now_ms(), 10_000) is None
    # next event reseeds (snapshot #2) but is strictly newer than the snapshot
    # without chaining → changes were lost → book stays hidden
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "ERAUSDT", "U": 902, "u": 903, "pu": 901,
        "b": [], "a": [],
    }))
    assert n["snapshots"] == 2
    assert w.get_book("ERA", ws_books._now_ms(), 10_000) is None
    # a properly straddling event recovers the chain (snapshot #3 at interval 0)
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "ERAUSDT", "U": 400, "u": 501, "pu": 499,
        "b": [["1.0", "7"]], "a": [],
    }))
    book = w.get_book("ERA", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 7.0)]


def test_binance_buffered_events_drained_without_refetch(monkeypatch):
    """Events older than the snapshot (socket buffer backlog) are drained
    silently — they must NOT trigger extra REST reseeds."""
    w = _worker("aster", {"DOOD"})
    n = {"snapshots": 0}

    def fake_snapshot(base):
        n["snapshots"] += 1
        return [(1.0, 10.0)], [(1.02, 5.0)], {"lastUpdateId": 500}

    monkeypatch.setattr(w, "_rest_snapshot", fake_snapshot)
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "DOODUSDT", "U": 400, "u": 450, "pu": 449,
        "b": [], "a": [],
    }))  # first event seeds; u=450 <= seed 500 → drained
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "DOODUSDT", "U": 460, "u": 480, "pu": 459,
        "b": [], "a": [],
    }))  # still predating the snapshot → drained
    assert n["snapshots"] == 1  # no refetch for drained events
    book = w.get_book("DOOD", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 10.0)]  # snapshot book served meanwhile
    # straddling event starts the delta chain
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "DOODUSDT", "U": 400, "u": 501, "pu": 499,
        "b": [["1.0", "8"]], "a": [],
    }))
    book = w.get_book("DOOD", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 8.0)]


def test_binance_resync_backoff(monkeypatch):
    """When REST is unavailable the reseed rate backs off adaptively."""
    w = _worker("binance", {"ERA"})

    def boom(base):
        raise RuntimeError("418 banned")

    monkeypatch.setattr(w, "_rest_snapshot", boom)
    monkeypatch.setattr(ws_books, "RESYNC_MIN_INTERVAL_SEC", 2.0)
    ev = json.dumps({
        "e": "depthUpdate", "s": "ERAUSDT", "U": 400, "u": 450, "pu": 449,
        "b": [], "a": [],
    })
    t0 = time.time()
    w.handle_message(ev)   # failure #1 → next attempt allowed after 4s (2 × 2^1)
    w.handle_message(ev)   # rate-limited → no call
    w.handle_message(ev)   # still rate-limited
    assert time.time() - t0 < 1.0  # no blocking retries
    assert w.states["ERA"].synced is False


def test_aster_relaxed_chain_accepts_newer_event(monkeypatch):
    """Aster REST lags its WS id space: a newer non-chaining event becomes the
    new chain head instead of triggering an endless reseed loop."""
    w = _worker("aster", {"DOOD"})
    n = {"snapshots": 0}

    def fake_snapshot(base):
        n["snapshots"] += 1
        return [(1.0, 10.0)], [(1.02, 5.0)], {"lastUpdateId": 500}

    monkeypatch.setattr(w, "_rest_snapshot", fake_snapshot)
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "DOODUSDT", "U": 400, "u": 450, "pu": 449,
        "b": [], "a": [],
    }))  # seeds; u=450 <= 500 → drained
    # newer event far ahead of the REST id → chain head, NO reseed loop
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "DOODUSDT", "U": 12000, "u": 12100, "pu": 11900,
        "b": [["1.0", "6"]], "a": [],
    }))
    assert n["snapshots"] == 1  # relaxed mode: no reseed storm
    assert w.states["DOOD"].meta["prev_u"] == 12100
    book = w.get_book("DOOD", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 10.0)]  # snapshot book still served
    # subsequent events chain from the new head and ARE applied
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "DOODUSDT", "U": 12101, "u": 12200, "pu": 12100,
        "b": [["1.0", "7"]], "a": [],
    }))
    book = w.get_book("DOOD", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 7.0)]


def test_okx_snapshot_update_and_seq_gap(monkeypatch):
    w = _worker("okx", {"ERA"})
    monkeypatch.setattr(ws_books, "_okx_ctval_map", lambda: {"ERA-USDT-SWAP": 10.0})

    def msg(action, seq, bids, asks, prev=None):
        row = {"bids": bids, "asks": asks, "seqId": seq}
        if prev is not None:
            row["prevSeqId"] = prev
        return json.dumps({
            "arg": {"channel": "books", "instId": "ERA-USDT-SWAP"},
            "action": action, "data": [row],
        })

    w.handle_message(msg("snapshot", 700, [["1.00", "1"]], [["1.02", "2"]]))
    book = w.get_book("ERA", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 10.0)]  # contracts × ctVal → base qty
    # OKX seqId is a global counter: steps are > 1, continuity via prevSeqId
    w.handle_message(msg("update", 750, [["1.00", "0.5"]], [], prev=700))
    book = w.get_book("ERA", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 5.0)]
    w.handle_message(msg("update", 900, [["1.00", "0.1"]], [], prev=712))  # prevSeqId mismatch
    assert w.states["ERA"].gap is True
    assert w.get_book("ERA", ws_books._now_ms(), 10_000) is None


def test_okx_update_before_snapshot_ignored(monkeypatch):
    w = _worker("okx", {"ERA"})
    monkeypatch.setattr(ws_books, "_okx_ctval_map", lambda: {"ERA-USDT-SWAP": 1.0})
    w.handle_message(json.dumps({
        "arg": {"channel": "books", "instId": "ERA-USDT-SWAP"}, "action": "update",
        "data": [{"bids": [["1", "1"]], "asks": [], "seqId": 3}],
    }))
    assert w.states["ERA"].synced is False


def test_bitget_snapshot_and_update():
    w = _worker("bitget", {"ERA"})

    def msg(action, bids, asks, seq=None, prev=None):
        row = {"bids": bids, "asks": asks}
        if seq is not None:
            row["seqId"] = seq
        if prev is not None:
            row["prevSeqId"] = prev
        return json.dumps({
            "arg": {"channel": "books", "instType": "USDT-FUTURES", "instId": "ERAUSDT"},
            "action": action, "data": [row],
        })

    w.handle_message(msg("snapshot", [["1.00", "4"]], [["1.02", "6"]], seq=10))
    book = w.get_book("ERA", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 4.0)]
    w.handle_message(msg("update", [["1.00", "8"]], [], seq=11, prev=10))
    book = w.get_book("ERA", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 8.0)]
    w.handle_message(msg("update", [["1.00", "1"]], [], seq=99, prev=98))  # break
    assert w.states["ERA"].gap is True


def test_hyperliquid_full_replace():
    w = _worker("hyperliquid", {"ERA"})
    w.handle_message(json.dumps({
        "channel": "l2Book",
        "data": {"coin": "ERA", "time": 1,
                 "levels": [[{"px": "1.0", "sz": "2"}], [{"px": "1.1", "sz": "3"}]]},
    }))
    book = w.get_book("ERA", ws_books._now_ms(), 10_000)
    assert book["bids"] == [(1.0, 2.0)]
    assert book["asks"] == [(1.1, 3.0)]
    w.handle_message(json.dumps({
        "channel": "l2Book",
        "data": {"coin": "ERA", "time": 2,
                 "levels": [[{"px": "1.0", "sz": "5"}], [{"px": "1.2", "sz": "1"}]]},
    }))
    book = w.get_book("ERA", ws_books._now_ms(), 10_000)
    assert book["asks"] == [(1.2, 1.0)]  # full replace, no leftovers


# ── Staleness gate ────────────────────────────────────────────────────────


def test_stale_book_not_served():
    w = _worker("bybit", {"ERA"})
    w.handle_message(json.dumps({
        "topic": "orderbook.50.ERAUSDT", "type": "snapshot",
        "data": {"s": "ERAUSDT", "u": 1, "b": [["1.00", "1"]], "a": [["1.01", "1"]]},
    }))
    old = ws_books._now_ms() - 60_000
    w.states["ERA"].last_msg_ms = old
    assert w.get_book("ERA", ws_books._now_ms(), 10_000) is None  # 60s old > 10s gate
    assert w.get_book("ERA", ws_books._now_ms(), 120_000) is not None


def test_unknown_base_returns_none():
    w = _worker("bybit", {"ERA"})
    assert w.get_book("SOL", ws_books._now_ms(), 10_000) is None


# ── Stream manager ────────────────────────────────────────────────────────


def test_stream_get_book_and_stats():
    s = WsQuoteStream(max_stale_sec=10.0)
    s.workers["bybit"] = _worker("bybit", {"ERA"})
    w = s.workers["bybit"]
    w.handle_message(json.dumps({
        "topic": "orderbook.50.ERAUSDT", "type": "snapshot",
        "data": {"s": "ERAUSDT", "u": 1, "b": [["1.00", "1"]], "a": [["1.01", "1"]]},
    }))
    got = s.get_book("bybit", "ERA")
    assert got is not None
    book, age = got
    assert book["bids"] == [(1.0, 1.0)]
    assert 0 <= age < 5
    assert s.get_book("lighter", "ERA") is None  # no connector → REST fallback
    stats = s.stats()
    assert stats["workers"]["bybit"]["bases"]["ERA"]["synced"] is True


def test_ensure_started_skips_unsupported_venues():
    s = WsQuoteStream()
    s.ensure_started({("lighter", "ERA"), ("dydx", "ERA")})
    assert s.workers == {}
    assert s.unsupported == {"lighter", "dydx"}
    s.stop_all()


# ── fetch_books integration: WS first, REST fallback ─────────────────────


class _StubStream:
    def __init__(self, result):
        self.result = result
        self.asked = []

    def get_book(self, venue, base):
        self.asked.append((venue, base))
        return self.result


def test_fetch_books_uses_ws_book_when_available(monkeypatch):
    stub = _StubStream(({"bids": [(100.0, 5.0)], "asks": [(101.0, 5.0)]}, 0.001))
    monkeypatch.setattr(spread_signal.ws_books, "stream", lambda: stub)
    rest_calls = []
    monkeypatch.setattr(spread_signal, "fetch_futures_depth",
                        lambda *a, **k: rest_calls.append(a) or (_ for _ in ()).throw(AssertionError))
    out = spread_signal.fetch_books(["bybit", "aster"], "ERA")
    assert out["bybit"]["source"] == "ws"
    assert out["bybit"]["book"]["bids"] == [(100.0, 5.0)]
    assert out["aster"]["source"] == "ws"  # stub answers both
    assert rest_calls == []


def test_fetch_books_falls_back_to_rest(monkeypatch):
    stub = _StubStream(None)  # WS has nothing fresh
    monkeypatch.setattr(spread_signal.ws_books, "stream", lambda: stub)
    monkeypatch.setattr(spread_signal, "fetch_futures_depth",
                        lambda v, b, q="USDT", limit=50: {
                            "bids": [(99.0, 1.0)], "asks": [(100.0, 1.0)]})
    out = spread_signal.fetch_books(["bybit"], "ERA")
    assert out["bybit"]["source"] == "rest"
    assert out["bybit"]["book"]["asks"] == [(100.0, 1.0)]
    assert stub.asked == [("bybit", "ERA")]


def test_fetch_books_rest_failure_yields_none_book(monkeypatch):
    monkeypatch.setattr(spread_signal.ws_books, "stream", lambda: None)

    def boom(*a, **k):
        raise RuntimeError("api down")

    monkeypatch.setattr(spread_signal, "fetch_futures_depth", boom)
    out = spread_signal.fetch_books(["bybit"], "ERA")
    assert out["bybit"]["book"] is None


def test_books_fresh_unchanged_by_ws_entries():
    books = {"bybit": {"book": {"bids": [(1, 1)], "asks": [(1.1, 1)]},
                       "fetched_at_ms": int(time.time() * 1000), "source": "ws"}}
    ok, why = spread_signal.books_fresh(books, 3.0)
    assert ok and why == "ok"


# ── Config-driven startup ─────────────────────────────────────────────────


def _cfg(**sc_over):
    sc = {"symbols": ["ERAUSDT"], "venues": ["aster", "bybit"]}
    sc.update(sc_over)
    return {"spreadConvergence": sc, "cash": "USDT"}


def test_ensure_started_for_cfg_disabled(monkeypatch):
    monkeypatch.setattr(ws_books, "stop_all", lambda: None)
    assert ws_books.ensure_started_for_cfg(_cfg(quoteStream=False)) is None


def test_ensure_started_for_cfg_subscribes_watchlist(monkeypatch):
    created = {}

    class _FakeStream:
        def ensure_started(self, pairs, quote="USDT"):
            created["pairs"] = set(pairs)
            created["quote"] = quote

    monkeypatch.setattr(ws_books, "start_stream", lambda ms: _FakeStream())
    ws_books.ensure_started_for_cfg(_cfg())
    assert created["pairs"] == {("aster", "ERA"), ("bybit", "ERA")}
    assert created["quote"] == "USDT"


def test_ensure_started_for_cfg_includes_open_positions(monkeypatch):
    created = {}

    class _FakeStream:
        def ensure_started(self, pairs, quote="USDT"):
            created["pairs"] = set(pairs)

    monkeypatch.setattr(ws_books, "start_stream", lambda ms: _FakeStream())
    from execution.spread_convergence_executor import POSITIONS_PATH

    ledger = json.dumps([
        {"id": "p1", "status": "open", "base": "SOL",
         "long_venue": "okx", "short_venue": "bybit"},
        {"id": "p2", "status": "closed", "base": "DOOD",
         "long_venue": "aster", "short_venue": "bybit"},
    ])
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        f.write(ledger)
        path = Path(f.name)
    try:
        ws_books.ensure_started_for_cfg(_cfg(), positions_path=path)
        assert created["pairs"] == {
            ("aster", "ERA"), ("bybit", "ERA"),     # watchlist
            ("okx", "SOL"), ("bybit", "SOL"),       # open position (incl. its venues)
        }
    finally:
        path.unlink(missing_ok=True)


# ── entry/exit decisions carry quote_sources ─────────────────────────────


def test_entry_decision_sources_present(monkeypatch):
    monkeypatch.setattr(spread_signal.ws_books, "stream", lambda: None)
    monkeypatch.setattr(spread_signal, "fetch_futures_depth",
                        lambda v, b, q="USDT", limit=50: {
                            "bids": [(99.0, 50.0)], "asks": [(100.0, 50.0)]})
    sig = spread_signal.entry_decision(
        "ERA", ["aster", "bybit"], trade_usd=100.0, entry_threshold_pct=0.05,
        taker_fee_pct={"aster": 0.04, "bybit": 0.055}, max_quote_age_sec=3.0,
    )
    assert sig["ok"] is True
    assert sig["quote_sources"] == {"aster": "rest", "bybit": "rest"}
