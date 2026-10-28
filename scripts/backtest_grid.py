# -*- coding: utf-8 -*-
"""
Сетка порогов входа и блэк-аута фандинга для DOOD + ERA (Aster vs Bybit).
Выход всегда 0.2. Блэк-аут: запрет ВХОДА за ±blackout_min минут вокруг сеттлмента.
  mode 'all'    — блокируются все сеттлменты обеих бирж
  mode 'costly' — только события, убыточные для направления позиции
Позиции, открытые заранее, фандинг по-прежнему платят (блокируется только вход).
Usage: python3 backtest_grid.py
"""
import csv
import json
import sys

sys.path.insert(0, "/home/z/my-project/scripts")
import backtest_full as bt

N = 1000
EXIT_PCT = 0.2
COINS = [("DOODUSDT", "dood_full"), ("ERAUSDT", "era_full")]

SCENARIOS = [
    # (label, entry, blackout_min, blackout_mode, pre_close_min)
    ("0.7 / без блэкаута",              0.7,  0,  "all",  0),
    ("0.7 / закрытие за 2мин до Bybit", 0.7,  0,  "all",  2),
    ("0.8 / без блэкаута",              0.8,  0,  "all",  0),
    ("0.9 / без блэкаута",              0.9,  0,  "all",  0),
    ("0.9 / ±10мин все (запрос)",       0.9, 10,  "all",  0),
    ("0.9 / закрытие за 2мин до Bybit", 0.9,  0,  "all",  2),
    ("0.9 / ±10мин все + закр.за 2мин", 0.9, 10, "all",  2),
    ("1.0 / без блэкаута",              1.0,  0,  "all",  0),
    ("0.9 / без блэкаута (Mode B-бот)", 0.9,  0,  "all",  0),
    ("0.9 / закр.за 2мин (Mode B-бот)", 0.9, 0,  "all",  2),
]

out = {}
for symbol, prefix in COINS:
    bt.PREFIX = prefix
    rows = bt.load()
    events = bt.load_funding_events()
    slip, _ = bt.calibrate_slippage()
    slipN = {v: slip[N][v] for v in slip[N]}
    n_min = len(rows)

    coin_res = []
    for label, entry, bmin, bmode, premin in SCENARIOS:
        mode = "B" if "Mode B" in label else "A"
        tr, _, _, missed, blk = bt.run(rows, events, mode, N, slipN,
                                       entry_pct=entry, exit_pct=EXIT_PCT,
                                       blackout_min=bmin, blackout_mode=bmode,
                                       pre_close_min=premin)
        st = bt.stats_block(tr, n_min, label)
        st["missed_signals_invalid_min"] = missed
        st["blocked_by_blackout"] = blk
        st["pre_fund_closes"] = sum(1 for t in tr if t.get("pre_fund_close"))
        coin_res.append(st)
    out[symbol] = {"minutes": n_min, "scenarios": coin_res}

json.dump(out, open("/home/z/my-project/scripts/grid_results.json", "w"),
          ensure_ascii=False, indent=1)

# --- консольная таблица ---
hdr = f"{'вход / блэк-аут':36s} {'сд':>3s} {'win%':>5s} {'gross':>8s} {'slip':>8s} {'fees':>7s} {'fund':>8s} {'NET':>8s} {'avg':>7s} {'MAE%':>5s}"
for symbol, _ in COINS:
    r = out[symbol]
    print(f"\n===== {symbol}  ({r['minutes']} минут, ${N}/ногу, выход {EXIT_PCT}) =====")
    print(hdr)
    for st in r["scenarios"]:
        if st.get("n_trades", 0) == 0:
            print(f"{st['scenario']:36s}   0     —        —        —       —        —       —       —      —")
            continue
        print(f"{st['scenario']:36s} {st['n_trades']:3d} {st['winrate_pct']:5.1f} "
              f"{st['gross_raw_usd']:8.2f} {-st['slippage_usd']:8.2f} {st['fees_usd']:7.2f} "
              f"{st['funding_usd']:8.2f} {st['net_usd']:8.2f} {st['avg_net_usd']:7.2f} "
              f"{st['max_mae_pp']:5.2f}")

# --- CSV в download ---
with open("/home/z/my-project/download/grid_DOOD_ERA_thresholds_blackout.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["symbol", "scenario", "n_trades", "winrate_pct", "gross_raw_usd",
                "slippage_usd", "fees_usd", "funding_usd", "net_usd", "avg_net_usd",
                "max_mae_pp", "blocked_by_blackout", "pre_fund_closes"])
    for symbol, _ in COINS:
        for st in out[symbol]["scenarios"]:
            w.writerow([symbol, st["scenario"], st.get("n_trades", 0),
                        st.get("winrate_pct", "-"), st.get("gross_raw_usd", "-"),
                        st.get("slippage_usd", "-"), st.get("fees_usd", "-"),
                        st.get("funding_usd", "-"), st.get("net_usd", "-"),
                        st.get("avg_net_usd", "-"), st.get("max_mae_pp", "-"),
                        st.get("blocked_by_blackout", "-"), st.get("pre_fund_closes", "-")])

print("\nsaved: scripts/grid_results.json + download/grid_DOOD_ERA_thresholds_blackout.csv")
