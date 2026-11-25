#!/usr/bin/env python3
"""Inter-process execution lock for the strategy lifecycle (review P1.2).

The JSON ledgers already use write locks, but the whole lifecycle

    read state -> decide -> claim -> send order -> verify -> write ledger

must be serialized per symbol across processes (runner vs spread_watcher vs
manual CLI), otherwise two processes can open the same coin, close one
position in parallel, or re-hedge over a manual close.

Implementation: OS-level advisory locks (flock) on lock files under
data/locks/. Properties that matter for crash safety:

  * a lock is held by an open file descriptor — the OS releases it
    automatically when the process dies (no stale locks, no TTL/heartbeat
    bookkeeping to get wrong);
  * acquisition is exclusive within one host (runner + watcher + CLI);
  * for multi-host deployments use PostgreSQL advisory locks / Redis leases
    instead (see review P1.2) — this module deliberately covers the
    single-host case and fails loudly if asked to do more.

Usage:
    with execution_lock("WLD", mode="real"):
        ... read ledger, decide, send orders, verify, write ledger ...

Non-blocking by design: if the lock is busy the caller ABORTS the action
(fail-safe — never queue a second order behind an unknown first one).
"""

from __future__ import annotations

import fcntl
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
LOCK_DIR = SCRIPTS_DIR / "data" / "locks"


class LockBusy(RuntimeError):
    """Another process holds the lifecycle lock for this key."""


def _lock_path(mode: str, key: str) -> Path:
    safe_key = "".join(c if c.isalnum() else "-" for c in key.upper())[:64]
    return LOCK_DIR / f"spread-{mode}-{safe_key}.lock"


@contextmanager
def execution_lock(
    key: str,
    *,
    mode: str = "real",
    timeout: float = 5.0,
    poll: float = 0.05,
) -> Iterator[int]:
    """Hold the per-key execution lifecycle lock (blocking up to timeout).

    Raises LockBusy when the key is still locked after the timeout — callers
    must treat that as "another process is executing this symbol right now"
    and abort the action. fd number is yielded for diagnostics.
    """
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    path = _lock_path(mode, key)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    deadline = time.monotonic() + max(0.0, timeout)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LockBusy(
                        f"execution lock busy: {path.name} (another process is "
                        "executing this symbol — action aborted)"
                    ) from None
                time.sleep(poll)
        try:
            os.write(fd, f"{os.getpid()} {int(time.time())}\n".encode())
        except OSError:
            pass  # diagnostics only
        yield fd
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def probe_lock(key: str, *, mode: str = "real") -> bool:
    """True when the lock is FREE right now (diagnostics, never blocks)."""
    path = _lock_path(mode, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


if __name__ == "__main__":
    # manual sanity check: python3 scripts/core/strategy_lock.py
    with execution_lock("SELFTEST", timeout=1.0):
        print("held:", probe_lock("SELFTEST") is False)
    print("released:", probe_lock("SELFTEST") is True)
    try:
        with execution_lock("SELFTEST", timeout=0.1):
            with execution_lock("SELFTEST", timeout=0.1):
                print("ERROR: nested acquire should have failed")
    except LockBusy as e:
        print("busy ok:", e)
    if sys.platform != "win32":
        pass
