#!/usr/bin/env python3
"""Source-of-truth reconciliation of open REAL positions (review P1.7).

The watcher reacts to market signals; this pass reacts to REALITY. For every
open real position it re-reads both venues' position APIs and classifies:

    hedged    — both legs present within tolerance → refresh lastReconciledAt
    skewed    — both legs present but sizes diverge → ledger update + alert
    naked     — one leg flat, the other open → ledger update + P0 alert
    flat      — both venues flat → SELF-HEAL the ledger (manual close, ADL,
                liquidation or a previous partial close happened outside the
                bot's knowledge)
    unverified— a positions API is down → legs_unverified + alert (the state
                is UNKNOWN, never silently treated as flat)

It runs at startup of the runner/watcher and periodically, even when no
market-data signal exists. It NEVER opens/closes anything on its own except
the safe ledger self-heal when both venues verifiably show nothing.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.notify import send_notification  # noqa: E402
from core.strategy_lock import LockBusy, execution_lock  # noqa: E402
from core.trading_mode import MODE_REAL, position_mode  # noqa: E402
from execution.spread_convergence_executor import (  # noqa: E402
    POSITIONS_PATH,
    _leg_qty_match,
    _update_position,
    _venue,
    _verify_leg_qty,
)
from execution.pure_futures_executor import load_pure_futures_positions  # noqa: E402
from venues import get_venue  # noqa: E402


def normalize_symbols(value: object) -> list[str]:
    """Config symbol field → clean list of uppercased symbols.

    A single-symbol string ("ERAUSDT" or symbols: "ERAUSDT") must NOT be
    iterated per character (review report §6.4) — normalize once, use
    everywhere: lists, single strings, None and junk all degrade safely.
    """
    if isinstance(value, str):
        return [value.strip().upper()] if value.strip() else []
    if isinstance(value, (list, tuple, set, frozenset)):
        out: list[str] = []
        for x in value:
            s = str(x).strip().upper()
            if s:
                out.append(s)
        return out
    return []


def reconcile_real_positions(
    config: dict[str, Any] | None,
    positions_path: Path = POSITIONS_PATH,
    *,
    quote: str = "USDT",
    verbose: bool = False,
) -> list[dict[str, Any]]:
    """One reconciliation pass over all open REAL spread positions.

    Returns a list of per-position findings. Demo positions are skipped:
    their truth is the virtual ledger, not an exchange.
    """
    cfg = config or {}
    sc_cfg = cfg.get("spreadConvergence") or {}
    qty_tolerance_pct = float(sc_cfg.get("qtyTolerancePct", 0.1) or 0.1)
    positions = load_pure_futures_positions(positions_path)
    findings: list[dict[str, Any]] = []

    venue_cache: dict[str, Any] = {}

    def _venue_for(vid: str) -> Any:
        if vid not in venue_cache:
            try:
                venue_cache[vid] = _venue(vid, None)
            except Exception:
                venue_cache[vid] = None
        return venue_cache[vid]

    from core.persistence import record_event

    for pos in positions:
        if pos.get("status") != "open":
            continue
        if position_mode(pos) != MODE_REAL:
            continue
        pid = str(pos.get("id", ""))
        base = str(pos.get("base", ""))
        long_id = str(pos.get("long_venue", ""))
        short_id = str(pos.get("short_venue", ""))
        finding: dict[str, Any] = {
            "position_id": pid,
            "base": base,
            "long_venue": long_id,
            "short_venue": short_id,
        }
        record_event("reconciliation_started", position_id=pid, base=base,
                     detail={"long_venue": long_id, "short_venue": short_id})
        lv = _venue_for(long_id)
        sv = _venue_for(short_id)
        # Reconciliation updates the SAME ledger the order lifecycle writes
        # (review report §6.1): take the per-symbol lifecycle lock so a
        # concurrent open/close/re-hedge can never be overwritten from a
        # stale snapshot. Busy → skip this pass (the next periodic pass or
        # watcher cycle re-checks); never queue behind a live order.
        try:
            with execution_lock(base or pid, mode=MODE_REAL, timeout=0.5):
                _reconcile_one(pos, finding, lv, sv, quote, cfg, positions_path,
                               qty_tolerance_pct, pid, base, long_id, short_id)
        except LockBusy as e:
            finding["outcome"] = "reconciliation_busy"
            finding["skipped"] = True
            finding["detail"] = str(e)
        findings.append(finding)
        if finding.get("outcome") not in ("hedged", "reconciliation_busy"):
            record_event("reconciliation_mismatch", position_id=pid, base=base,
                         detail={"outcome": finding.get("outcome"),
                                 "held": finding.get("held"),
                                 "naked_venue": finding.get("naked_venue")})
        if verbose:
            print(f"[reconcile] {pid} {base}: {finding['outcome']}")
    return findings


def _reconcile_one(
    pos: dict[str, Any],
    finding: dict[str, Any],
    lv: Any,
    sv: Any,
    quote: str,
    cfg: dict[str, Any],
    positions_path: Path,
    qty_tolerance_pct: float,
    pid: str,
    base: str,
    long_id: str,
    short_id: str,
) -> None:
    """Classify one REAL position against venue truth and update the ledger.

    Called with the per-symbol execution lock HELD (review report §6.1).
    Mutates `finding` in place; sends operator alerts.
    """
    lq = _verify_leg_qty(lv, base, "long", quote) if lv else None
    sq = _verify_leg_qty(sv, base, "short", quote) if sv else None

    if lq is None or sq is None:
        _update_position(pid, {"state": "legs_unverified"}, positions_path)
        finding["outcome"] = "unverified"
        send_notification(
            "RECONCILE UNVERIFIED",
            f"{pid} {base}: position check unavailable on "
            f"{long_id if lq is None else short_id} — state UNKNOWN, "
            "manual check advised",
            cfg,
        )
    elif lq <= 1e-9 and sq <= 1e-9:
        # VERIFIED flat on both venues — the position ended outside the
        # bot's knowledge; self-heal the ledger (safe: nothing to trade).
        _update_position(
            pid,
            {
                "status": "closed",
                "exit_reason": "reconciliation_self_heal",
                "note": "reconciliation: verified already flat on both venues",
                "closed_at": int(time.time() * 1000),
            },
            positions_path,
        )
        finding["outcome"] = "self_healed_flat"
    elif lq <= 1e-9 or sq <= 1e-9:
        held = lq if lq > 1e-9 else sq
        vid = long_id if lq > 1e-9 else short_id
        _update_position(pid, {"state": "naked"}, positions_path)
        finding["outcome"] = "naked"
        finding["held"] = held
        finding["naked_venue"] = vid
        send_notification(
            "NAKED POSITION (RECONCILE)",
            f"{pid} {base}: {vid} holds {held} unhedged — close the naked "
            "leg or restore the hedge manually",
            cfg,
        )
    elif not _leg_qty_match(lq, sq, qty_tolerance_pct * 2):
        _update_position(
            pid,
            {
                "long_qty": lq,
                "short_qty": sq,
                "state": "skewed",
            },
            positions_path,
        )
        finding["outcome"] = "skewed"
        finding["long_qty"] = lq
        finding["short_qty"] = sq
        send_notification(
            "SKEWED POSITION (RECONCILE)",
            f"{pid} {base}: legs diverged long={lq} short={sq} — "
            "rebalance manually or wait for the watcher's auto-rebalance",
            cfg,
        )
    else:
        _update_position(
            pid,
            {
                "state": "hedged",
                "lastReconciledAt": int(time.time() * 1000),
            },
            positions_path,
        )
        finding["outcome"] = "hedged"


def detect_orphans(
    config: dict[str, Any] | None,
    positions_path: Path = POSITIONS_PATH,
    *,
    quote: str = "USDT",
    extra_bases: list[str] | None = None,
    verbose: bool = False,
) -> list[dict[str, Any]]:
    """Exchange positions that no open ledger position backs (manual trades,
    leftovers from a crash). Alerts only — never trades."""
    cfg = config or {}
    sc_cfg = cfg.get("spreadConvergence") or {}
    # normalize_symbols (review report §6.4): a single-symbol string must not
    # be iterated per character ("E", "R", "A"… would poison known_bases).
    known_bases = set(
        normalize_symbols(sc_cfg.get("symbols") or sc_cfg.get("symbol"))
    )
    # 'DOODUSDT' → 'DOOD'
    known_bases = {b.replace(quote.upper(), "").upper() for b in known_bases}
    known_bases |= {str(b).upper() for b in (extra_bases or [])}

    positions = load_pure_futures_positions(positions_path)
    open_bases = {
        (str(p.get("base", "")).upper(), str(p.get("long_venue", "")).lower(),
         str(p.get("short_venue", "")).lower())
        for p in positions
        if p.get("status") == "open" and position_mode(p) == MODE_REAL
    }
    open_venues = {v for _, l, s in open_bases for v in (l, s) if v}

    orphans: list[dict[str, Any]] = []
    from execution.spread_convergence_executor import _sym_is_base

    for vid in sorted(open_venues):
        try:
            v = get_venue({"venue": {"type": vid}})
            rows = v.fetch_futures_positions(quote)
        except Exception:
            continue
        if rows is None:
            # §5.2: None = unknown state — never treat as an empty (flat)
            # answer; skipping the venue this pass is the safe direction
            # (a missed orphan alert, not a false all-clear).
            continue
        for row in rows:
            sym = str(row.get("symbol", ""))
            qty = float(row.get("qty", 0) or 0)
            side = str(row.get("side", "")).lower()
            if qty <= 1e-9:
                continue
            matched = next(
                (b for b in known_bases if _sym_is_base(sym, b)),
                None,
            )
            if matched and any(
                b == matched and vid in (l, s) for b, l, s in open_bases
            ):
                continue  # backed by an open ledger position
            orphans.append({"venue": vid, "symbol": sym, "side": side, "qty": qty})
            try:
                from core.persistence import record_event

                record_event("orphan_detected", venue=vid, base=matched,
                             detail={"symbol": sym, "side": side, "qty": qty})
            except Exception:
                pass
            if verbose:
                print(f"[reconcile] ORPHAN {vid} {sym} {side} {qty}")
    if orphans:
        send_notification(
            "ORPHAN EXCHANGE POSITIONS",
            "Positions on exchanges not backed by any ledger position: "
            + "; ".join(f"{o['venue']} {o['symbol']} {o['side']} {o['qty']}" for o in orphans)
            + " — verify manually",
            cfg,
        )
    return orphans
