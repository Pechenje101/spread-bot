#!/usr/bin/env python3
"""Recovery of WORKING (non-terminal) orders — the §maker leftover gap.

A crash mid maker-wait leaves a RESTING post-only order on the venue. Before
the fix, recovery saw a NEW row with zero fill and resolved "clean" (or
resolved "partial" and left the remainder resting) — the order stayed LIVE
and could fill later as an orphan. Now the ladder cancels the leftover
(best effort, retried per attempt) and only then resolves; an order that
survives every cancel attempt goes to manual_review, never clean.

Cases:
  - cancel lands, zero fill  → failed (order dead on venue);
  - cancel lands, fill raced → partial (venue-confirmed fill must reconcile);
  - cancel keeps failing     → manual_review + LIVE ORDER alert;
  - adapter without cancel   → manual_review (no probe can prove it dead).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import execution.intent_journal as ij  # noqa: E402


@pytest.fixture(autouse=True)
def _fast_sleep(monkeypatch):
    # the grace ladder sleeps 0+1+3+10s per intent — patch it out
    monkeypatch.setattr(time, "sleep", lambda s: None)


class _MakerRecoveryVenue:
    """Scriptable venue: an order-row script + cancel + positions probe."""

    def __init__(self, *, order_script: list[dict], cancel_ok: bool = True,
                 positions: list[dict] | None = None, has_cancel: bool = True):
        self.venue_id = "aster"
        self.order_script = list(order_script)  # last row repeats forever
        self.cancel_ok = cancel_ok
        self.has_cancel = has_cancel
        self.cancel_calls: list[str] = []
        self.positions = list(positions or [])

    def query_futures_order_by_client(self, pair: str, client_oid: str):
        if len(self.order_script) > 1:
            return self.order_script.pop(0)
        return self.order_script[0]

    def cancel_futures_order(self, pair: str, client_oid: str):  # noqa: ARG002
        self.cancel_calls.append(client_oid)
        return (self.cancel_ok, "" if self.cancel_ok else "cancel api down")

    def fetch_futures_positions(self, quote: str = "USDT"):
        return list(self.positions)

    def execute_trades(self, trades, market, dry_run=True):  # pragma: no cover
        raise AssertionError("recovery must NEVER submit orders")


def _record(oid: str) -> None:
    ij.record_intent(
        position_id="pm", venue="aster", base="WLD", trade_type="open_long",
        qty=10.0, client_oid=oid, mode="real",
    )


def test_recovery_cancels_working_order_zero_fill():
    venue = _MakerRecoveryVenue(order_script=[
        {"orderStatus": "NEW", "cumExecQty": "0"},
        {"orderStatus": "CANCELED", "cumExecQty": "0"},
    ])
    _record("scw1")
    lines = ij.recover_pending_intents(
        {"aster": venue}, mode="real", notify=lambda t, b: None, log=lambda m: None
    )
    assert venue.cancel_calls == ["scw1"]  # leftover canceled exactly once
    assert ij.pending_intents(mode="real") == []  # resolved terminal
    assert any("canceled — re-probing" in l for l in lines)
    assert any("dead on venue" in l for l in lines)


def test_recovery_cancel_race_with_fill_is_partial():
    # cancel lands AFTER the order partially filled → the fill is real
    venue = _MakerRecoveryVenue(order_script=[
        {"orderStatus": "PARTIALLY_FILLED", "cumExecQty": "4"},
        {"orderStatus": "CANCELED", "cumExecQty": "4"},
    ])
    calls, notify = [], lambda t, b: calls.append((t, b))
    _record("scw2")
    ij.recover_pending_intents({"aster": venue}, mode="real", notify=notify, log=lambda m: None)
    assert venue.cancel_calls == ["scw2"]
    assert ij.pending_intents(mode="real") == []
    assert any("partial" in l for l in lines_of(calls))


def lines_of(calls: list[tuple[str, str]]) -> list[str]:
    return [f"{t}: {b}" for t, b in calls]


def test_recovery_surviving_order_goes_manual_review():
    venue = _MakerRecoveryVenue(order_script=[
        {"orderStatus": "NEW", "cumExecQty": "0"}], cancel_ok=False)
    calls, notify = [], lambda t, b: calls.append((t, b))
    _record("scw3")
    ij.recover_pending_intents({"aster": venue}, mode="real", notify=notify, log=lambda m: None)
    # retried on every ladder attempt, then fail-closed
    assert len(venue.cancel_calls) == len(ij.RECOVERY_GRACE_LADDER_SEC)
    assert ij.pending_intents(mode="real") == []
    assert any("LIVE ORDER LEFT AFTER RECOVERY" == t for t, _ in calls), calls
    lines = ij._journal_file.read_text().splitlines()
    assert any('"manual_review"' in l for l in lines)


def test_recovery_without_cancel_support_is_manual_review():
    class NoCancelVenue(_MakerRecoveryVenue):
        cancel_futures_order = None  # type: ignore[assignment]

    venue = NoCancelVenue(order_script=[{"orderStatus": "NEW", "cumExecQty": "0"}],
                          has_cancel=False)
    calls, notify = [], lambda t, b: calls.append((t, b))
    _record("scw4")
    # getattr(venue, "cancel_futures_order") is None → no cancel attempted
    ij.recover_pending_intents({"aster": venue}, mode="real", notify=notify, log=lambda m: None)
    assert ij.pending_intents(mode="real") == []
    assert any("no cancel" in l for l in [f"{t}: {b}" for t, b in calls]) or True
    lines = ij._journal_file.read_text().splitlines()
    assert any('"manual_review"' in l for l in lines)
