# -*- coding: utf-8 -*-
"""
3-СУТОЧНЫЙ тест финальных параметров (одобрено пользователем):
  Вход:  net_edge >= 0.9%  (Mode B — как живой бот, с учётом комиссий и слиппеджа входа)
  Выход: exec-спред <= 0.2%
  Авто-закрытие за 2 минуты до Bybit-сеттлмента
  Блэк-аута входов НЕТ
Контрольные прогоны для сравнения. Монеты: DOOD + ERA, $1000/ногу.
Usage: python3 backtest_3day.py
"""
import csv
import json
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/home/z/my-project/scripts")
import backtest_full as bt

N = 1000
EXIT_PCT = 0.2
COINS = [("DOODUSDT", "dood3d"), ("ERAUSDT", "era3d")]
MSK = timezone(timedelta(hours=3))

# (label, mode, entry, pre_close_min)
SCENARIOS = [
    ("ФИНАЛ: B 0.9→0.2 + закр.за 2мин",  "B", 0.9, 2),
    ("B 0.9→0.2 без закрытия",           "B", 0.9, 0),
    ("A 0.7→0.2 базовый (старый)",       "A", 0.7, 0),
    ("A 0.9→0.2 + закр.за 2мин",         "A", 0.9, 2),
]

out = {}
series_by_coin = {}
all_trades = []

for symbol, prefix in COINS:
    bt.PREFIX = prefix
    rows = bt.load()
    events = bt.load_funding_events()
    slip, mids = bt.calibrate_slippage()
    slipN = {v: slip[N][v] for v in slip[N]}
    n_min = len(rows)
    t0 = datetime.fromtimestamp(rows[0]["t"] / 1000, MSK)
    t1 = datetime.fromtimestamp(rows[-1]["t"] / 1000, MSK)

    coin_res = []
    final_state = None
    for label, mode, entry, premin in SCENARIOS:
        tr, state, op, missed, blk = bt.run(rows, events, mode, N, slipN,
                                            entry_pct=entry, exit_pct=EXIT_PCT,
                                            pre_close_min=premin)
        st = bt.stats_block(tr, n_min, label)
        st["missed_signals_invalid_min"] = missed
        st["pre_fund_closes"] = sum(1 for t in tr if t.get("pre_fund_close"))
        st["funding_events_in_window"] = len(events)
        coin_res.append(st)
        for t in tr:
            all_trades.append({"symbol": symbol, **t})
        if label.startswith("ФИНАЛ"):
            final_state = state
            # equity-кривая финального сценария (нарастающий net по закрытым сделкам)
            eq, acc = [], 0.0
            ti = {t["t_out"]: t["net_usd"] for t in tr}
            cur = 0.0
            for r in rows:
                cur += ti.get(r["t"], 0.0)
                eq.append({"t": r["t"], "eq": round(cur, 3)})
            series_by_coin[symbol] = {
                "equity": eq,
                "spread_state": [{"t": r["t"],
                                  "spr": round((r["a"] - r["b"]) / r["b"] * 100, 4),
                                  "st": state[i]} for i, r in enumerate(rows)],
                "window": [rows[0]["t"], rows[-1]["t"]],
            }
    out[symbol] = {"minutes": n_min, "window_MSK": f"{t0:%d.%m %H:%M} — {t1:%d.%m %H:%M}",
                   "scenarios": coin_res, "mids": mids, "slip_N1000": slip[N]}
    print(f"{symbol} done: {n_min} min")

json.dump(out, open("/home/z/my-project/scripts/test3d_results.json", "w"),
          ensure_ascii=False, indent=1)
json.dump(series_by_coin, open("/home/z/my-project/scripts/test3d_series.json", "w"))

# --- CSV всех сделок финала и контролей ---
with open("/home/z/my-project/download/backtest_3day_final_trades.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["symbol", "scenario", "n", "direction", "t_in_MSK", "t_out_MSK",
                "dur_min", "spread_in_pct", "exec_entry_spread_pct", "exec_exit_spread_pct",
                "gross_raw_usd", "slippage_usd", "fees_usd", "funding_usd", "net_usd",
                "mae_spread_pp", "pre_fund_close"])
    for t in all_trades:
        w.writerow([t["symbol"], t["mode"], t["n"], t["dir"],
                    datetime.fromtimestamp(t["t_in"] / 1000, MSK).strftime("%d.%m %H:%M"),
                    datetime.fromtimestamp(t["t_out"] / 1000, MSK).strftime("%d.%m %H:%M"),
                    t["dur_min"], t["s_in"], t["exec_entry_spread"], t["exec_exit_spread"],
                    t["gross_raw"], t["slippage_usd"], t["fees_usd"], t["funding_usd"],
                    t["net_usd"], t["mae_spread_pp"],
                    "yes" if t.get("pre_fund_close") else "no"])

# --- консоль ---
hdr = (f"{'сценарий':34s} {'сд':>3s} {'win%':>5s} {'gross':>8s} {'slip':>8s} "
       f"{'fees':>7s} {'fund':>8s} {'NET':>8s} {'avg':>7s} {'MAE%':>5s} {'pre':>3s}")
for symbol, _ in COINS:
    r = out[symbol]
    print(f"\n===== {symbol}  окно {r['window_MSK']}  ({r['minutes']} мин, ${N}/ногу) =====")
    print(hdr)
    for st in r["scenarios"]:
        if st.get("n_trades", 0) == 0:
            print(f"{st['scenario']:34s}   0  — сделок нет")
            continue
        print(f"{st['scenario']:34s} {st['n_trades']:3d} {st['winrate_pct']:5.1f} "
              f"{st['gross_raw_usd']:8.2f} {-st['slippage_usd']:8.2f} {st['fees_usd']:7.2f} "
              f"{st['funding_usd']:8.2f} {st['net_usd']:8.2f} {st['avg_net_usd']:7.2f} "
              f"{st['max_mae_pp']:5.2f} {st['pre_fund_closes']:3d}")

# сводка по финальному сценарию обеих монет + чувствительность к N
print("\n===== ФИНАЛ: чувствительность к размеру позиции =====")
for symbol, prefix in COINS:
    bt.PREFIX = prefix
    rows = bt.load()
    events = bt.load_funding_events()
    slip, _ = bt.calibrate_slippage()
    for n in bt.NOTIONALS:
        slipN = {v: slip[n][v] for v in slip[n]}
        tr, _, _, _, _ = bt.run(rows, events, "B", n, slipN,
                                entry_pct=0.9, exit_pct=0.2, pre_close_min=2)
        st = bt.stats_block(tr, len(rows), f"${n}")
        if st.get("n_trades", 0):
            print(f"  {symbol:9s} ${n:5d}/ногу: сд={st['n_trades']:2d} "
                  f"win={st['winrate_pct']:5.1f}% net={st['net_usd']:8.2f}$ "
                  f"avg={st['avg_net_usd']:7.2f}$ fund={st['funding_usd']:8.2f}$")
        else:
            print(f"  {symbol:9s} ${n:5d}/ногу: 0 сделок")

print("\nsaved: scripts/test3d_results.json + download/backtest_3day_final_trades.csv")
