# -*- coding: utf-8 -*-
"""
Бэктест 3 суток по конфигу пользователя:
  вход net_edge >= 0.9 (Mode B) -> выход 0.2 -> авто-закрытие за 2 мин до Bybit-сеттлмента,
  без блэк-аута входов. Монеты: DOOD + ERA (Aster vs Bybit), $1000/ногу.
Сценарии-компаньоны для атрибуции эффекта:
  baseline Mode A 0.7; Mode A 0.9; Mode B 0.9; Mode B 0.9+preclose (ФИНАЛ); Mode A 0.9+preclose.
Usage: python3 backtest_3d.py
"""
import csv
import json
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/home/z/my-project/scripts")
import backtest_full as bt

MSK = timezone(timedelta(hours=3))
N = 1000
EXIT_PCT = 0.2
COINS = [("DOODUSDT", "dood_3d"), ("ERAUSDT", "era_3d")]

SCENARIOS = [
    ("baseline A 0.7 (без фильтров)",  "A", 0.7, 0),
    ("A 0.9 (порог выше)",             "A", 0.9, 0),
    ("B 0.9 (вход net_edge)",          "B", 0.9, 0),
    ("B 0.9 + закр.за 2мин (ФИНАЛ)",   "B", 0.9, 2),
    ("A 0.9 + закр.за 2мин",           "A", 0.9, 2),
]

out = {}
for symbol, prefix in COINS:
    bt.PREFIX = prefix
    rows = bt.load()
    events = bt.load_funding_events()
    slip, mids = bt.calibrate_slippage()
    slipN = {v: slip[N][v] for v in slip[N]}
    n_min = len(rows)

    t0 = datetime.fromtimestamp(rows[0]["t"] / 1000, MSK)
    t1 = datetime.fromtimestamp(rows[-1]["t"] / 1000, MSK)

    coin = {"window": f"{t0:%d.%m %H:%M} — {t1:%d.%m %H:%M} МСК", "minutes": n_min,
            "slippage": slip[N], "scenarios": []}
    series_data = None
    final_trades = None

    for label, mode, entry, premin in SCENARIOS:
        tr, state, op, missed, blk = bt.run(rows, events, mode, N, slipN,
                                            entry_pct=entry, exit_pct=EXIT_PCT,
                                            pre_close_min=premin)
        st = bt.stats_block(tr, n_min, label)
        st["mode"] = mode
        st["entry"] = entry
        st["pre_close_min"] = premin
        st["pre_fund_closes"] = sum(1 for t in tr if t.get("pre_fund_close"))
        st["open_pos_left"] = op
        coin["scenarios"].append(st)
        if "ФИНАЛ" in label:
            final_trades = tr
            series_data = [{"t": r["t"],
                            "spr": round((r["a"] - r["b"]) / r["b"] * 100, 4),
                            "valid": r["qvol_a"] > 0 and r["qvol_b"] > 0,
                            "state": state[i]} for i, r in enumerate(rows)]
    coin["final_trades"] = final_trades
    json.dump(series_data, open(f"/home/z/my-project/scripts/{prefix}_series_final.json", "w"))
    out[symbol] = coin

json.dump(out, open("/home/z/my-project/scripts/backtest_3d_results.json", "w"),
          ensure_ascii=False, indent=1)

# --- консоль ---
hdr = (f"{'сценарий':32s} {'сд':>3s} {'win%':>5s} {'gross':>8s} {'slip':>8s} "
       f"{'fees':>7s} {'fund':>8s} {'NET':>8s} {'avg':>7s} {'ср.холд':>7s} {'MAE%':>5s}")
for symbol, _ in COINS:
    c = out[symbol]
    print(f"\n===== {symbol}  {c['window']}  ({c['minutes']} мин) =====")
    print(f"slippage $1000: aster buy/sell {c['slippage']['aster']['buy']:.3f}/{c['slippage']['aster']['sell']:.3f}%  "
          f"bybit buy/sell {c['slippage']['bybit']['buy']:.3f}/{c['slippage']['bybit']['sell']:.3f}%")
    print(hdr)
    for st in c["scenarios"]:
        if st.get("n_trades", 0) == 0:
            print(f"{st['scenario']:32s}   0")
            continue
        print(f"{st['scenario']:32s} {st['n_trades']:3d} {st['winrate_pct']:5.1f} "
              f"{st['gross_raw_usd']:8.2f} {-st['slippage_usd']:8.2f} {st['fees_usd']:7.2f} "
              f"{st['funding_usd']:8.2f} {st['net_usd']:8.2f} {st['avg_net_usd']:7.2f} "
              f"{st['avg_dur_min']:6.0f}м {st['max_mae_pp']:5.2f}")

# --- CSV сделок ФИНАЛЬНОГО конфига ---
with open("/home/z/my-project/download/backtest_3d_final_trades.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["symbol", "mode", "n", "direction", "t_in_MSK", "t_out_MSK", "dur_min",
                "spread_in_pct", "spread_out_pct", "exec_entry_spread_pct",
                "gross_raw_usd", "slippage_usd", "fees_usd", "funding_usd",
                "net_usd", "mae_spread_pp", "pre_fund_close"])
    for symbol, _ in COINS:
        for t in out[symbol]["final_trades"]:
            w.writerow([symbol, t["mode"], t["n"], t["dir"],
                        datetime.fromtimestamp(t["t_in"] / 1000, MSK).strftime("%d.%m %H:%M"),
                        datetime.fromtimestamp(t["t_out"] / 1000, MSK).strftime("%d.%m %H:%M"),
                        t["dur_min"], t["s_in"], t["s_out"], t["exec_entry_spread"],
                        t["gross_raw"], t["slippage_usd"], t["fees_usd"],
                        t["funding_usd"], t["net_usd"], t["mae_spread_pp"],
                        "yes" if t["pre_fund_close"] else "no"])

print("\nsaved: scripts/backtest_3d_results.json + download/backtest_3d_final_trades.csv")
