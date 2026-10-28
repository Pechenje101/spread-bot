# -*- coding: utf-8 -*-
"""
ПОЛНЫЙ бэктест <SYMBOL>: Aster vs Bybit, последние 24ч.
Все условия рынка:
  - taker-комиссии обеих ног: aster 0.04% (General) / 0.1% (Group B), bybit 0.055%
  - проскальзывание: калибровка по живому стакану (VWAP-прогрызание) для N=$20..1000
  - фандинг: реальные сеттлменты обеих бирж (любой интервал) за время удержания
  - фильтр ликвидности: минута валидна, если на ОБОИХ биржах был оборот
Режимы:
  A — как старый бэктест: вход |спред close|>=0.7, выход |спред close|<=0.2
  B — как живой бот: вход net_edge (после комиссий и слиппеджа входа) >= 0.7,
      выход когда EXEC-спред закрытия (по стакану) <= 0.2
Usage: python3 backtest_full.py DOODUSDT dood_full
"""
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

S = Path("/home/z/my-project/scripts")
DL = Path("/home/z/my-project/download")
MSK = timezone(timedelta(hours=3))

ENTRY_PCT = 0.7
EXIT_PCT = 0.2
FEE_ASTER = 0.04     # % taker General
FEE_ASTER_B = 0.10   # % taker Group B
FEE_BYBIT = 0.055    # % taker
NOTIONALS = [20, 50, 100, 500, 1000]
BASE_N = 1000

SYMBOL = sys.argv[1].upper() if len(sys.argv) > 1 else "DOODUSDT"
PREFIX = sys.argv[2] if len(sys.argv) > 2 else SYMBOL.lower().replace("usdt", "") + "_full"
SYM_SHORT = SYMBOL.replace("USDT", "")


# ---------- data ----------
def load():
    bb = json.load(open(S / f"{PREFIX}_bybit.json"))
    aa = json.load(open(S / f"{PREFIX}_aster.json"))
    tb = {r[0]: r for r in bb}
    ta = {r[0]: r for r in aa}
    common = sorted(set(tb) & set(ta))
    rows = []
    for t in common:
        rows.append({
            "t": t,
            "a": ta[t][4], "b": tb[t][4],
            "qvol_a": ta[t][7], "qvol_b": tb[t][6],
        })
    return rows


def load_funding_events():
    """[(ts_ms, venue, rate_decimal)] — каждое событие биржи отдельно."""
    ev = []
    for r in json.load(open(S / f"{PREFIX}_funding_bybit.json")):
        ev.append((int(r["fundingRateTimestamp"]) // 60000 * 60000, "bybit", float(r["fundingRate"])))
    for r in json.load(open(S / f"{PREFIX}_funding_aster.json")):
        ev.append((int(r["fundingTime"]) // 60000 * 60000, "aster", float(r["fundingRate"])))
    ev.sort()
    return ev


# ---------- slippage calibration ----------
def vwap(levels, qty):
    need, cost, filled = qty, 0.0, 0.0
    for p, q in levels:
        take = min(need, q)
        cost += p * take
        filled += take
        need -= take
        if need <= 1e-12:
            break
    return (cost / filled if filled > 0 else 0.0), filled


def calibrate_slippage():
    bkb = json.load(open(S / f"{PREFIX}_book_bybit.json"))
    bka = json.load(open(S / f"{PREFIX}_book_aster.json"))
    books = {
        "aster": {"bids": [(float(p), float(q)) for p, q in bka["bids"]],
                  "asks": [(float(p), float(q)) for p, q in bka["asks"]]},
        "bybit": {"bids": [(float(p), float(q)) for p, q in bkb["b"]],
                  "asks": [(float(p), float(q)) for p, q in bkb["a"]]},
    }
    mids = {v: (b["bids"][0][0] + b["asks"][0][0]) / 2 for v, b in books.items()}
    table = {}
    for N in NOTIONALS:
        row = {}
        for v, b in books.items():
            mid = mids[v]
            vw, fl = vwap(b["asks"], N / b["asks"][0][0])
            buy = (vw - mid) / mid * 100 if vw > 0 and fl * vw >= N * 0.999 else None
            vw, fl = vwap(b["bids"], N / b["bids"][0][0])
            sell = (mid - vw) / mid * 100 if vw > 0 and fl * vw >= N * 0.999 else None
            row[v] = {"buy": buy, "sell": sell}
        table[N] = row
    return table, mids


# ---------- engine ----------
def run(rows, events, mode, N, slip, entry_pct=ENTRY_PCT, exit_pct=EXIT_PCT,
        fee_aster=FEE_ASTER, fee_bybit=FEE_BYBIT, min_qvol_a=0.0,
        blackout_min=0, blackout_mode="all",
        pre_close_min=0, pre_close_venue="bybit"):
    """mode 'A' — старый бэктест; 'B' — как живой бот (net_edge и exec-выход)."""
    sa, sb = slip["aster"], slip["bybit"]
    fa, fb = fee_aster, fee_bybit
    pos = None
    trades = []
    state = [0] * len(rows)
    missed_signals = 0
    blocked_entries = 0
    window_end = rows[-1]["t"] + 60000
    ev_min = [(t // 60000, v, r) for t, v, r in events]

    def is_blocked(t_ms, d):
        """blackout_mode: 'all' — любые сеттлменты; 'costly' — только убыточные для направления d."""
        tm = t_ms // 60000
        for em, v, r in ev_min:
            if abs(em - tm) <= blackout_min:
                if blackout_mode == "all":
                    return True
                if v == "aster":
                    if (d == 1 and r < 0) or (d == -1 and r > 0):
                        return True
                else:
                    if (d == -1 and r < 0) or (d == 1 and r > 0):
                        return True
        return False

    def close_trade(i, forced=False, pre=False):
        nonlocal pos
        r = rows[i]
        d = pos["d"]
        # exec close prices
        if d == 1:      # short aster, long bybit
            L_out = r["b"] * (1 - sb["sell"] / 100)
            S_out = r["a"] * (1 + sa["buy"] / 100)
        else:           # long aster, short bybit
            L_out = r["a"] * (1 - sa["sell"] / 100)
            S_out = r["b"] * (1 + sb["buy"] / 100)
        L_in, S_in = pos["L_in"], pos["S_in"]
        qty_l = N / L_in
        qty_s = N / S_in
        gross_exec = qty_l * (L_out - L_in) + qty_s * (S_in - S_out)
        # raw (без слиппеджа) — для атрибуции издержек
        if d == 1:
            L_in_r, S_in_r = pos["b_in"], pos["a_in"]
            L_out_r, S_out_r = r["b"], r["a"]
        else:
            L_in_r, S_in_r = pos["a_in"], pos["b_in"]
            L_out_r, S_out_r = r["a"], r["b"]
        gross_raw = N * (L_out_r - L_in_r) / L_in_r + N * (S_in_r - S_out_r) / S_in_r
        fee_l = fb if d == 1 else fa
        fee_s = fa if d == 1 else fb
        fees = 2 * N * (fee_l + fee_s) / 100
        slip_usd = gross_exec - gross_raw
        # funding: события в (entry_fill, exit_fill]
        entry_fill = pos["t"] + 60000
        exit_fill = r["t"] + 60000 if not forced else window_end
        funding = 0.0
        fund_detail = []
        for ev_t, venue, rate in events:
            if entry_fill < ev_t <= exit_fill:
                long_pays = -rate * N          # long leg
                short_gets = rate * N          # short leg
                if (d == 1 and venue == "aster") or (d == -1 and venue == "bybit"):
                    c = short_gets             # aster short / bybit short
                else:
                    c = long_pays
                funding += c
                fund_detail.append({"ts": ev_t, "venue": venue, "rate": rate, "usd": round(c, 4)})
        net = gross_exec - fees + funding
        mae = max(abs(s) for s in pos["s_path"]) - abs(pos["s_in"])
        trades.append({
            "n": len(trades) + 1, "mode": mode, "N": N,
            "dir": "short_aster_long_bybit" if d == 1 else "long_aster_short_bybit",
            "t_in": pos["t"], "t_out": r["t"],
            "dur_min": int((r["t"] - pos["t"]) // 60000),
            "s_in": round(pos["s_in"], 3), "s_out": round(r["a"] and (r["a"] - r["b"]) / r["b"] * 100, 3),
            "L_in": L_in, "S_in": S_in, "L_out": L_out, "S_out": S_out,
            "exec_entry_spread": round(pos["gross_in"], 3),
            "exec_exit_spread": round((S_out - L_out) / L_out * 100, 3),
            "gross_raw": round(gross_raw, 2),
            "slippage_usd": round(slip_usd, 2),
            "fees_usd": round(fees, 2),
            "funding_usd": round(funding, 2),
            "fund_detail": fund_detail,
            "net_usd": round(net, 2),
            "mae_spread_pp": round(mae, 3),
            "forced": forced, "pre_fund_close": pre,
        })
        pos = None

    for i, r in enumerate(rows):
        s = (r["a"] - r["b"]) / r["b"] * 100
        valid = r["qvol_a"] > 0 and r["qvol_b"] > 0 and r["qvol_a"] >= min_qvol_a
        if pos is not None:
            pos["s_path"].append(s)
            state[i] = pos["d"]
        if pos is None:
            if not valid:
                continue
            if abs(s) < entry_pct:
                continue
            d = 1 if s > 0 else -1
            if blackout_min > 0 and is_blocked(r["t"], d):
                blocked_entries += 1
                continue
            if d == 1:
                L_in = r["b"] * (1 + sb["buy"] / 100)
                S_in = r["a"] * (1 - sa["sell"] / 100)
                fee_l, fee_s = fb, fa
            else:
                L_in = r["a"] * (1 + sa["buy"] / 100)
                S_in = r["b"] * (1 - sb["sell"] / 100)
                fee_l, fee_s = fa, fb
            gross_in = (S_in - L_in) / L_in * 100
            net_edge = gross_in - 2 * (fee_l + fee_s)
            if mode == "B" and net_edge < entry_pct:
                continue
            pos = {"i": i, "d": d, "t": r["t"], "a_in": r["a"], "b_in": r["b"],
                   "L_in": L_in, "S_in": S_in, "s_in": s, "s_path": [s], "gross_in": gross_in}
            state[i] = d
        else:
            if not valid:
                continue
            d = pos["d"]
            # принудительное закрытие незадолго до сеттлмента (не держим через фандинг)
            if pre_close_min > 0:
                tm = r["t"] // 60000
                if any(v == pre_close_venue and 0 < em - tm <= pre_close_min
                       for em, v, _ in ev_min):
                    close_trade(i, pre=True)
                    continue
            # exec-спред закрытия для позиции
            if d == 1:
                L_out = r["b"] * (1 - sb["sell"] / 100)
                S_out = r["a"] * (1 + sa["buy"] / 100)
            else:
                L_out = r["a"] * (1 - sa["sell"] / 100)
                S_out = r["b"] * (1 + sb["buy"] / 100)
            exec_exit = (S_out - L_out) / L_out * 100
            if mode == "A":
                do_exit = abs(s) <= exit_pct
            else:
                do_exit = exec_exit <= exit_pct
            if do_exit:
                close_trade(i)

    open_pos = None
    if pos is not None:
        open_pos = {"dir": pos["d"], "t_in": pos["t"], "s_in": round(pos["s_in"], 3)}
        close_trade(len(rows) - 1, forced=True)

    # сигналы на невалидных минутах (исполнить нельзя)
    for r in rows:
        s = (r["a"] - r["b"]) / r["b"] * 100
        if r["qvol_a"] <= 0 or r["qvol_a"] < min_qvol_a:
            if abs(s) >= entry_pct:
                missed_signals += 1

    return trades, state, open_pos, missed_signals, blocked_entries


def stats_block(trades, minutes, label):
    if not trades:
        return {"scenario": label, "n_trades": 0}
    nets = [t["net_usd"] for t in trades]
    wins = sum(1 for n in nets if n > 0)
    return {
        "scenario": label,
        "n_trades": len(trades),
        "wins": wins, "losses": len(trades) - wins,
        "winrate_pct": round(100 * wins / len(trades), 1),
        "gross_raw_usd": round(sum(t["gross_raw"] for t in trades), 2),
        "slippage_usd": round(-sum(t["slippage_usd"] for t in trades), 2),
        "fees_usd": round(sum(t["fees_usd"] for t in trades), 2),
        "funding_usd": round(sum(t["funding_usd"] for t in trades), 2),
        "net_usd": round(sum(nets), 2),
        "avg_net_usd": round(sum(nets) / len(nets), 2),
        "best": round(max(nets), 2), "worst": round(min(nets), 2),
        "avg_dur_min": round(sum(t["dur_min"] for t in trades) / len(trades), 1),
        "max_dur_min": max(t["dur_min"] for t in trades),
        "max_mae_pp": round(max(t["mae_spread_pp"] for t in trades), 2),
        "forced": sum(1 for t in trades if t["forced"]),
        "time_in_pos_pct": round(100 * sum(t["dur_min"] for t in trades) / minutes, 1),
    }


def main():
    rows = load()
    events = load_funding_events()
    slip, mids = calibrate_slippage()
    n_min = len(rows)

    t0 = datetime.fromtimestamp(rows[0]["t"] / 1000, MSK)
    t1 = datetime.fromtimestamp(rows[-1]["t"] / 1000, MSK)

    results = {"params": {
        "symbol": SYMBOL, "exchanges": "AsterDex vs Bybit",
        "window_MSK": f"{t0:%d.%m.%Y %H:%M} — {t1:%d.%m.%Y %H:%M}", "minutes": n_min,
        "entry_pct": ENTRY_PCT, "exit_pct": EXIT_PCT,
        "fee_aster_general_pct": FEE_ASTER, "fee_aster_groupb_pct": FEE_ASTER_B,
        "fee_bybit_pct": FEE_BYBIT,
        "funding_settlements_in_window": len(events),
        "funding_events": [{"ts": t, "venue": v, "rate": r} for t, v, r in events],
        "slippage_calibration_pct": slip,
        "mid_prices_now": mids,
    }, "runs": {}}

    # --- базовые прогоны на BASE_N ---
    for mode in ("A", "B"):
        slipN = {v: slip[BASE_N][v] for v in slip[BASE_N]}
        tr, state, op, missed, blk = run(rows, events, mode, BASE_N, slipN)
        results["runs"][f"{mode}_base"] = {
            "stats": stats_block(tr, n_min, f"Mode {mode}, ${BASE_N}/leg"),
            "trades": tr, "open_pos": op, "missed_signals_invalid_min": missed,
            "blocked_by_blackout": blk,
        }
        if mode == "A":
            stateA, tradesA = state, tr
        else:
            stateB, tradesB = state, tr

    # --- Group B fees (mode A base) ---
    trA = results["runs"]["A_base"]["trades"]
    extra = sum(2 * BASE_N * (FEE_ASTER_B - FEE_ASTER) / 100 for _ in trA)
    stB = dict(results["runs"]["A_base"]["stats"])
    stB["scenario"] = f"Mode A, ${BASE_N}/leg, Aster Group B (0.1%)"
    stB["fees_usd"] = round(stB["fees_usd"] + extra, 2)
    stB["net_usd"] = round(stB["net_usd"] - extra, 2)
    stB["avg_net_usd"] = round(stB["net_usd"] / len(trA), 2) if trA else None
    results["runs"]["A_base_groupB"] = {"stats": stB}

    # --- чувствительность к размеру позиции ---
    sens = {}
    for N in NOTIONALS:
        slipN = {v: slip[N][v] for v in slip[N]}
        for mode in ("A", "B"):
            tr, _, _, missed, _ = run(rows, events, mode, N, slipN)
            st = stats_block(tr, n_min, f"{mode} ${N}")
            st["missed_signals_invalid_min"] = missed
            sens[f"{mode}_{N}"] = st
    results["sensitivity"] = sens

    # --- робастность: минимальный оборот Aster $50/мин ---
    slipB = {v: slip[BASE_N][v] for v in slip[BASE_N]}
    tr, _, _, missed, _ = run(rows, events, "A", BASE_N, slipB, min_qvol_a=50)
    results["runs"]["A_base_qvol50"] = {"stats": stats_block(tr, n_min, f"Mode A ${BASE_N}, aster qvol>=50$/min"),
                                        "missed_signals_invalid_min": missed}

    # --- ликвидность ---
    qvols = sorted(r["qvol_a"] for r in rows)
    results["liquidity"] = {
        "aster_minutes_qvol_ge": {
            str(thr): round(100 * sum(1 for q in qvols if q >= thr) / len(qvols), 1)
            for thr in (1, 20, 50, 100, 200, 500, 1000, 2000)
        },
        "aster_qvol_median_usd": round(qvols[len(qvols) // 2], 1),
        "bybit_qvol_median_usd": round(sorted(r["qvol_b"] for r in rows)[len(rows) // 2], 1),
    }
    for N in (100, 500, 1000):
        slipN = {v: slip[N][v] for v in slip[N]}
        for mode in ("A", "B"):
            tr, _, _, missed, _ = run(rows, events, mode, N, slipN, min_qvol_a=N)
            st = stats_block(tr, n_min, f"Mode {mode} ${N}, строго торгуемые (qvol>={N}$)")
            st["missed_signals_invalid_min"] = missed
            results["runs"][f"{mode}_strict_{N}"] = {"stats": st}

    # --- series для графиков ---
    series = [{"t": r["t"],
               "spr": round((r["a"] - r["b"]) / r["b"] * 100, 4),
               "valid": r["qvol_a"] > 0 and r["qvol_b"] > 0,
               "stateA": stateA[i], "stateB": stateB[i]}
              for i, r in enumerate(rows)]
    json.dump(series, open(S / f"{PREFIX}_series.json", "w"))
    json.dump(results, open(S / f"{PREFIX}_results.json", "w"), ensure_ascii=False, indent=1)

    # --- CSV ---
    csvp = DL / f"backtest_{SYM_SHORT}_full_trades.csv"
    with open(csvp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["mode", "N_per_leg", "n", "direction", "t_in_MSK", "t_out_MSK",
                    "dur_min", "spread_in_pct", "spread_out_pct",
                    "exec_entry_spread_pct", "exec_exit_spread_pct",
                    "gross_raw_usd", "slippage_usd", "fees_usd", "funding_usd",
                    "net_usd", "mae_spread_pp", "forced"])
        for t in tradesA + tradesB:
            w.writerow([t["mode"], t["N"], t["n"], t["dir"],
                        datetime.fromtimestamp(t["t_in"] / 1000, MSK).strftime("%d.%m %H:%M"),
                        datetime.fromtimestamp(t["t_out"] / 1000, MSK).strftime("%d.%m %H:%M"),
                        t["dur_min"], t["s_in"], t["s_out"],
                        t["exec_entry_spread"], t["exec_exit_spread"],
                        t["gross_raw"], t["slippage_usd"], t["fees_usd"],
                        t["funding_usd"], t["net_usd"], t["mae_spread_pp"],
                        "yes" if t["forced"] else "no"])

    # --- console ---
    p = results["params"]
    print(f"OKNO: {p['window_MSK']}  minutes={n_min}")
    print("slippage %:", json.dumps(slip, indent=1))
    for key in ("A_base", "A_base_groupB", "A_base_qvol50", "B_base"):
        st = results["runs"][key]["stats"]
        print(f"\n== {st.get('scenario')} ==")
        for k, v in st.items():
            if k != "scenario":
                print(f"  {k}: {v}")
    print("\n== sensitivity ==")
    for k, st in sens.items():
        if st.get("n_trades", 0):
            print(f"  {k:8s} trades={st['n_trades']:2d} win={st['winrate_pct']:5.1f}% "
                  f"net={st['net_usd']:8.2f}$ avg={st['avg_net_usd']:7.2f}$ "
                  f"slip={st['slippage_usd']:7.2f} fund={st['funding_usd']:7.2f} maxMAE={st['max_mae_pp']}%")
        else:
            print(f"  {k:8s} trades=0")
    for key in ("A_base", "B_base"):
        m = results["runs"][key].get("missed_signals_invalid_min")
        print(f"missed signals on invalid minutes ({key}): {m}")
    print("funding events in window:", len(events))


if __name__ == "__main__":
    main()
