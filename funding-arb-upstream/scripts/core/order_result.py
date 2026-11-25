#!/usr/bin/env python3
"""Unified order-result contract (report v3 §5.1, Phase C).

Every venue adapter must normalize its order outcome into `OrderResult`.
The executor makes lifecycle decisions ONLY on `OrderResult.state` — never on
a raw status string from a specific adapter.

State mapping (all CEX adapters share the `execute_trades` record shape):

    record["status"]             OrderResult.state       meaning
    --------------------------   ---------------------   -------------------------
    "filled"                     FILLED                  venue-confirmed terminal
                                                         fill, exec_qty == requested
    "partial"                    PARTIAL                 venue-confirmed terminal,
                                                         0 < exec < requested — a
                                                         REAL position that must be
                                                         reconciled, never "success"
    "unknown"                    UNKNOWN                 polls exhausted / state not
                                                         readable — resolve via the
                                                         positions API, never re-fire
    "failed"                     REJECTED                definitive reject or a clean
                                                         no-land failure (raw_status
                                                         keeps the adapter detail)
    "simulated"                  SIMULATED               demo/paper fill (documented
                                                         extension of the §5.1 set —
                                                         demo never reaches the real
                                                         lifecycle)
    missing / empty / other      UNKNOWN                 fail-closed

Invariant enforced by `is_venue_confirmed_fill`: a submit acceptance (HTTP 200,
transaction accepted) can never produce FILLED — FILLED requires a
venue-confirmed terminal status with a positive executed quantity.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Mapping

OrderState = Literal[
    "intent_created",
    "submitted",
    "working",
    "partial",
    "filled",
    "canceled",
    "rejected",
    "unknown",
    "manual_review",
    # documented extension (demo/paper fills) — never produced by a real order
    "simulated",
]

STATE_FILLED: OrderState = "filled"
STATE_PARTIAL: OrderState = "partial"
STATE_UNKNOWN: OrderState = "unknown"
STATE_REJECTED: OrderState = "rejected"
STATE_SIMULATED: OrderState = "simulated"

#: States a venue-confirmed fill can take (demo "simulated" included where the
#: caller explicitly wants paper fills to count as completed).
FILL_LIKE_STATES: frozenset[str] = frozenset({STATE_FILLED, STATE_PARTIAL, STATE_SIMULATED})

#: States that mean "we do not know what happened to the order" — callers must
#: resolve via the positions API instead of firing more orders. The legacy
#: tri-state helper collapsed both into "failed"; the contract separates them
#: while preserving that downstream behavior.
ADVERSE_STATES: frozenset[str] = frozenset({STATE_REJECTED, STATE_UNKNOWN})


@dataclass(frozen=True)
class OrderResult:
    """Normalized outcome of ONE order on ONE venue (report §5.1)."""

    venue: str
    order_id: str | None
    client_order_id: str
    state: OrderState
    requested_qty: Decimal
    executed_qty: Decimal
    average_price: Decimal | None
    fee: Decimal | None
    reduce_only: bool
    exchange_ts_ms: int | None
    raw_status: str | None = None
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def _dec(value: Any) -> Decimal | None:
    """Decimal(str(x)) keeps the exact string form; None/"" → None; bad → None."""
    if value is None:
        return None
    try:
        s = str(value).strip()
        return Decimal(s) if s else None
    except Exception:
        return None


def record_to_order_result(
    record: Mapping[str, Any], *, venue: str | None = None
) -> OrderResult:
    """Normalize an adapter `execute_trades` record into the contract."""
    status = str(record.get("status") or "").strip().lower()
    if status == "filled":
        state: OrderState = STATE_FILLED
    elif status == "partial":
        state = STATE_PARTIAL
    elif status == "simulated":
        state = STATE_SIMULATED
    elif status == "failed":
        state = STATE_REJECTED
    else:
        # "unknown", empty, or anything unrecognized → fail-closed UNKNOWN
        state = STATE_UNKNOWN

    trade_type = str(record.get("type") or "").strip().lower()
    fill_ts = record.get("fill_ts")
    exchange_ts_ms: int | None = None
    try:
        if fill_ts is not None and float(fill_ts) > 0:
            exchange_ts_ms = int(float(fill_ts) * 1000)
    except Exception:
        exchange_ts_ms = None

    requested = _dec(record.get("requested_qty"))
    if requested is None:
        requested = _dec(record.get("amount_base")) or Decimal("0")

    return OrderResult(
        venue=str(record.get("venue") or venue or "?"),
        order_id=(str(record.get("order_id")) or None)
        if record.get("order_id") not in (None, "", "?")
        else None,
        client_order_id=str(record.get("client_oid") or ""),
        state=state,
        requested_qty=requested,
        executed_qty=_dec(record.get("exec_qty")) or Decimal("0"),
        average_price=_dec(record.get("exec_price")),
        fee=_dec(record.get("fee")),
        reduce_only=trade_type in ("close_long", "close_short"),
        exchange_ts_ms=exchange_ts_ms,
        raw_status=str(record.get("order_status") or status or "") or None,
        error=(str(record.get("error")) or None) if record.get("error") else None,
        extra={},
    )


def results_to_order_result(
    results: list[dict[str, Any]] | None, *, venue: str | None = None
) -> OrderResult:
    """Contract view of an `execute_trades` batch (first order, fail-closed).

    An empty/unreadable batch is UNKNOWN — never FILLED, never REJECTED:
    absence of an adapter reply is not proof the order did not land.
    """
    if not results:
        return OrderResult(
            venue=venue or "?",
            order_id=None,
            client_order_id="",
            state=STATE_UNKNOWN,
            requested_qty=Decimal("0"),
            executed_qty=Decimal("0"),
            average_price=None,
            fee=None,
            reduce_only=False,
            exchange_ts_ms=None,
            raw_status=None,
            error="no adapter result",
        )
    return record_to_order_result(results[0], venue=venue)


def is_venue_confirmed_fill(r: OrderResult) -> bool:
    """Invariant (report §5 acceptance): FILLED/PARTIAL require venue proof.

    A submit acceptance (HTTP 200 / transaction accepted / submit reply) can
    never satisfy this: it carries no terminal venue status and no executed qty.
    """
    if r.state not in (STATE_FILLED, STATE_PARTIAL):
        return False
    if r.executed_qty <= 0:
        return False
    if r.order_id is None and not r.raw_status:
        return False
    return True


def fill_state(results: list[dict[str, Any]] | None, *, venue: str | None = None) -> OrderState:
    """Contract replacement for the legacy tri-state `_fill_state` helper.

    Legacy mapping for reference: filled|simulated → filled, partial → partial,
    everything else → "failed". The contract returns the canonical state;
    downstream code compares against `ADVERSE_STATES` (rejected ∪ unknown)
    where it used to compare against "failed".
    """
    return results_to_order_result(results, venue=venue).state
