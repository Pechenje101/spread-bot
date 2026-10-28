# -*- coding: utf-8 -*-
"""Extra stats for ERA report: sensitivity trade counts, duration stats, top trades."""
import json
import statistics
import sys

sys.path.insert(0, "/home/z/my-project/scripts")
from backtest_era import load, spread_series, run, FEE_ASTER_GENERAL  # noqa

SCRIPTS = "/home/z/my-project/scripts"

with open(f"{SCRIPTS}/backtest_era_results.json") as f:
    res = json.load(f)

ts, aster, bybit = load()
spr = spread_series(aster, bybit)

counts = {}
for e in [0.4, 0.5, 0.6, 0.8, 1.0]:
    for x in [0.1, 0.2, 0.3]:
        tr, _, _ = run(ts, aster, bybit, spr, entry_pct=e, exit_pct=x,
                       fee_aster=FEE_ASTER_GENERAL)
        counts[f"{e}|{x}"] = len(tr)

durs = [t["dur_min"] for t in res["trades"]]
tops = sorted(res["trades"], key=lambda t: -t["net"])[:5]

extra = {
    "sens_counts": counts,
    "dur": {
        "median": statistics.median(durs),
        "mean": round(statistics.mean(durs), 1),
        "max": max(durs),
        "min": min(durs),
        "le_5min_pct": round(100.0 * sum(1 for d in durs if d <= 5) / len(durs), 1),
    },
    "top5": [
        {
            "n": t["n"], "dir": t["dir"], "spread_in": round(t["spread_in"], 3),
            "spread_out": round(t["spread_out"], 3), "dur": t["dur_min"],
            "net": round(t["net"], 2),
        }
        for t in tops
    ],
    "long_short": {
        "long_aster": sum(1 for t in res["trades"] if t["dir"] == "long_aster"),
        "short_aster": sum(1 for t in res["trades"] if t["dir"] == "short_aster"),
    },
}
with open(f"{SCRIPTS}/backtest_era_extra.json", "w") as f:
    json.dump(extra, f, ensure_ascii=False, indent=1)
print(json.dumps(extra, ensure_ascii=False, indent=1))
