# -*- coding: utf-8 -*-
"""Графики 3-суточного теста ФИНАЛЬНЫХ параметров (B 0.9->0.2 + pre-close 2мин).
Usage: python3 charts_3day.py"""
import json
import os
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

S = "/home/z/my-project/scripts"
DL = "/home/z/my-project/download"
MSK = timezone(timedelta(hours=3))
COINS = [("DOODUSDT", "dood3d"), ("ERAUSDT", "era3d")]

sys.path.insert(0, S)
import backtest_full as bt


def msk(t):
    return datetime.fromtimestamp(t / 1000, MSK).replace(tzinfo=None)


res = json.load(open(f"{S}/test3d_results.json"))
series = json.load(open(f"{S}/test3d_series.json"))

# перезапуск ФИНАЛА для получения сделок с полными полями
final_trades = {}
for symbol, prefix in COINS:
    bt.PREFIX = prefix
    rows = bt.load()
    events = bt.load_funding_events()
    slip, _ = bt.calibrate_slippage()
    slipN = {v: slip[1000][v] for v in slip[1000]}
    tr, _, _, _, _ = bt.run(rows, events, "B", 1000, slipN,
                            entry_pct=0.9, exit_pct=0.2, pre_close_min=2)
    final_trades[symbol] = tr

# ---------- 1. кривые капитала ----------
fig, axes = plt.subplots(1, 2, figsize=(13, 4.6), constrained_layout=True)
for ax, (symbol, _) in zip(axes, COINS):
    eq = series[symbol]["equity"]
    ts = [msk(e["t"]) for e in eq]
    ys = [e["eq"] for e in eq]
    ax.plot(ts, ys, lw=1.6, color="#1f4e79")
    st = [s for s in res[symbol]["scenarios"] if s["scenario"].startswith("ФИНАЛ")][0]
    ax.axhline(0, color="gray", lw=0.8)
    ax.set_title(f"{symbol} — ФИНАЛ: net_edge≥0.9 → выход 0.2 + закр. за 2мин до Bybit")
    ax.set_ylabel("Кумулятивный NET, USDT ($1000/ногу)")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m %H:%M"))
    ax.xaxis.set_major_locator(mdates.DayLocator())
    ax.xaxis.set_minor_locator(mdates.HourLocator(byhour=range(0, 24, 6)))
    ax.grid(alpha=0.3)
    ax.annotate(f"итог {st['net_usd']:+.2f}$\n{st['n_trades']} сделок, win {st['winrate_pct']}%",
                xy=(0.02, 0.92), xycoords="axes fraction", fontsize=10,
                bbox=dict(boxstyle="round,pad=0.35", fc="#eaf2f8", ec="#1f4e79"))
fig.suptitle("3-суточный бэктест 26–29.10.2026 МСК: кумулятивный P&L после комиссий, слиппеджа и фандинга",
             fontsize=11)
fig.savefig(f"{DL}/backtest_3day_equity.png", dpi=150)
plt.close(fig)

# ---------- 2. спред + входы/выходы ----------
fig, axes = plt.subplots(2, 1, figsize=(13.5, 8.6), constrained_layout=True)
for ax, (symbol, prefix) in zip(axes, COINS):
    ss = series[symbol]["spread_state"]
    ts = [msk(r["t"]) for r in ss]
    spr = [r["spr"] for r in ss]
    ax.plot(ts, spr, lw=0.9, color="#1f77b4", label="спред (aster−bybit)/bybit, close")
    for y, c in ((0.9, "#d62728"), (0.2, "#2ca02c")):
        for sgn in (1, -1):
            ax.axhline(sgn * y, color=c, ls="--", lw=0.9, alpha=0.7)
    tr = final_trades[symbol]
    ein = [msk(t["t_in"]) for t in tr]
    ax.scatter(ein, [t["s_in"] for t in tr], marker="^", s=70, color="#2ca02c",
               zorder=5, label=f"вход ({len(tr)})")
    eout = [msk(t["t_out"]) for t in tr if not t.get("pre_fund_close")]
    ax.scatter(eout, [t["s_out"] for t in tr if not t.get("pre_fund_close")],
               marker="x", s=55, color="black", zorder=5, label="выход по сходимости")
    pc = [t for t in tr if t.get("pre_fund_close")]
    ax.scatter([msk(t["t_out"]) for t in pc], [t["s_out"] for t in pc],
               marker="s", s=70, color="#ff7f0e", zorder=6,
               label=f"авто-закрытие за 2мин до Bybit-сеттлмента ({len(pc)})")
    ax.axhline(0, color="gray", lw=0.6)
    ax.set_title(f"{symbol}: спред и сделки ФИНАЛЬНОГО сценария ($1000/ногу)")
    ax.set_ylabel("%")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m %H:%M"))
    ax.xaxis.set_major_locator(mdates.DayLocator())
    ax.grid(alpha=0.3)
    ax.legend(loc="upper right", fontsize=8, ncol=2)
fig.savefig(f"{DL}/backtest_3day_spread_trades.png", dpi=150)
plt.close(fig)

# ---------- 3. разбор P&L по сделкам ----------
fig, axes = plt.subplots(1, 2, figsize=(13.5, 5.2), constrained_layout=True)
for ax, (symbol, _) in zip(axes, COINS):
    tr = final_trades[symbol]
    idx = np.arange(len(tr))
    w = 0.2
    comps = [("gross_raw", "валовая", "#2ca02c", 1),
             ("slippage_usd", "слиппедж", "#ff7f0e", -1),
             ("fees_usd", "комиссии", "#d62728", -1),
             ("funding_usd", "фандинг", "#9467bd", 1)]
    for k, (key, lab, col, sgn) in enumerate(comps):
        vals = [t[key] for t in tr]
        ax.bar(idx + (k - 1.5) * w, [v * sgn if key != "gross_raw" else v for v in vals],
               w, label=lab, color=col, alpha=0.9)
    nets = [t["net_usd"] for t in tr]
    ax.plot(idx, nets, "kD", ms=5, label="NET")
    ax.axhline(0, color="gray", lw=0.8)
    ax.set_xticks(idx)
    ax.set_xticklabels([f"#{t['n']}\n{msk(t['t_in']):%d.%m %H:%M}" for t in tr],
                       fontsize=7, rotation=0)
    ax.set_title(f"{symbol}: разбор NET по сделкам ({len(tr)} шт., {sum(nets):+.1f}$ итого)")
    ax.set_ylabel("USDT")
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3, axis="y")
fig.savefig(f"{DL}/backtest_3day_costs.png", dpi=150)
plt.close(fig)

print("charts done:")
for f in ("backtest_3day_equity", "backtest_3day_spread_trades", "backtest_3day_costs"):
    print(f, os.path.getsize(f"{DL}/{f}.png") // 1024, "KB")
