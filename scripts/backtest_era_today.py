# -*- coding: utf-8 -*-
"""
Backtest: ERAUSDT perp spread AsterDex <-> Bybit, today (MSK midnight -> now).
Entry: |spread| >= 0.7% -> long cheaper leg / short richer leg (1000 USDT per leg)
Exit : |spread| <= 0.2% -> close both legs.
Taker fees, no funding, force close at window end.
Reuses the state machine from backtest_era.py.
"""
import csv
import json
import statistics
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, "/home/z/my-project/scripts")
from backtest_era import (  # noqa: E402
    FEE_ASTER_GENERAL,
    FEE_ASTER_GROUPB,
    FEE_BYBIT,
    NOTIONAL,
    run,
    spread_series,
    stats_block,
)

MSK = timezone(timedelta(hours=3))
SCRIPTS = "/home/z/my-project/scripts"
DOWNLOAD = "/home/z/my-project/download"

ENTRY_PCT = 0.7
EXIT_PCT = 0.2


def load():
    with open(f"{SCRIPTS}/data_era_bybit_today.json") as f:
        bb = {int(r[0]): r[4] for r in json.load(f)}
    with open(f"{SCRIPTS}/data_era_aster_today.json") as f:
        aa = {int(r[0]): r[4] for r in json.load(f)}
    common = sorted(set(bb) & set(aa))
    return common, [aa[t] for t in common], [bb[t] for t in common]


def main():
    ts, aster, bybit = load()
    spr = spread_series(aster, bybit)
    n = len(ts)
    t_start = datetime.fromtimestamp(ts[0] / 1000, MSK)
    t_end = datetime.fromtimestamp(ts[-1] / 1000, MSK)

    trades, state, open_pos = run(ts, aster, bybit, spr,
                                  entry_pct=ENTRY_PCT, exit_pct=EXIT_PCT)
    st_a = stats_block(ts, spr, trades, open_pos, FEE_ASTER_GENERAL,
                       "Aster General (taker 0.04%)")

    fee_rt_a = (FEE_BYBIT * 2 + FEE_ASTER_GENERAL * 2) * NOTIONAL
    fee_rt_b = (FEE_BYBIT * 2 + FEE_ASTER_GROUPB * 2) * NOTIONAL
    st_b = dict(st_a)
    st_b["scenario"] = "Aster Group B (taker 0.1%)"
    st_b["total_fees_usd"] = round(st_a["total_fees_usd"] + (fee_rt_b - fee_rt_a) * len(trades), 2)
    st_b["total_net_usd"] = round(st_a["total_net_usd"] - (fee_rt_b - fee_rt_a) * len(trades), 2)
    st_b["avg_net_per_trade"] = round(st_b["total_net_usd"] / len(trades), 2) if trades else None

    spr_stats = {
        "max": round(max(spr), 3),
        "min": round(min(spr), 3),
        "mean": round(statistics.mean(spr), 3),
        "median": round(statistics.median(spr), 3),
        "std": round(statistics.pstdev(spr), 3),
        "pct_time_ge_entry": round(100.0 * sum(1 for s in spr if abs(s) >= ENTRY_PCT) / n, 2),
        "pct_time_le_exit": round(100.0 * sum(1 for s in spr if abs(s) <= EXIT_PCT) / n, 2),
    }

    # sensitivity around the chosen thresholds
    entries = [0.6, 0.7, 0.8, 1.0]
    exits = [0.1, 0.2, 0.3]
    grid = {}
    for e in entries:
        for x in exits:
            tr, _, _ = run(ts, aster, bybit, spr, entry_pct=e, exit_pct=x)
            grid[f"{e}|{x}"] = round(sum(t["net"] for t in tr), 2)
    sens = {"entries": entries, "exits": exits, "net": grid}

    # trades csv
    with open(f"{DOWNLOAD}/backtest_ERA_today_trades.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["n", "direction", "entry_time_MSK", "exit_time_MSK",
                    "duration_min", "spread_in_pct", "spread_out_pct",
                    "aster_in", "aster_out", "bybit_in", "bybit_out",
                    "gross_usd", "fees_usd", "net_usd", "forced_close"])
        for t in trades:
            w.writerow([t["n"], t["dir"],
                        datetime.fromtimestamp(t["t_in"] / 1000, MSK).strftime("%d.%m %H:%M"),
                        datetime.fromtimestamp(t["t_out"] / 1000, MSK).strftime("%d.%m %H:%M"),
                        t["dur_min"], round(t["spread_in"], 3), round(t["spread_out"], 3),
                        t["a_in"], t["a_out"], t["b_in"], t["b_out"],
                        round(t["gross"], 2), round(t["fees"], 2), round(t["net"], 2),
                        "yes" if t["forced"] else "no"])

    series = [{"t": ts[i], "spr": round(spr[i], 4), "state": state[i]} for i in range(n)]
    with open(f"{SCRIPTS}/backtest_era_today_series.json", "w") as f:
        json.dump(series, f)

    result = {
        "params": {
            "symbol": "ERAUSDT", "exchanges": "AsterDex vs Bybit",
            "entry_pct": ENTRY_PCT, "exit_pct": EXIT_PCT,
            "notional_per_leg": NOTIONAL, "funding": "excluded",
            "fee_bybit_taker": FEE_BYBIT,
            "fee_aster_general": FEE_ASTER_GENERAL,
            "fee_aster_groupb": FEE_ASTER_GROUPB,
            "window_start_MSK": t_start.strftime("%d.%m.%Y %H:%M"),
            "window_end_MSK": t_end.strftime("%d.%m.%Y %H:%M"),
            "minutes": n,
        },
        "scenario_a": st_a,
        "scenario_b": st_b,
        "round_trip_fees_usd": {"general": round(fee_rt_a, 2), "groupb": round(fee_rt_b, 2)},
        "spread_stats": spr_stats,
        "sensitivity": sens,
        "trades": trades,
    }
    with open(f"{SCRIPTS}/backtest_era_today_results.json", "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=1, default=str)

    print(json.dumps(result["params"], ensure_ascii=False, indent=1))
    print("A:", json.dumps(st_a, ensure_ascii=False, indent=1))
    print("B:", json.dumps(st_b, ensure_ascii=False, indent=1))
    print("spread:", spr_stats)
    print("sensitivity:", sens)
    for t in trades:
        print(f"#{t['n']} {t['dir']} in={t['spread_in']:.3f}% out={t['spread_out']:.3f}% "
              f"dur={t['dur_min']}min gross={t['gross']:.2f} net={t['net']:.2f} "
              f"forced={t['forced']}")


if __name__ == "__main__":
    main()
