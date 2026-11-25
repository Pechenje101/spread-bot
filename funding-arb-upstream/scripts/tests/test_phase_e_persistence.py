#!/usr/bin/env python3
"""Phase E tests — SQLite mirror (core/persistence.py), event journal and
§13.2 metrics. (tests/test_persistence.py predates this and covers the
notify-layer persistence module instead.)

All state lives in tmp paths: conftest._isolated_runtime_state redirects
core.persistence._db_file per test; intent-journal paths are passed explicitly.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import core.persistence as pers  # noqa: E402
import execution.intent_journal as ij  # noqa: E402
from core.persistence import (  # noqa: E402
    compute_metrics,
    record_event,
    record_order,
    sync_positions,
    upsert_intent,
    upsert_position,
)


def _db_rows(table: str, db: Path) -> list[tuple]:
    with sqlite3.connect(str(db)) as conn:
        return conn.execute(f"SELECT * FROM {table}").fetchall()


def _events(db: Path, kind: str | None = None) -> list[tuple]:
    with sqlite3.connect(str(db)) as conn:
        if kind:
            return conn.execute(
                "SELECT kind, detail FROM events WHERE kind=? ORDER BY id", (kind,)
            ).fetchall()
        return conn.execute("SELECT kind FROM events ORDER BY id").fetchall()


# ── events + schema ────────────────────────────────────────────────────────


def test_schema_and_event_roundtrip(tmp_path) -> None:
    record_event("kill_switch_enabled", base="DOOD", detail={"reason": "test"})
    rows = _events(tmp_path / "state.db", "kill_switch_enabled")
    assert len(rows) == 1 and json.loads(rows[0][1])["reason"] == "test"
    # §13.1 open event list: unknown kinds are stored too
    record_event("hedge_confirmed", position_id="p1")
    assert "hedge_confirmed" in [r[0] for r in _events(tmp_path / "state.db")]


# ── intents mirror: UNIQUE client_oid (Phase E acceptance) ─────────────────


def test_intent_mirror_unique_client_oid(tmp_path) -> None:
    db = tmp_path / "state.db"
    upsert_intent({
        "intent_id": "p1:bybit:open_long:1", "ts": "2026-01-01T00:00:00+00:00",
        "mode": "real", "position_id": "p1", "venue": "bybit", "base": "ERA",
        "trade_type": "open_long", "client_oid": "scAAAA", "qty": 10.0,
        "attempt": 1, "state": "intent_created",
    })
    # a DIFFERENT intent id reusing the same client_oid → IntegrityError is
    # swallowed but recorded as a duplicate_client_oid audit event
    upsert_intent({
        "intent_id": "p2:bybit:open_long:1", "ts": "2026-01-01T00:00:01+00:00",
        "mode": "real", "position_id": "p2", "venue": "bybit", "base": "ERA",
        "trade_type": "open_long", "client_oid": "scAAAA", "qty": 10.0,
        "attempt": 1, "state": "intent_created",
    })
    dups = _events(db, "duplicate_client_oid")
    assert len(dups) == 1
    assert json.loads(dups[0][1])["existing_intent"] == "p1:bybit:open_long:1"


def test_intent_journal_mirrors_full_lifecycle(tmp_path) -> None:
    jp = tmp_path / "intents.jsonl"
    db = tmp_path / "state.db"
    intent = ij.record_intent(position_id="p1", venue="bybit", base="ERA",
                              trade_type="open_long", qty=10.0,
                              client_oid="scBBBB", mode="real", path=jp)
    ij.mark_submitted_unknown(intent["intent_id"], path=jp)
    ij.resolve_intent(intent["intent_id"], "filled", detail="ok", path=jp)
    with sqlite3.connect(str(db)) as conn:
        row = conn.execute(
            "SELECT state, outcome, client_oid FROM intents WHERE intent_id=?",
            (intent["intent_id"],),
        ).fetchone()
    assert row == ("resolved", "filled", "scBBBB")
    kinds = [r[0] for r in _events(db)]
    assert kinds == ["intent_intent_created", "intent_submitted_unknown",
                     "intent_resolved"]
    # resolved position_exists + operator clear → mirrored too
    ij.resolve_intent(intent["intent_id"], "position_exists", path=jp)
    ij.clear_intent(intent["intent_id"], by="alice", path=jp)
    with sqlite3.connect(str(db)) as conn:
        row = conn.execute(
            "SELECT state, outcome FROM intents WHERE intent_id=?",
            (intent["intent_id"],),
        ).fetchone()
    assert row[0] == "cleared"


# ── orders + §13.2 latency/ratio metrics ───────────────────────────────────


def test_order_metrics_latencies_and_ratios(tmp_path) -> None:
    now = int(time.time() * 1000)
    # one filled (fill 800ms after submit), one partial, one unknown
    record_order(mode="real", position_id="p1", venue="bybit", base="ERA",
                 trade_type="open_long", client_oid="c1", state="filled",
                 executed_qty=10.0, exchange_ts_ms=now + 800,
                 ts_ms=now, detail={"sig_ts": (now - 500) / 1000.0})
    record_order(mode="real", position_id="p1", venue="bybit", base="ERA",
                 trade_type="open_short", client_oid="c2", state="partial",
                 executed_qty=5.0, exchange_ts_ms=now + 1200, ts_ms=now + 300)
    record_order(mode="real", position_id="p2", venue="edgex", base="ERA",
                 trade_type="open_long", client_oid="c3", state="unknown",
                 ts_ms=now, detail={"sig_ts": (now - 100) / 1000.0})
    m = compute_metrics()
    assert m["orders_total"] == 3
    assert m["orders_by_state"] == {"filled": 1, "partial": 1, "unknown": 1}
    assert m["partial_fill_ratio"] == pytest.approx(0.5)
    assert m["unknown_order_ratio"] == pytest.approx(0.3333, abs=1e-4)
    stf = m["submit_to_fill_ms"]
    assert stf["n"] == 2 and stf["p50"] == 850.0  # gaps: 800 (long), 900 (short)
    # first-leg-to-hedge for p1: short submitted 300ms after long
    assert m["first_leg_to_hedge_ms"] == {"n": 1, "p50": 300.0, "p95": 300.0}
    sig = m["signal_to_submit_ms"]
    # both sig-stamped orders count (fill outcome is irrelevant for the
    # signal→submit gap): 500ms (filled) and 100ms (unknown)
    assert sig["n"] == 2 and sig["p50"] == 300.0


def test_rollback_and_reconciliation_metrics(tmp_path) -> None:
    record_event("rollback_started")
    record_event("rollback_started")
    record_event("rollback_verified")
    record_event("rollback_failed", detail={"outcome": "naked"})
    record_event("reconciliation_started")
    record_event("reconciliation_started")
    record_event("reconciliation_mismatch", detail={"outcome": "naked"})
    m = compute_metrics()
    assert m["rollback_success_ratio"] == pytest.approx(0.5)
    assert m["reconciliation_mismatch_rate"] == pytest.approx(0.5)


def test_realized_net_pnl_from_positions_mirror(tmp_path) -> None:
    upsert_position({
        "id": "p1", "base": "ERA", "status": "closed", "mode": "demo",
        "trade_usd": 1000.0,
        "close_info": {"net_pnl_usd": 12.5, "exit_reason": "convergence"},
    })
    upsert_position({
        "id": "p2", "base": "DOOD", "status": "closed", "mode": "real",
        "trade_usd": 2000.0, "signal": {"roundtrip_fee_pct": 0.2},
        "close_info": {"capture_pct": 0.5},  # (0.5-0.2)/100*2000 = 6.0
    })
    upsert_position({"id": "p3", "base": "AAA", "status": "open", "mode": "demo"})
    m = compute_metrics()
    assert m["realized_net_pnl_usd"]["n"] == 2
    assert m["realized_net_pnl_usd"]["total"] == pytest.approx(18.5)


# ── positions mirror sync (Phase E acceptance: operator sees everything) ───


def test_sync_positions_repairs_mirror(tmp_path) -> None:
    ledger = tmp_path / "ledger.json"
    ledger.write_text(json.dumps([
        {"id": "p1", "base": "ERA", "status": "open", "state": "hedged",
         "long_venue": "aster", "short_venue": "bybit", "trade_usd": 500.0,
         "opened_at": int(time.time() * 1000)},
    ]), encoding="utf-8")
    # stale row in the mirror (position closed elsewhere / deleted manually)
    upsert_position({"id": "ghost", "base": "OLD", "status": "open"})
    assert sync_positions(ledger) == 1
    with sqlite3.connect(str(tmp_path / "state.db")) as conn:
        ids = {r[0] for r in conn.execute("SELECT id FROM positions").fetchall()}
    assert ids == {"p1"}  # ghost removed — the ledger file is the truth
    # empty ledger → mirror emptied
    ledger.write_text("[]", encoding="utf-8")
    assert sync_positions(ledger) == 0
    # unreadable ledger → best-effort 0, no exception
    ledger.write_text("{broken", encoding="utf-8")
    assert sync_positions(ledger) == 0


def test_persistence_never_raises(tmp_path) -> None:
    # a directory where the DB file should be → every writer fails silently
    broken = tmp_path / "state.db"
    broken.mkdir()
    original = pers._db_file
    pers._db_file = broken  # simulate the worst case
    try:
        record_event("x")
        upsert_intent({"intent_id": "i", "state": "intent_created"})
        record_order(mode="real", position_id="p", venue="v", base="B",
                     trade_type="open_long", client_oid="c", state="filled")
        upsert_position({"id": "p"})
        assert sync_positions(tmp_path / "missing.json") == 0
    finally:
        pers._db_file = original
