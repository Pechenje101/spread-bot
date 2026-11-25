#!/usr/bin/env python3
"""Deployment healthcheck (report v3 §13 operational items, Phase C tail).

A lightweight offline probe for cron / systemd timer / monitoring. It never
touches the venues (network-free) and answers one question: does the bot's
STATE look healthy right now?

Checks:
  1. runner journal freshness   — last cycle in journal.jsonl is not stale
                                  (threshold: max(interval × 3, 90s))
  2. kill switch                — visible (ACTIVE halts are reported, not a
                                  failure — a deliberate halt is operational)
  3. ledger unresolved states   — naked / skewed / legs_unverified / close_unverified
                                  count == 0 (any of these is a failure)
  4. pending + adverse intents  — pending == 0 (a stuck submission) and
                                  adverse recovery outcomes == 0 (operator
                                  must clear them)
  5. SQLite mirror reachable    — state.db opens and has the schema

Exit code: 0 = healthy, 1 = UNHEALTHY (any failed check), 2 = degraded
(checks failed to RUN — e.g. unreadable files; treat as failure in monitoring).

Usage:
  python3 scripts/deploy/healthcheck.py [--config ...] [--json]
  systemd timer / cron example in deploy/README.md
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts"
if not SCRIPTS_DIR.exists():
    SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

DATA_DIR = SCRIPTS_DIR / "data" / "spread-convergence"


def _mode_ledger(cfg: dict[str, Any]) -> tuple[str, Path]:
    from core.trading_mode import ledger_path_for, resolve_mode

    try:
        mode = str(resolve_mode(cfg).get("mode", "demo"))
    except Exception:
        mode = "demo"
    return mode, ledger_path_for(mode)


def run_checks(
    *,
    cfg: dict[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """All checks; every result is {ok, detail}. Network-free."""
    now = now if now is not None else time.time()
    cfg = cfg or {}
    results: dict[str, dict[str, Any]] = {}

    # 1) runner journal freshness
    sc = cfg.get("spreadConvergence") or {}
    interval = float(sc.get("pollIntervalSec", 10) or 10)
    max_age = max(interval * 3.0, 90.0)
    try:
        journal = DATA_DIR / "journal.jsonl"
        last_ts = ""
        if journal.exists():
            with journal.open("r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        try:
                            last_ts = json.loads(line).get("ts", "") or last_ts
                        except Exception:
                            continue
        if not last_ts:
            results["journal_fresh"] = {
                "ok": False,
                "detail": "journal.jsonl missing or empty — runner never ran",
            }
        else:
            from datetime import datetime, timedelta, timezone

            # the runner stamps journal lines in its fixed display timezone
            # (UTC+8, run_spread_convergence.TZ) WITHOUT an offset suffix —
            # parse as local-naive would skew the age by the zone difference
            ts_aware = datetime.fromisoformat(last_ts).replace(
                tzinfo=timezone(timedelta(hours=8))
            )
            age = now - ts_aware.timestamp()
            results["journal_fresh"] = {
                "ok": 0 <= age <= max_age,
                "detail": f"last cycle {age:.0f}s ago (limit {max_age:.0f}s)",
            }
    except Exception as e:
        results["journal_fresh"] = {"ok": None, "detail": f"unreadable: {e}"}

    # 2) kill switch (ACTIVE is visible, not a failure — deliberate halt)
    try:
        from core.kill_switch import is_halted

        halt = is_halted()
        results["kill_switch"] = {
            "ok": True,
            "detail": (
                f"ACTIVE: {halt.get('reason', '')[:80]} since {halt.get('since')}"
                if halt else "inactive"
            ),
        }
    except Exception as e:
        results["kill_switch"] = {"ok": None, "detail": f"unreadable: {e}"}

    # 3) ledger unresolved states
    try:
        from execution.pure_futures_executor import load_pure_futures_positions

        _mode, ledger_path = _mode_ledger(cfg)
        positions = load_pure_futures_positions(ledger_path)
        bad_states = {"naked", "skewed", "legs_unverified", "close_unverified"}
        unresolved = [
            f"{p.get('id')}:{p.get('state')}" for p in positions
            if p.get("status") == "open" and str(p.get("state", "hedged")) in bad_states
        ]
        results["ledger_unresolved"] = {
            "ok": not unresolved,
            "detail": (
                "clean (" + str(len(positions)) + " rows)"
                if not unresolved else "; ".join(unresolved[:5])
            ),
        }
    except FileNotFoundError:
        results["ledger_unresolved"] = {"ok": True, "detail": "ledger empty"}
    except Exception as e:
        results["ledger_unresolved"] = {"ok": None, "detail": f"unreadable: {e}"}

    # 4) pending + adverse intents
    try:
        from execution.intent_journal import adverse_intents, pending_intents

        _mode, _ledger = _mode_ledger(cfg)
        mode = _mode
        pending = pending_intents(mode=mode)
        adverse = adverse_intents(mode=mode)
        results["intents"] = {
            "ok": not pending and not adverse,
            "detail": (
                f"pending={len(pending)} adverse={len(adverse)}"
                + (f" [{'; '.join(str(a.get('intent_id')) for a in adverse[:3])}]"
                   if adverse else "")
            ),
        }
    except Exception as e:
        results["intents"] = {"ok": None, "detail": f"unreadable: {e}"}

    # 5) SQLite mirror reachable
    try:
        import sqlite3

        db = DATA_DIR / "state.db"
        if not db.exists():
            results["sqlite_mirror"] = {"ok": True, "detail": "no mirror yet (fresh install)"}
        else:
            with sqlite3.connect(str(db), timeout=3.0) as conn:
                conn.execute("SELECT 1 FROM events LIMIT 1").fetchall()
            results["sqlite_mirror"] = {"ok": True, "detail": "reachable"}
    except Exception as e:
        results["sqlite_mirror"] = {"ok": None, "detail": f"unreachable: {e}"}

    checks = [r["ok"] for r in results.values()]
    if any(ok is False for ok in checks):
        verdict = "UNHEALTHY"
    elif any(ok is None for ok in checks):
        verdict = "DEGRADED"
    else:
        verdict = "HEALTHY"
    return {"verdict": verdict, "ts": time.strftime("%Y-%m-%d %H:%M:%S"), "checks": results}


def main() -> int:
    ap = argparse.ArgumentParser(description="Offline deployment healthcheck (no venue calls)")
    ap.add_argument("--config", default=None, help="config JSON path (mode/interval)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--no-notify", action="store_true",
                    help="do not push a notification on UNHEALTHY (§13.3)")
    args = ap.parse_args()

    cfg: dict[str, Any] = {}
    if args.config:
        try:
            cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        except Exception as e:
            print(f"config unreadable ({e}) — running with defaults", file=sys.stderr)

    report = run_checks(cfg=cfg)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        print(f"═══ healthcheck: {report['verdict']} ({report['ts']}) ═══")
        for name, r in report["checks"].items():
            mark = {True: "✓", False: "✗", None: "?"}.get(r["ok"], "?")
            print(f"  [{mark}] {name}: {r['detail']}")

    # §13.3: the timer runs this probe every 2 minutes — an UNHEALTHY verdict
    # must reach the operator, not just the exit code of a cron nobody watches.
    # The message lists only the FAILING CHECK NAMES (stable across runs), so
    # the 5-minute notification dedup absorbs consecutive probe repeats.
    if report["verdict"] == "UNHEALTHY" and not args.no_notify:
        try:
            from core.notify import send_notification

            failed = [n for n, r in report["checks"].items() if r["ok"] is False]
            send_notification(
                "Bot healthcheck UNHEALTHY",
                f"failed checks: {', '.join(failed) or '?'}\n"
                "details: python3 scripts/deploy/healthcheck.py  |  "
                "botctl status --deep",
                cfg,
            )
        except Exception as e:
            print(f"(healthcheck notification failed: {e})", file=sys.stderr)
    return {"HEALTHY": 0, "DEGRADED": 2, "UNHEALTHY": 1}[report["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
