# -*- coding: utf-8 -*-
"""Сравнение ключевых сценариев сетки: baseline vs блэк-аут входа vs pre-close."""
import json
import sys
from datetime import datetime, timedelta, timezone

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.font_manager as fm
fm.fontManager.addfont('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')
import matplotlib.pyplot as plt

plt.rcParams['font.sans-serif'] = ['DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False

sys.path.insert(0, "/home/z/my-project/scripts")
import backtest_full as bt

MSK = timezone(timedelta(hours=3))
N = 1000


def msk(t):
    return datetime.fromtimestamp(t / 1000, MSK).replace(tzinfo=None)


COINS = [("DOODUSDT", "dood_full"), ("ERAUSDT", "era_full")]
RUNS = [
    ("baseline 0.7 (без фильтров)",        dict(entry_pct=0.7)),
    ("0.9 + блэк-аут входа ±10мин",        dict(entry_pct=0.9, blackout_min=10)),
    ("0.9 + закрытие за 2мин до Bybit",    dict(entry_pct=0.9, pre_close_min=2)),
    ("Mode B 0.9 + закрытие за 2мин",      dict(entry_pct=0.9, pre_close_min=2, mode="B")),
]
COLORS = ["#7f7f7f", "#d62728", "#1f77b4", "#2ca02c"]

fig, axes = plt.subplots(2, 1, figsize=(12.5, 9), constrained_layout=True)
for ax, (symbol, prefix) in zip(axes, COINS):
    bt.PREFIX = prefix
    rows = bt.load()
    ev = bt.load_funding_events()
    slip, _ = bt.calibrate_slippage()
    sN = {v: slip[N][v] for v in slip[N]}
    t0 = msk(rows[0]["t"])
    for (label, kw), col in zip(RUNS, COLORS):
        mode = kw.get("mode", "A")
        kw2 = {k: v for k, v in kw.items() if k != "mode"}
        tr, _, _, _, _ = bt.run(rows, ev, mode, N, sN, **kw2)
        if not tr:
            continue
        xs, ys, cum = [t0], [0.0], 0.0
        for t in tr:
            cum += t["net_usd"]
            xs.append(msk(t["t_out"]))
            ys.append(round(cum, 2))
        ax.step(xs, ys, where="post", lw=1.8, color=col, label=f"{label}: {cum:+.2f}$")
    ax.axhline(0, color="gray", lw=0.8)
    ax.set_title(f"{symbol} Aster×Bybit, 24ч, $1000/ногу — NET после всех издержек")
    ax.set_ylabel("USDT")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    ax.legend(loc="upper left", fontsize=9)
    ax.grid(alpha=0.3)
axes[-1].set_xlabel("время (МСК)")
fig.savefig("/home/z/my-project/download/grid_DOOD_ERA_scenarios.png", dpi=150)
print("saved download/grid_DOOD_ERA_scenarios.png")
