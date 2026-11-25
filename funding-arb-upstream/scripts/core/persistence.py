#!/usr/bin/env python3
"""SQLite persistence + event journal + metrics (report v3 §12 / Phase E).

Single-host pilot store (report §E.1: SQLite for single-host, PostgreSQL only
for multi-process). The JSONL files (ledger, intent journal) remain the
RECOVERY source of truth — battle-tested and append-only; SQLite is the
queryable MIRROR written best-effort at the same call sites:

    intents    — mirror of intent_journal (UNIQUE client_oid makes a
                 duplicate client id physically impossible, not just unlikely)
    orders     — one row per real order submission (normalized OrderResult)
    positions  — mirror of the JSON ledger (synced on every ledger save)
    events     — audit journal of every position/intent/switch change (§13.1)

Everything here is best-effort: observability must never break trading — any
DB error is swallowed after recording nothing (the JSONL paths keep working).

`_db_file` is resolved at CALL time so tests can redirect it by monkeypatching
the module attribute (same pattern as intent_journal._journal_file).
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

DEFAULT_DB = SCRIPTS_DIR / "data" / "spread-convergence" / "state.db"

_db_file: Path = DEFAULT_DB

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms        INTEGER NOT NULL,
    kind         TEXT NOT NULL,
    mode         TEXT,
    position_id  TEXT,
    intent_id    TEXT,
    venue        TEXT,
    base         TEXT,
    detail       TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_kind_ts ON events(kind, ts_ms);
CREATE INDEX IF NOT EXISTS idx_events_position ON events(position_id);

CREATE TABLE IF NOT EXISTS intents (
    intent_id     TEXT PRIMARY KEY,
    ts_created_ms INTEGER NOT NULL,
    ts_updated_ms INTEGER NOT NULL,
    mode          TEXT,
    position_id   TEXT,
    venue         TEXT,
    base          TEXT,
    trade_type    TEXT,
    client_oid    TEXT UNIQUE,
    qty           REAL,
    attempt       INTEGER,
    state         TEXT NOT NULL,
    outcome       TEXT,
    detail        TEXT
);
CREATE INDEX IF NOT EXISTS idx_intents_position ON intents(position_id);

CREATE TABLE IF NOT EXISTS orders (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms         INTEGER NOT NULL,
    mode          TEXT,
    position_id   TEXT,
    venue         TEXT,
    base          TEXT,
    trade_type    TEXT,
    client_oid    TEXT,
    state         TEXT NOT NULL,
    requested_qty REAL,
    executed_qty  REAL,
    average_price REAL,
    fee           REAL,
    reduce_only   INTEGER,
    exchange_ts_ms INTEGER,
    raw_status    TEXT,
    error         TEXT,
    detail        TEXT
);
CREATE INDEX IF NOT EXISTS idx_orders_position ON orders(position_id);

CREATE TABLE IF NOT EXISTS positions (
    id          TEXT PRIMARY KEY,
    mode        TEXT,
    base        TEXT,
    status      TEXT,
    state       TEXT,
    long_venue  TEXT,
    short_venue TEXT,
    trade_usd   REAL,
    entry_spread_pct REAL,
    opened_at_ms INTEGER,
    closed_at_ms INTEGER,
    updated_ms  INTEGER NOT NULL,
    snapshot    TEXT
);
"""


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_db_file), timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    _db_file.parent.mkdir(parents=True, exist_ok=True)
    conn.executescript(_SCHEMA)


# ── events (§13.1 audit journal) ────────────────────────────────────────────


def record_event(
    kind: str,
    *,
    mode: str | None = None,
    position_id: str | None = None,
    intent_id: str | None = None,
    venue: str | None = None,
    base: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """Append ONE audit event. Best-effort: never raises."""
    try:
        with _connect() as conn:
            _ensure_schema(conn)
            conn.execute(
                "INSERT INTO events (ts_ms, kind, mode, position_id, intent_id,"
                " venue, base, detail) VALUES (?,?,?,?,?,?,?,?)",
                (
                    int(time.time() * 1000),
                    str(kind)[:60],
                    mode,
                    position_id,
                    intent_id,
                    venue,
                    base,
                    json.dumps(detail, ensure_ascii=False) if detail else None,
                ),
            )
    except Exception:
        pass


# ── intents mirror (UNIQUE client_oid) ──────────────────────────────────────


def upsert_intent(intent: dict[str, Any]) -> None:
    """Mirror one intent transition (overlay row from the JSONL journal).

    Existing intent_id → UPDATE (state/outcome transitions). New intent_id →
    plain INSERT: a client_oid already held by a DIFFERENT intent fails the
    UNIQUE constraint — nothing is replaced or deleted, the JSONL journal
    stays authoritative, and the violation is recorded as a
    duplicate_client_oid audit event (fail-loud in the audit trail).
    """
    try:
        now = int(time.time() * 1000)
        ts_created = _ts_to_ms(intent.get("ts", ""), default=now)
        with _connect() as conn:
            _ensure_schema(conn)
            cur = conn.execute(
                "UPDATE intents SET ts_updated_ms=?, mode=?, position_id=?,"
                " venue=?, base=?, trade_type=?, client_oid=?, qty=?, attempt=?,"
                " state=?, outcome=?, detail=? WHERE intent_id=?",
                (
                    now,
                    intent.get("mode"),
                    intent.get("position_id"),
                    intent.get("venue"),
                    intent.get("base"),
                    intent.get("trade_type"),
                    intent.get("client_oid"),
                    _f(intent.get("qty")),
                    int(intent.get("attempt") or 1),
                    str(intent.get("state", "")),
                    intent.get("outcome"),
                    intent.get("detail"),
                    str(intent.get("intent_id", "")),
                ),
            )
            if cur.rowcount == 0:
                conn.execute(
                    "INSERT INTO intents (intent_id, ts_created_ms,"
                    " ts_updated_ms, mode, position_id, venue, base, trade_type,"
                    " client_oid, qty, attempt, state, outcome, detail)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        str(intent.get("intent_id", "")),
                        ts_created,
                        now,
                        intent.get("mode"),
                        intent.get("position_id"),
                        intent.get("venue"),
                        intent.get("base"),
                        intent.get("trade_type"),
                        intent.get("client_oid"),
                        _f(intent.get("qty")),
                        int(intent.get("attempt") or 1),
                        str(intent.get("state", "")),
                        intent.get("outcome"),
                        intent.get("detail"),
                    ),
                )
    except sqlite3.IntegrityError:
        # client_oid UNIQUE violation: a duplicate client id was about to
        # enter the mirror — audit it and keep the first intent untouched.
        _record_duplicate_client_oid(intent)
    except Exception:
        pass  # observability must never break the order path


def _record_duplicate_client_oid(intent: dict[str, Any]) -> None:
    try:
        existing = None
        try:
            with _connect() as conn:
                _ensure_schema(conn)
                row = conn.execute(
                    "SELECT intent_id FROM intents WHERE client_oid=? AND intent_id<>?",
                    (str(intent.get("client_oid")), str(intent.get("intent_id", ""))),
                ).fetchone()
                existing = row[0] if row else None
        except Exception:
            pass
        record_event(
            "duplicate_client_oid",
            mode=intent.get("mode"),
            intent_id=str(intent.get("intent_id", "")),
            venue=intent.get("venue"),
            base=intent.get("base"),
            detail={"client_oid": intent.get("client_oid"),
                    "existing_intent": existing,
                    "detail": "UNIQUE(client_oid) violation — insert skipped"},
        )
    except Exception:
        pass


def _ts_to_ms(ts: str, *, default: int) -> int:
    try:
        from datetime import datetime

        dt = datetime.fromisoformat(str(ts))
        return int(dt.timestamp() * 1000)
    except Exception:
        return default


def _f(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except Exception:
        return None


# ── orders (one row per real submission, normalized OrderResult) ────────────


def record_order(
    *,
    mode: str,
    position_id: str,
    venue: str,
    base: str,
    trade_type: str,
    client_oid: str,
    state: str,
    requested_qty: float | None = None,
    executed_qty: float | None = None,
    average_price: float | None = None,
    fee: float | None = None,
    reduce_only: bool = False,
    exchange_ts_ms: int | None = None,
    raw_status: str | None = None,
    error: str | None = None,
    detail: dict[str, Any] | None = None,
    ts_ms: int | None = None,
) -> None:
    """One orders row. `ts_ms` overrides the local submit time (backfill/tests);
    two legs can otherwise land in the same millisecond, which makes the
    first-leg-to-hedge metric undefined for that pair."""
    try:
        with _connect() as conn:
            _ensure_schema(conn)
            conn.execute(
                "INSERT INTO orders (ts_ms, mode, position_id, venue, base,"
                " trade_type, client_oid, state, requested_qty, executed_qty,"
                " average_price, fee, reduce_only, exchange_ts_ms, raw_status,"
                " error, detail) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    int(ts_ms or time.time() * 1000),
                    mode,
                    position_id,
                    venue,
                    base,
                    trade_type,
                    client_oid or None,
                    str(state)[:20],
                    requested_qty,
                    executed_qty,
                    average_price,
                    fee,
                    1 if reduce_only else 0,
                    exchange_ts_ms,
                    raw_status,
                    error,
                    json.dumps(detail, ensure_ascii=False) if detail else None,
                ),
            )
    except Exception:
        pass


# ── positions mirror (synced from the JSON ledger) ──────────────────────────


def upsert_position(row: dict[str, Any]) -> None:
    """Mirror ONE ledger row (idempotent REPLACE by id). Best-effort."""
    try:
        with _connect() as conn:
            _ensure_schema(conn)
            conn.execute(
                "INSERT OR REPLACE INTO positions (id, mode, base, status,"
                " state, long_venue, short_venue, trade_usd, entry_spread_pct,"
                " opened_at_ms, closed_at_ms, updated_ms, snapshot)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    str(row.get("id", "")),
                    row.get("mode"),
                    row.get("base"),
                    row.get("status"),
                    row.get("state"),
                    row.get("long_venue"),
                    row.get("short_venue"),
                    _f(row.get("trade_usd")),
                    _f(row.get("entry_spread_pct")),
                    int(row.get("opened_at") or 0) or None,
                    int(row.get("closed_at") or 0) or None,
                    int(time.time() * 1000),
                    json.dumps(row, ensure_ascii=False),
                ),
            )
    except Exception:
        pass


def sync_positions(ledger_path: Path) -> int:
    """Mirror the WHOLE JSON ledger into the positions table.

    Repair path + the per-save hook target: rows absent from the ledger are
    deleted from the mirror (the ledger file IS the source of truth).
    Returns the mirrored row count (0 on any error — best-effort).
    """
    try:
        rows = json.loads(ledger_path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            return 0
        with _connect() as conn:
            _ensure_schema(conn)
            ids = set()
            for row in rows:
                pid = str(row.get("id", ""))
                if not pid:
                    continue
                ids.add(pid)
                upsert_position(row)
            placeholders = ",".join("?" for _ in ids)
            if ids:
                conn.execute(
                    f"DELETE FROM positions WHERE id NOT IN ({placeholders})",
                    tuple(sorted(ids)),
                )
            else:
                conn.execute("DELETE FROM positions")
            return len(ids)
    except Exception:
        return 0


# ── §13.2 metrics (SQL over the mirror; best-effort, None = not available) ──


def _percentile(sorted_vals: list[float], q: float) -> float | None:
    """Linear-interpolation percentile (standard numpy definition)."""
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = q * (len(sorted_vals) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def compute_metrics() -> dict[str, Any]:
    """§13.2 metrics from the mirror. Absent data → key omitted (operator sees
    only metrics that actually have observations)."""
    out: dict[str, Any] = {}
    try:
        with _connect() as conn:
            _ensure_schema(conn)

            # order-state mix → partial/unknown ratios
            counts = dict(conn.execute(
                "SELECT state, COUNT(*) FROM orders GROUP BY state"
            ).fetchall())
            terminal = (counts.get("filled", 0) + counts.get("partial", 0))
            if terminal:
                out["partial_fill_ratio"] = round(counts.get("partial", 0) / terminal, 4)
            total_orders = sum(counts.values())
            if total_orders:
                out["unknown_order_ratio"] = round(counts.get("unknown", 0) / total_orders, 4)
                out["orders_total"] = total_orders
                out["orders_by_state"] = counts

            # submit-to-fill latency: exchange fill ts − local submit ts
            gaps = [r[0] for r in conn.execute(
                "SELECT exchange_ts_ms - ts_ms FROM orders"
                " WHERE exchange_ts_ms IS NOT NULL AND exchange_ts_ms > ts_ms"
            ).fetchall()]
            gaps.sort()
            if gaps:
                out["submit_to_fill_ms"] = {
                    "n": len(gaps), "p50": round(_percentile(gaps, 0.5), 0),
                    "p95": round(_percentile(gaps, 0.95), 0),
                }

            # first-leg-to-hedge: open_short.ts − open_long.ts per position
            rows = conn.execute(
                "SELECT position_id,"
                " MAX(CASE WHEN trade_type='open_long' THEN ts_ms END),"
                " MAX(CASE WHEN trade_type='open_short' THEN ts_ms END)"
                " FROM orders WHERE trade_type IN ('open_long','open_short')"
                " GROUP BY position_id"
            ).fetchall()
            hedge_gaps = sorted(
                float(r[2] - r[1]) for r in rows if r[1] and r[2] and r[2] > r[1]
            )
            if hedge_gaps:
                out["first_leg_to_hedge_ms"] = {
                    "n": len(hedge_gaps), "p50": round(_percentile(hedge_gaps, 0.5), 0),
                    "p95": round(_percentile(hedge_gaps, 0.95), 0),
                }

            # signal-to-submit: sig_ts (float seconds) stamped into orders.detail;
            # multiply BEFORE any integer cast — truncating the fractional
            # second would jitter the gap by up to 1000ms
            sig_gaps = [r[0] for r in conn.execute(
                "SELECT ts_ms - json_extract(detail,'$.sig_ts') * 1000.0"
                " FROM orders"
                " WHERE detail IS NOT NULL"
                "   AND json_extract(detail,'$.sig_ts') IS NOT NULL"
                "   AND json_extract(detail,'$.sig_ts') > 0"
                "   AND ts_ms > json_extract(detail,'$.sig_ts') * 1000.0"
            ).fetchall()]
            sig_gaps.sort()
            if sig_gaps:
                out["signal_to_submit_ms"] = {
                    "n": len(sig_gaps), "p50": round(_percentile(sig_gaps, 0.5), 0),
                    "p95": round(_percentile(sig_gaps, 0.95), 0),
                }

            # rollback success ratio (§13.1 events)
            ev = dict(conn.execute(
                "SELECT kind, COUNT(*) FROM events WHERE kind LIKE 'rollback%'"
                " GROUP BY kind"
            ).fetchall())
            started = ev.get("rollback_started", 0)
            verified = ev.get("rollback_verified", 0)
            if started:
                out["rollback_success_ratio"] = round(verified / started, 4)

            # reconciliation mismatch rate
            rec = dict(conn.execute(
                "SELECT kind, COUNT(*) FROM events WHERE kind LIKE 'reconciliation%'"
                " GROUP BY kind"
            ).fetchall())
            findings = rec.get("reconciliation_started", 0)
            mismatches = (rec.get("reconciliation_mismatch", 0)
                          + rec.get("reconciliation_failed", 0))
            if findings:
                out["reconciliation_mismatch_rate"] = round(mismatches / findings, 4)

            # realized net PnL (positions mirror; demo exact, real estimator)
            pnls = []
            for (snap,) in conn.execute(
                "SELECT snapshot FROM positions WHERE status='closed'"
                " AND snapshot IS NOT NULL"
            ).fetchall():
                try:
                    p = json.loads(snap)
                    ci = p.get("close_info") or {}
                    net = ci.get("net_pnl_usd")
                    if net is None:
                        capture = float(ci.get("capture_pct", 0) or 0)
                        trade_usd = float(p.get("trade_usd", 0) or 0)
                        rt = float((p.get("signal") or {}).get("roundtrip_fee_pct", 0) or 0)
                        net = (capture - rt) / 100.0 * trade_usd if trade_usd > 0 else None
                    if net is not None:
                        pnls.append(float(net))
                except Exception:
                    continue
            if pnls:
                out["realized_net_pnl_usd"] = {
                    "n": len(pnls), "total": round(sum(pnls), 4),
                    "min": round(min(pnls), 4), "max": round(max(pnls), 4),
                }

            # actual vs configured taker fees (§13.2): real fills carry the
            # venue-commissioned fee in orders.fee; the estimate is the static
            # futures taker rate × executed notional. Demo orders have no fee
            # → the metric only appears when real fee observations exist.
            fee_rows = conn.execute(
                "SELECT venue, executed_qty, average_price, fee FROM orders"
                " WHERE fee IS NOT NULL AND fee > 0 AND executed_qty IS NOT NULL"
                " AND average_price IS NOT NULL AND executed_qty > 0"
                " AND average_price > 0"
            ).fetchall()
            if fee_rows:
                try:
                    from core.fee_providers import DEFAULT_TAKER_PCT, FUTURES_TAKER_FEE_PCT

                    act_total = est_total = 0.0
                    for venue, ex_qty, avg_px, fee in fee_rows:
                        v = str(venue or "").lower()
                        rate_pct = FUTURES_TAKER_FEE_PCT.get(
                            v, DEFAULT_TAKER_PCT.get(v, 0.06))
                        notional = float(ex_qty) * float(avg_px)
                        est = notional * float(rate_pct) / 100.0
                        act_total += float(fee)
                        est_total += est
                    if est_total > 0:
                        out["fee_deviation"] = {
                            "n_orders": len(fee_rows),
                            "actual_usd": round(act_total, 4),
                            "estimated_usd": round(est_total, 4),
                            "ratio": round(act_total / est_total, 4)
                            if est_total > 0 else None,
                        }
                except Exception:
                    pass
    except Exception as e:
        out["metrics_error"] = str(e)[:200]
    return out


def api_error_rate(window_sec: float = 86400.0) -> int | None:
    """API errors in the window from the shared breaker state file."""
    try:
        from core.risk_engine import BREAKER_STATE_PATH

        state = json.loads(BREAKER_STATE_PATH.read_text(encoding="utf-8"))
        cutoff = time.time() - window_sec
        return sum(1 for e in state.get("api_errors", [])
                   if isinstance(e, dict) and float(e.get("ts", 0)) >= cutoff)
    except Exception:
        return None
