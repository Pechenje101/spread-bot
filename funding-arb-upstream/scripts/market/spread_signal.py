#!/usr/bin/env python3
"""Spread-convergence signal — executable price spread between two venues.

This is the signal engine for the `spread_convergence` strategy (perp long on
the cheap venue + perp short on the expensive venue, exit on convergence).
It replaces the funding-rate signal of the upstream `pure_futures` strategy
with an executable bid/ask spread taken from live order books.

Definitions (all taker, volume-aware VWAP through the book):

  Entry (open both legs):
    long_entry_price      = VWAP of asks on the CHEAP venue   (we buy)
    short_entry_price     = VWAP of bids on the EXPENSIVE venue (we sell)
    gross_entry_spread_pct = (short_entry - long_entry) / long_entry * 100

  Exit (close both legs):
    long_exit_price       = VWAP of bids on the long venue
    short_exit_price      = VWAP of asks on the short venue
    gross_exit_spread_pct = (short_exit - long_exit) / long_exit * 100

  Costs:
    roundtrip_fee_pct = 2 * (taker_fee_long + taker_fee_short)
    net_edge_pct = gross_entry_spread_pct
                   - roundtrip_fee_pct
                   - slippage_buffer_pct
                   - funding_buffer_pct (optional, default 0)

  Decisions:
    ENTRY: net_edge_pct >= entry_threshold_pct
    EXIT:  gross_exit_spread_pct <= exit_threshold_pct

Two different thresholds create a hysteresis band so the bot does not
flip-flop around a single value.

Only executable prices (ask for the long leg, bid for the short leg) are
used — never last/mark price.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from market.futures_depth import Book, fetch_futures_depth
from market import ws_books

# ── VWAP through the order book ────────────────────────────────────────────


def vwap_fill(
    levels: list[tuple[float, float]],
    qty_base: float | None = None,
) -> dict[str, float]:
    """Walk an order-book side and compute the volume-weighted executable price.

    levels: [(price, base_qty), ...] sorted by priority (asks ascending, bids descending).
    qty_base: target size in base units. None → top-of-book only (1 unit).

    Returns dict:
      avg_price   — VWAP of the consumed levels (0.0 if the book cannot fill)
      filled_qty  — base quantity actually fillable
      worst_price — worst level price touched (true "worst-case" taker price)
      notional    — avg_price * filled_qty
    If qty_base exceeds available depth, filled_qty < qty_base and the caller
    should reject the trade (insufficient liquidity at acceptable prices).
    """
    if not levels:
        return {"avg_price": 0.0, "filled_qty": 0.0, "worst_price": 0.0, "notional": 0.0}
    if qty_base is None or qty_base <= 0:
        px, q = levels[0]
        return {
            "avg_price": px,
            "filled_qty": q,
            "worst_price": px,
            "notional": px * min(q, q),
        }
    remaining = qty_base
    cost = 0.0
    filled = 0.0
    worst = 0.0
    for px, q in levels:
        take = min(remaining, q)
        if take <= 0:
            break
        cost += px * take
        filled += take
        remaining -= take
        worst = px
        if remaining <= 1e-12:
            break
    if filled <= 0:
        return {"avg_price": 0.0, "filled_qty": 0.0, "worst_price": 0.0, "notional": 0.0}
    avg = cost / filled
    return {
        "avg_price": avg,
        "filled_qty": filled,
        "worst_price": worst,
        "notional": avg * filled,
    }


# ── Book fetching with freshness stamp ─────────────────────────────────────


def fetch_books(
    venues: list[str],
    base: str,
    quote: str = "USDT",
    limit: int = 50,
) -> dict[str, dict[str, Any]]:
    """Fetch order books for all venues.

    Source priority per venue:
      1. Live WebSocket book (market/ws_books.py) when the stream is enabled,
         synced and fresh — zero round-trip, updated in milliseconds.
      2. REST snapshot (legacy path, also the automatic fallback whenever the
         WS book is missing/stale/unsupported).

    Returns {venue: {"book": Book, "fetched_at_ms": int, "source": "ws"|"rest",
    "exchange_ts": int|0}}. exchange_ts (REST, where the venue provides it) is
    the exchange-side publish time — books_fresh() checks BOTH clocks: a
    cached/proxied response can arrive "fresh" with stale data inside.
    Venues that fail are simply absent from the result (caller decides whether
    that blocks).
    """
    out: dict[str, dict[str, Any]] = {}
    stream = ws_books.stream()
    for v in venues:
        if stream is not None:
            got = stream.get_book(v, base)
            if got is not None:
                # WS book freshness is governed by the stream itself
                # (stale books are not served); mark "fetched now" so the
                # existing books_fresh() semantics stay untouched.
                out[v] = {
                    "book": got[0],
                    "fetched_at_ms": int(time.time() * 1000),
                    "source": "ws",
                    "exchange_ts": 0,
                }
                continue
        try:
            book = fetch_futures_depth(v, base, quote, limit=limit)
            ok = bool(book.get("bids")) and bool(book.get("asks"))
        except Exception:
            ok = False
            book = {"bids": [], "asks": []}
        out[v] = {
            "book": book if ok else None,
            "fetched_at_ms": int(time.time() * 1000),
            "source": "rest",
            "exchange_ts": int(float(book.get("ts") or 0)) if ok else 0,
        }
    return out


#: §13.2 stale-book rate counters (fresh vs stale freshness checks), shared
#: across processes via a tiny atomically rewritten JSON file. Tests redirect
#: it via the conftest isolation fixture.
BOOK_FRESHNESS_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "book_freshness.json"
)


def _note_freshness(fresh: bool) -> None:
    """Increment the freshness counter; NEVER let bookkeeping break trading."""
    try:
        stats: dict[str, Any] = {}
        try:
            stats.update(json.loads(BOOK_FRESHNESS_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
        key = "fresh" if fresh else "stale"
        stats[key] = int(stats.get(key, 0)) + 1
        stats["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        tmp = BOOK_FRESHNESS_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(stats), encoding="utf-8")
        tmp.replace(BOOK_FRESHNESS_PATH)
    except Exception:
        pass


def books_fresh(
    books: dict[str, dict[str, Any]], max_age_sec: float, *, record: bool = True
) -> tuple[bool, str]:
    """Check that every fetched book exists and is younger than max_age_sec.

    For REST books carrying an exchange publish timestamp the EXCHANGE age is
    checked as well — a response that took long or a stale cached snapshot
    must not pass just because the HTTP round-trip just finished.

    Every check is counted into BOOK_FRESHNESS_PATH (§13.2 stale-book rate)
    unless ``record=False``.
    """
    fresh, why = _books_fresh_impl(books, max_age_sec)
    if record:
        _note_freshness(fresh)
    return fresh, why


def _books_fresh_impl(
    books: dict[str, dict[str, Any]], max_age_sec: float
) -> tuple[bool, str]:
    now_ms = int(time.time() * 1000)
    for v, entry in books.items():
        if not entry.get("book"):
            return False, f"{v}: order book unavailable"
        age = (now_ms - int(entry["fetched_at_ms"])) / 1000.0
        if age > max_age_sec:
            return False, f"{v}: quote stale ({age:.1f}s > {max_age_sec}s)"
        exch_ts = int(entry.get("exchange_ts") or 0)
        if exch_ts > 0:
            exch_age = (now_ms - exch_ts) / 1000.0
            if exch_age > max_age_sec:
                return False, f"{v}: exchange data stale ({exch_age:.1f}s > {max_age_sec}s)"
    return True, "ok"


# ── Entry signal ───────────────────────────────────────────────────────────


def _roundtrip_fee_pct(fee_long: float, fee_short: float) -> float:
    """Full round-trip taker cost as % of notional (open + close, both legs)."""
    return 2.0 * (fee_long + fee_short)


def compute_entry_signal(
    base: str,
    books: dict[str, dict[str, Any]],
    *,
    trade_usd: float,
    quote: str = "USDT",
    taker_fee_pct: dict[str, float] | None = None,
    slippage_buffer_pct: float = 0.0,
    funding_buffer_pct: float = 0.0,
) -> dict[str, Any]:
    """Evaluate an entry signal from two venue order books.

    Direction is automatic: the venue with the lower ask is the long (cheap) leg,
    the other is the short (expensive) leg. Both directions are supported.

    Returns a dict with:
      ok, reason
      direction: "forward" (venue_a long / venue_b short) or "reverse" (swapped)
      long_venue, short_venue
      long_entry_price, short_entry_price   — VWAP taker prices
      long_worst_price, short_worst_price   — worst level touched
      fillable_qty (base units, min of the two legs)
      gross_entry_spread_pct, roundtrip_fee_pct, net_edge_pct
      open (bool) — final decision
    """
    fees = taker_fee_pct or {}
    venue_ids = [str(v) for v in books.keys()]
    if len(venue_ids) != 2:
        return {"ok": False, "open": False, "reason": f"need exactly 2 venues, got {venue_ids}"}
    a, b = venue_ids[0], venue_ids[1]
    ba = books[a].get("book")
    bb = books[b].get("book")
    if not ba or not bb:
        return {"ok": False, "open": False, "reason": "order book missing for one/both venues"}

    ask_a = ba["asks"][0][0]
    ask_b = bb["asks"][0][0]
    if ask_a <= 0 or ask_b <= 0:
        return {"ok": False, "open": False, "reason": "invalid ask prices"}

    # Target base quantity implied by trade_usd at the cheaper venue's top ask.
    ref_ask = min(ask_a, ask_b)
    qty_base = trade_usd / ref_ask

    # Executable VWAP for each side of the trade.
    if ask_a <= ask_b:
        long_venue, short_venue = a, b
        long_fill = vwap_fill(ba["asks"], qty_base)
        short_fill = vwap_fill(bb["bids"], qty_base)
    else:
        long_venue, short_venue = b, a
        long_fill = vwap_fill(bb["asks"], qty_base)
        short_fill = vwap_fill(ba["bids"], qty_base)

    if long_fill["filled_qty"] <= 0 or short_fill["filled_qty"] <= 0:
        return {"ok": False, "open": False, "reason": "empty book side on one/both venues"}

    fillable = min(long_fill["filled_qty"], short_fill["filled_qty"])
    depth_shortfall = fillable < qty_base * 0.999
    long_entry = long_fill["avg_price"]
    short_entry = short_fill["avg_price"]
    if long_entry <= 0 or short_entry <= 0:
        return {"ok": False, "open": False, "reason": "unfillable size in the books"}

    gross_spread = (short_entry - long_entry) / long_entry * 100.0
    fee_long = float(fees.get(long_venue, 0.0))
    fee_short = float(fees.get(short_venue, 0.0))
    rt_fee = _roundtrip_fee_pct(fee_long, fee_short)
    net_edge = gross_spread - rt_fee - slippage_buffer_pct - funding_buffer_pct

    return {
        "ok": True,
        "open": False,  # caller applies the threshold
        "base": base.upper(),
        "quote": quote.upper(),
        "direction": "forward" if long_venue == a else "reverse",
        "long_venue": long_venue,
        "short_venue": short_venue,
        "qty_base_target": qty_base,
        "qty_base_fillable": fillable,
        "depth_shortfall": depth_shortfall,
        "long_entry_price": long_entry,
        "short_entry_price": short_entry,
        "long_worst_price": long_fill["worst_price"],
        "short_worst_price": short_fill["worst_price"],
        "gross_entry_spread_pct": round(gross_spread, 6),
        "roundtrip_fee_pct": round(rt_fee, 6),
        "slippage_buffer_pct": slippage_buffer_pct,
        "funding_buffer_pct": funding_buffer_pct,
        "net_edge_pct": round(net_edge, 6),
        "taker_fee_pct": {long_venue: fee_long, short_venue: fee_short},
    }


def decide_entry(signal: dict[str, Any], entry_threshold_pct: float) -> dict[str, Any]:
    """Apply the entry threshold to a computed signal.

    Rejects when: book missing, depth cannot cover the size, or net_edge below
    the threshold. The threshold is compared against net_edge (after all costs),
    as specified.
    """
    out = dict(signal)
    if not signal.get("ok"):
        return out
    net_edge = float(signal["net_edge_pct"])
    if signal.get("depth_shortfall"):
        out["open"] = False
        out["reason"] = "depth insufficient for full size (fillable < target)"
        return out
    out["open"] = net_edge >= entry_threshold_pct
    out["entry_threshold_pct"] = entry_threshold_pct
    out["reason"] = (
        f"net_edge {net_edge:.4f}% >= threshold {entry_threshold_pct:.4f}%"
        if out["open"]
        else f"net_edge {net_edge:.4f}% < threshold {entry_threshold_pct:.4f}%"
    )
    return out


# ── Exit signal ────────────────────────────────────────────────────────────


def compute_exit_signal(
    pos: dict[str, Any],
    books: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate the exit (closing) spread for an open spread-convergence position.

    Closing prices are the opposite side of the book vs entry:
      long leg closes on BIDS of the long venue
      short leg closes on ASKS of the short venue
    exit_spread_pct = (short_exit - long_exit) / long_exit * 100

    Profit condition: exit_spread < entry_spread - fees. The caller compares
    exit_spread against exit_threshold_pct (hysteresis vs entry).
    """
    long_venue = str(pos.get("long_venue", ""))
    short_venue = str(pos.get("short_venue", ""))
    qty = float(pos.get("qty", 0) or min(float(pos.get("long_qty", 0)), float(pos.get("short_qty", 0))))
    lb = books.get(long_venue, {}).get("book")
    sb = books.get(short_venue, {}).get("book")
    if not lb or not sb:
        return {"ok": False, "close": False, "reason": "order book missing for one/both legs"}
    long_fill = vwap_fill(lb["bids"], qty)
    short_fill = vwap_fill(sb["asks"], qty)
    if long_fill["filled_qty"] <= 0 or short_fill["filled_qty"] <= 0:
        return {"ok": False, "close": False, "reason": "empty book side on one/both legs"}

    long_exit = long_fill["avg_price"]
    short_exit = short_fill["avg_price"]
    exit_spread = (short_exit - long_exit) / long_exit * 100.0
    entry_spread = float(pos.get("entry_spread_pct", 0.0) or 0.0)

    # Unhedged P&L estimate in % of notional: capture = entry_spread - exit_spread,
    # minus roundtrip fees stored on the position (or recomputed by caller).
    capture_pct = entry_spread - exit_spread

    return {
        "ok": True,
        "close": False,  # caller applies the threshold
        "qty_base_fillable": min(long_fill["filled_qty"], short_fill["filled_qty"]),
        "long_exit_price": long_exit,
        "short_exit_price": short_exit,
        "long_worst_price": long_fill["worst_price"],
        "short_worst_price": short_fill["worst_price"],
        "exit_spread_pct": round(exit_spread, 6),
        "entry_spread_pct": entry_spread,
        "capture_pct": round(capture_pct, 6),
    }


def decide_exit(exit_sig: dict[str, Any], exit_threshold_pct: float) -> dict[str, Any]:
    """Apply the exit threshold: close when exit spread has converged to <= threshold."""
    out = dict(exit_sig)
    if not exit_sig.get("ok"):
        return out
    esp = float(exit_sig["exit_spread_pct"])
    out["close"] = esp <= exit_threshold_pct
    out["exit_threshold_pct"] = exit_threshold_pct
    out["reason"] = (
        f"exit_spread {esp:.4f}% <= threshold {exit_threshold_pct:.4f}%"
        if out["close"]
        else f"exit_spread {esp:.4f}% > threshold {exit_threshold_pct:.4f}%"
    )
    return out


# ── One-shot helpers used by runner / CLI ──────────────────────────────────


def entry_decision(
    base: str,
    venues: list[str],
    *,
    trade_usd: float,
    entry_threshold_pct: float,
    quote: str = "USDT",
    taker_fee_pct: dict[str, float] | None = None,
    slippage_buffer_pct: float = 0.0,
    funding_buffer_pct: float = 0.0,
    max_quote_age_sec: float = 3.0,
    book_limit: int = 50,
) -> dict[str, Any]:
    """Fetch books → freshness check → signal → threshold. Single entry point."""
    books = fetch_books(venues, base, quote, limit=book_limit)
    sources = {v: str((books.get(v) or {}).get("source", "rest")) for v in venues}
    fresh, why = books_fresh(books, max_quote_age_sec)
    if not fresh:
        return {"ok": False, "open": False, "reason": why, "quote_sources": sources}
    sig = compute_entry_signal(
        base,
        books,
        trade_usd=trade_usd,
        quote=quote,
        taker_fee_pct=taker_fee_pct,
        slippage_buffer_pct=slippage_buffer_pct,
        funding_buffer_pct=funding_buffer_pct,
    )
    if not sig.get("ok"):
        return sig
    return decide_entry(sig, entry_threshold_pct) | {"quote_sources": sources}


def exit_decision(
    pos: dict[str, Any],
    *,
    exit_threshold_pct: float,
    quote: str = "USDT",
    max_quote_age_sec: float = 3.0,
    book_limit: int = 50,
) -> dict[str, Any]:
    """Fetch books for the position's venues → exit signal → threshold."""
    venues = [str(pos.get("long_venue", "")), str(pos.get("short_venue", ""))]
    if not all(venues):
        return {"ok": False, "close": False, "reason": "position missing venue fields"}
    books = fetch_books(venues, str(pos.get("base", "")), quote, limit=book_limit)
    sources = {v: str((books.get(v) or {}).get("source", "rest")) for v in venues}
    fresh, why = books_fresh(books, max_quote_age_sec)
    if not fresh:
        return {"ok": False, "close": False, "reason": why, "quote_sources": sources}
    sig = compute_exit_signal(pos, books)
    if not sig.get("ok"):
        return sig
    return decide_exit(sig, exit_threshold_pct) | {"quote_sources": sources}
