# -*- coding: utf-8 -*-
"""Charts for DOODUSDT spread backtest report (Russian labels)."""
import json
from datetime import datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))
SCRIPTS = "/home/z/my-project/scripts"
ASSETS = "/home/z/my-project/download/assets"

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

plt.rcParams["font.sans-serif"] = ["DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

# palette (aligned with report)
C_SPREAD = "#1F5F8B"
C_ENTRY = "#2E7D32"
C_EXIT = "#C62828"
C_POSBG = "#BBDEFB"
C_NET_A = "#1565C0"
C_NET_B = "#EF6C00"
C_GRID = "#D7DEE6"
C_TEXT = "#26323D"

with open(f"{SCRIPTS}/backtest_series.json") as f:
    series = json.load(f)
with open(f"{SCRIPTS}/backtest_results.json") as f:
    res = json.load(f)

ts = [datetime.fromtimestamp(s["t"] / 1000, MSK) for s in series]
spr = [s["spr"] for s in series]
state = [s["state"] for s in series]
trades = res["trades"]


def style_ax(ax):
    ax.grid(True, linestyle="--", color=C_GRID, linewidth=0.5, alpha=0.35, zorder=1)
    ax.set_axisbelow(True)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        ax.spines[spine].set_color("#9AA7B4")
    ax.tick_params(colors=C_TEXT, labelsize=9)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=MSK))
    ax.xaxis.set_major_locator(mdates.HourLocator(interval=4))


# ---------- 1. spread with trades ----------
fig, ax = plt.subplots(figsize=(11.2, 4.6), dpi=200, constrained_layout=True)
ax.axhspan(-0.2, 0.2, color="#E8F1E9", zorder=0)
in_pos = False
seg_start = None
for i, st in enumerate(state):
    if st != 0 and not in_pos:
        in_pos, seg_start = True, i
    elif st == 0 and in_pos:
        in_pos = False
        ax.axvspan(ts[seg_start], ts[i], color=C_POSBG, alpha=0.35, lw=0, zorder=0)
if in_pos:
    ax.axvspan(ts[seg_start], ts[-1], color=C_POSBG, alpha=0.35, lw=0, zorder=0)

ax.plot(ts, spr, color=C_SPREAD, lw=0.9, zorder=3, label="Спред Aster − Bybit, %")
ax.axhline(0.5, color=C_ENTRY, ls="--", lw=1.1, zorder=2)
ax.axhline(-0.5, color=C_ENTRY, ls="--", lw=1.1, zorder=2)
ax.axhline(0.2, color=C_EXIT, ls=":", lw=1.1, zorder=2)
ax.axhline(-0.2, color=C_EXIT, ls=":", lw=1.1, zorder=2)
ax.axhline(0, color="#78909C", lw=0.8, zorder=2)

ax.text(ts[2], 0.53, "вход +0.5%", color=C_ENTRY, fontsize=8.5, va="bottom")
ax.text(ts[2], -0.53, "вход −0.5%", color=C_ENTRY, fontsize=8.5, va="top")
ax.text(ts[2], 0.23, "выход +0.2%", color=C_EXIT, fontsize=8.5, va="bottom")
ax.text(ts[2], -0.23, "выход −0.2%", color=C_EXIT, fontsize=8.5, va="top")

ax.set_ylabel("Спред, %", color=C_TEXT, fontsize=10)
style_ax(ax)
fig.savefig(f"{ASSETS}/bt_spread.png")
plt.close(fig)

# ---------- 2. cumulative net P&L ----------
fig, ax = plt.subplots(figsize=(11.2, 4.2), dpi=200, constrained_layout=True)
cum_a, cum_b = [], []
run_a = run_b = 0.0
fee_rt_a = res["round_trip_fees_usd"]["general"]
fee_rt_b = res["round_trip_fees_usd"]["groupb"]
by_time = {}
for t in trades:
    by_time[t["t_out"]] = (t["gross"], )
ordered = sorted(by_time)
pts_t = [ts[0]]
pts_a = [0.0]
pts_b = [0.0]
for t in trades:
    t_out_dt = datetime.fromtimestamp(t["t_out"] / 1000, MSK)
    run_a += t["net"]
    run_b += t["gross"] - res["round_trip_fees_usd"]["groupb"]
    pts_t.append(t_out_dt)
    pts_a.append(run_a)
    pts_b.append(run_b)
# extend to window end
pts_t.append(ts[-1]); pts_a.append(run_a); pts_b.append(run_b)

ax.step(pts_t, pts_a, where="post", color=C_NET_A, lw=1.8,
        label="Net P&L, комиссия Aster 0.04%% (General): +$%.0f" % run_a)
ax.step(pts_t, pts_b, where="post", color=C_NET_B, lw=1.8,
        label="Net P&L, комиссия Aster 0.1%% (Group B): +$%.0f" % run_b)
ax.fill_between(pts_t, pts_a, step="post", color=C_NET_A, alpha=0.08)
ax.set_ylabel("USD", color=C_TEXT, fontsize=10)
lg = ax.legend(loc="upper left", fontsize=9, frameon=False)
style_ax(ax)
fig.savefig(f"{ASSETS}/bt_equity.png")
plt.close(fig)

# ---------- 3. spread histogram ----------
import statistics
fig, ax = plt.subplots(figsize=(11.2, 3.8), dpi=200, constrained_layout=True)
ax.hist(spr, bins=90, color=C_SPREAD, alpha=0.85, edgecolor="white", linewidth=0.3)
mean_v = statistics.mean(spr)
med_v = statistics.median(spr)
ax.axvline(mean_v, color="#C62828", lw=1.4, ls="--",
           label="среднее %.2f%%" % mean_v)
ax.axvline(med_v, color="#2E7D32", lw=1.4, ls=":",
           label="медиана %.2f%%" % med_v)
ax.axvline(0.5, color="#78909C", lw=1.0)
ax.axvline(-0.5, color="#78909C", lw=1.0, label="порог входа ±0.5%")
ax.set_xlabel("Спред Aster − Bybit, %", color=C_TEXT, fontsize=10)
ax.set_ylabel("Минут", color=C_TEXT, fontsize=10)
lg = ax.legend(loc="upper left", fontsize=9, frameon=False)
style_ax(ax)
ax.xaxis.set_major_formatter(matplotlib.ticker.FormatStrFormatter("%.1f"))
ax.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(nbins=8))
fig.savefig(f"{ASSETS}/bt_hist.png")
plt.close(fig)

print("charts done:", run_a, run_b)
