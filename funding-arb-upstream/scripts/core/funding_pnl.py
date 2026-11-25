#!/usr/bin/env python3
"""Funding PnL estimation for closed spread positions (report §13.2).

The ledger books gross capture and taker fees, but funding payments on the
two perp legs were previously invisible — §13.2 of the review explicitly
lists "funding PnL" as a metric the operator must see. This module estimates
it from PUBLIC funding-rate history (no keys needed):

  per settlement in [opened_at, closed_at]:
      long leg  PnL = −rate × V_long      (a long pays a positive rate)
      short leg PnL = +rate × V_short     (a short receives it)
      total     = rate × (V_short − V_long)

  where V = entry_price × qty of the leg (entry-price approximation of the
  mark notional at settlement time — documented, small for short holds).

Sources (public, read-only):
  bybit:  GET /v5/market/funding/history   (category=linear, 8h settlements)
  aster:  GET /fapi/v1/fundingRate          (binance-compatible, 8h)
Unsupported venues are reported as "unsupported" instead of guessed — the
metric only appears when it actually has data (same contract as
persistence.compute_metrics).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

import requests

_REQUEST_TIMEOUT = 10.0
_CACHE_TTL_SEC = 1800.0  # refetch venue funding history at most every 30 min


class UnsupportedVenueError(ValueError):
    """Funding history is not implemented for this venue."""


def _venue_symbol(base: str, quote: str) -> str:
    return f"{base.upper()}{quote.upper()}"


def _fetch_bybit(symbol: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    r = requests.get(
        "https://api.bybit.com/v5/market/funding/history",
        params={
            "category": "linear",
            "symbol": symbol,
            "startTime": start_ms,
            "endTime": end_ms,
            "limit": 200,
        },
        timeout=_REQUEST_TIMEOUT,
    )
    r.raise_for_status()
    rows = (r.json() or {}).get("result", {}).get("list", []) or []
    return [
        {"ts_ms": int(row["fundingRateTimestamp"]), "rate": float(row["fundingRate"])}
        for row in rows
    ]


def _fetch_aster(symbol: str, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
    r = requests.get(
        "https://fapi.asterdex.com/fapi/v1/fundingRate",
        params={
            "symbol": symbol,
            "startTime": start_ms,
            "endTime": end_ms,
            "limit": 1000,
        },
        timeout=_REQUEST_TIMEOUT,
    )
    r.raise_for_status()
    return [
        {"ts_ms": int(row["fundingTime"]), "rate": float(row["fundingRate"])}
        for row in (r.json() or [])
    ]


_FETCHERS: dict[str, Callable[[str, int, int], list[dict[str, Any]]]] = {
    "bybit": _fetch_bybit,
    "aster": _fetch_aster,
}


def fetch_funding_history(
    venue: str,
    base: str,
    quote: str,
    start_ms: int,
    end_ms: int,
    *,
    cache: dict | None = None,
) -> list[dict[str, Any]]:
    """Settlements [{ts_ms, rate}] for venue/base overlapping the window.

    Raises UnsupportedVenueError for venues without a public history fetcher.
    In-memory per-call cache keyed (venue, base) avoids refetching for every
    closed position of the same symbol in one metrics run.
    """
    key = (venue.lower(), base.upper())
    fetcher = _FETCHERS.get(key[0])
    if fetcher is None:
        raise UnsupportedVenueError(venue)
    if cache is not None and key in cache:
        ts, rows = cache[key]
        if time.time() - ts < _CACHE_TTL_SEC:
            return rows
    symbol = _venue_symbol(base, quote)
    # fetch a window slightly wider than requested so cache entries stay
    # useful for neighbouring positions
    rows = fetcher(symbol, start_ms - 8 * 3600 * 1000, end_ms + 8 * 3600 * 1000)
    if cache is not None:
        cache[key] = (time.time(), rows)
    return rows


def funding_pnl_for_position(
    pos: dict[str, Any],
    quote: str = "USDT",
    *,
    fetch: Callable[..., list[dict[str, Any]]] = fetch_funding_history,
    cache: dict | None = None,
    now_ms: int | None = None,
) -> dict[str, Any] | None:
    """Estimated funding PnL for one closed position, or None when it cannot
    be computed (unsupported venue, no qty/prices, open position)."""
    closed_ms = pos.get("closed_at_ms")
    opened_ms = pos.get("opened_at_ms")
    qty = float(pos.get("qty") or 0)
    long_px = float(pos.get("long_price") or 0)
    short_px = float(pos.get("short_price") or 0)
    lv = str(pos.get("long_venue") or "").lower()
    sv = str(pos.get("short_venue") or "").lower()
    base = str(pos.get("base") or "")
    if not (closed_ms and opened_ms and closed_ms > opened_ms):
        return None
    if qty <= 0 or long_px <= 0 or short_px <= 0 or not base:
        return None
    if lv not in _FETCHERS or sv not in _FETCHERS:
        raise UnsupportedVenueError(lv if lv not in _FETCHERS else sv)

    v_long = long_px * qty
    v_short = short_px * qty
    settlements = fetch(lv, base, quote, opened_ms, closed_ms, cache=cache)
    settlements += fetch(sv, base, quote, opened_ms, closed_ms, cache=cache)
    total = 0.0
    n = 0
    for s in settlements:
        ts, rate = int(s["ts_ms"]), float(s["rate"])
        if opened_ms <= ts <= closed_ms:
            # long pays a positive rate; short receives it
            total += rate * (v_short - v_long)
            n += 1
    return {
        "funding_pnl_usd": round(total, 6),
        "settlements": n,
        "base": base,
        "long_venue": lv,
        "short_venue": sv,
        "notional_long_usd": round(v_long, 2),
        "notional_short_usd": round(v_short, 2),
    }


def funding_pnl_summary(
    positions: list[dict[str, Any]],
    quote: str = "USDT",
    *,
    fetch: Callable[..., list[dict[str, Any]]] = fetch_funding_history,
) -> dict[str, Any]:
    """Aggregate over closed positions. Unsupported venues are collected in
    "unsupported" (never guessed); network errors degrade to "errors"."""
    cache: dict = {}
    out: dict[str, Any] = {"total_usd": 0.0, "n": 0, "per_position": [],
                           "unsupported": [], "errors": []}
    total, n = 0.0, 0
    for pos in positions:
        try:
            r = funding_pnl_for_position(pos, quote, fetch=fetch, cache=cache)
        except UnsupportedVenueError as e:
            v = str(e)
            if v and v not in out["unsupported"]:
                out["unsupported"].append(v)
            continue
        except Exception as e:
            out["errors"].append(f"{pos.get('id')}: {e}")
            continue
        if r is None:
            continue
        out["per_position"].append(r)
        total += r["funding_pnl_usd"]
        n += 1
    out["total_usd"] = round(total, 6)
    out["n"] = n
    if not out["unsupported"]:
        del out["unsupported"]
    if not out["errors"]:
        del out["errors"]
    return out


def load_closed_positions_from_mirror(db_file: Path) -> list[dict[str, Any]]:
    """Closed positions from the SQLite mirror (id, venues, window, snapshot)."""
    import sqlite3

    rows: list[dict[str, Any]] = []
    conn = sqlite3.connect(str(db_file), timeout=5.0)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        for row in conn.execute(
            "SELECT id, base, long_venue, short_venue, opened_at_ms, closed_at_ms,"
            " snapshot FROM positions WHERE status='closed'"
            " AND closed_at_ms IS NOT NULL"
        ).fetchall():
            pid, base, lv, sv, opened, closed, snap = row
            pos: dict[str, Any] = {
                "id": pid, "base": base, "long_venue": lv, "short_venue": sv,
                "opened_at_ms": opened, "closed_at_ms": closed,
            }
            try:
                snap_d = json.loads(snap) if snap else {}
                pos.update({
                    "qty": snap_d.get("qty"),
                    "long_price": snap_d.get("long_price"),
                    "short_price": snap_d.get("short_price"),
                })
            except Exception:
                pass
            rows.append(pos)
    finally:
        conn.close()
    return rows
