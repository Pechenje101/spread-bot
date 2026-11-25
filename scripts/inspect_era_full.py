# -*- coding: utf-8 -*-
"""Качество данных ERA full: мёртвые минуты, распределение спреда, калибровка стакана."""
import json
import statistics
from pathlib import Path

S = Path("/home/z/my-project/scripts")

bb = json.load(open(S / "era_full_bybit.json"))     # [ts,o,h,l,c,vol,turnover]
aa = json.load(open(S / "era_full_aster.json"))     # [ts,o,h,l,c,vol,closeTime,qvol]
bkb = json.load(open(S / "era_full_book_bybit.json"))
bka = json.load(open(S / "era_full_book_aster.json"))

tb = {r[0]: r for r in bb}
ta = {r[0]: r for r in aa}
common = sorted(set(tb) & set(ta))
print(f"common minutes: {len(common)} (bybit {len(tb)}, aster {len(ta)})")

dead_a = sum(1 for t in common if ta[t][5] <= 0)
dead_b = sum(1 for t in common if tb[t][5] <= 0)
print(f"zero-volume minutes: aster {dead_a}, bybit {dead_b}")

qa = [ta[t][7] for t in common]
qb = [tb[t][6] for t in common]
print(f"aster quote vol/min: median {statistics.median(qa):.0f}$  mean {statistics.mean(qa):.0f}$  p10 {sorted(qa)[len(qa)//10]:.0f}$")
print(f"bybit quote vol/min: median {statistics.median(qb):.0f}$  mean {statistics.mean(qb):.0f}$")

spr = [(ta[t][4] - tb[t][4]) / tb[t][4] * 100 for t in common]
valid = [s for s, t in zip(spr, common) if ta[t][5] > 0 and tb[t][5] > 0]
print(f"\nspread ALL : max {max(spr):.3f} min {min(spr):.3f} mean {statistics.mean(spr):.3f} median {statistics.median(spr):.3f} std {statistics.pstdev(spr):.3f}")
print(f"spread VALID(max {len(valid)}): max {max(valid):.3f} min {min(valid):.3f} mean {statistics.mean(valid):.3f} median {statistics.median(valid):.3f} std {statistics.pstdev(valid):.3f}")
for thr in (0.3, 0.5, 0.7, 1.0):
    n_all = sum(1 for s in spr if abs(s) >= thr)
    n_val = sum(1 for s in valid if abs(s) >= thr)
    print(f"  |s|>={thr}%: all {n_all} min ({100*n_all/len(spr):.1f}%)  valid {n_val} min ({100*n_val/len(valid):.1f}%)")

# where are the big spreads?
big = [(t, s) for t, s in zip(common, spr) if abs(s) >= 0.7]
print(f"\nminutes with |s|>=0.7: {len(big)}")
for t, s in big[:12]:
    qva = ta[t][7]
    print(f"  {t} s={s:+.3f}% aster_close={ta[t][4]:.5f} bybit_close={tb[t][4]:.5f} aster_qvol={qva:.0f}$")

# --- slippage calibration from live books ---
def vwap(levels, qty):
    need, cost, filled = qty, 0.0, 0.0
    for p, q in levels:
        take = min(need, q)
        cost += p * take
        filled += take
        need -= take
        if need <= 1e-12:
            break
    return (cost / filled if filled > 0 else 0.0), filled

bids_b = [(float(p), float(q)) for p, q in bkb["b"]]
asks_b = [(float(p), float(q)) for p, q in bkb["a"]]
bids_a = [(float(p), float(q)) for p, q in bka["bids"]]
asks_a = [(float(p), float(q)) for p, q in bka["asks"]]
mid_b = (bids_b[0][0] + asks_b[0][0]) / 2
mid_a = (bids_a[0][0] + asks_a[0][0]) / 2
print(f"\nbook: aster bid/ask {bids_a[0][0]}/{asks_a[0][0]}  bybit bid/ask {bids_b[0][0]}/{asks_b[0][0]}")
print(f"cross-mid gap now: {(asks_a[0][0]-bids_a[0][0])/mid_a*1e4:.1f} bps (aster spread), {(asks_b[0][0]-bids_b[0][0])/mid_b*1e4:.1f} bps (bybit spread)")
for N in (20, 50, 100, 500, 1000):
    out = {}
    for name, bids, asks, mid in (("aster", bids_a, asks_a, mid_a), ("bybit", bids_b, asks_b, mid_b)):
        qty = N / asks[0][0]
        vw, fl = vwap(asks, qty)
        buy = (vw - mid) / mid * 100 if vw > 0 else None
        qty = N / bids[0][0]
        vw, fl = vwap(bids, qty)
        sell = (mid - vw) / mid * 100 if vw > 0 else None
        out[name] = (buy, sell)
    a = out["aster"]; b = out["bybit"]
    print(f"N=${N:5d}: aster buy {a[0]:.3f}% sell {a[1]:.3f}% | bybit buy {b[0]:.3f}% sell {b[1]:.3f}% | sum 2 legs entry {a[1]+b[0]:.3f}%")
