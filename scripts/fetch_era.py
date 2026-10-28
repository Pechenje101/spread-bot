# -*- coding: utf-8 -*-
"""Fetch 1m klines for ERAUSDT from Bybit and AsterDex for the last 24h."""
import json
import time
import urllib.request
import urllib.parse

BYBIT = "https://api.bybit.com/v5/market/kline"
ASTER = "https://fapi.asterdex.com/fapi/v1/klines"

SYMBOL = "ERAUSDT"
WINDOW_MS = 24 * 60 * 60 * 1000  # 24h
CHUNK_MS = 12 * 60 * 60 * 1000   # 12h chunks -> 720 candles each, under limits


def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def fetch_bybit(start_ms, end_ms):
    """Bybit v5 kline: returns [startTime, open, high, low, close, volume, turnover], newest first."""
    params = {
        "category": "linear",
        "symbol": SYMBOL,
        "interval": "1",
        "start": int(start_ms),
        "end": int(end_ms),
        "limit": 1000,
    }
    data = http_json(BYBIT + "?" + urllib.parse.urlencode(params))
    if data.get("retCode") != 0:
        raise RuntimeError(f"Bybit error: {data}")
    rows = [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            for r in data["result"]["list"]]
    rows.sort()  # ascending by openTime
    return rows


def fetch_aster(start_ms, end_ms):
    """Binance-style klines: [openTime, open, high, low, close, volume, closeTime, ...]."""
    params = {
        "symbol": SYMBOL,
        "interval": "1m",
        "startTime": int(start_ms),
        "endTime": int(end_ms),
        "limit": 1000,
    }
    data = http_json(ASTER + "?" + urllib.parse.urlencode(params))
    rows = [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            for r in data]
    rows.sort()
    return rows


def main():
    now_ms = int(time.time() * 1000)
    start0 = now_ms - WINDOW_MS

    bybit_all, aster_all = {}, {}
    t0 = start0
    while t0 < now_ms:
        t1 = min(t0 + CHUNK_MS, now_ms)
        bb = fetch_bybit(t0, t1)
        aa = fetch_aster(t0, t1)
        for r in bb:
            bybit_all[r[0]] = r
        for r in aa:
            aster_all[r[0]] = r
        print(f"chunk {t0}-{t1}: bybit={len(bb)} aster={len(aa)}")
        t0 = t1
        time.sleep(0.3)

    bb_rows = [bybit_all[k] for k in sorted(bybit_all)]
    aa_rows = [aster_all[k] for k in sorted(aster_all)]

    with open("/home/z/my-project/scripts/data_era_bybit.json", "w") as f:
        json.dump(bb_rows, f)
    with open("/home/z/my-project/scripts/data_era_aster.json", "w") as f:
        json.dump(aa_rows, f)

    print(f"TOTAL bybit={len(bb_rows)} aster={len(aa_rows)}")
    print(f"bybit first={bb_rows[0][0]} last={bb_rows[-1][0]}")
    print(f"aster first={aa_rows[0][0]} last={aa_rows[-1][0]}")
    print(f"bybit last close={bb_rows[-1][4]}, aster last close={aa_rows[-1][4]}")


if __name__ == "__main__":
    main()
