# -*- coding: utf-8 -*-
"""Live depth measurement for ERAUSDT on Aster and Bybit.

Uses the bot's own production depth path (futures_depth.fetch_books).
Measures, for $1000 notional:
  - top-of-book spread per venue
  - ask-side VWAP (buy) and bid-side VWAP (sell) + slippage vs mid
  - executable entry spread for both hedge directions
Saves scripts/era_live_depth.json for the backtest report.
"""
import json
import sys
import time

sys.path.insert(0, "/home/z/my-project/funding-arb-upstream/scripts")

from market.futures_depth import fetch_futures_depth  # noqa: E402

SYMBOL = "ERAUSDT"
TRADE_USD = 1000.0
FEES_PCT = {"aster": 0.04, "bybit": 0.055}
OUT = "/home/z/my-project/scripts/era_live_depth.json"


def walk_book(levels, side, trade_usd):
    """VWAP over `trade_usd` notional. side='ask' -> buying (price ascending),
    side='bid' -> selling (price descending). Returns (vwap, filled_usd)."""
    filled = 0.0
    cost = 0.0
    for price, qty in levels:
        notional = price * qty
        take = min(notional, trade_usd - filled)
        cost += take * price
        filled += take
        if filled >= trade_usd - 1e-9:
            break
    if filled <= 0:
        return None, 0.0
    return cost / filled, filled


def main():
    out = {"symbol": SYMBOL, "ts": int(time.time() * 1000), "trade_usd": TRADE_USD,
           "venues": {}, "pairs": {}}
    mids = {}
    books = {}
    for venue in ("aster", "bybit"):
        try:
            books[venue] = fetch_futures_depth(venue, "ERA", "USDT", limit=50)
        except Exception as e:  # noqa: BLE001
            out["venues"][venue] = {"error": str(e)}
    for name, bk in books.items():
        bids = [(float(p), float(q)) for p, q in bk.get("bids", []) if float(q) > 0]
        asks = [(float(p), float(q)) for p, q in bk.get("asks", []) if float(q) > 0]
        if not bids or not asks:
            out["venues"][name] = {"error": "empty book"}
            continue
        bids.sort(key=lambda x: -x[0])
        asks.sort(key=lambda x: x[0])
        best_bid, best_ask = bids[0][0], asks[0][0]
        mid = (best_bid + best_ask) / 2.0
        mids[name] = mid
        buy_vwap, buy_filled = walk_book(asks, "ask", TRADE_USD)
        sell_vwap, sell_filled = walk_book(bids, "bid", TRADE_USD)
        out["venues"][name] = {
            "best_bid": best_bid, "best_ask": best_ask, "mid": mid,
            "top_spread_pct": (best_ask - best_bid) / mid * 100.0,
            "buy_vwap_1000": buy_vwap,
            "sell_vwap_1000": sell_vwap,
            "buy_filled_usd": round(buy_filled, 2),
            "sell_filled_usd": round(sell_filled, 2),
            "buy_slip_pct": (buy_vwap - mid) / mid * 100.0 if buy_vwap else None,
            "sell_slip_pct": (mid - sell_vwap) / mid * 100.0 if sell_vwap else None,
        }

    if "aster" in mids and "bybit" in mids:
        a, b = out["venues"]["aster"], out["venues"]["bybit"]
        # Direction 1: long Aster / short Bybit -> buy Aster askVWAP, sell Bybit bidVWAP
        d1_gross = (b["sell_vwap_1000"] / a["buy_vwap_1000"] - 1.0) * 100.0
        # Direction 2: long Bybit / short Aster
        d2_gross = (a["sell_vwap_1000"] / b["buy_vwap_1000"] - 1.0) * 100.0
        fee_rt = 2 * (FEES_PCT["aster"] + FEES_PCT["bybit"])  # % per round trip
        out["pairs"] = {
            "long_aster_short_bybit": {
                "gross_executable_pct": round(d1_gross, 4),
                "net_edge_pct": round(d1_gross - fee_rt, 4),
            },
            "long_bybit_short_aster": {
                "gross_executable_pct": round(d2_gross, 4),
                "net_edge_pct": round(d2_gross - fee_rt, 4),
            },
            "fee_round_trip_pct": round(fee_rt, 3),
        }
    with open(OUT, "w") as f:
        json.dump(out, f, indent=1)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
