# -*- coding: utf-8 -*-
"""
Fetch 24h of 1m klines + funding history + live order books for a symbol (Aster + Bybit).
Usage: python3 fetch_full.py DOODUSDT dood_full
Saves: /home/z/my-project/scripts/<prefix>_<name>.json
"""
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPTS = Path("/home/z/my-project/scripts")
BYBIT = "https://api.bybit.com"
ASTER = "https://fapi.asterdex.com"


def get(url, params=None, retries=3, timeout=25):
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"GET failed {url}: {last}")


def main():
    symbol = sys.argv[1].upper() if len(sys.argv) > 1 else "DOODUSDT"
    prefix = sys.argv[2] if len(sys.argv) > 2 else symbol.lower().replace("usdt", "") + "_full"
    days = float(sys.argv[3]) if len(sys.argv) > 3 else 1.0

    now_ms = int(time.time() * 1000)
    start_ms = now_ms - int(days * 24 * 3600 * 1000)
    start_ms -= start_ms % 60000

    # --- Bybit 1m klines (paginated, max 1000/call, newest first) ---
    bb_rows = []
    end = now_ms
    while True:
        d = get(BYBIT + "/v5/market/kline", dict(
            category="linear", symbol=symbol, interval="1",
            start=start_ms, end=end, limit=1000))
        rows = d.get("result", {}).get("list", [])
        if not rows:
            break
        bb_rows.extend(rows)
        oldest = min(int(r[0]) for r in rows)
        if len(rows) < 1000 or oldest <= start_ms:
            break
        end = oldest - 1
        time.sleep(0.2)
    bb = [[int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]),
           float(r[5]), float(r[6])] for r in bb_rows]
    bb.sort(key=lambda x: x[0])

    # --- Aster 1m klines (Binance-compatible, max 1500/call, paginated) ---
    aa_raw = []
    cursor = start_ms
    while True:
        part = get(ASTER + "/fapi/v1/klines", dict(
            symbol=symbol, interval="1m", startTime=cursor, endTime=now_ms, limit=1500))
        if not part:
            break
        aa_raw.extend(part)
        if len(part) < 1500:
            break
        cursor = part[-1][0] + 60000
        if cursor >= now_ms:
            break
        time.sleep(0.2)
    aa = [[int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]),
           float(r[5]), int(r[6]), float(r[7])] for r in aa_raw]

    # --- funding history (window - 5h margin, any settlement interval) ---
    f_start = start_ms - 5 * 3600 * 1000
    fb = get(BYBIT + "/v5/market/funding/history", dict(
        category="linear", symbol=symbol, startTime=f_start, endTime=now_ms,
        limit=200)).get("result", {}).get("list", [])
    fa = get(ASTER + "/fapi/v1/fundingRate", dict(
        symbol=symbol, startTime=f_start, endTime=now_ms, limit=200))

    # --- live order books for slippage calibration ---
    book_bb = get(BYBIT + "/v5/market/orderbook", dict(
        category="linear", symbol=symbol, limit=200)).get("result", {})
    book_aa = get(ASTER + "/fapi/v1/depth", dict(symbol=symbol, limit=500))

    out = {
        "window_start": start_ms,
        "window_end": now_ms,
        "bybit": bb,
        "aster": aa,
        "funding_bybit": fb,
        "funding_aster": fa,
        "book_bybit": book_bb,
        "book_aster": book_aa,
    }
    for k, v in out.items():
        p = SCRIPTS / f"{prefix}_{k}.json"
        p.write_text(json.dumps(v))
        n = len(v) if isinstance(v, (list, dict)) else v
        print(f"{k:15s} rows={n} -> {p.name}")

    # quick sanity
    if bb:
        print("bybit  first", bb[0][0], "last", bb[-1][0], "last close", bb[-1][4])
    if aa:
        print("aster  first", aa[0][0], "last", aa[-1][0], "last close", aa[-1][4])
    print("funding bybit:", [(r["fundingRate"], r["fundingRateTimestamp"]) for r in fb][:4])
    print("funding aster:", [(r["fundingRate"], r["fundingTime"]) for r in fa][:4])


if __name__ == "__main__":
    main()
