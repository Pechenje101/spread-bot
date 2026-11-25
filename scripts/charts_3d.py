# -*- coding: utf-8 -*-
"""Графики 3-суточного бэктеста: equity по сценариям, разбор P&L финального конфига, спред."""
import json
import sys
from datetime import datetime, timedelta, timezone

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.font_manager as fm
fm.fontManager.addfont('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')
import matplotlib.pyplot as plt
import numpy as np

plt.rcParams['font.sans-serif'] = ['DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False

sys.path.insert(0, "/home/z/my-project/scripts")
import backtest_full as bt

S = "/home/z/my-project/scripts"
DL = "/home/z/my-project/download"
MSK = timezone(timedelta(hours=3))
N = 1000

res = json.load(open(f"{S}/backtest_3d_results.json"))


def msk(t):
    return datetime.fromtimestamp(t / 1000, MSK).replace(tzinfo=None)


EQ_SHOW = ["baseline A 0.7 (без фильтров)", "B 0.9 (вход net_edge)",
           "B 0.9 + закр.за 2мин (ФИНАЛ)", "A 0.9 + закр.за 2мин"]
COLORS = ["#7f7f7f", "#ed7d31", "#2ca02c", "#5b9bd5"]

COINS = [("DOODUSDT", "dood_3d"), ("ERAUSDT", "era_3d")]

# ---------- 1. equity ----------
fig, axes = plt.subplots(2, 1, figsize=(13, 9.5), constrained_layout=True)
for ax, (symbol, prefix) in zip(axes, COINS):
    bt.PREFIX = prefix
    rows = bt.load()
    ev = bt.load_funding_events()
    slip, _ = bt.calibrate_slippage()
    sN = {v: slip[N][v] for v in slip[N]}
    t0 = msk(rows[0]["t"])
    stmap = {st["scenario"]: st for st in res[symbol]["scenarios"]}
    for label, col in zip(EQ_SHOW, COLORS):
        st = stmap[label]
        mode, entry, pre = st["mode"], st["entry"], st["pre_close_min"]
        tr, _, _, _, _ = bt.run(rows, ev, mode, N, sN, entry_pct=entry,
                                exit_pct=0.2, pre_close_min=pre)
        if not tr:
            continue
        xs, ys, cum = [t0], [0.0], 0.0
        for t in tr:
            cum += t["net_usd"]
            xs.append(msk(t["t_out"]))
            ys.append(round(cum, 2))
        ax.step(xs, ys, where="post", lw=1.8, color=col,
                label=f"{label}: {cum:+.0f}$ ({st['n_trades']} сд, {st['winrate_pct']:.0f}%)")
    ax.axhline(0, color="gray", lw=0.8)
    ax.set_title(f"{symbol} Aster×Bybit, 3 суток (26–29.10), $1000/ногу — кумулятивный NET")
    ax.set_ylabel("USDT")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m %H:%M"))
    ax.legend(loc="upper left", fontsize=9)
    ax.grid(alpha=0.3)
axes[-1].set_xlabel("время (МСК)")
fig.savefig(f"{DL}/backtest_3d_equity.png", dpi=150)
plt.close(fig)

# ---------- 2. разбор P&L финального конфига ----------
fig, axes = plt.subplots(2, 1, figsize=(13, 9), constrained_layout=True)
for ax, (symbol, _) in zip(axes, COINS):
    tr = res[symbol]["final_trades"]
    if not tr:
        continue
    idx = np.arange(len(tr))
    w = 0.2
    comps = [("gross_raw", "валовая", "#2ca02c", 1),
             ("slippage_usd", "слиппедж", "#ff7f0e", -1),
             ("fees_usd", "комиссии", "#d62728", -1),
             ("funding_usd", "фандинг", "#9467bd", 1)]
    for k, (key, lab, col, sgn) in enumerate(comps):
        vals = [t[key] for t in tr]
        ax.bar(idx + (k - 1.5) * w, vals, w, label=lab, color=col, alpha=0.9)
    nets = [t["net_usd"] for t in tr]
    ax.plot(idx, nets, "kD", ms=6, label="NET")
    ax.axhline(0, color="gray", lw=0.8)
    ax.set_xticks(idx)
    ax.set_xticklabels([f"#{t['n']}\n{msk(t['t_in']):%d.%m %H:%M}" for t in tr], fontsize=6.5)
    ax.set_title(f"{symbol} — разбор P&L по сделкам, финальный конфиг (B 0.9 + закрытие за 2мин до Bybit)")
    ax.set_ylabel("USDT")
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3, axis="y")
fig.savefig(f"{DL}/backtest_3d_costs.png", dpi=150)
plt.close(fig)

# ---------- 3. спред + сделки финального конфига ----------
fig, axes = plt.subplots(2, 1, figsize=(13, 9), constrained_layout=True)
for ax, (symbol, prefix) in zip(axes, COINS):
    series = json.load(open(f"{S}/{prefix}_series_final.json"))
    ts = [msk(r["t"]) for r in series]
    spr = np.array([r["spr"] for r in series])
    valid = np.array([r["valid"] for r in series])
    ax.plot(ts, np.where(valid, spr, np.nan), lw=0.7, color="#1f77b4", label="спред close")
    ax.plot(ts, np.where(~valid, spr, np.nan), lw=0, marker=".", ms=1.5, color="lightgray",
            label="невалидные минуты")
    for y, c in ((0.9, "#d62728"), (0.2, "#2ca02c")):
        ax.axhline(y, color=c, ls="--", lw=1, alpha=0.7)
        ax.axhline(-y, color=c, ls="--", lw=1, alpha=0.7)
    tr = res[symbol]["final_trades"]
    ax.scatter([msk(t["t_in"]) for t in tr], [t["s_in"] for t in tr], marker="^",
               s=70, color="#2ca02c", zorder=5, label="вход (net_edge≥0.9)")
    ax.scatter([msk(t["t_out"]) for t in tr], [t["s_out"] for t in tr], marker="x",
               s=50, color="black", zorder=5, label="выход")
    ax.set_title(f"{symbol} — спред (aster−bybit)/bybit, % и сделки финального конфига")
    ax.set_ylabel("%")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m %H:%M"))
    ax.legend(loc="upper right", fontsize=8, ncol=2)
    ax.grid(alpha=0.3)
axes[-1].set_xlabel("время (МСК)")
fig.savefig(f"{DL}/backtest_3d_spread.png", dpi=150)
plt.close(fig)

import os
for f in ("backtest_3d_equity", "backtest_3d_costs", "backtest_3d_spread"):
    print(f, os.path.getsize(f"{DL}/{f}.png") // 1024, "KB")
