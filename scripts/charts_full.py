# -*- coding: utf-8 -*-
"""Графики полного бэктеста <SYMBOL> (Aster vs Bybit, 24ч, все издержки).
Usage: python3 charts_full.py DOODUSDT dood_full"""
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

SYMBOL = sys.argv[1].upper() if len(sys.argv) > 1 else "DOODUSDT"
PREFIX = sys.argv[2] if len(sys.argv) > 2 else SYMBOL.lower().replace("usdt", "") + "_full"
SHORT = SYMBOL.replace("USDT", "")


def msk(t):
    return datetime.fromtimestamp(t / 1000, MSK).replace(tzinfo=None)


res = json.load(open(f"{S}/{PREFIX}_results.json"))
series = json.load(open(f"{S}/{PREFIX}_series.json"))
bybit = json.load(open(f"{S}/{PREFIX}_bybit.json"))
aster = json.load(open(f"{S}/{PREFIX}_aster.json"))

p = res["params"]
wtitle = f"{SYMBOL} Aster vs Bybit, {p['window_MSK']} МСК"

ts = [msk(r["t"]) for r in series]
spr = np.array([r["spr"] for r in series])
valid = np.array([r["valid"] for r in series])

# ---------- 1. цены ----------
fig, ax = plt.subplots(figsize=(12, 4.8), constrained_layout=True)
tb = [msk(r[0]) for r in bybit]
cb = [r[4] for r in bybit]
ta_ = [msk(r[0]) for r in aster]
ca = [r[4] for r in aster]
ax.plot(tb, cb, lw=1.0, label="Bybit close", color="#1f77b4")
ax.plot(ta_, ca, lw=1.0, label="Aster close", color="#d62728", alpha=0.85)
ax.set_title(f"Цена {SYMBOL} (1м close) — {wtitle}")
ax.set_ylabel("USDT")
ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
ax.legend(loc="upper right")
ax.grid(alpha=0.3)
fig.savefig(f"{DL}/backtest_{SHORT}_full_price.png", dpi=150)
plt.close(fig)

# ---------- 2. спред + сделки ----------
fig, ax = plt.subplots(figsize=(13, 5.4), constrained_layout=True)
spr_inv = np.where(valid, np.nan, spr)
ax.plot(ts, spr_inv, lw=0, marker=".", ms=2, color="lightgray", label="невалидные минуты (Aster без оборота)")
spv = np.where(valid, spr, np.nan)
ax.plot(ts, spv, lw=1.0, color="#1f77b4", label="спред по close (валидные минуты)")
for y, c, lab in ((0.7, "#d62728", "порог входа ±0.7%"), (0.2, "#2ca02c", "порог выхода ±0.2%")):
    ax.axhline(y, color=c, ls="--", lw=1, alpha=0.8)
    ax.axhline(-y, color=c, ls="--", lw=1, alpha=0.8)
trA = res["runs"]["A_base"]["trades"]
trB = res["runs"]["B_base"]["trades"]
ein = [msk(t["t_in"]) for t in trA]
ax.scatter(ein, [t["s_in"] for t in trA], marker="^", s=90, color="#2ca02c", zorder=5, label="вход Mode A")
eout = [msk(t["t_out"]) for t in trA]
ax.scatter(eout, [t["s_out"] for t in trA], marker="x", s=70, color="black", zorder=5, label="выход Mode A")
einB = [msk(t["t_in"]) for t in trB]
ax.scatter(einB, [t["s_in"] for t in trB], marker="*", s=160, color="#9467bd", zorder=6, label="вход Mode B (бот-условие)")
eoutB = [msk(t["t_out"]) for t in trB]
ax.scatter(eoutB, [t["s_out"] for t in trB], marker="P", s=110, color="#9467bd", zorder=6, label="выход Mode B")
ax.set_title(f"Спред (aster−bybit)/bybit, % — {wtitle}")
ax.set_ylabel("%")
ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
ax.legend(loc="lower left", fontsize=8, ncol=2)
ax.grid(alpha=0.3)
fig.savefig(f"{DL}/backtest_{SHORT}_full_spread.png", dpi=150)
plt.close(fig)

# ---------- 3. кривые капитала ----------
fig, ax = plt.subplots(figsize=(12, 4.8), constrained_layout=True)
sys.path.insert(0, S)
from backtest_full import run as bt_run, load as bt_load, load_funding_events, calibrate_slippage
_rows = bt_load(); _ev = load_funding_events(); _slip, _ = calibrate_slippage()
_s100 = {v: _slip[100][v] for v in _slip[100]}
trA100, _, _, _, _ = bt_run(_rows, _ev, "A", 100, _s100)
trB100, _, _, _, _ = bt_run(_rows, _ev, "B", 100, _s100)
cfg = [("A1000", res["runs"]["A_base"]["trades"], "Mode A, $1000/ногу", "#1f4e79"),
       ("B1000", res["runs"]["B_base"]["trades"], "Mode B (бот), $1000/ногу", "#c00000"),
       ("A100", trA100, "Mode A, $100/ногу", "#5b9bd5"),
       ("B100", trB100, "Mode B (бот), $100/ногу", "#ed7d31")]
t0 = ts[0]
for _, trades, lab, col in cfg:
    if not trades:
        continue
    xs, ys, cum = [t0], [0.0], 0.0
    for t in trades:
        cum += t["net_usd"]
        xs.append(msk(t["t_out"]))
        ys.append(round(cum, 2))
    ax.step(xs, ys, where="post", lw=1.8, label=f"{lab}: итог {cum:+.2f}$", color=col)
ax.axhline(0, color="gray", lw=0.8)
ax.set_title(f"Кумулятивный NET P&L (после комиссий, слиппеджа и фандинга) — {wtitle}")
ax.set_ylabel("USDT")
ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
ax.legend(loc="upper left", fontsize=9)
ax.grid(alpha=0.3)
fig.savefig(f"{DL}/backtest_{SHORT}_full_equity.png", dpi=150)
plt.close(fig)

# ---------- 4. разбор издержек по сделкам (Mode A $1000) ----------
tr = res["runs"]["A_base"]["trades"]
if tr:
    fig, ax = plt.subplots(figsize=(11, 4.8), constrained_layout=True)
    idx = np.arange(len(tr))
    w = 0.2
    comps = [("gross_raw", "валовая прибыль", "#2ca02c", 1),
             ("slippage_usd", "слиппедж", "#ff7f0e", -1),
             ("fees_usd", "комиссии", "#d62728", -1),
             ("funding_usd", "фандинг", "#9467bd", 1)]
    for k, (key, lab, col, sgn) in enumerate(comps):
        vals = [t[key] for t in tr]
        ax.bar(idx + (k - 1.5) * w, vals, w, label=lab, color=col, alpha=0.9)
    nets = [t["net_usd"] for t in tr]
    ax.plot(idx, nets, "kD", ms=7, label="NET")
    for i, v in enumerate(nets):
        ax.annotate(f"{v:+.1f}", (i, v), textcoords="offset points", xytext=(8, 4), fontsize=9)
    ax.axhline(0, color="gray", lw=0.8)
    ax.set_xticks(idx)
    ax.set_xticklabels([f"#{t['n']}\n{msk(t['t_in']):%H:%M}→{msk(t['t_out']):%H:%M}" for t in tr], fontsize=8)
    ax.set_title(f"Разбор P&L по сделкам, Mode A $1000/ногу — {wtitle}")
    ax.set_ylabel("USDT")
    ax.legend(fontsize=9)
    ax.grid(alpha=0.3, axis="y")
    fig.savefig(f"{DL}/backtest_{SHORT}_full_costs.png", dpi=150)
    plt.close(fig)

# ---------- 5. слиппедж по стакану ----------
fig, ax = plt.subplots(figsize=(9, 4.8), constrained_layout=True)
slip = p["slippage_calibration_pct"]
Ns = [20, 50, 100, 500, 1000]
lines = [("aster", "buy", "Aster: покупка (ask)", "#d62728", "-"),
         ("aster", "sell", "Aster: продажа (bid)", "#ff9896", "--"),
         ("bybit", "buy", "Bybit: покупка (ask)", "#1f77b4", "-"),
         ("bybit", "sell", "Bybit: продажа (bid)", "#9ecae1", "--")]
for v, side, lab, col, ls in lines:
    ys = [slip[str(N)][v][side] for N in Ns]
    ax.plot(Ns, ys, marker="o", color=col, ls=ls, lw=1.8, label=lab)
tot = [sum(slip[str(N)][v][side] for v in ("aster", "bybit") for side in ("buy", "sell")) for N in Ns]
ax.plot(Ns, tot, marker="s", color="black", lw=2, ls=":", label="круг всего (4 исполнения)")
ax.set_xscale("log")
ax.set_xticks(Ns)
ax.get_xaxis().set_major_formatter(matplotlib.ticker.ScalarFormatter())
ax.set_xlabel("Размер позиции, $ на ногу (лог. шкала)")
ax.set_ylabel("% от номинала")
snap = msk(bybit[-1][0]).strftime("%d.%m %H:%M")
ax.set_title(f"Проскальзывание taker по живому стакану {SYMBOL} (снимок {snap} МСК)")
ax.legend(fontsize=9)
ax.grid(alpha=0.3, which="both")
fig.savefig(f"{DL}/backtest_{SHORT}_full_slippage.png", dpi=150)
plt.close(fig)

print("charts done")
for f in (f"backtest_{SHORT}_full_price", f"backtest_{SHORT}_full_spread",
          f"backtest_{SHORT}_full_equity", f"backtest_{SHORT}_full_costs",
          f"backtest_{SHORT}_full_slippage"):
    print(f, os.path.getsize(f"{DL}/{f}.png") // 1024, "KB")
