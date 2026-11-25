#!/usr/bin/env python3
"""Kill switch — report v3 §13.3 / Phase D.

An independent, file-based halt that EVERY process path respects:

  botctl halt --reason "..."    # block new entries immediately
  botctl resume --confirm       # explicit manual resume (never automatic)
  botctl status                 # show the switch + risk dashboard

`halt` semantics per §13.3:
  - new entries are forbidden (runner's pre_trade_check is fail-closed on it);
  - re-entry stops (the runner checks the switch before every open);
  - emergency closes stay ALLOWED (the watcher's exit/leg-health paths do not
    consult the switch — closing a naked position must always be possible);
  - the reason and time are persisted;
  - resume requires an explicit manual action with a confirmation flag.

The file lives under scripts/data/spread-convergence/ (runtime state, git-
ignored via data/).
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

KILL_SWITCH_PATH = SCRIPTS_DIR / "data" / "spread-convergence" / "killswitch.json"
HISTORY_PATH = SCRIPTS_DIR / "data" / "spread-convergence" / "killswitch.history.jsonl"


def _read() -> dict[str, Any] | None:
    """Halt info when the switch is ACTIVE.

    Fail-closed on read errors (report §8 philosophy): a file we cannot read
    or parse is treated as HALTED — we must not trade on an unknown switch
    state. Only the normal "no halt file" case (FileNotFoundError) means
    inactive. Writes are atomic (tmp + replace), so corruption means external
    tampering or disk failure — exactly when entries should stop.
    """
    try:
        data = json.loads(KILL_SWITCH_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception as e:
        # §13.3: fail-closed must be LOUD — an unreadable switch silently
        # blocks entries in every process, and without this alert the operator
        # only finds out from botctl status. Message stays stable for the
        # 5-minute notification dedup (no timestamps inside).
        try:
            from core.notify import send_notification

            send_notification(
                "KILL SWITCH FILE UNREADABLE — fail-closed halt",
                f"{KILL_SWITCH_PATH}: {e}\n"
                "new entries are BLOCKED everywhere; exits still allowed\n"
                "fix the file (botctl status shows the synthetic halt), then "
                "verify with botctl status",
            )
        except Exception:
            pass
        return {
            "halted": True,
            "reason": f"kill switch file unreadable ({e}) — fail-closed",
            "by": "system",
            "since": time.strftime("%Y-%m-%d %H:%M:%S"),
            "ts_ms": int(time.time() * 1000),
            "synthetic": True,
        }
    return data if data.get("halted") else None


def is_halted() -> dict[str, Any] | None:
    """Halt info dict when the switch is ACTIVE, None otherwise."""
    return _read()


def halt(reason: str, *, by: str = "operator") -> dict[str, Any]:
    """Activate the kill switch. Idempotent: keeps the EARLIEST halt.

    Idempotency is decided by file EXISTENCE, not by _read(): a corrupt file
    must be overwritable by a real halt, not silently swallowed by the
    fail-closed synthetic dict.
    """
    if KILL_SWITCH_PATH.exists():
        existing = _read()
        if existing and not existing.get("synthetic"):
            return existing
    info = {
        "halted": True,
        "reason": str(reason)[:300],
        "by": str(by)[:80],
        "since": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ts_ms": int(time.time() * 1000),
    }
    KILL_SWITCH_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = KILL_SWITCH_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    tmp.replace(KILL_SWITCH_PATH)  # atomic replace — readers never see a half file
    _append_history("halt", info)
    try:
        from core.persistence import record_event

        record_event(
            "kill_switch_enabled",
            detail={"reason": info["reason"], "by": info["by"], "since": info["since"]},
        )
    except Exception:
        pass
    return info


def resume(*, by: str = "operator") -> None:
    """Deactivate the switch. The audit trail keeps the halt/resume pair."""
    existing = _read()
    if existing and existing.get("synthetic"):
        existing = None  # nothing real was on disk — no halt pair to archive
    if KILL_SWITCH_PATH.exists():
        KILL_SWITCH_PATH.unlink(missing_ok=True)
    if existing:
        _append_history("resume", {
            "reason": f"resumed by {by}",
            "halted_reason": existing.get("reason", ""),
            "halted_since": existing.get("since", ""),
            "by": str(by)[:80],
            "ts_ms": int(time.time() * 1000),
        })
        try:
            from core.persistence import record_event

            record_event(
                "kill_switch_disabled",
                detail={"halted_reason": existing.get("reason", ""),
                        "halted_since": existing.get("since", ""), "by": str(by)[:80]},
            )
        except Exception:
            pass


def _append_history(event: str, payload: dict[str, Any]) -> None:
    try:
        HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        with HISTORY_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"event": event, **payload}, ensure_ascii=False) + "\n")
    except Exception:
        pass  # audit best-effort; the switch file itself is authoritative
