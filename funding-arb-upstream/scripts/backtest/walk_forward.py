#!/usr/bin/env python3
"""Walk-forward / out-of-sample validation (report v3 §15.1, Phase F).

Backtest results on ONE window are not evidence (§15.1: parameter choice after
viewing the data gives optimistic results). This harness splits the collected
snapshot timeline into train / validation / out-of-sample slices, searches the
parameter grid ON TRAIN ONLY, sanity-checks the winner on validation, and
reports the frozen winner's statistics on out-of-sample data it never saw.

Splits are time-based (60/20/20 by default). The grid is deliberately small —
a 3×3×3 grid on the three strategy-driving parameters (min_spread, exit_edge,
max_holding_hours) is enough to expose overfitting (train-best vs OOS decay)
without inviting a thousand-cells data dredge.

Usage:
  python3 scripts/backtest/walk_forward.py --jsonl-file data/spreads.jsonl
  python3 scripts/backtest/walk_forward.py --jsonl-file ... \
      --grid-min-spread 0.04,0.06,0.08 --grid-exit-edge 0.01,0.02 \
      --grid-max-hold 24,72,240 --json

Input format: the same JSONL funding snapshots as backtest_pure_futures_spread
(collected by scan_pure_futures_spreads --watch or fetched via --history).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backtest.backtest_pure_futures_spread import (  # noqa: E402
    load_snapshots,
    run_backtest,
)

#: minimum trades a train slice must produce for a grid point to be eligible
MIN_TRAIN_TRADES = 5


def _slice_by_time(
    snapshots: list[dict[str, Any]], start_frac: float, end_frac: float
) -> list[dict[str, Any]]:
    """Time-ordered slice of the snapshot timeline by fraction bounds."""
    rows = sorted(snapshots, key=lambda s: _ts_of(s))
    n = len(rows)
    return rows[int(start_frac * n):int(end_frac * n)]


def _ts_of(s: dict[str, Any]) -> float:
    for key in ("ts", "timestamp", "ts_ms"):
        if key in s:
            try:
                return float(s[key])
            except Exception:
                continue
    return 0.0


def _grid(raw: str, cast) -> list[Any]:
    return [cast(x.strip()) for x in raw.split(",") if x.strip()]


def walk_forward(
    snapshots: list[dict[str, Any]],
    *,
    grid_min_spread: list[float],
    grid_exit_edge: list[float],
    grid_max_hold: list[float],
    train_frac: float = 0.6,
    val_frac: float = 0.2,
    trade_usd: float = 5000.0,
    capital: float = 100000.0,
    allow_mismatch: bool = False,
    verbose: bool = False,
) -> dict[str, Any]:
    """Train → validate → out-of-sample. Returns the full audit dict."""
    if len(snapshots) < 20:
        raise SystemExit(
            f"too few snapshots ({len(snapshots)}) for a meaningful split — "
            "collect more history first (walk-forward needs weeks, not hours)"
        )
    train = _slice_by_time(snapshots, 0.0, train_frac)
    val = _slice_by_time(snapshots, train_frac, train_frac + val_frac)
    oos = _slice_by_time(snapshots, train_frac + val_frac, 1.0)

    # ── train: grid search ────────────────────────────────────────────────
    scored = []
    for ms in grid_min_spread:
        for ee in grid_exit_edge:
            for mh in grid_max_hold:
                res = run_backtest(
                    train, initial_capital=capital, trade_usd=trade_usd,
                    min_spread_pct=ms, exit_edge_pct=ee, max_holding_hours=mh,
                    allow_mismatch=allow_mismatch,
                )
                if res.trade_count < MIN_TRAIN_TRADES:
                    continue
                scored.append({
                    "min_spread_pct": ms, "exit_edge_pct": ee,
                    "max_holding_hours": mh,
                    "sharpe": res.sharpe_ratio,
                    "return_pct": res.total_return_pct,
                    "trades": res.trade_count,
                    "win_rate_pct": res.win_rate_pct,
                    "max_dd_pct": res.max_drawdown_pct,
                })
                if verbose:
                    print(f"  train ms={ms} ee={ee} mh={mh}: sharpe={res.sharpe_ratio:.2f} "
                          f"ret={res.total_return_pct:.2f}% trades={res.trade_count}")
    if not scored:
        raise SystemExit(
            "no grid point produced enough trades on the train slice — widen "
            "the grid or collect a longer train window"
        )
    best = max(scored, key=lambda s: (s["sharpe"], s["return_pct"]))

    # ── validate: does the train winner hold on unseen validation data? ───
    val_res = run_backtest(
        val, initial_capital=capital, trade_usd=trade_usd,
        min_spread_pct=best["min_spread_pct"], exit_edge_pct=best["exit_edge_pct"],
        max_holding_hours=best["max_holding_hours"], allow_mismatch=allow_mismatch,
    )

    # ── out-of-sample: the number that matters ────────────────────────────
    oos_res = run_backtest(
        oos, initial_capital=capital, trade_usd=trade_usd,
        min_spread_pct=best["min_spread_pct"], exit_edge_pct=best["exit_edge_pct"],
        max_holding_hours=best["max_holding_hours"], allow_mismatch=allow_mismatch,
    )

    decay = None
    if best["sharpe"] != 0:
        decay = round((best["sharpe"] - oos_res.sharpe_ratio) / abs(best["sharpe"]), 4)
    return {
        "splits": {"train": len(train), "validation": len(val), "oos": len(oos)},
        "grid_size": len(grid_min_spread) * len(grid_exit_edge) * len(grid_max_hold),
        "eligible_grid_points": len(scored),
        "best_params": best,
        "validation": {
            "sharpe": val_res.sharpe_ratio, "return_pct": val_res.total_return_pct,
            "trades": val_res.trade_count, "win_rate_pct": val_res.win_rate_pct,
        },
        "out_of_sample": {
            "sharpe": oos_res.sharpe_ratio, "return_pct": oos_res.total_return_pct,
            "trades": oos_res.trade_count, "win_rate_pct": oos_res.win_rate_pct,
            "max_dd_pct": oos_res.max_drawdown_pct,
        },
        "sharpe_decay_train_to_oos": decay,
        "verdict": _verdict(best, oos_res, decay),
    }


def _verdict(best: dict[str, Any], oos: Any, decay: float | None) -> str:
    if oos.trade_count < MIN_TRAIN_TRADES:
        return "INCONCLUSIVE: too few OOS trades — collect more history"
    if decay is None:
        return "INCONCLUSIVE: zero train sharpe"
    if oos.sharpe_ratio > 0 and decay <= 0.5:
        return ("PASS: positive out-of-sample sharpe with ≤50% decay from "
                "train — parameters generalize; freeze them and start shadow")
    if oos.sharpe_ratio > 0:
        return "WEAK: positive OOS sharpe but heavy decay — suspect overfitting; extend shadow"
    return "FAIL: negative out-of-sample sharpe — train-window parameters do NOT generalize"


def main() -> int:
    ap = argparse.ArgumentParser(description="Walk-forward / OOS validation harness")
    ap.add_argument("--jsonl-file", required=True, help="collected snapshots JSONL")
    ap.add_argument("--grid-min-spread", default="0.04,0.06,0.08")
    ap.add_argument("--grid-exit-edge", default="0.01,0.02,0.03")
    ap.add_argument("--grid-max-hold", default="24,72,240")
    ap.add_argument("--train-frac", type=float, default=0.6)
    ap.add_argument("--val-frac", type=float, default=0.2)
    ap.add_argument("--capital", type=float, default=100000.0)
    ap.add_argument("--trade-usd", type=float, default=5000.0)
    ap.add_argument("--allow-mismatch", action="store_true")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    snapshots = load_snapshots(Path(args.jsonl_file))
    result = walk_forward(
        snapshots,
        grid_min_spread=_grid(args.grid_min_spread, float),
        grid_exit_edge=_grid(args.grid_exit_edge, float),
        grid_max_hold=_grid(args.grid_max_hold, float),
        train_frac=args.train_frac, val_frac=args.val_frac,
        trade_usd=args.trade_usd, capital=args.capital,
        allow_mismatch=args.allow_mismatch, verbose=args.verbose,
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return 0
    print("═══ walk-forward validation ═══")
    print(f"splits: train={result['splits']['train']} "
          f"validation={result['splits']['validation']} "
          f"oos={result['splits']['oos']} snapshots "
          f"(grid {result['eligible_grid_points']}/{result['grid_size']} eligible)")
    bp = result["best_params"]
    print(f"best (train): min_spread={bp['min_spread_pct']} "
          f"exit_edge={bp['exit_edge_pct']} max_hold={bp['max_holding_hours']}h "
          f"sharpe={bp['sharpe']:.2f} trades={bp['trades']}")
    v, o = result["validation"], result["out_of_sample"]
    print(f"validation: sharpe={v['sharpe']:.2f} ret={v['return_pct']:.2f}% "
          f"trades={v['trades']}")
    print(f"OUT-OF-SAMPLE: sharpe={o['sharpe']:.2f} ret={o['return_pct']:.2f}% "
          f"trades={o['trades']} win={o['win_rate_pct']:.1f}% "
          f"maxDD={o['max_dd_pct']:.2f}%")
    d = result["sharpe_decay_train_to_oos"]
    print(f"sharpe decay train→oos: {d if d is None else f'{d:.1%}'}")
    print(f"verdict: {result['verdict']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
