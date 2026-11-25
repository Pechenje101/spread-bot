#!/usr/bin/env python3
"""Scan all symbols common to Aster + Hyperliquid and rank them by the
spread-convergence entry signal (executable VWAP spread, net of fees).

Uses the production signal path: market.spread_signal (VWAP, auto direction,
net_edge). This is an end-to-end test of the aster<->hyperliquid pair.

Usage: python3 scripts/scan_aster_hl_candidates.py [--trade-usd 1000] [--top 15]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

from market.spread_signal import (  # noqa: E402
    compute_entry_signal,
    fetch_books,
    books_fresh,
)

TRADE_USD = 1000.0
FEES = {"aster": 0.04, "hyperliquid": 0.045}  # taker % per side


def common_symbols() -> list[str]:
    import urllib.request

    from venues.http_util import http_get_json

    req = urllib.request.Request(
        "https://api.hyperliquid.xyz/info",
        data=json.dumps({"type": "meta"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        meta = json.loads(r.read().decode())
    hu = {str(e.get("name", "")).upper() for e in meta.get("universe", [])}

    info = http_get_json("https://fapi.asterdex.com/fapi/v1/exchangeInfo", timeout=20)
    au = {
        str(s.get("symbol", "")).upper()
        for s in info.get("symbols", [])
        if s.get("status") == "TRADING" and str(s.get("symbol", "")).endswith("USDT")
    }
    return sorted({f"{c}USDT" for c in hu} & au)


def main() -> None:
    syms = common_symbols()
    bases = [s[:-4] for s in syms]
    print(f"Scanning {len(bases)} common symbols, trade_usd={TRADE_USD:.0f}, "
          f"fees={FEES} ...")
    rows: list[dict] = []
    t_start = time.time()
    for i, base in enumerate(bases):
        try:
            books = fetch_books(["aster", "hyperliquid"], base, limit=50)
            fresh, _ = books_fresh(books, max_age_sec=10.0)
            if not fresh:
                continue
            sig = compute_entry_signal(
                base, books, trade_usd=TRADE_USD, taker_fee_pct=FEES
            )
            if not sig.get("ok"):
                continue
            rows.append({
                "base": base,
                "gross": sig["gross_entry_spread_pct"],
                "net_edge": sig["net_edge_pct"],
                "long_v": sig["long_venue"],
                "short_v": sig["short_venue"],
                "dir": sig["direction"],
                "shortfall": sig.get("depth_shortfall", False),
            })
        except Exception:
            continue
        if (i + 1) % 25 == 0:
            print(f"  ... {i + 1}/{len(bases)} done ({time.time() - t_start:.0f}s)")
        time.sleep(0.08)  # be polite to public endpoints

    rows.sort(key=lambda r: abs(r["gross"]), reverse=True)
    print(f"\n{'base':<12} {'gross%':>8} {'net_edge%':>10}  {'long@':<12} {'short@':<12} depth")
    print("-" * 72)
    for r in rows[:20]:
        print(f"{r['base']:<12} {r['gross']:>8.3f} {r['net_edge']:>10.3f}  "
              f"{r['long_v']:<12} {r['short_v']:<12} "
              f"{'SHORTFALL' if r['shortfall'] else 'ok'}")
    n_open = sum(1 for r in rows if r["net_edge"] >= 0.5 and not r["shortfall"])
    print(f"\nTotal computable: {len(rows)}/{len(bases)}; "
          f"with net_edge >= 0.5%: {n_open}")
    # save full snapshot for reference (в data/, не в кодовую директорию)
    out = Path(SCRIPTS_DIR) / "data" / "scan_aster_hl_snapshot.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, indent=1))
    print(f"saved: {out}")


if __name__ == "__main__":
    main()
