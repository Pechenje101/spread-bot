#!/usr/bin/env python3
"""Shadow report (report v3 §14 Phase F): virtual decisions vs actual market
movement.

Reads the shadow ledger (positions.shadow.json, written by shadow_runner) and
answers the only question that matters before micro-live:

  - did the ENTRY decision make sense? (per-entry MFE/MAE of the spread from
    the stamped book marks — best/worst the spread went after entry)
  - did the EXIT decisions make sense? (paper capture vs entry threshold;
    win rate; expectancy in USD; exit-reason mix)
  - what would real money have done? (net paper PnL after roundtrip fees)

Usage:
  python3 scripts/cli/shadow_report.py --config templates/config.spread_convergence.json
  python3 scripts/cli/shadow_report.py --config ... --last 20
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from execution.shadow_runner import SHADOW_LEDGER, _load_shadow  # noqa: E402


def _spread_of(mark: dict[str, Any]) -> float | None:
    lp, sp = float(mark.get("long_price") or 0), float(mark.get("short_price") or 0)
    if lp <= 0:
        return None
    return (sp - lp) / lp * 100.0


def _movement(pos: dict[str, Any]) -> dict[str, Any]:
    """MFE/MAE of the spread after entry, from the stamped book marks.

    MFE (max favorable excursion) = largest drop of the spread below entry
    (a converging move is GOOD for a short-the-spread position);
    MAE (max adverse excursion) = largest divergence above entry.
    """
    entry = float(pos.get("entry_spread_pct", 0.0) or 0.0)
    spreads = [s for s in (_spread_of(m) for m in pos.get("marks", [])) if s is not None]
    if not spreads:
        return {"marks": 0, "mfe_bps": None, "mae_bps": None}
    min_after = min(spreads[1:]) if len(spreads) > 1 else spreads[0]
    max_after = max(spreads[1:]) if len(spreads) > 1 else spreads[0]
    return {
        "marks": len(spreads),
        "mfe_bps": round(max(0.0, entry - min_after) * 100.0, 1),
        "mae_bps": round(max(0.0, max_after - entry) * 100.0, 1),
    }


def build_report(rows: list[dict[str, Any]], *, last: int | None = None) -> dict[str, Any]:
    open_rows = [p for p in rows if p.get("status") == "open"]
    closed = [p for p in rows if p.get("status") == "closed"]
    if last:
        closed = closed[-int(last):]
    pnls = [float((p.get("close_info") or {}).get("net_pnl_usd") or 0.0) for p in closed]
    wins = [x for x in pnls if x > 0]
    reasons: dict[str, int] = {}
    for p in closed:
        r = str((p.get("close_info") or {}).get("exit_reason", "?"))
        reasons[r] = reasons.get(r, 0) + 1
    moves = [_movement(p) for p in closed]
    mfes = [m["mfe_bps"] for m in moves if m["mfe_bps"] is not None]
    maes = [m["mae_bps"] for m in moves if m["mae_bps"] is not None]
    return {
        "entries_total": len(rows),
        "open": len(open_rows),
        "closed": len(closed),
        "win_rate": round(len(wins) / len(pnls), 4) if pnls else None,
        "net_pnl_usd": round(sum(pnls), 4) if pnls else None,
        "avg_net_pnl_usd": round(sum(pnls) / len(pnls), 4) if pnls else None,
        "best_pnl_usd": round(max(pnls), 4) if pnls else None,
        "worst_pnl_usd": round(min(pnls), 4) if pnls else None,
        "exit_reasons": reasons,
        "median_mfe_bps": round(sorted(mfes)[len(mfes) // 2], 1) if mfes else None,
        "median_mae_bps": round(sorted(maes)[len(maes) // 2], 1) if maes else None,
        "max_mae_bps": round(max(maes), 1) if maes else None,
        "open_positions": [
            {"base": p.get("base"), "entry_spread_pct": p.get("entry_spread_pct"),
             "hours_open": round(
                 (time.time() * 1000 - int(p.get("opened_at", 0))) / 3_600_000.0, 1)}
            for p in open_rows
        ],
    }


def print_report(rep: dict[str, Any]) -> None:
    print("═══ shadow report (virtual decisions vs market movement) ═══")
    print(f"entries: {rep['entries_total']} (open {rep['open']}, closed {rep['closed']})")
    if rep["closed"]:
        print(f"win rate: {rep['win_rate']:.1%}   net paper PnL: {rep['net_pnl_usd']:+.2f} USD "
              f"(avg {rep['avg_net_pnl_usd']:+.2f}, best {rep['best_pnl_usd']:+.2f}, "
              f"worst {rep['worst_pnl_usd']:+.2f})")
        print(f"exit reasons: {rep['exit_reasons']}")
    if rep["median_mfe_bps"] is not None:
        print(f"spread movement after entry: median MFE {rep['median_mfe_bps']} bps "
              f"(converged in our favor), median MAE {rep['median_mae_bps']} bps, "
              f"max MAE {rep['max_mae_bps']} bps")
    verdict = _verdict(rep)
    print(f"verdict: {verdict}")


def _verdict(rep: dict[str, Any]) -> str:
    if rep["closed"] < 10:
        return (f"INCONCLUSIVE: {rep['closed']} closed shadow pairs — let the "
                "shadow run collect at least 10 closures (days, not hours)")
    if (rep["win_rate"] or 0) >= 0.5 and (rep["net_pnl_usd"] or 0) > 0:
        return ("PASS: shadow stats positive with ≥50% win rate — candidate "
                "for micro-live gates (`botctl micro-live-gates`)")
    if (rep["net_pnl_usd"] or 0) > 0:
        return "WEAK: net positive but win rate below 50% — review exit thresholds before micro-live"
    return "FAIL: shadow period net negative — do NOT go micro-live on this parameter set"


def main() -> int:
    ap = argparse.ArgumentParser(description="Shadow period evaluation report")
    ap.add_argument("--config", default=None, help="unused (kept for CLI symmetry)")
    ap.add_argument("--ledger", default=None, help="shadow ledger path override")
    ap.add_argument("--last", type=int, default=None, help="only last N closed pairs")
    args = ap.parse_args()

    ledger = Path(args.ledger) if args.ledger else SHADOW_LEDGER
    rows = _load_shadow(ledger)
    if not rows:
        print(f"shadow ledger is empty ({ledger.name}) — run shadow_runner first")
        return 0
    print_report(build_report(rows, last=args.last))
    return 0


if __name__ == "__main__":
    sys.exit(main())
