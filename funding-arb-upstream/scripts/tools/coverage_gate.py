#!/usr/bin/env python3
"""Coverage gate — locks in the per-module floors for the ACTIVE bot path.

Run in CI / before release:
  python3 scripts/tools/coverage_gate.py

Fails (exit 1) when a tracked module drops below its floor or the TOTAL
drops below the global floor. Floors are the measured values at lock time
(see worklog Task 20); raise them, never lower them. Modules NOT in the
floors table (venues/, scan CLIs, tools) are intentionally untracked —
they are either thin API wrappers verified against live venues or one-off
operator utilities.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent

# module (relative to scripts/) → minimum covered percent
FLOORS: dict[str, float] = {
    "execution/spread_watcher.py": 99.0,
    "execution/run_spread_convergence.py": 99.0,
    "execution/pure_futures_watcher.py": 98.5,
    "market/ws_books.py": 99.0,
    "execution/intent_journal.py": 88.4,
    "execution/reconcile.py": 87.5,
    "execution/spread_convergence_executor.py": 83.5,
    "execution/pure_futures_executor.py": 76.3,
    "core/strategy_lock.py": 75.0,
    "core/strategy_config.py": 75.0,
    "execution/run_pure_futures_spread.py": 75.0,
}
TOTAL_FLOOR = 65.0


def main() -> int:
    cov_json = SCRIPTS / "coverage.json"
    rc = subprocess.run(
        [
            sys.executable, "-m", "pytest", "tests/", "-q",
            "--cov=execution", "--cov=core", "--cov=market",
            "--cov=venues", "--cov=accounting", "--cov=deploy",
            f"--cov-report=json:{cov_json}",
        ],
        cwd=SCRIPTS,
    ).returncode
    if rc != 0:
        print("coverage gate: TESTS FAILED — fix before anything else", file=sys.stderr)
        return 1
    data = json.loads(cov_json.read_text(encoding="utf-8"))
    files = data.get("files") or {}
    bad: list[str] = []
    for rel, floor in FLOORS.items():
        pct = float(files.get(rel, {}).get("summary", {}).get("percent_covered", 0.0))
        mark = "OK " if pct >= floor else "LOW"
        print(f"{mark} {rel}: {pct:.1f}% (floor {floor:g})")
        if pct < floor:
            bad.append(rel)
    total = float(data.get("totals", {}).get("percent_covered", 0.0))
    print(f"{'OK ' if total >= TOTAL_FLOOR else 'LOW'} TOTAL: {total:.1f}% "
          f"(floor {TOTAL_FLOOR:g})")
    if total < TOTAL_FLOOR:
        bad.append("TOTAL")
    if bad:
        print(f"coverage gate: FAILED — below floor: {', '.join(bad)}", file=sys.stderr)
        return 1
    print("coverage gate: PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
