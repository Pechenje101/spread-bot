# -*- coding: utf-8 -*-
"""
Backtest: DOODUSDT perp spread arbitrage AsterDex <-> Bybit, last 24h.
Entry: |spread| >= 0.5%  -> long cheaper leg, short richer leg (1000 USDT each)
Exit : |spread| <= 0.2%  -> close both legs
No funding. Taker fees. Force close at end of window.
"""
import json
from datetime import datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))

# ---------------- params ----------------
ENTRY_PCT = 0.5
EXIT_PCT = 0.2
NOTIONAL = 1000.0          # USDT per leg
FEE_BYBIT = 0.00055        # taker 0.055%
FEE_ASTER_GENERAL = 0.0004 # Aster Crypto General taker 0.04%
FEE_ASTER_GROUPB = 0.001   # Aster Crypto Group B taker 0.1%

SCRIPTS = "/home/z/my-project/scripts"
DOWNLOAD = "/home/z/my-project/download"


def load():
    with open(f"{SCRIPTS}/data_bybit.json") as f:
        bb = {int(r[0]): r[4] for r in json.load(f)}
    with open(f"{SCRIPTS}/data_aster.json") as f:
        aa = {int(r[0]): r[4] for r in json.load(f)}
    common = sorted(set(bb) & set(aa))
    ts = common
    aster = [aa[t] for t in common]
    bybit = [bb[t] for t in common]
    return ts, aster, bybit


def spread_series(aster, bybit):
    return [(a - b) / b * 100.0 for a, b in zip(aster, bybit)]


def run(ts, aster, bybit, spr, entry_pct=ENTRY_PCT, exit_pct=EXIT_PCT,
        fee_aster=FEE_ASTER_GENERAL, allow_force_close=True):
    """State machine simulation. Returns trades list and per-minute state array."""
    pos = None  # None or dict
    trades = []
    state = [0] * len(ts)  # 0 flat, +1 in pos (short aster/long bybit), -1 in pos (long aster/short bybit)

    def close_trade(i, force=False):
        nonlocal pos
        a_in, b_in = pos["a_in"], pos["b_in"]
        a_out, b_out = aster[i], bybit[i]
        d = pos["dir"]
        if d > 0:   # short Aster, long Bybit
            pnl_a = NOTIONAL * (1 - a_out / a_in)
            pnl_b = NOTIONAL * (b_out / b_in - 1)
        else:       # long Aster, short Bybit
            pnl_a = NOTIONAL * (a_out / a_in - 1)
            pnl_b = NOTIONAL * (1 - b_out / b_in)
        gross = pnl_a + pnl_b
        fees = (FEE_BYBIT * NOTIONAL * 2) + (fee_aster * NOTIONAL * 2)
        trades.append({
            "n": len(trades) + 1,
            "dir": "short_aster" if d > 0 else "long_aster",
            "t_in": ts[pos["i"]], "t_out": ts[i],
            "a_in": a_in, "a_out": a_out, "b_in": b_in, "b_out": b_out,
            "spread_in": pos["spread_in"], "spread_out": spr[i],
            "dur_min": (ts[i] - ts[pos["i"]]) // 60000,
            "gross": gross, "fees": fees, "net": gross - fees,
            "forced": force,
        })
        pos = None

    for i in range(len(ts)):
        s = spr[i]
        if pos is None:
            if abs(s) >= entry_pct:
                d = 1 if s > 0 else -1  # +1: aster richer -> short aster, long bybit
                pos = {"i": i, "dir": d, "a_in": aster[i], "b_in": bybit[i],
                       "spread_in": s}
                state[i] = d
        else:
            state[i] = pos["dir"]
            if abs(s) <= exit_pct:
                close_trade(i)

    # force close at the end
    open_pos = None
    if pos is not None:
        open_pos = {
            "dir": "short_aster" if pos["dir"] > 0 else "long_aster",
            "t_in": ts[pos["i"]], "spread_in": pos["spread_in"],
            "spread_now": spr[-1],
            "mtm_net": None,
        }
        if allow_force_close:
            close_trade(len(ts) - 1, force=True)

    return trades, state, open_pos


def sensitivity(ts, aster, bybit, spr):
    """Net P&L grid: entry thresholds x exit thresholds (fee scenario A)."""
    entries = [0.4, 0.5, 0.6, 0.8, 1.0]
    exits = [0.1, 0.2, 0.3]
    grid = {}
    for e in entries:
        for x in exits:
            trades, _, _ = run(ts, aster, bybit, spr, entry_pct=e, exit_pct=x,
                               fee_aster=FEE_ASTER_GENERAL)
            grid[f"{e}|{x}"] = round(sum(t["net"] for t in trades), 2)
    return {"entries": entries, "exits": exits, "net": grid}


def stats_block(ts, spr, trades, open_pos, fee_aster, label):
    nets = [t["net"] for t in trades]
    total_net = sum(nets)
    total_gross = sum(t["gross"] for t in trades)
    total_fees = sum(t["fees"] for t in trades)
    wins = sum(1 for n in nets if n > 0)
    # time in position
    mins_in_pos = sum(t["dur_min"] for t in trades)
    # recompute for scenario B fee
    alt_fees = (FEE_BYBIT * NOTIONAL * 2) + (fee_aster * NOTIONAL * 2) * len(trades)
    return {
        "scenario": label,
        "n_trades": len(trades),
        "wins": wins,
        "losses": len(trades) - wins,
        "winrate_pct": round(100.0 * wins / len(trades), 1) if trades else None,
        "total_gross_usd": round(total_gross, 2),
        "total_fees_usd": round(total_fees, 2),
        "total_net_usd": round(total_net, 2),
        "avg_net_per_trade": round(total_net / len(trades), 2) if trades else None,
        "best_trade": round(max(nets), 2) if nets else None,
        "worst_trade": round(min(nets), 2) if nets else None,
        "time_in_pos_min": mins_in_pos,
        "time_in_pos_pct": round(100.0 * mins_in_pos / len(ts), 1),
        "open_pos_at_end": open_pos,
    }


def main():
    ts, aster, bybit = load()
    spr = spread_series(aster, bybit)

    n = len(ts)
    t_start = datetime.fromtimestamp(ts[0] / 1000, MSK)
    t_end = datetime.fromtimestamp(ts[-1] / 1000, MSK)

    # base scenario: Aster General (0.04%)
    trades, state, open_pos = run(ts, aster, bybit, spr)
    st_a = stats_block(ts, spr, trades, open_pos, FEE_ASTER_GENERAL, "Aster General (taker 0.04%)")

    # scenario B: Aster Group B (0.1%) — same trades, higher fee
    fee_rt_a = (FEE_BYBIT * 2 + FEE_ASTER_GENERAL * 2) * NOTIONAL
    fee_rt_b = (FEE_BYBIT * 2 + FEE_ASTER_GROUPB * 2) * NOTIONAL
    st_b = dict(st_a)
    st_b["scenario"] = "Aster Group B (taker 0.1%)"
    st_b["total_fees_usd"] = round(st_a["total_fees_usd"] + (fee_rt_b - fee_rt_a) * len(trades), 2)
    st_b["total_net_usd"] = round(st_a["total_net_usd"] - (fee_rt_b - fee_rt_a) * len(trades), 2)
    st_b["avg_net_per_trade"] = round(st_b["total_net_usd"] / len(trades), 2) if trades else None

    # spread stats
    import statistics
    spr_stats = {
        "max": round(max(spr), 3),
        "min": round(min(spr), 3),
        "mean": round(statistics.mean(spr), 3),
        "median": round(statistics.median(spr), 3),
        "std": round(statistics.pstdev(spr), 3),
        "pct_time_ge_entry": round(100.0 * sum(1 for s in spr if abs(s) >= ENTRY_PCT) / n, 2),
        "pct_time_le_exit": round(100.0 * sum(1 for s in spr if abs(s) <= EXIT_PCT) / n, 2),
    }

    sens = sensitivity(ts, aster, bybit, spr)

    # trades csv
    import csv
    with open(f"{DOWNLOAD}/backtest_DOOD_trades.csv", "w", newline="") as f:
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

    # series for charts
    series = [{"t": ts[i], "spr": round(spr[i], 4), "state": state[i]} for i in range(n)]
    with open(f"{SCRIPTS}/backtest_series.json", "w") as f:
        json.dump(series, f)

    result = {
        "params": {
            "symbol": "DOODUSDT", "exchanges": "AsterDex vs Bybit",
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
    with open(f"{SCRIPTS}/backtest_results.json", "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=1, default=str)

    # console summary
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
