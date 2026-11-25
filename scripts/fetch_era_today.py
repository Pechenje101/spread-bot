# -*- coding: utf-8 -*-
"""Fetch 1m klines for ERAUSDT (Bybit + AsterDex) from today's MSK midnight to now."""
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))
BYBIT = "https://api.bybit.com/v5/market/kline"
ASTER = "https://fapi.asterdex.com/fapi/v1/klines"
SYMBOL = "ERAUSDT"
CHUNK_MS = 12 * 60 * 60 * 1000  # 12h chunks -> under 1000-candle limits

SCRIPTS = "/home/z/my-project/scripts"


def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def fetch_bybit(start_ms, end_ms):
    params = {
        "category": "linear", "symbol": SYMBOL, "interval": "1",
        "start": int(start_ms), "end": int(end_ms), "limit": 1000,
    }
    data = http_json(BYBIT + "?" + urllib.parse.urlencode(params))
    if data.get("retCode") != 0:
        raise RuntimeError(f"Bybit error: {data}")
    rows = [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]))
            for r in data["result"]["list"]]
    rows.sort()
    return rows


def fetch_aster(start_ms, end_ms):
    params = {
        "symbol": SYMBOL, "interval": "1m",
        "startTime": int(start_ms), "endTime": int(end_ms), "limit": 1000,
    }
    data = http_json(ASTER + "?" + urllib.parse.urlencode(params))
    rows = [(int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in data]
    rows.sort()
    return rows


def main():
    now_ms = int(time.time() * 1000)
    now_msk = datetime.fromtimestamp(now_ms / 1000, MSK)
    start0 = int(now_msk.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    print(f"window: {datetime.fromtimestamp(start0/1000, MSK):%d.%m.%Y %H:%M} MSK .. {now_msk:%H:%M} MSK")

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

    with open(f"{SCRIPTS}/data_era_bybit_today.json", "w") as f:
        json.dump(bb_rows, f)
    with open(f"{SCRIPTS}/data_era_aster_today.json", "w") as f:
        json.dump(aa_rows, f)

    print(f"TOTAL bybit={len(bb_rows)} aster={len(aa_rows)}")
    print(f"bybit first={datetime.fromtimestamp(bb_rows[0][0]/1000, MSK):%d.%m %H:%M} last={datetime.fromtimestamp(bb_rows[-1][0]/1000, MSK):%d.%m %H:%M}")
    print(f"aster last close={aa_rows[-1][4]}, bybit last close={bb_rows[-1][4]}")


if __name__ == "__main__":
    main()
