#!/usr/bin/env python3
"""Live WebSocket order books — real-time quote cache for the signal layer.

Maintains L2 books for the watchlist from exchange WS streams so the strategy
loop reads books from memory (sub-ms freshness after each update) instead of a
REST round-trip (~300-800ms) on every cycle.

Design:
  - One connection per VENUE (multiple symbols on the same socket), one daemon
    thread per venue. Delta-style streams (bybit/binance/aster/okx/bitget) keep
    a local book in sync from a REST snapshot + deltas; hyperliquid pushes a
    full book on every message.
  - Sequence continuity is enforced: a gap marks the book for resync (fresh
    REST snapshot / reconnect). Stale books (no updates for ws_max_stale_sec)
    are not served — callers fall back to REST transparently.
  - `fetch_books()` (market/spread_signal.py) consults this cache first; every
    failure mode degrades to the existing REST path, so the strategy logic is
    unchanged.

Supported WS venues: bybit, binance, aster, okx, bitget, hyperliquid.
lighter / edgex / dydx have no connector yet and always go through REST.

All exchanges here are public market-data streams: no API keys are used.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote as urlquote

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from market.futures_depth import _okx_ctval_map  # noqa: E402
from venues.http_util import http_get_json  # noqa: E402

WS_VENUES = frozenset(
    {"bybit", "binance", "aster", "okx", "bitget", "hyperliquid"}
)

# How often a broken/desynced book may trigger a REST re-snapshot (per book).
RESYNC_MIN_INTERVAL_SEC = 2.0

# binance REST lastUpdateId is in sync with the WS id space → strict chaining;
# aster's REST depth lags its WS feed (ids are ~10k behind), so a straddling
# event can never be guaranteed → relaxed mode: accept the first newer event
# as the new chain head (without applying it) and reseed periodically to heal
# the tiny drift between snapshot and chain head.
STRICT_CHAIN = {"binance": True, "aster": False}
RELAXED_RESEED_SEC = 60.0

# Events streamed while a book is unsynced are buffered and replayed after the
# next REST snapshot (the algorithm documented by binance): the snapshot id
# usually falls INSIDE the buffered window, so a straddling event exists and
# the chain starts deterministically instead of racing the 100 ms feed.
_BUF_CAP = 300

_KEEPALIVE_SEC = {"bybit": 18.0, "okx": 25.0, "bitget": 25.0, "hyperliquid": 45.0}

_WS_URLS = {
    "bybit": "wss://stream.bybit.com/v5/public/linear",
    "binance": "wss://fstream.binance.com/stream",
    "aster": "wss://fstream.asterdex.com/stream",
    "okx": "wss://ws.okx.com/ws/v5/public",
    "bitget": "wss://ws.bitget.com/v2/ws/public",
    "hyperliquid": "wss://api.hyperliquid.xyz/ws",
}


def _now_ms() -> int:
    return int(time.time() * 1000)


# ── Local book state (pure logic, unit-testable without sockets) ──────────


class BookState:
    """One symbol's L2 book maintained from snapshot + delta messages."""

    __slots__ = (
        "bids",
        "asks",
        "synced",
        "gap",
        "last_msg_ms",
        "msgs",
        "resyncs",
        "meta",
        "buf",
        "_last_resync_ms",
        "_resync_failures",
    )

    def __init__(self) -> None:
        self.bids: dict[float, float] = {}  # price -> base qty
        self.asks: dict[float, float] = {}
        self.synced = False
        self.gap = False  # sequence break on a previously synced book
        self.last_msg_ms = 0
        self.msgs = 0
        self.resyncs = 0
        self.meta: dict[str, Any] = {}
        self.buf: list[tuple[int, int, int, list, list]] = []  # events awaiting a snapshot
        self._last_resync_ms = 0
        self._resync_failures = 0

    # -- mutations ---------------------------------------------------------
    def apply_snapshot(self, bids: list[tuple[float, float]], asks: list[tuple[float, float]]) -> None:
        self.bids = {px: q for px, q in bids if px > 0 and q > 0}
        self.asks = {px: q for px, q in asks if px > 0 and q > 0}
        self.synced = True
        self.gap = False

    def apply_delta(self, bids: list[tuple[float, float]], asks: list[tuple[float, float]]) -> None:
        for px, q in bids:
            if q > 0:
                self.bids[px] = q
            else:
                self.bids.pop(px, None)
        for px, q in asks:
            if q > 0:
                self.asks[px] = q
            else:
                self.asks.pop(px, None)

    def note_resync(self) -> bool:
        """True when a REST re-snapshot is allowed now (adaptive backoff).

        Backoff doubles per consecutive failed/uneventful attempt (2s → 30s)
        so a banned/unavailable REST endpoint is not hammered; reset_resync()
        restores the fast path once the book chains again.
        """
        now = _now_ms()
        interval = min(RESYNC_MIN_INTERVAL_SEC * (2 ** self._resync_failures), 30.0)
        if now - self._last_resync_ms < interval * 1000:
            return False
        self._last_resync_ms = now
        self._resync_failures += 1
        self.resyncs += 1
        return True

    def reset_resync(self) -> None:
        self._resync_failures = 0

    def touch(self) -> None:
        self.last_msg_ms = _now_ms()
        self.msgs += 1

    # -- readout -----------------------------------------------------------
    def to_book(self) -> dict[str, list[tuple[float, float]]] | None:
        if not self.synced or not self.bids or not self.asks:
            return None
        return {
            "bids": sorted(self.bids.items(), key=lambda x: -x[0]),
            "asks": sorted(self.asks.items(), key=lambda x: x[0]),
        }

    def best(self) -> tuple[float, float, float, float] | None:
        """(best_bid, bid_qty, best_ask, ask_qty) for stats/logging."""
        if not self.bids or not self.asks:
            return None
        b = max(self.bids.items(), key=lambda x: x[0])
        a = min(self.asks.items(), key=lambda x: x[0])
        return b[0], b[1], a[0], a[1]


def _levels(raw: Any, qty_mult: float = 1.0) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for lvl in raw or []:
        try:
            px = float(lvl[0])
            qty = float(lvl[1]) * qty_mult
        except (TypeError, ValueError, IndexError):
            continue
        if px > 0 and qty >= 0:
            out.append((px, qty))
    return out


# ── Venue workers ─────────────────────────────────────────────────────────


class _VenueWorker:
    """One WS connection per venue serving every subscribed base symbol."""

    def __init__(self, venue: str, bases: set[str], quote: str = "USDT") -> None:
        self.venue = venue.lower()
        if self.venue not in WS_VENUES:
            raise ValueError(f"no WebSocket connector for venue {venue!r}")
        self.quote = quote.upper()
        self.bases: set[str] = {b.upper() for b in bases}
        self._pending: list[str] = []
        self._lock = threading.Lock()
        self.states: dict[str, BookState] = {b: BookState() for b in self.bases}
        self.stop = threading.Event()
        self.status = "starting"
        self.connects = 0
        self.last_error = ""
        # symbols that repeatedly kill the connection (invalid instrument on
        # this venue) are culled → REST fallback, healthy symbols keep the WS
        self._disabled: set[str] = set()
        self._base_failures: dict[str, int] = {}
        self._conn_started = 0.0
        self._msgs_at_start: dict[str, int] = {}
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name=f"ws-{self.venue}")

    # -- public ------------------------------------------------------------
    def start(self) -> None:
        self._thread.start()

    def add_bases(self, bases: set[str]) -> None:
        for b in (x.upper() for x in bases):
            with self._lock:
                if b in self.bases:
                    continue
                self.bases.add(b)
                self.states[b] = BookState()
                self._pending.append(b)
                self._disabled.discard(b)  # give re-added symbols a fresh chance
                self._base_failures.pop(b, None)

    def join(self, timeout: float) -> None:
        self._thread.join(timeout)

    # -- subscription plumbing --------------------------------------------
    def _active_bases(self) -> list[str]:
        with self._lock:
            return sorted(self.bases - self._disabled)

    def _symbol(self, base: str) -> str:
        return f"{base}{self.quote}"

    def _sub_messages(self, bases: list[str]) -> list[str]:
        v = self.venue
        if v == "bybit":
            return [json.dumps({"op": "subscribe",
                                "args": [f"orderbook.50.{self._symbol(b)}" for b in bases]})] if bases else []
        if v in ("binance", "aster"):
            return []  # streams are baked into the connect URL
        if v == "okx":
            return [json.dumps({"op": "subscribe", "args": [
                {"channel": "books", "instId": f"{b}-{self.quote}-SWAP"} for b in bases]})] if bases else []
        if v == "bitget":
            return [json.dumps({"op": "subscribe", "args": [
                {"instType": f"{self.quote}-FUTURES", "channel": "books",
                 "instId": self._symbol(b)} for b in bases]})] if bases else []
        if v == "hyperliquid":
            return [json.dumps({"method": "subscribe",
                                "subscription": {"type": "l2Book", "coin": b}}) for b in bases]
        return []

    def _keepalive_msg(self) -> str:
        v = self.venue
        if v == "bybit":
            return json.dumps({"op": "ping"})
        if v == "hyperliquid":
            return json.dumps({"method": "ping"})
        if v in ("okx", "bitget"):
            return "ping"  # server replies text "pong" — ignored by the parser
        return ""

    def _connect_url(self) -> str:
        v = self.venue
        if v in ("binance", "aster"):
            streams = "/".join(
                f"{urlquote(self._symbol(b).lower())}@depth@100ms"
                for b in self._active_bases()
            )
            if not streams:
                raise RuntimeError(f"{v}: no active symbols to stream")
            return f"{_WS_URLS[v]}?streams={streams}"
        return _WS_URLS[v]

    # -- REST snapshots for delta venues -----------------------------------
    def _rest_snapshot(self, base: str) -> tuple[list, list, dict[str, Any]] | None:
        """Raw snapshot + ids for local book seeding (binance/aster only).

        bybit/okx/bitget re-snapshot on reconnect, so they never call this.
        """
        v = self.venue
        if v in ("binance", "aster"):
            host = ("fapi.binance.com" if v == "binance" else "fapi.asterdex.com")
            d = http_get_json(
                f"https://{host}/fapi/v1/depth?symbol={self._symbol(base)}&limit=50",
                timeout=10, retries=2,
            )
            return _levels(d.get("bids")), _levels(d.get("asks")), {"lastUpdateId": d.get("lastUpdateId", 0)}
        return None

    # -- message parsing (per venue) ---------------------------------------
    def handle_message(self, payload: str | bytes) -> None:
        try:
            msg = json.loads(payload)
        except (ValueError, TypeError):
            return
        if not isinstance(msg, dict):
            return
        v = self.venue
        if v == "bybit":
            self._on_bybit(msg)
        elif v in ("binance", "aster"):
            self._on_binance(msg.get("data") if isinstance(msg.get("data"), dict) else msg)
        elif v == "okx":
            self._on_okx(msg)
        elif v == "bitget":
            self._on_bitget(msg)
        elif v == "hyperliquid":
            self._on_hyperliquid(msg)

    def _base_from_symbol(self, sym: str) -> str:
        sym = str(sym).upper()
        q = self.quote
        return sym[: -len(q)] if sym.endswith(q) and len(sym) > len(q) else sym

    def _on_bybit(self, msg: dict) -> None:
        if not str(msg.get("topic", "")).startswith("orderbook."):
            return  # subscribe/pong acks
        data = msg.get("data") or {}
        base = self._base_from_symbol(data.get("s", ""))
        st = self.states.get(base)
        if st is None:
            return
        st.touch()
        bids, asks = _levels(data.get("b")), _levels(data.get("a"))
        kind = msg.get("type")
        if kind == "snapshot":
            st.apply_snapshot(bids, asks)
            st.meta["u"] = int(data.get("u", 0) or 0)
            return
        if kind != "delta":
            return
        u = int(data.get("u", 0) or 0)
        prev = int(st.meta.get("u", 0) or 0)
        if not prev:
            return  # delta before the snapshot → ignore, wait for it
        if u != prev + 1:
            st.synced = False
            st.gap = True  # sequence break → reconnect will re-snapshot
            return
        st.apply_delta(bids, asks)
        st.meta["u"] = u

    def _binance_event(
        self,
        st: BookState,
        ev_U: int,
        ev_u: int,
        ev_pu: int,
        bids: list[tuple[float, float]],
        asks: list[tuple[float, float]],
    ) -> None:
        """Chain one depthUpdate event onto a seeded book (binance/aster)."""
        seed_id = int(st.meta.get("seed_id", 0) or 0)
        prev_u = int(st.meta.get("prev_u", 0) or 0)
        if not prev_u:
            if seed_id and ev_U <= seed_id + 1 <= ev_u:
                # first event straddling the snapshot id → start the chain
                st.apply_delta(bids, asks)
                st.meta["prev_u"] = ev_u
                st.reset_resync()
            elif ev_u and ev_u <= seed_id:
                pass  # buffered event predating the snapshot → drain silently
            elif STRICT_CHAIN.get(self.venue, False):
                # strictly newer than the snapshot but not chaining → changes
                # were lost between snapshot and now → hide + reseed
                st.synced = False
            else:
                # relaxed (aster): REST id space lags the WS feed, so the first
                # live event becomes the new chain head WITHOUT applying its
                # delta; the snapshot book stays valid modulo a tiny gap that
                # a periodic reseed heals.
                st.meta["prev_u"] = ev_u
                st.reset_resync()
            return
        if ev_pu == prev_u:
            st.apply_delta(bids, asks)
            st.meta["prev_u"] = ev_u
            st.reset_resync()
        elif (not STRICT_CHAIN.get(self.venue, False)
              and _now_ms() - int(st.meta.get("seeded_ms", 0) or 0) >= RELAXED_RESEED_SEC * 1000):
            # relaxed venues: periodic full reseed heals accumulated drift
            st.synced = False
        else:
            # chain broken → the local book is no longer trustworthy:
            # hide it (get_book → REST fallback) and reseed on the next event
            st.meta["prev_u"] = 0
            st.synced = False

    def _on_binance(self, data: dict) -> None:
        if not isinstance(data, dict) or data.get("e") != "depthUpdate":
            return
        base = self._base_from_symbol(data.get("s", ""))
        st = self.states.get(base)
        if st is None:
            return
        st.touch()
        bids, asks = _levels(data.get("b")), _levels(data.get("a"))
        ev_u = int(data.get("u", 0) or 0)
        ev_U = int(data.get("U", 0) or 0)
        ev_pu = int(data.get("pu", 0) or 0)
        if not st.synced:
            # Buffer the event, then (when the adaptive backoff allows) take a
            # REST snapshot and replay the buffer on top of it: the straddling
            # event is almost certainly already in the buffer, so the chain
            # starts on the first attempt instead of chasing the live feed.
            st.buf.append((ev_U, ev_u, ev_pu, bids, asks))
            if len(st.buf) > _BUF_CAP:
                del st.buf[:-_BUF_CAP]
            if not st.note_resync():
                return
            try:
                snap = self._rest_snapshot(base)
            except Exception as e:  # noqa: BLE001 — REST hiccup ≠ socket error
                self.last_error = f"snapshot {base}: {e}"
                return
            if not snap:
                return
            sb, sa, meta = snap
            seed_id = int(meta.get("lastUpdateId", 0) or 0)
            if not seed_id:
                return
            st.apply_snapshot(sb, sa)
            st.meta["seed_id"] = seed_id
            st.meta["prev_u"] = 0
            st.meta["seeded_ms"] = _now_ms()
            st.synced = True
            buf, st.buf = st.buf, []
            for bU, bu, bpu, bb, ba in buf:
                if bu <= seed_id:
                    continue  # predates the snapshot → drain silently
                self._binance_event(st, bU, bu, bpu, bb, ba)
                if not st.synced:
                    break  # chain failed inside the replay → reseed later
            return
        self._binance_event(st, ev_U, ev_u, ev_pu, bids, asks)

    def _on_okx(self, msg: dict) -> None:
        arg = msg.get("arg") or {}
        if str(arg.get("channel", "")) != "books":
            return
        inst = str(arg.get("instId", ""))
        base = inst.split("-")[0].upper()
        st = self.states.get(base)
        if st is None:
            return
        rows = msg.get("data") or []
        if not rows:
            return
        row = rows[0]
        ctval = float(_okx_ctval_map().get(inst, 0) or 0)
        if ctval <= 0:
            return  # cannot scale contracts → leave the book to REST
        st.touch()
        bids = _levels(row.get("bids"), ctval)
        asks = _levels(row.get("asks"), ctval)
        seq = int(row.get("seqId", 0) or 0)
        action = msg.get("action")
        if action == "snapshot":
            st.apply_snapshot(bids, asks)
            st.meta["seq"] = seq
            return
        if action != "update":
            return
        prev = int(st.meta.get("seq", 0) or 0)
        if not prev:
            return  # update before the snapshot → ignore
        prev_seq = int(row.get("prevSeqId", 0) or 0)
        # OKX seqId is a global per-instrument counter (step > 1 per push):
        # continuity = prevSeqId == stored seq, NOT seq == prev + 1.
        ok = (prev_seq == prev) if prev_seq else (seq == prev + 1)
        if not ok:
            st.synced = False
            st.gap = True  # gap → reconnect re-snapshots
            return
        st.apply_delta(bids, asks)
        st.meta["seq"] = seq

    def _on_bitget(self, msg: dict) -> None:
        arg = msg.get("arg") or {}
        if str(arg.get("channel", "")) != "books":
            return
        base = self._base_from_symbol(str(arg.get("instId", "")))
        st = self.states.get(base)
        if st is None:
            return
        rows = msg.get("data") or []
        if not rows:
            return
        row = rows[0]
        st.touch()
        bids, asks = _levels(row.get("bids")), _levels(row.get("asks"))
        action = msg.get("action")
        if action == "snapshot":
            st.apply_snapshot(bids, asks)
            st.meta["seq"] = int(row.get("seqId", 0) or 0)
            return
        if action != "update":
            return
        seq = int(row.get("seqId", 0) or 0)
        prev = int(row.get("prevSeqId", 0) or 0)
        known = int(st.meta.get("seq", 0) or 0)
        if not known:
            return  # update before the snapshot → ignore
        # continuity: prevSeqId must match the stored seq, seq = prev + 1
        ok = (prev == known and seq == prev + 1) if prev else (seq == known + 1)
        if not ok:
            st.synced = False
            st.gap = True
            return
        st.apply_delta(bids, asks)
        if seq:
            st.meta["seq"] = seq

    def _on_hyperliquid(self, msg: dict) -> None:
        if str(msg.get("channel", "")) != "l2Book":
            return
        data = msg.get("data") or {}
        base = str(data.get("coin", "")).upper()
        st = self.states.get(base)
        if st is None:
            return
        st.touch()
        levels = data.get("levels") or [[], []]

        def conv(rows: Any) -> list[tuple[float, float]]:
            out: list[tuple[float, float]] = []
            for r in rows or []:
                try:
                    out.append((float(r["px"]), float(r["sz"])))
                except (TypeError, KeyError, ValueError):
                    continue
            return out

        st.apply_snapshot(conv(levels[0]), conv(levels[1]))

    # -- main loop ----------------------------------------------------------
    def _needs_resync(self) -> bool:
        """True when a previously synced book hit a sequence gap.

        "Not synced yet" (waiting for the first snapshot) does NOT trigger a
        reconnect — only a break in an established sequence does.
        """
        return any(st.gap for st in self.states.values())

    def _on_disconnect(self) -> None:
        """Detect symbols that keep killing the connection.

        An instrument that does not exist on a venue (the exchange closes the
        socket on a bad subscription) shows up as: short-lived connections
        where this symbol received zero messages. After 3 such connections the
        symbol is culled to the REST fallback so healthy symbols on the same
        connection stop being collateral damage.
        """
        lifetime = time.monotonic() - self._conn_started
        for b in self._active_bases():
            st = self.states.get(b)
            if st is None:
                continue
            if st.msgs > self._msgs_at_start.get(b, 0) or lifetime >= 5.0:
                self._base_failures[b] = 0
                continue
            fails = self._base_failures.get(b, 0) + 1
            self._base_failures[b] = fails
            if fails >= 3:
                self._disabled.add(b)
                print(f"[ws] {self.venue}: {b} culled to REST fallback "
                      f"(no data on {fails} short-lived connections)",
                      file=sys.stderr)

    def _run(self) -> None:
        from websockets.sync.client import connect as ws_connect
        from websockets.exceptions import ConnectionClosed

        ka = _KEEPALIVE_SEC.get(self.venue, 0.0)
        backoff = 1.0
        while not self.stop.is_set():
            ws = None
            try:
                self.status = "connecting"
                ws = ws_connect(self._connect_url(), open_timeout=10,
                                ping_interval=20, ping_timeout=15, close_timeout=3,
                                max_size=2 ** 22)
                self.connects += 1
                backoff = 1.0
                for st in self.states.values():
                    st.synced = False
                    st.meta = {}
                    st.gap = False
                self._conn_started = time.monotonic()
                self._msgs_at_start = {b: st.msgs for b, st in self.states.items()}
                self._last_ka = self._conn_started
                for text in self._sub_messages(self._active_bases()):
                    ws.send(text)
                self.status = "live"
                while not self.stop.is_set():
                    try:
                        raw = ws.recv(timeout=0.5)
                    except TimeoutError:
                        raw = None
                    if raw is not None:
                        self.handle_message(raw)
                    now = time.monotonic()
                    if ka and now - self._last_ka > ka:
                        kmsg = self._keepalive_msg()
                        if kmsg:
                            ws.send(kmsg)
                        self._last_ka = now
                    with self._lock:
                        pending = list(self._pending)
                        self._pending.clear()
                    if pending:
                        for text in self._sub_messages(pending):
                            ws.send(text)
                    if self._needs_resync() and self.venue in ("bybit", "okx", "bitget"):
                        break  # reconnect → server sends a fresh snapshot
            except Exception as e:  # noqa: BLE001 — any socket error → reconnect
                self.last_error = str(e)
            finally:
                self._on_disconnect()
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
            if self.stop.is_set():
                break
            self.status = "backoff"
            time.sleep(min(backoff, 30.0))
            backoff *= 1.7

    # -- readout ------------------------------------------------------------
    def get_book(self, base: str, now_ms: int, max_stale_ms: int) -> dict | None:
        b = str(base).upper()
        if b in self._disabled:
            return None
        st = self.states.get(b)
        if st is None or not st.synced:
            return None
        if not st.last_msg_ms or now_ms - st.last_msg_ms > max_stale_ms:
            return None
        return st.to_book()

    def stats(self) -> dict[str, Any]:
        now = _now_ms()
        bases = {}
        for b, st in self.states.items():
            best = st.best()
            bases[b] = {
                "synced": st.synced,
                "age_ms": now - st.last_msg_ms if st.last_msg_ms else None,
                "msgs": st.msgs,
                "resyncs": st.resyncs,
                "disabled": b in self._disabled,
                "best_bid": best[0] if best else None,
                "best_ask": best[2] if best else None,
            }
        return {
            "status": self.status,
            "connects": self.connects,
            "last_error": self.last_error,
            "disabled": sorted(self._disabled),
            "bases": bases,
        }


# ── Process-wide manager ──────────────────────────────────────────────────

_STREAM: "WsQuoteStream | None" = None
_STREAM_LOCK = threading.Lock()


class WsQuoteStream:
    """Registry of venue workers; safe to share across threads."""

    def __init__(self, max_stale_sec: float = 10.0) -> None:
        self.max_stale_sec = float(max_stale_sec)
        self.workers: dict[str, _VenueWorker] = {}
        self.unsupported: set[str] = set()
        self._lock = threading.Lock()

    def ensure_started(self, pairs: set[tuple[str, str]], quote: str = "USDT") -> None:
        """pairs: {(venue, base)} — idempotent; adds symbols to live workers."""
        by_venue: dict[str, set[str]] = {}
        for venue, base in pairs:
            v = str(venue).lower()
            if v not in WS_VENUES:
                self.unsupported.add(v)
                continue
            by_venue.setdefault(v, set()).add(str(base).upper())
        with self._lock:
            for v, bases in by_venue.items():
                w = self.workers.get(v)
                if w is None or not w._thread.is_alive():
                    self.workers[v] = _VenueWorker(v, bases, quote)
                    self.workers[v].start()
                else:
                    w.add_bases(bases - w.bases)

    def get_book(self, venue: str, base: str) -> tuple[dict, float] | None:
        """(book, age_sec) when a fresh live book exists; None → REST fallback."""
        w = self.workers.get(str(venue).lower())
        if w is None:
            return None
        book = w.get_book(base, _now_ms(), int(self.max_stale_sec * 1000))
        if book is None:
            return None
        age = (_now_ms() - w.states[str(base).upper()].last_msg_ms) / 1000.0
        return book, age

    def stats(self) -> dict[str, Any]:
        with self._lock:
            out = {
                "max_stale_sec": self.max_stale_sec,
                "workers": {v: w.stats() for v, w in self.workers.items()},
            }
            if self.unsupported:
                out["rest_only_venues"] = sorted(self.unsupported)
            return out

    def stop_all(self) -> None:
        with self._lock:
            for w in self.workers.values():
                w.stop.set()
            for w in self.workers.values():
                w.join(2.0)
            self.workers.clear()


def stream() -> WsQuoteStream | None:
    """Active stream manager or None when the WS layer is disabled."""
    return _STREAM


def start_stream(max_stale_sec: float = 10.0) -> WsQuoteStream:
    global _STREAM
    with _STREAM_LOCK:
        if _STREAM is None:
            _STREAM = WsQuoteStream(max_stale_sec)
        else:
            _STREAM.max_stale_sec = float(max_stale_sec)
        return _STREAM


def stop_all() -> None:
    global _STREAM
    with _STREAM_LOCK:
        if _STREAM is not None:
            _STREAM.stop_all()
            _STREAM = None


# ── Config-driven startup (runner / watcher) ──────────────────────────────


def _bases_from_cfg(cfg: dict[str, Any]) -> list[str]:
    sc = cfg.get("spreadConvergence") or {}
    quote = str(sc.get("quote") or cfg.get("cash", "USDT")).upper()

    def split(sym: str) -> str:
        s = str(sym).strip().upper()
        return s[: -len(quote)] if s.endswith(quote) and len(s) > len(quote) else s

    raw = sc.get("symbols")
    out: list[str] = []
    if isinstance(raw, list) and raw:
        for s in raw:
            b = split(s)
            if b and b not in out:
                out.append(b)
        return out
    b = split(sc.get("symbol", ""))
    return [b] if b else []


def ensure_started_for_cfg(
    cfg: dict[str, Any], positions_path: Path | None = None
) -> WsQuoteStream | None:
    """Start / refresh the WS stream from the spread-convergence config.

    Subscribes the watchlist bases plus every base/venue of open positions
    (a position can outlive its watchlist entry). Returns None when the
    feature is disabled (quoteStream=false) — then the strategy works in
    the legacy REST-only mode.
    """
    sc = cfg.get("spreadConvergence") or {}
    if not bool(sc.get("quoteStream", True)):
        stop_all()
        return None
    quote = str(sc.get("quote") or cfg.get("cash", "USDT")).upper()
    venues = [str(v).lower() for v in sc.get("venues", [])]
    bases = _bases_from_cfg(cfg)
    pairs: set[tuple[str, str]] = {(v, b) for v in venues for b in bases}
    if positions_path is not None:
        try:
            from execution.pure_futures_executor import load_pure_futures_positions

            for p in load_pure_futures_positions(positions_path):
                if p.get("status") != "open":
                    continue
                base = str(p.get("base", "")).upper()
                if not base:
                    continue
                for key in ("long_venue", "short_venue"):
                    v = str(p.get(key, "")).lower()
                    if v:
                        pairs.add((v, base))
        except Exception as e:  # ledger unreadable → watchlist only
            print(f"[ws] positions scan skipped: {e}", file=sys.stderr)
    if not pairs:
        return None
    st = start_stream(float(sc.get("wsMaxStaleSec", 10.0) or 10.0))
    st.ensure_started(pairs, quote)
    return st
