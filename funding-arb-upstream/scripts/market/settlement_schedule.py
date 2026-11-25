#!/usr/bin/env python3
"""Next funding-settlement timestamps (public REST, cached).

The spread_convergence watcher uses this for the pre-settlement close: exit
both legs shortly BEFORE the settlement instant of the configured venue, so a
held position never crosses the timestamp at which the exchange credits/debits
funding (backtest-validated on DOOD/ERA: closing inside the last 2 minutes
turns Bybit funding from -1.5%..-2% per event into zero).

Design:
  - One public REST call per (venue, symbol) with a short TTL cache — the
    watcher evaluates positions every cycle, and `nextFundingTime` only
    changes at the settlement instant.
  - A cached timestamp that has already passed is treated as expired: the
    next call refetches, so the window [T-2min, T) is followed by the NEXT
    settlement (T+interval) right after T — no stale window, no double-fire.
  - Any failure returns None: the caller skips the check that cycle. We never
    guess a settlement time (a wrong guess could force or skip closes).

Supported venues: bybit, aster, binance, okx, bitget. Others return None
(pre-settlement close silently disabled for them).

All endpoints here are public market data: no API keys are used.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from venues.http_util import http_get_json

_TTL_SEC = 30.0

_cache: dict[tuple[str, str], tuple[int, float]] = {}
_lock = threading.Lock()


def _symbol(venue: str, base: str, quote: str) -> str:
    v, b, q = venue.lower(), base.upper(), quote.upper()
    if v in ("bybit", "aster", "binance"):
        return f"{b}{q}"
    if v == "okx":
        return f"{b}-{q}-SWAP"
    if v == "bitget":
        return f"{b}{q}"
    return f"{b}{q}"


def _fetch_next_ts(venue: str, base: str, quote: str) -> int | None:
    """Next settlement ts in ms from the venue's public API; None = unknown."""
    v = venue.lower()
    try:
        if v == "bybit":
            d = http_get_json(
                f"https://api.bybit.com/v5/market/tickers?category=linear"
                f"&symbol={_symbol(v, base, quote)}"
            )
            rows = (d.get("result") or {}).get("list") or []
            ts = int(float(rows[0].get("nextFundingTime") or 0)) if rows else 0
            return ts or None

        if v in ("aster", "binance"):
            host = "fapi.asterdex.com" if v == "aster" else "fapi.binance.com"
            d = http_get_json(
                f"https://{host}/fapi/v1/premiumIndex?symbol={_symbol(v, base, quote)}"
            )
            if isinstance(d, list):  # defensive: no-symbol variant returns a list
                d = d[0] if d else {}
            ts = int(float(d.get("nextFundingTime") or 0))
            return ts or None

        if v == "okx":
            d = http_get_json(
                f"https://www.okx.com/api/v5/public/funding-rate"
                f"?instId={_symbol(v, base, quote)}"
            )
            rows = d.get("data") or []
            ts = int(float(rows[0].get("nextFundingTime") or 0)) if rows else 0
            return ts or None

        if v == "bitget":
            d = http_get_json(
                f"https://api.bitget.com/api/v2/mix/market/tickers"
                f"?instType={quote.upper()}-FUTURES"
            )
            rows = d.get("data") or []
            want = _symbol(v, base, quote).upper()
            for r in rows:
                if str(r.get("symbol", "")).upper() == want:
                    ts = int(float(r.get("nextFundingTime") or 0))
                    return ts or None
            return None
    except Exception:
        return None
    return None  # venue without a settlement source


def next_settlement_ts(
    venue: str, base: str, quote: str = "USDT", ttl_sec: float = _TTL_SEC
) -> int | None:
    """Cached next settlement timestamp (ms) or None.

    Thread-safe. A cached ts in the past is stale by definition (settlement
    happened) and triggers a refetch on the next call.
    """
    v = str(venue).lower()
    b = str(base).upper()
    key = (v, b)
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > now * 1000 and now - hit[1] < ttl_sec:
            return hit[0]
    ts = _fetch_next_ts(v, b, quote)
    if ts:
        with _lock:
            _cache[key] = (ts, now)
    return ts


def clear_cache() -> None:
    """Test helper."""
    with _lock:
        _cache.clear()
