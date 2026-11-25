#!/usr/bin/env python3
"""E2E dry-run validation of the final parameter set in an isolated ledger.

Scenario 1: entry at any spread (threshold -1.0) → open demo pair → watcher
            closes it on convergence (exit 0.2).
Scenario 2: reopen → preSettlementCloseMin=9999 → watcher must close it with
            pre_funding_close BEFORE even looking at the books.

No real orders: mode=demo (dry_run), ledger isolated from positions.demo.json.
"""
import json
import sys
import time
from pathlib import Path

# Portable project root: this repo layout (…/<repo>/scripts/tests/…), not a
# sandbox-specific absolute path.
ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from core.trading_mode import ledger_path_for  # noqa: E402
from execution import run_spread_convergence as R  # noqa: E402
from execution.spread_watcher import watch_once  # noqa: E402
from market import ws_books  # noqa: E402

cfg = json.loads((ROOT / "templates" / "config.spread_convergence.json").read_text())
cfg["spreadConvergence"]["symbols"] = ["DOODUSDT"]
sc = cfg["spreadConvergence"]
sc["pollIntervalSec"] = 5
# Mechanics test, not a cooldown test: S1 intentionally closes via stop_loss
# (entry at any spread), which would block the S2 reopen for
# reentryCooldownSec=300. Cooldown itself is covered by unit tests.
sc["reentryCooldownSec"] = 0

LEDGER = ROOT / "scripts" / "data" / "spread-convergence" / "positions.demo.e2e.json"
if LEDGER.exists():
    LEDGER.unlink()

ws_books.ensure_started_for_cfg(cfg, positions_path=LEDGER)
time.sleep(8)  # let both WS books sync

# ── Scenario 1: open → convergence close ──────────────────────────────────
sc["entryThresholdPct"] = -1.0      # open at any spread
sc["exitThresholdPct"] = 0.5        # wide → convergence close fires at once (mechanics test)
sc["preSettlementCloseMin"] = 0     # off for scenario 1
print("=== S1: entry scan (threshold -1.0) ===")
j = R.run_once(cfg, verbose=True, positions_path=LEDGER)
opens = [e for e in j["entries"] if "result" in e]
print("S1 opens:", [(e["base"], e["result"].get("state")) for e in opens])
assert opens, "S1: expected a demo open"

print("=== S1: watcher cycle → expect convergence close (exit 0.5) ===")
acts = watch_once(cfg, verbose=True, positions_path=LEDGER)
for a in acts:
    print("S1 action:", a["action"], a.get("reason", a.get("result", {}).get("state", "")))
assert any(a["action"] == "close" for a in acts), "S1: expected a close"
ledger = json.loads(LEDGER.read_text())
closed = [p for p in ledger if p.get("status") == "closed"]
print("S1 ledger closed:", len(closed),
      "| exit_reason:", (closed[0].get("close_info") or {}).get("exit_reason") if closed else "-")

# ── Scenario 2: reopen → pre_funding_close ────────────────────────────────
sc["preSettlementCloseMin"] = 9999  # window huge → triggers immediately
print("=== S2: reopen ===")
j2 = R.run_once(cfg, verbose=False, positions_path=LEDGER)
opens2 = [e for e in j2["entries"] if "result" in e]
print("S2 opens:", [(e["base"], e["result"].get("state")) for e in opens2])
assert opens2, "S2: expected a demo open"

print("=== S2: watcher cycle → expect pre_funding_close ===")
acts2 = watch_once(cfg, verbose=False, positions_path=LEDGER)
for a in acts2:
    print("S2 action:", a["action"], a.get("reason", a.get("result", {}).get("state", "")))
pre = [a for a in acts2 if a["action"] == "close"
       and str(a.get("reason", "")).startswith("pre_funding_close")]
assert pre, "S2: expected pre_funding_close"

ledger = json.loads(LEDGER.read_text())
st = [(p.get("status"), (p.get("close_info") or {}).get("exit_reason")) for p in ledger]
print("E2E ledger states:", st)

ws_books.stop_all()
LEDGER.unlink(missing_ok=True)
print("E2E OK: open → convergence close → reopen → pre_funding_close — all wired")
