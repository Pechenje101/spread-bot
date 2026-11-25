#!/usr/bin/env python3
"""Durable intent journal + timeout recovery (review P1.3).

Problem being solved: client ids are generated at order time and nothing is
persisted BEFORE the order is sent. If a process dies (or a network timeout
hits) between acceptance and the ledger write, nobody knows afterwards:

    * which order was sent,
    * whether it filled,
    * which client id to search for,
    * whether a retry would duplicate the order.

State machine (append-only journal, latest line per intent wins):

    intent_created  — intent fully described BEFORE any network call
    submitted_unknown — order sent, reply lost/timeout/unknown state
    resolved        — terminal: outcome = filled | partial | failed |
                      clean (nothing on venue) | position_exists (operator
                      must act)

Rules enforced here:
  * the client order id is DETERMINISTIC (uuid5 over the intent identity) —
    a retry of the same intent reuses the same id, so the exchange can never
    book it as a second order;
  * recovery NEVER submits orders — it only resolves facts (order query ->
    positions query -> journal transition + alerts);
  * an unresolved intent is reported at startup (fail-loud, fail-safe).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
DEFAULT_JOURNAL = SCRIPTS_DIR / "data" / "spread-convergence" / "intents.jsonl"

# Resolved at CALL time (not def time) so tests can redirect the journal
# by monkeypatching this module attribute.
_journal_file: Path = DEFAULT_JOURNAL


def _rp(path: Path | None) -> Path:
    return path if path is not None else _journal_file

_INTENT_NS = uuid.UUID("9f0e1d2c-3b4a-5968-7a8b-9c0d1e2f3a4b")

# ── deterministic client order ids ────────────────────────────────────────────


def new_client_oid(position_id: str, venue: str, trade_type: str, attempt: int = 1) -> str:
    """Deterministic, exchange-safe client order id for an intent.

    Same intent (position, venue, leg, attempt) always maps to the SAME id,
    so a retry after a timeout can never create a duplicate order: the venue
    either rejects the duplicate client id or dedupes it.
    Format: 'sc' + 30 hex chars (alphanumeric only — okx clOrdId and bybit
    orderLinkId both accept it; ≤ 32 chars everywhere).
    """
    name = f"{position_id}|{venue}|{trade_type}|{int(attempt)}"
    return "sc" + uuid.uuid5(_INTENT_NS, name).hex[:30]


# ── journal primitives (append-only + fsync) ─────────────────────────────────


def _append(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line.encode())
        os.fsync(fd)  # durable BEFORE the order goes out
    finally:
        os.close(fd)


def _mirror(intent_id: str, *, path: Path | None = None, **transition: Any) -> None:
    """Phase E: mirror the overlaid intent row into SQLite (best-effort).

    The JSONL journal stays the recovery source of truth; the DB mirror adds
    the UNIQUE client_oid guard and SQL queries for the dashboard/metrics.
    """
    try:
        from core.persistence import record_event, upsert_intent

        latest = _latest_state(_rp(path)).get(intent_id, {})
        row = {**latest, **transition}
        if not row:
            return
        upsert_intent(row)
        record_event(
            f"intent_{row.get('state', 'unknown')}",
            mode=row.get("mode"),
            position_id=row.get("position_id"),
            intent_id=intent_id,
            venue=row.get("venue"),
            base=row.get("base"),
            detail={"outcome": row.get("outcome"),
                    "detail": row.get("detail")} if row.get("outcome") else None,
        )
    except Exception:
        pass  # observability must never break the order path


def _latest_state(path: Path) -> dict[str, dict[str, Any]]:
    """intent_id -> last journal line."""
    if not path.exists():
        return {}
    out: dict[str, dict[str, Any]] = {}
    try:
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue  # torn tail write after a crash — skip
                iid = str(row.get("intent_id", ""))
                if iid:
                    # overlay: transition lines carry only intent_id/ts/state,
                    # earlier fields (mode/venue/base/client_oid) survive
                    out[iid] = {**out.get(iid, {}), **row}
    except OSError:
        return {}
    return out


def record_intent(
    *,
    position_id: str,
    venue: str,
    base: str,
    trade_type: str,
    qty: float,
    client_oid: str,
    mode: str = "real",
    attempt: int = 1,
    path: Path | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist the intent BEFORE the order is submitted (durable)."""
    intent = {
        "intent_id": f"{position_id}:{venue}:{trade_type}:{int(attempt)}",
        "ts": datetime.now(timezone.utc).isoformat(),
        "state": "intent_created",
        "mode": mode,
        "position_id": position_id,
        "venue": venue,
        "base": base,
        "trade_type": trade_type,
        "qty": qty,
        "client_oid": client_oid,
        "attempt": int(attempt),
    }
    if extra:
        intent.update(extra)
    _append(_rp(path), intent)
    _mirror(intent["intent_id"], path=path, **{
        k: intent.get(k) for k in ("mode", "position_id", "venue", "base",
                                   "trade_type", "client_oid", "qty", "attempt")
    }, state="intent_created")
    return intent


def mark_submitted_unknown(intent_id: str, *, path: Path | None = None) -> None:
    _append(
        _rp(path),
        {
            "intent_id": intent_id,
            "ts": datetime.now(timezone.utc).isoformat(),
            "state": "submitted_unknown",
        },
    )
    _mirror(intent_id, path=path, state="submitted_unknown")


def resolve_intent(
    intent_id: str,
    outcome: str,
    *,
    detail: str = "",
    path: Path | None = None,
) -> None:
    """Terminal transition: filled | partial | failed | clean | position_exists | manual_review."""
    _append(
        _rp(path),
        {
            "intent_id": intent_id,
            "ts": datetime.now(timezone.utc).isoformat(),
            "state": "resolved",
            "outcome": outcome,
            "detail": detail[:500],
        },
    )
    _mirror(intent_id, path=path, state="resolved", outcome=outcome, detail=detail[:500])
    if outcome in ADVERSE_OUTCOMES:
        # §13.3 spirit: an adverse recovery outcome means the venue may hold a
        # real position — the operator must not learn about it from the next
        # botctl status. Best-effort: notification failure never breaks the
        # journal transition; dedup (300 s) absorbs repeated resolutions.
        try:
            from core.notify import send_notification

            send_notification(
                "Adverse recovery intent — operator action needed",
                f"intent {intent_id} resolved as {outcome}: {detail[:160]}\n"
                "entries on the symbol are BLOCKED until verified and cleared:\n"
                "botctl clear-intents <intent_id>",
            )
        except Exception:
            pass


def pending_intents(mode: str | None = None, path: Path | None = None) -> list[dict[str, Any]]:
    """Intents whose latest state is not terminal (crash/timeout orphans)."""
    latest = _latest_state(_rp(path))
    out = []
    for row in latest.values():
        if row.get("state") in ("resolved",):
            continue
        if mode and str(row.get("mode", "")) != mode:
            continue
        out.append(row)
    out.sort(key=lambda r: str(r.get("ts", "")))
    return out


#: Recovery outcomes that mean "the venue may hold a real position / the state
#: was never proven" — report §6.3: entries on the symbol stay blocked until
#: the operator clears them (botctl clear-intents).
ADVERSE_OUTCOMES: frozenset[str] = frozenset({"position_exists", "manual_review"})


def adverse_intents(
    mode: str | None = None,
    *,
    base: str | None = None,
    path: Path | None = None,
) -> list[dict[str, Any]]:
    """Resolved intents with an adverse outcome and no operator acknowledgement.

    These are NOT pending (recovery finished, no orders will ever be retried),
    but they ARE unresolved FACTS: a venue may hold a position that has no
    ledger entry, or the order state was never proven. New entries on the same
    base are blocked by the risk engine until `clear_intent` is called.
    """
    latest = _latest_state(_rp(path))
    out = []
    for row in latest.values():
        if row.get("state") != "resolved":
            continue
        if str(row.get("outcome", "")) not in ADVERSE_OUTCOMES:
            continue
        if mode and str(row.get("mode", "")) != mode:
            continue
        if base and str(row.get("base", "")).upper() != base.upper():
            continue
        out.append(row)
    out.sort(key=lambda r: str(r.get("ts", "")))
    return out


def clear_intent(intent_id: str, *, by: str = "operator", path: Path | None = None) -> bool:
    """Operator acknowledgement: the adverse fact was verified and handled.

    Appends a `cleared` line (journal stays append-only); the overlay makes it
    the intent's latest state, so `adverse_intents` stops reporting it.
    Returns False when the intent does not exist or is not in an adverse
    resolved state (nothing left to acknowledge — no duplicate journal line).
    """
    latest = _latest_state(_rp(path)).get(intent_id)
    # the overlay merges historical fields, so `outcome` survives a later
    # transition — the LATEST state line is what decides
    if (not latest or str(latest.get("state", "")) != "resolved"
            or str(latest.get("outcome", "")) not in ADVERSE_OUTCOMES):
        return False
    _append(
        _rp(path),
        {
            "intent_id": intent_id,
            "ts": datetime.now(timezone.utc).isoformat(),
            "state": "cleared",
            "by": str(by)[:80],
        },
    )
    _mirror(intent_id, path=path, state="cleared", by=str(by)[:80])
    return True


# ── recovery (never submits orders) ─────────────────────────────────────────


def _venue_position_qty(venue: Any, base: str, side: str, quote: str) -> float | None:
    """Mirror of the executor's verifier: 0=flat, >0=size, None=unknown."""
    fn = getattr(venue, "fetch_futures_positions", None)
    if fn is None:
        return None
    try:
        positions = fn(quote)
    except Exception:
        return None
    if positions is None:
        # Review report §5.2: None = UNKNOWN, never an empty (verified flat).
        return None
    from execution.spread_convergence_executor import _sym_is_base

    total = 0.0
    for p in positions:
        if not _sym_is_base(str(p.get("symbol", "")), base):
            continue
        p_side = str(p.get("side", "")).lower()
        if p_side and p_side != side:
            continue
        total += abs(float(p.get("qty", 0) or p.get("amount", 0) or 0))
    return total


def _order_state_from_row(row: dict[str, Any]) -> tuple[str, float]:
    """Normalize an adapter order row → (classification, executed_qty)."""
    st = str(
        row.get("order_status")
        or row.get("status")
        or row.get("orderStatus")
        or row.get("state")
        or ""
    ).lower()
    qty = float(
        row.get("exec_qty")
        or row.get("cumExecQty")
        or row.get("executedQty")
        or row.get("accFillSz")
        or row.get("fillQuantity")
        or 0
    )
    terminal_filled = {"filled", "closed", "filled_partial"}
    terminal_dead = {"canceled", "cancelled", "rejected", "expired", "expired_in_match", "deactivated"}
    if st in terminal_filled and qty > 0:
        return ("filled", qty)
    if st in terminal_dead:
        # A DEAD order with executed qty is a venue-confirmed PARTIAL fill
        # (a canceled/expired post-only maker that filled before dying) —
        # never "failed": the fill is real and must be reconciled.
        return ("partial", qty) if qty > 0 else ("failed", 0.0)
    if qty > 0:
        return ("partial", qty)
    return ("unknown", qty)


# Review report §7.1: a single probe right after a timeout is not enough —
# eventual-consistency windows can show a flat positions API while the order
# is actually landing. Resolution grace window: retry BOTH probes on this
# backoff ladder before any terminal decision. Cumulative ~14s; after the
# ladder an unresolved-but-flat intent goes to manual_review (never
# auto-clean, never auto-retried as a new order).
RECOVERY_GRACE_LADDER_SEC: tuple[float, ...] = (0.0, 1.0, 3.0, 10.0)

#: Order statuses that mean the order is still LIVE on the venue. Recovery
#: must not leave a live order behind (§maker: a post-only order left resting
#: by a crash mid-wait keeps working and could fill later as an orphan) —
#: a working row triggers a best-effort cancel + re-probe in the ladder.
WORKING_ORDER_STATUSES: frozenset[str] = frozenset({
    "new", "pending_new", "partially_filled", "open", "live", "working", "submitted",
})


def recover_pending_intents(
    venues: dict[str, Any],
    *,
    quote: str = "USDT",
    mode: str = "real",
    path: Path | None = None,
    notify: Any | None = None,
    log: Any | None = None,
) -> list[str]:
    """Resolve orphans left by a crash/timeout. NEVER submits an order.

    Resolution ladder per pending intent (review report §7.1):
      0s → 1s → 3s → 10s, both probes each attempt:
      1. adapter order query by deterministic client_oid (if supported);
      2. venue positions API — is there an actual position for the base?
    Terminal outcomes:
      * order found → filled/partial/failed (venue-confirmed);
      * order found STILL WORKING (§maker: a resting post-only order) →
        best-effort cancel_leftover + re-probe; still working after the
        whole ladder → manual_review (a live order must never be left
        behind or auto-cleaned);
      * position held → position_exists (manual action required);
      * order query authoritatively not-found and positions flat → clean;
      * both probes unavailable the whole window → stays PENDING (alert);
      * positions flat but NO authoritative order query → manual_review
        (flat alone is not proof the order never landed).
    """
    lines: list[str] = []

    def _say(msg: str) -> None:
        lines.append(msg)
        if log is not None:
            log(msg)

    def _alert(title: str, body: str) -> None:
        if notify is not None:
            try:
                notify(title, body)
            except Exception:
                pass

    for it in pending_intents(mode=mode, path=path):
        intent_id = str(it.get("intent_id", ""))
        venue_id = str(it.get("venue", ""))
        base = str(it.get("base", ""))
        side = "long" if str(it.get("trade_type", "")).endswith("long") else "short"
        client_oid = str(it.get("client_oid", ""))
        venue = venues.get(venue_id)
        qfn = getattr(venue, "query_futures_order_by_client", None) if venue else None

        resolved = False
        leftover_working = False
        both_probe_failures = 0
        for attempt, delay in enumerate(RECOVERY_GRACE_LADDER_SEC):
            if delay:
                time.sleep(delay)

            # 1) order query by client id
            row = None
            query_failed = False
            if qfn is not None:
                try:
                    pair = f"{base}{quote.upper()}"
                    row = qfn(pair, client_oid)
                except Exception:
                    query_failed = True
            if row:
                row_status = str(
                    row.get("order_status")
                    or row.get("status")
                    or row.get("orderStatus")
                    or row.get("state")
                    or ""
                ).lower()
                if row_status in WORKING_ORDER_STATUSES:
                    # Non-terminal row → the order is (still) WORKING on the
                    # venue — e.g. a post-only maker order left resting by a
                    # crash mid-wait. Recovery never submits, but it must not
                    # leave a LIVE order behind: cancel the leftover (best
                    # effort, retried each ladder attempt) and re-probe. A
                    # cancel that loses the race to a fill is harmless — the
                    # next probe reads the terminal state below.
                    cfn = getattr(venue, "cancel_futures_order", None)
                    if cfn is not None:
                        try:
                            ok_c, err_c = cfn(f"{base}{quote.upper()}", client_oid)
                            _say(
                                f"RECOVERY {intent_id}: working order {client_oid} "
                                + (
                                    "canceled — re-probing"
                                    if ok_c
                                    else f"cancel failed ({str(err_c)[:80]}) — re-probing"
                                )
                            )
                        except Exception as e:
                            _say(
                                f"RECOVERY {intent_id}: cancel error "
                                f"({str(e)[:80]}) — re-probing"
                            )
                    else:
                        _say(
                            f"RECOVERY {intent_id}: order {client_oid} still working "
                            "and the adapter has no cancel — re-probing"
                        )
                    leftover_working = True
                    continue
                state, qty = _order_state_from_row(row)
                if state in ("filled", "partial"):
                    resolve_intent(
                        intent_id, state, detail=f"recovered via order query: qty={qty}",
                        path=path,
                    )
                    _say(
                        f"RECOVERY {intent_id}: order {client_oid} {state} qty={qty} "
                        "on venue — ledger check advised"
                    )
                    _alert(
                        "INTENT RECOVERED (order exists)",
                        f"{intent_id}: recovered {state} qty={qty} on {venue_id} — "
                        "verify the ledger and positions manually",
                    )
                    resolved = True
                    break
                if state == "failed":
                    resolve_intent(intent_id, "failed", detail="order dead on venue", path=path)
                    _say(f"RECOVERY {intent_id}: order {client_oid} dead on venue — resolved failed")
                    resolved = True
                    break

            # 2) positions API
            held = (
                _venue_position_qty(venue, base, side, quote)
                if venue is not None
                else None
            )
            if held is not None and held > 0:
                resolve_intent(
                    intent_id, "position_exists",
                    detail=f"venue holds {held} {base} — no auto-fix",
                    path=path,
                )
                _say(
                    f"RECOVERY {intent_id}: venue {venue_id} HOLDS {held} {base} "
                    "without a ledger position — MANUAL ACTION REQUIRED"
                )
                _alert(
                    "UNRECONCILED POSITION AFTER RECOVERY",
                    f"{intent_id}: {venue_id} holds {held} {base} but no open ledger "
                    "position backs it — reconcile manually before trading",
                )
                resolved = True
                break
            if held is None:
                if qfn is not None and not query_failed:
                    # Order query authoritatively reports no such order —
                    # with a deterministic client oid that means the order
                    # never landed; nothing to recover → clean.
                    resolve_intent(
                        intent_id, "clean",
                        detail="order not found by client id; positions probe unavailable",
                        path=path,
                    )
                    _say(f"RECOVERY {intent_id}: no order on venue — resolved clean")
                    resolved = True
                    break
                both_probe_failures += 1
                continue  # probes down this attempt — retry after backoff
            # held == 0.0: positions API says flat
            if qfn is not None and not query_failed:
                resolve_intent(
                    intent_id, "clean",
                    detail="no order and no position found on venue",
                    path=path,
                )
                _say(f"RECOVERY {intent_id}: nothing on venue — resolved clean")
                resolved = True
                break
            # Flat positions WITHOUT an authoritative order query is NOT
            # enough proof the order never landed (review report §7.1) —
            # retry within the grace window.
            continue

        if resolved:
            continue

        if both_probe_failures == len(RECOVERY_GRACE_LADDER_SEC):
            # Every attempt: probes unavailable → keep pending, alert once.
            _say(
                f"RECOVERY {intent_id}: venue probes unavailable — stays PENDING "
                "(no orders will be retried automatically)"
            )
            _alert(
                "PENDING INTENT UNRESOLVED",
                f"{intent_id}: order state unknown, probes unavailable — "
                "check the venue manually",
            )
            continue

        if leftover_working:
            # A working order survived every cancel attempt — there is a LIVE
            # order on the venue. Fail-closed manual review (never "clean":
            # that would leave the order free to fill later as an orphan the
            # bot only discovers at the next reconcile pass).
            resolve_intent(
                intent_id, "manual_review",
                detail="order still working after the cancel ladder — "
                       "cancel/verify it on the venue manually",
                path=path,
            )
            _say(
                f"RECOVERY {intent_id}: order {client_oid} STILL WORKING after "
                "cancel attempts — resolved MANUAL_REVIEW (live order on venue)"
            )
            _alert(
                "LIVE ORDER LEFT AFTER RECOVERY",
                f"{intent_id}: {venue_id} order {client_oid} kept working through "
                "the cancel ladder — cancel it manually before trading",
            )
            continue

        # Grace window exhausted: positions flat but no order-level proof.
        resolve_intent(
            intent_id, "manual_review",
            detail="positions flat through the grace window but no authoritative "
                   "order query available — operator must verify the venue",
            path=path,
        )
        _say(
            f"RECOVERY {intent_id}: grace window exhausted with flat positions and "
            "no order-level proof — resolved MANUAL_REVIEW"
        )
        _alert(
            "RECOVERY MANUAL REVIEW",
            f"{intent_id}: {venue_id} positions showed flat for the whole grace "
            "window, but the adapter has no authoritative order query — verify "
            "the venue manually before trading this symbol",
        )

    return lines
