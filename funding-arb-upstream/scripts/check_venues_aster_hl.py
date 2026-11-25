#!/usr/bin/env python3
"""Live connectivity check: Aster + Hyperliquid venues.

Checks (public endpoints, no keys):
  1. Aster fapi: exchangeInfo rules, ticker, depth for a symbol
  2. Hyperliquid Info: meta universe (which coins listed), ticker, l2Book depth
  3. Which symbols are available on BOTH venues (candidates for spread pairs)
  4. Top-of-book executable spread for the candidate symbols

Usage: python3 scripts/check_venues_aster_hl.py [SYMBOL ...]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

from venues.http_util import http_get_json  # noqa: E402
from market.futures_depth import fetch_futures_depth  # noqa: E402


def check_aster(symbol: str) -> dict:
    out: dict = {"venue": "aster", "symbol": symbol}
    try:
        t0 = time.time()
        px = http_get_json(
            f"https://fapi.asterdex.com/fapi/v1/ticker/price?symbol={symbol}", timeout=15
        )
        out["last"] = float(px.get("price", 0))
        out["ticker_ms"] = int((time.time() - t0) * 1000)
    except Exception as e:
        out["error"] = f"ticker: {e}"
        return out
    try:
        book = fetch_futures_depth("aster", symbol[:-4] if symbol.endswith("USDT") else symbol)
        out["bids"] = len(book["bids"])
        out["asks"] = len(book["asks"])
        if book["bids"] and book["asks"]:
            out["bid"] = book["bids"][0][0]
            out["ask"] = book["asks"][0][0]
            out["top_depth_usd"] = round(
                book["bids"][0][0] * book["bids"][0][1]
                + book["asks"][0][0] * book["asks"][0][1], 0
            )
        out["ok"] = True
    except Exception as e:
        out["error"] = f"depth: {e}"
    return out


def check_hyperliquid(base: str) -> dict:
    out: dict = {"venue": "hyperliquid", "symbol": f"{base}USDT"}
    try:
        t0 = time.time()
        book = fetch_futures_depth("hyperliquid", base)
        out["latency_ms"] = int((time.time() - t0) * 1000)
        out["bids"] = len(book["bids"])
        out["asks"] = len(book["asks"])
        if book["bids"] and book["asks"]:
            out["bid"] = book["bids"][0][0]
            out["ask"] = book["asks"][0][0]
            out["top_depth_usd"] = round(
                book["bids"][0][0] * book["bids"][0][1]
                + book["asks"][0][0] * book["asks"][0][1], 0
            )
        out["ok"] = True
    except Exception as e:
        out["error"] = str(e)
    return out


def hl_universe() -> list[str]:
    """All perp coins listed on Hyperliquid mainnet."""
    import urllib.request
    req = urllib.request.Request(
        "https://api.hyperliquid.xyz/info",
        data=json.dumps({"type": "meta"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        meta = json.loads(r.read().decode())
    return [str(e.get("name", "")).upper() for e in meta.get("universe", [])]


def aster_universe() -> list[str]:
    info = http_get_json("https://fapi.asterdex.com/fapi/v1/exchangeInfo", timeout=20)
    return [
        str(s.get("symbol", "")).upper()
        for s in info.get("symbols", [])
        if s.get("status") == "TRADING" and str(s.get("symbol", "")).endswith("USDT")
    ]


def main() -> None:
    print("=" * 72)
    print("LIVE CONNECTIVITY CHECK: Aster (fapi.asterdex.com) + Hyperliquid (mainnet)")
    print("=" * 72)

    # 1. Universes
    try:
        au = set(aster_universe())
        print(f"\n[Aster] listed USDT perps: {len(au)}")
    except Exception as e:
        au = set()
        print(f"\n[Aster] exchangeInfo FAILED: {e}")
    try:
        hu = set(hl_universe())
        print(f"[Hyperliquid] listed perp coins: {len(hu)}")
    except Exception as e:
        hu = set()
        print(f"[Hyperliquid] meta FAILED: {e}")

    common = sorted(
        {f"{c}USDT" for c in hu} & au
    )
    print(f"[Both] symbols traded on BOTH: {len(common)}")
    if common:
        show = ", ".join(common[:40]) + (" ..." if len(common) > 40 else "")
        print(f"        examples: {show}")

    # 2. Requested symbols (default: try a few liquid candidates)
    bases = [s[:-4] if s.endswith("USDT") else s for s in sys.argv[1:]] or [
        "BTC", "ETH", "SOL", "HYPE", "DOOD"
    ]
    print("\n--- per-symbol depth check (top of book) ---")
    for b in bases:
        sym = f"{b}USDT"
        listed_a = sym in au
        listed_h = b.upper() in hu
        row = {"symbol": sym, "aster_listed": listed_a, "hl_listed": listed_h}
        if listed_a:
            row.update(check_aster(sym))
        if listed_h:
            row.update(check_hyperliquid(b))
        # executable cross-venue spread if both books live
        if listed_a and listed_h and row.get("ok"):
            try:
                ba = fetch_futures_depth("aster", b)
                bh = fetch_futures_depth("hyperliquid", b)
                if ba["asks"] and bh["bids"] and ba["bids"] and bh["asks"]:
                    ask_lo = min(ba["asks"][0][0], bh["asks"][0][0])
                    bid_hi = max(ba["bids"][0][0], bh["bids"][0][0])
                    ex_spread = (bid_hi - ask_lo) / ask_lo * 100
                    row["exec_spread_pct"] = round(ex_spread, 4)
            except Exception as e:
                row["spread_err"] = str(e)
        print(json.dumps(row, ensure_ascii=False))

    print("\nResult:", "OK — both venues reachable" if common else "check errors above")


if __name__ == "__main__":
    main()
