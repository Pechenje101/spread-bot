#!/usr/bin/env python3
"""Phase C contract tests — unified OrderResult across venue adapters.

Report v3 §5.1 / §16 Phase C acceptance:
  - every adapter response normalizes into the OrderResult contract;
  - NO adapter reports "filled" from a submit acceptance (invariant via
    is_venue_confirmed_fill);
  - partial/unknown are handled IDENTICALLY by the executor (state-driven
    decisions, not adapter-specific strings);
  - close_* requests carry reduce_only;
  - executor intent resolution is driven by the contract state.
"""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.order_result import (  # noqa: E402
    ADVERSE_STATES,
    STATE_FILLED,
    STATE_PARTIAL,
    STATE_REJECTED,
    STATE_SIMULATED,
    STATE_UNKNOWN,
    OrderResult,
    fill_state,
    is_venue_confirmed_fill,
    record_to_order_result,
    results_to_order_result,
)


# ── §5.1 mapping table ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "status,expected",
    [
        ("filled", STATE_FILLED),
        ("partial", STATE_PARTIAL),
        ("unknown", STATE_UNKNOWN),
        ("failed", STATE_REJECTED),
        ("simulated", STATE_SIMULATED),
        ("", STATE_UNKNOWN),           # empty → fail-closed
        ("FILLED", STATE_FILLED),      # case-insensitive adapter output
        ("weird-new-status", STATE_UNKNOWN),  # unrecognized → fail-closed
    ],
)
def test_status_mapping(status: str, expected: str) -> None:
    r = record_to_order_result({"status": status}, venue="bybit")
    assert r.state == expected


def test_empty_batch_is_unknown_never_filled() -> None:
    """An absent adapter reply is UNKNOWN — not 'failed', not 'filled'.

    Fail-closed: absence of a reply is not proof the order did not land, so
    the executor must keep the intent PENDING (startup recovery resolves it),
    exactly like an unknown status.
    """
    r = results_to_order_result([], venue="aster")
    assert r.state == STATE_UNKNOWN
    assert r.executed_qty == Decimal("0")
    assert r.error == "no adapter result"
    assert not is_venue_confirmed_fill(r)
    assert results_to_order_result(None, venue="aster").state == STATE_UNKNOWN


def test_contract_fields_roundtrip() -> None:
    rec = {
        "venue": "bybit",
        "type": "close_short",
        "status": "partial",
        "order_id": "ord-1",
        "client_oid": "sc-X-1",
        "requested_qty": 10.0,
        "exec_qty": 4.2,
        "exec_price": 0.00123,
        "fee": 0.0005,
        "fill_ts": 1793238082.25,
        "order_status": "PartiallyFilledCanceled",
        "error": None,
    }
    r = record_to_order_result(rec)
    assert isinstance(r, OrderResult)
    assert r.venue == "bybit"
    assert r.order_id == "ord-1"
    assert r.client_order_id == "sc-X-1"
    assert r.state == STATE_PARTIAL
    assert r.requested_qty == Decimal("10.0")
    assert r.executed_qty == Decimal("4.2")
    assert r.average_price == Decimal("0.00123")
    assert r.fee == Decimal("0.0005")
    assert r.exchange_ts_ms == 1793238082250
    assert r.raw_status == "PartiallyFilledCanceled"
    assert r.error is None


def test_placeholder_order_id_becomes_none() -> None:
    """Adapters use "?" for an unreadable order id — contract normalizes to None."""
    r = record_to_order_result({"status": "filled", "order_id": "?"}, venue="aster")
    assert r.order_id is None
    assert r.state == STATE_FILLED


# ── reduce_only semantics ──────────────────────────────────────────────────


@pytest.mark.parametrize("trade_type,expected", [
    ("close_long", True),
    ("close_short", True),
    ("open_long", False),
    ("open_short", False),
    ("buy", False),
    ("sell", False),
    ("", False),
])
def test_reduce_only_from_trade_type(trade_type: str, expected: bool) -> None:
    r = record_to_order_result({"status": "filled", "type": trade_type}, venue="bybit")
    assert r.reduce_only is expected


# ── Submit-acceptance invariant (§16 Phase C acceptance) ───────────────────


def test_submit_acceptance_is_never_a_fill() -> None:
    """HTTP 200 / accepted reply carries no venue-confirmed qty → never FILLED."""
    submit_ok = OrderResult(
        venue="bybit", order_id=None, client_order_id="c1",
        state=STATE_FILLED, requested_qty=Decimal("5"), executed_qty=Decimal("0"),
        average_price=None, fee=None, reduce_only=False,
        exchange_ts_ms=None, raw_status=None,
    )
    assert not is_venue_confirmed_fill(submit_ok)
    no_qty = record_to_order_result(
        {"status": "filled", "order_id": "x", "exec_qty": 0}, venue="bybit"
    )
    assert not is_venue_confirmed_fill(no_qty)


def test_venue_confirmed_fill_positive_cases() -> None:
    r = record_to_order_result(
        {"status": "filled", "order_id": "x", "exec_qty": 3, "order_status": "Filled"},
        venue="bitget",
    )
    assert is_venue_confirmed_fill(r)
    p = record_to_order_result(
        {"status": "partial", "order_id": "y", "exec_qty": 1}, venue="bitget"
    )
    assert is_venue_confirmed_fill(p)


# ── Legacy tri-state bridge ────────────────────────────────────────────────


def test_adverse_states_cover_old_failed() -> None:
    """The legacy helper collapsed rejected+unknown into 'failed'.

    Every downstream comparison that used to check `state == "failed"` must
    now check membership in ADVERSE_STATES — the two sets must be equivalent.
    """
    legacy_failed = {"filled": False, "partial": False, "unknown": True,
                     "failed": True, "simulated": False}
    for status, was_failed in legacy_failed.items():
        st = fill_state([{"status": status}])
        assert (st in ADVERSE_STATES) is was_failed, status


def test_fill_state_takes_first_record() -> None:
    assert fill_state([{"status": "partial"}, {"status": "filled"}]) == STATE_PARTIAL


# ── Live adapters normalize through the contract (no network: dry_run) ─────


ALLOWLIST_FUTURES_ADAPTERS = ["aster", "bybit", "bitget", "binance", "okx"]


@pytest.mark.parametrize("venue_type", ALLOWLIST_FUTURES_ADAPTERS)
def test_adapter_dry_run_record_normulates_to_simulated(venue_type: str) -> None:
    from venues import get_venue

    v = get_venue({"venue": {"type": venue_type}})
    market = {"DOOD": {"pair": "DOODUSDT", "price": 0.001,
                       "quantity_precision": 0, "quote_precision": 4}}
    trade = {"symbol": "DOOD", "type": "open_long", "amount_base": 100.0,
             "amount_usdt": 0.1}
    recs = v.execute_trades([trade], market, dry_run=True)
    assert recs and recs[0].get("status") == "simulated"
    r = record_to_order_result(recs[0])
    assert r.state == STATE_SIMULATED
    assert r.venue == venue_type
    # demo paper fills must never satisfy the venue-confirmed-fill invariant
    assert not is_venue_confirmed_fill(r)


@pytest.mark.parametrize("venue_type", ALLOWLIST_FUTURES_ADAPTERS)
def test_allowlist_adapter_has_recovery_hook(venue_type: str) -> None:
    """Recovery by client/order ID (report §16 Phase C acceptance)."""
    from venues import get_venue

    v = get_venue({"venue": {"type": venue_type}})
    assert callable(getattr(v, "query_futures_order_by_client", None)), (
        f"{venue_type} must expose query_futures_order_by_client"
    )
    assert callable(getattr(v, "place_futures_order", None))


# ── Executor decisions are contract-driven (§5.1) ──────────────────────────


class _FakeVenue:
    venue_id = "bybit"

    def __init__(self, records: list[dict[str, Any]]):
        self._records = records

    def execute_trades(self, trades, market, dry_run):
        return [dict(r) for r in self._records]


@pytest.fixture()
def _journal_spy(monkeypatch):
    calls: dict[str, Any] = {"resolved": [], "unknown": [], "recorded": 0}

    def _record_intent(**kwargs):
        calls["recorded"] += 1
        return {"intent_id": "int-1", **kwargs}

    monkeypatch.setattr(
        "execution.spread_convergence_executor.record_intent", _record_intent
    )
    monkeypatch.setattr(
        "execution.spread_convergence_executor.resolve_intent",
        lambda iid, st, detail="": calls["resolved"].append((iid, st, detail)),
    )
    monkeypatch.setattr(
        "execution.spread_convergence_executor.mark_submitted_unknown",
        lambda iid: calls["unknown"].append(iid),
    )
    return calls


def _run_exec_with_intent(monkeypatch, records: list[dict[str, Any]]):
    import execution.spread_convergence_executor as ex

    logs: list[str] = []
    monkeypatch.setattr(
        "execution.spread_convergence_executor.new_client_oid",
        lambda *a, **k: "sc-t-1",
    )
    res = ex._exec_with_intent(
        _FakeVenue(records),
        {"symbol": "DOOD", "type": "open_long", "amount_base": 10.0},
        {"DOOD": {"price": 0.001, "pair": "DOODUSDT",
                  "quantity_precision": 0, "quote_precision": 4}},
        position_id="sc-DOOD-test", mode="real", logs=logs,
    )
    return res, logs


def test_executor_intent_filled_via_contract(monkeypatch, _journal_spy) -> None:
    recs = [{"status": "filled", "order_id": "o1", "exec_qty": 10.0,
             "exec_price": 0.001, "client_oid": "sc-t-1"}]
    _run_exec_with_intent(monkeypatch, recs)
    assert _journal_spy["resolved"] == [("int-1", "filled", "exec_qty=10.0")]
    assert not _journal_spy["unknown"]


def test_executor_intent_partial_via_contract(monkeypatch, _journal_spy) -> None:
    recs = [{"status": "partial", "order_id": "o1", "exec_qty": 4.0,
             "exec_price": 0.001, "client_oid": "sc-t-1"}]
    _run_exec_with_intent(monkeypatch, recs)
    assert _journal_spy["resolved"] == [("int-1", "partial", "exec_qty=4.0")]


def test_executor_intent_unknown_stays_pending(monkeypatch, _journal_spy) -> None:
    recs = [{"status": "unknown", "order_id": "o1", "exec_qty": 0.0,
             "client_oid": "sc-t-1", "error": "order state unknown after polling"}]
    res, logs = _run_exec_with_intent(monkeypatch, recs)
    assert _journal_spy["unknown"] == ["int-1"]
    assert _journal_spy["resolved"] == []
    assert any("INTENT PENDING" in line for line in logs)


def test_executor_intent_empty_batch_stays_pending(monkeypatch, _journal_spy) -> None:
    """Empty adapter reply → UNKNOWN → PENDING (fail-closed, recovery resolves).

    Deliberate hardening vs the legacy behavior that resolved an empty batch
    as "failed" (a clean no-land): absence of a reply is not proof the order
    did not land.
    """
    res, logs = _run_exec_with_intent(monkeypatch, [])
    assert _journal_spy["unknown"] == ["int-1"]
    assert _journal_spy["resolved"] == []


def test_executor_intent_rejected_fails_intent(monkeypatch, _journal_spy) -> None:
    recs = [{"status": "failed", "order_id": None, "error": "110007 insufficient balance"}]
    _run_exec_with_intent(monkeypatch, recs)
    assert _journal_spy["resolved"] == [("int-1", "failed", "110007 insufficient balance")]
    assert not _journal_spy["unknown"]
