#!/usr/bin/env python3
"""Coverage tests for market/ws_books.py — socket-free where possible.

Extends the older suite with: level-parsing edge cases, per-venue message
guards (okx/bitget/hyperliquid/binance), REST snapshot plumbing, the
silent-symbol culling on disconnect, the worker's real `_run` loop driven by
a fake websockets connection (connect → subscribe → messages → gap-reconnect
→ stop, plus the error/backoff path), the stream manager globals and the
config-driven startup decision logic.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from market import ws_books
from market.ws_books import BookState, WsQuoteStream, _VenueWorker  # noqa: E402


def _worker(venue: str, bases: set[str], quote: str = "USDT") -> _VenueWorker:
    return _VenueWorker(venue, bases, quote)  # thread NOT started


def _cfg(**sc_over):
    sc = {"symbols": ["ERAUSDT"], "venues": ["aster", "bybit"]}
    sc.update(sc_over)
    return {"spreadConvergence": sc, "cash": "USDT"}


# ── BookState readout edges ────────────────────────────────────────────────


def test_snapshot_filters_invalid_levels():
    st = BookState()
    st.apply_snapshot(
        [(0.0, 5.0), (-1.0, 5.0), (100.0, 0.0), (99.0, 2.0)], [(101.0, 3.0)])
    assert st.to_book()["bids"] == [(99.0, 2.0)]  # px>0 and qty>0 only


def test_apply_delta_removes_bid_level_and_best_going_empty():
    st = BookState()
    st.apply_snapshot([(100.0, 2.0)], [(101.0, 3.0)])
    assert st.best() == (100.0, 2.0, 101.0, 3.0)
    st.apply_delta([(100.0, 0.0)], [])  # qty 0 → bid level removed
    assert st.to_book() is None  # empty bid side → unusable
    assert st.best() is None


def test_levels_skips_malformed_rows():
    rows = [["1.0", "2"], "junk", [], [None, None], [2.0, "4"]]
    assert ws_books._levels(rows) == [(1.0, 2.0), (2.0, 4.0)]
    assert ws_books._levels(None) == []
    assert ws_books._levels([["5", "1"]], qty_mult=10.0) == [(5.0, 10.0)]


# ── worker construction / plumbing ─────────────────────────────────────────


def test_unknown_venue_rejected():
    with pytest.raises(ValueError):
        _VenueWorker("lighter", {"ERA"})


def test_subscription_plumbing_all_venues():
    for venue, needle in [("bybit", "orderbook.50.ERAUSDT"),
                          ("okx", "ERA-USDT-SWAP"),
                          ("bitget", '"instId": "ERAUSDT"'),
                          ("hyperliquid", '"coin": "ERA"')]:
        w = _worker(venue, {"ERA"})
        subs = w._sub_messages(["ERA"])
        assert len(subs) == 1 and needle in subs[0]
    assert _worker("binance", {"ERA"})._sub_messages(["ERA"]) == []
    assert _worker("aster", {"ERA"})._sub_messages(["ERA"]) == []
    for venue in ("bybit", "okx", "bitget", "hyperliquid", "binance"):
        assert _worker(venue, {"ERA"})._sub_messages([]) == []
    assert json.loads(_worker("bybit", {"ERA"})._keepalive_msg())["op"] == "ping"
    assert json.loads(
        _worker("hyperliquid", {"ERA"})._keepalive_msg())["method"] == "ping"
    assert _worker("okx", {"ERA"})._keepalive_msg() == "ping"
    assert _worker("bitget", {"ERA"})._keepalive_msg() == "ping"
    assert _worker("binance", {"ERA"})._keepalive_msg() == ""
    assert _worker("bybit", {"ERA"})._symbol("ERA") == "ERAUSDT"
    assert _worker("bybit", {"ERA"})._connect_url() == ws_books._WS_URLS["bybit"]
    url = _worker("binance", {"ERA"})._connect_url()
    assert url.endswith("?streams=erausdt@depth@100ms")


def test_connect_url_binance_requires_active_bases():
    w = _worker("binance", {"ERA"})
    w._disabled.add("ERA")  # all symbols culled → nothing to stream
    with pytest.raises(RuntimeError):
        w._connect_url()
    assert w._active_bases() == []


def test_rest_snapshot_binance_and_aster(monkeypatch):
    seen = {}

    def fake_get(url, **kw):
        seen["url"] = url
        return {"bids": [["1.0", "2"], ["bad", "x"]],
                "asks": [["1.1", "3"]], "lastUpdateId": 77}

    monkeypatch.setattr(ws_books, "http_get_json", fake_get)
    bids, asks, meta = _worker("binance", {"ERA"})._rest_snapshot("ERA")
    assert seen["url"].startswith(
        "https://fapi.binance.com/fapi/v1/depth?symbol=ERAUSDT")
    assert bids == [(1.0, 2.0)] and asks == [(1.1, 3.0)]
    assert meta == {"lastUpdateId": 77}
    _worker("aster", {"DOOD"})._rest_snapshot("DOOD")
    assert "asterdex" in seen["url"]
    assert _worker("bybit", {"ERA"})._rest_snapshot("ERA") is None  # re-snapshot venue


def test_handle_message_ignores_garbage():
    w = _worker("bybit", {"ERA"})
    w.handle_message("not json at all")
    w.handle_message("[1, 2, 3]")  # valid JSON but not an object
    assert w.states["ERA"].msgs == 0


# ── per-venue message guards ───────────────────────────────────────────────


def test_bybit_ignores_other_topics_unknown_symbols_and_kinds():
    w = _worker("bybit", {"ERA"})
    w.handle_message(json.dumps({"topic": "publicTrade.ERAUSDT", "data": {}}))
    w.handle_message(json.dumps({
        "topic": "orderbook.50.XYZUSDT", "type": "snapshot",
        "data": {"s": "XYZUSDT", "u": 1, "b": [], "a": []}}))
    w.handle_message(json.dumps({
        "topic": "orderbook.50.ERAUSDT", "type": "changed",
        "data": {"s": "ERAUSDT", "u": 1, "b": [], "a": []}}))
    assert w.states["ERA"].msgs == 1  # only the "changed" row touched the book


def test_binance_ignores_other_events_and_unknown_symbols():
    w = _worker("binance", {"ERA"})
    w.handle_message(json.dumps({"e": "trade", "s": "ERAUSDT"}))
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "XYZUSDT", "U": 1, "u": 2, "pu": 1,
        "b": [], "a": []}))
    assert w.states["ERA"].msgs == 0


def test_binance_snapshot_failure_paths(monkeypatch):
    w = _worker("binance", {"ERA"})
    monkeypatch.setattr(ws_books, "RESYNC_MIN_INTERVAL_SEC", 0.0)
    ev = json.dumps({
        "e": "depthUpdate", "s": "ERAUSDT", "U": 400, "u": 501, "pu": 499,
        "b": [["1", "1"]], "a": []})
    monkeypatch.setattr(w, "_rest_snapshot", lambda base: None)
    w.handle_message(ev)
    assert w.states["ERA"].synced is False  # snapshot unavailable → wait
    monkeypatch.setattr(
        w, "_rest_snapshot", lambda base: ([(1.0, 1.0)], [], {"lastUpdateId": 0}))
    w.handle_message(ev)
    assert w.states["ERA"].synced is False  # seed id missing → unusable
    assert w.states["ERA"].buf  # events stay buffered for the next attempt


def test_binance_buffer_capped_while_unsynced(monkeypatch):
    w = _worker("binance", {"ERA"})
    monkeypatch.setattr(ws_books, "RESYNC_MIN_INTERVAL_SEC", 1e9)  # no snapshot
    monkeypatch.setattr(ws_books, "_BUF_CAP", 3)

    def no_snapshot(base):
        raise RuntimeError("offline")

    monkeypatch.setattr(w, "_rest_snapshot", no_snapshot)  # keep the test offline
    for i in range(5):
        w.handle_message(json.dumps({
            "e": "depthUpdate", "s": "ERAUSDT", "U": i, "u": i + 1, "pu": i,
            "b": [], "a": []}))
    assert len(w.states["ERA"].buf) == 3  # oldest events dropped


def test_aster_periodic_reseed_after_drift(monkeypatch):
    w = _worker("aster", {"DOOD"})
    monkeypatch.setattr(
        w, "_rest_snapshot",
        lambda base: ([(1.0, 10.0)], [(1.02, 5.0)], {"lastUpdateId": 500}))
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "DOODUSDT", "U": 400, "u": 450, "pu": 449,
        "b": [], "a": []}))  # seeds (event predates the snapshot)
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "DOODUSDT", "U": 12000, "u": 12100,
        "pu": 11900, "b": [], "a": []}))  # relaxed: becomes the chain head
    st = w.states["DOOD"]
    assert st.synced is True and st.meta["prev_u"] == 12100
    st.meta["seeded_ms"] -= int(ws_books.RELAXED_RESEED_SEC * 1000 + 5000)
    w.handle_message(json.dumps({
        "e": "depthUpdate", "s": "DOODUSDT", "U": 12200, "u": 12250,
        "pu": 12150, "b": [], "a": []}))  # chain break + stale seed → reseed
    assert st.synced is False


def test_okx_message_guards(monkeypatch):
    w = _worker("okx", {"ERA"})
    monkeypatch.setattr(ws_books, "_okx_ctval_map", lambda: {"ERA-USDT-SWAP": 10.0})
    w.handle_message(json.dumps({"arg": {"channel": "ticker", "instId": "ERA-USDT-SWAP"}}))
    w.handle_message(json.dumps({"arg": {"channel": "books", "instId": "XYZ-USDT-SWAP"},
                                 "action": "update", "data": [{"seqId": 1}]}))
    w.handle_message(json.dumps({"arg": {"channel": "books", "instId": "ERA-USDT-SWAP"},
                                 "action": "update", "data": []}))
    monkeypatch.setattr(ws_books, "_okx_ctval_map", lambda: {})
    w.handle_message(json.dumps({"arg": {"channel": "books", "instId": "ERA-USDT-SWAP"},
                                 "action": "update", "data": [{"seqId": 1}]}))
    assert w.states["ERA"].msgs == 0  # none of the above touched the book
    monkeypatch.setattr(ws_books, "_okx_ctval_map", lambda: {"ERA-USDT-SWAP": 10.0})
    w.handle_message(json.dumps({"arg": {"channel": "books", "instId": "ERA-USDT-SWAP"},
                                 "data": [{"seqId": 1}]}))  # action: neither snapshot/update
    st = w.states["ERA"]
    assert st.msgs == 1 and st.synced is False


def test_bitget_message_guards():
    w = _worker("bitget", {"ERA"})

    def msg(payload, action=None):
        payload = dict(payload)
        if action is not None:
            payload["action"] = action
        return json.dumps({"arg": {"channel": "books", "instType": "USDT-FUTURES",
                                   "instId": "ERAUSDT"}, **payload})

    w.handle_message(json.dumps({"arg": {"channel": "ticker", "instId": "ERAUSDT"}}))
    w.handle_message(msg({"data": []}, action="update"))
    w.handle_message(json.dumps({"arg": {"channel": "books", "instId": "XYZUSDT"},
                                 "action": "update", "data": [{"seqId": 1}]}))
    w.handle_message(msg({"data": [{"seqId": 5}]}))  # action missing → ignore
    w.handle_message(msg({"data": [{"seqId": 5, "prevSeqId": 4}]}, action="update"))
    st = w.states["ERA"]
    assert st.msgs == 2  # the last two touched the book but never synced
    assert st.synced is False and st.meta == {}


def test_hyperliquid_guards_and_malformed_rows():
    w = _worker("hyperliquid", {"ERA"})
    w.handle_message(json.dumps({"channel": "ticker"}))
    w.handle_message(json.dumps({"channel": "l2Book", "data": {"coin": "XYZ", "levels": []}}))
    w.handle_message(json.dumps({
        "channel": "l2Book",
        "data": {"coin": "ERA", "levels": [[{"sz": "1"}], [{"px": "x"}]]}}))
    st = w.states["ERA"]
    assert st.synced is True  # full replace with empty sides is still a snapshot
    assert st.to_book() is None
    assert st.best() is None


# ── disconnect handling: silent-symbol culling ─────────────────────────────


def test_on_disconnect_culls_silent_symbols_and_resets_healthy(capsys):
    w = _worker("bybit", {"BAD", "GOOD"})
    w._conn_started = time.monotonic() - 1.0  # short-lived connection
    w._msgs_at_start = {"BAD": 0, "GOOD": 0}
    w.states["GOOD"].msgs = 5  # received data on this connection → healthy
    for _ in range(3):
        w._on_disconnect()
    assert w._disabled == {"BAD"}  # 3 silent short-lived connections → culled
    assert w._base_failures["GOOD"] == 0
    assert "culled to REST fallback" in capsys.readouterr().err
    # a long-lived connection forgives the failures of the survivors
    w._conn_started = time.monotonic() - 30.0
    w._on_disconnect()
    assert w._base_failures["GOOD"] == 0


def test_add_bases_creates_states_and_gives_readds_fresh_chance():
    w = _worker("bybit", {"ERA"})
    w._disabled.add("SOL")  # previously culled by repeated failures
    w._base_failures["SOL"] = 2
    w.add_bases({"SOL", "NEW", "SOL"})  # duplicates collapse
    assert w.states["NEW"] is not None and w.states["SOL"] is not None
    assert sorted(w._pending) == ["NEW", "SOL"]  # queued for subscribe
    assert "SOL" not in w._disabled  # re-added symbols get a fresh chance
    assert "SOL" not in w._base_failures
    w.add_bases({"NEW"})
    assert sorted(w._pending) == ["NEW", "SOL"]  # known base not re-queued


def test_get_book_disabled_base():
    w = _worker("bybit", {"ERA"})
    w._disabled.add("ERA")
    assert w.get_book("ERA", ws_books._now_ms(), 10_000) is None


# ── the worker's real run loop (fake websockets connection) ────────────────


class _FakeConn:
    """Scripted stand-in for websockets.sync.client connection."""

    def __init__(self, worker, messages, stop_after=None, close_raises=False):
        self._worker = worker
        self._messages = list(messages)
        self._seen = 0
        self._stop_after = stop_after
        self._close_raises = close_raises
        self.sent: list[str] = []
        self.closed = False

    def send(self, text):
        self.sent.append(text)

    def recv(self, timeout=None):
        if self._seen < len(self._messages):
            msg = self._messages[self._seen]
            self._seen += 1
            return msg
        self._seen += 1
        if self._stop_after is not None and self._seen >= self._stop_after:
            self._worker.stop.set()  # make the loop terminate deterministically
        raise TimeoutError()

    def close(self):
        self.closed = True
        if self._close_raises:
            raise RuntimeError("close failed")


def test_worker_run_lifecycle(monkeypatch):
    """connect → subscribe (+ pending drain, keepalive) → gap → reconnect → stop."""
    w = _worker("bybit", {"ERA"})
    w._pending.append("SOL")  # simulates add_bases while already streaming
    monkeypatch.setattr(ws_books, "_KEEPALIVE_SEC", {"bybit": -1.0})  # always fire
    snap = json.dumps({
        "topic": "orderbook.50.ERAUSDT", "type": "snapshot",
        "data": {"s": "ERAUSDT", "u": 100, "b": [["1.0", "5"]], "a": [["1.02", "5"]]}})
    gap = json.dumps({
        "topic": "orderbook.50.ERAUSDT", "type": "delta",
        "data": {"s": "ERAUSDT", "u": 105, "b": [], "a": []}})  # u jump → resync
    conns = []
    conn2 = _FakeConn(w, [], stop_after=2, close_raises=True)

    def fake_connect(url, **kw):
        conns.append(conn2 if conns else _FakeConn(w, [snap, gap]))
        return conns[-1]

    monkeypatch.setattr("websockets.sync.client.connect", fake_connect)
    sleeps = []
    monkeypatch.setattr(ws_books.time, "sleep", lambda s: sleeps.append(s))
    try:
        w.start()
        w.join(10.0)
        assert not w._thread.is_alive()
        assert w.connects == 2  # reconnected after the sequence gap
        assert w.status == "live"
        first = conns[0].sent
        assert any("orderbook.50.ERAUSDT" in s for s in first)  # initial subs
        assert any("orderbook.50.SOLUSDT" in s for s in first)  # pending drain
        assert '{"op": "ping"}' in first  # keepalive fired
        assert conns[0].closed and conns[1].closed  # close error swallowed
        assert sleeps[:1] == [1.0]  # initial backoff between connections
        st = w.states["ERA"]
        assert st.synced is False and st.meta == {} and st.gap is False  # reset
    finally:
        w.stop.set()
        w.join(5.0)


def test_worker_run_backoff_after_connect_error(monkeypatch):
    w = _worker("binance", {"ERA"})
    sleeps = []
    monkeypatch.setattr(ws_books.time, "sleep", lambda s: sleeps.append(s))
    attempts = []
    conn2 = _FakeConn(w, [], stop_after=2)

    def fake_connect(url, **kw):
        attempts.append(url)
        if len(attempts) == 1:
            raise RuntimeError("socket boom")
        return conn2

    monkeypatch.setattr("websockets.sync.client.connect", fake_connect)
    try:
        w.start()
        w.join(10.0)
        assert not w._thread.is_alive()
        assert w.last_error == "socket boom"
        assert w.connects == 1
        assert len(attempts) == 2
        assert attempts[0].startswith("wss://fstream.binance.com/stream?streams=")
        assert sleeps[:1] == [1.0]  # initial backoff before the retry
        assert w.status == "live"
    finally:
        w.stop.set()
        w.join(5.0)


# ── stream manager ─────────────────────────────────────────────────────────


def test_stream_stats_and_none_book():
    s = WsQuoteStream(max_stale_sec=10.0)
    s.workers["bybit"] = _worker("bybit", {"ERA"})  # never synced
    s.unsupported.add("lighter")
    assert s.get_book("bybit", "ERA") is None  # unsynced → REST fallback
    stats = s.stats()
    assert stats["rest_only_venues"] == ["lighter"]
    base = stats["workers"]["bybit"]["bases"]["ERA"]
    assert base["synced"] is False and base["best_bid"] is None
    assert base["disabled"] is False and base["msgs"] == 0


def test_ensure_started_creates_then_extends_worker(monkeypatch):
    s = WsQuoteStream()
    created = []

    class _FakeWorker:
        def __init__(self, venue, bases, quote="USDT"):
            self.venue = venue
            self.bases = {b.upper() for b in bases}
            self.quote = quote
            self.started = False
            self._thread = SimpleNamespace(is_alive=lambda: True)
            created.append(self)

        def start(self):
            self.started = True

        def add_bases(self, bases):
            self.bases |= {b.upper() for b in bases}

    monkeypatch.setattr(ws_books, "_VenueWorker", _FakeWorker)
    s.ensure_started({("bybit", "ERA")})
    s.ensure_started({("bybit", "ERA"), ("bybit", "SOL")})
    assert len(created) == 1  # live worker reused, not duplicated
    assert created[0].started is True
    assert created[0].bases == {"ERA", "SOL"}
    assert created[0].quote == "USDT"


def test_stream_stop_all_stops_workers():
    s = WsQuoteStream()
    w = _worker("bybit", {"ERA"})
    # production workers are always started; emulate a liveable thread without
    # opening a real socket
    w._thread = SimpleNamespace(is_alive=lambda: True,
                                join=lambda timeout: None)
    s.workers["bybit"] = w
    s.stop_all()
    assert w.stop.is_set()
    assert s.workers == {}


def test_start_stream_update_and_global_stop(monkeypatch):
    monkeypatch.setattr(ws_books, "_STREAM", None)
    s1 = ws_books.start_stream(5.0)
    assert s1.max_stale_sec == 5.0
    assert ws_books.stream() is s1
    s2 = ws_books.start_stream(20.0)  # same instance, refreshed staleness
    assert s2 is s1 and s2.max_stale_sec == 20.0
    ws_books.stop_all()
    assert ws_books.stream() is None


# ── config-driven startup ──────────────────────────────────────────────────


def test_bases_from_cfg_symbol_fallback():
    cfg = {"spreadConvergence": {"symbol": "ERAUSDT", "venues": ["aster", "bybit"]}}
    assert ws_books._bases_from_cfg(cfg) == ["ERA"]
    assert ws_books._bases_from_cfg({"spreadConvergence": {}}) == []


def test_ensure_started_for_cfg_positions_scan_failure(monkeypatch, tmp_path, capsys):
    import execution.pure_futures_executor as pfe

    created = {}

    class _FakeStream:
        def ensure_started(self, pairs, quote="USDT"):
            created["pairs"] = set(pairs)

    monkeypatch.setattr(ws_books, "start_stream", lambda ms: _FakeStream())
    monkeypatch.setattr(
        pfe, "load_pure_futures_positions",
        lambda p: (_ for _ in ()).throw(RuntimeError("ledger corrupt")))
    st = ws_books.ensure_started_for_cfg(_cfg(), positions_path=tmp_path / "p.json")
    assert st is not None
    assert created["pairs"] == {("aster", "ERA"), ("bybit", "ERA")}  # watchlist only
    assert "positions scan skipped" in capsys.readouterr().err


def test_ensure_started_for_cfg_skips_empty_base_and_no_pairs(monkeypatch, tmp_path):
    created = {}

    class _FakeStream:
        def ensure_started(self, pairs, quote="USDT"):
            created["pairs"] = set(pairs)

    monkeypatch.setattr(ws_books, "start_stream", lambda ms: _FakeStream())
    ledger = [{"id": "p1", "status": "open", "base": "", "long_venue": "okx"}]
    (tmp_path / "p.json").write_text(json.dumps(ledger), encoding="utf-8")
    ws_books.ensure_started_for_cfg(_cfg(), positions_path=tmp_path / "p.json")
    # a position without a base is ignored; the watchlist still streams
    assert created["pairs"] == {("aster", "ERA"), ("bybit", "ERA")}
    # empty watchlist + no streamable positions → WS stays off (None)
    empty = {"spreadConvergence": {"venues": ["aster", "bybit"], "quoteStream": True}}
    assert ws_books.ensure_started_for_cfg(empty) is None
