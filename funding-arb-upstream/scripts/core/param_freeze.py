#!/usr/bin/env python3
"""Parameter freeze (report v3 §14 Phase F / §15.1).

Phase F discipline: before shadow validation / walk-forward / micro-live, the
strategy parameter set is FROZEN — written once into a signed-by-content hash
file, and the shadow runner refuses to trade on any config whose relevant
parameters differ from the frozen set. Parameters may only be changed by
re-freezing (an explicit operator action that invalidates prior shadow
statistics — the freeze file records the previous hash chain).

Frozen scope: spreadConvergence.* (strategy) + riskManagement.* (risk
envelope). Everything else (notification keys, credentials, polling) is
free to change without invalidating the freeze.

Freeze file: scripts/data/spread-convergence/param_freeze.json (git-ignored
runtime state, same directory as the ledgers).
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

FREEZE_PATH = SCRIPTS_DIR / "data" / "spread-convergence" / "param_freeze.json"

#: config sections whose parameters are frozen
FROZEN_SECTIONS = ("spreadConvergence", "riskManagement")


def _config_digest(cfg: dict[str, Any]) -> str:
    """sha256 over the canonical JSON of the frozen sections."""
    payload = {k: cfg.get(k) for k in FROZEN_SECTIONS if k in cfg}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def freeze_params(cfg: dict[str, Any], *, by: str = "operator",
                  path: Path | None = None) -> dict[str, Any]:
    """Write the freeze file. Keeps a `previous_hash` chain for the audit."""
    target = path or FREEZE_PATH
    existing = read_freeze(path)
    info = {
        "frozen_at": datetime.now(timezone.utc).isoformat(),
        "by": str(by)[:80],
        "hash": _config_digest(cfg),
        "params": {k: cfg.get(k) for k in FROZEN_SECTIONS if k in cfg},
        "previous_hash": (existing or {}).get("hash", ""),
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(target)
    return info


def read_freeze(path: Path | None = None) -> dict[str, Any] | None:
    """The freeze file content, or None when nothing was frozen yet."""
    try:
        return json.loads((path or FREEZE_PATH).read_text(encoding="utf-8"))
    except Exception:
        return None


def check_frozen(cfg: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Verdict against the freeze file.

    {"frozen": bool, "match": bool, "reason": str, "freeze": info|None}
    """
    info = read_freeze(path)
    if not info:
        return {"frozen": False, "match": False,
                "reason": "no freeze file — run `botctl freeze-params` first",
                "freeze": None}
    current = _config_digest(cfg)
    match = current == info.get("hash")
    reason = "" if match else (
        "config parameters differ from the frozen set — re-freeze explicitly "
        "(`botctl freeze-params`), which invalidates prior shadow statistics"
    )
    return {"frozen": True, "match": match, "reason": reason, "freeze": info}
