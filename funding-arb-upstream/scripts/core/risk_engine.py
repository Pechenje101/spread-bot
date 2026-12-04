#!/usr/bin/env python3
"""Pre-trade risk engine — report v3 §8 / Phase D.

An independent module called BEFORE every entry decision (open). It never
sends orders and never mutates the ledger: it reads the ledger, the kill
switch and its own breaker counters, then returns a decision with
human-readable reasons that land in the runner journal (audit trail).

Runtime limits (§8.2) live in cfg["riskManagement"]; every field is optional
with a documented default. The engine is fail-closed: an unreadable ledger
blocks entries (we do not risk on top of an unknown book of positions).

Circuit breakers (§8.3) implemented here:
  - N unknown orders (pending intents) >= max_unknown_orders
  - API error rate: >= max_api_errors inside the sliding window → block
    (counters are shared across processes via a small JSON state file and are
    reported by botctl status)
  - daily realized loss <= -max_loss_per_day (and per-symbol variant)
  - kill switch active (core/kill_switch.py — botctl halt)
Exposure limits (§8.1):
  - max open pairs (independent of the strategy's maxConcurrentPairs; the
    effective cap is the min of the two — defense in depth)
  - max total notional, per-venue notional, per-symbol notional, single leg
  - expected slippage from the signal (VWAP worst vs entry price)
  - NO unresolved ledger state (naked/skewed/legs_unverified) and no adverse
    recovery outcome (position_exists/manual_review) on the symbol — §6.3
  - signal latency: a signal older than max_signal_age_sec is rejected
  - optional margin reserve probe (caller-supplied, fail-closed)
Entry is allowed only when NOTHING is violated (report §6.3: new entries are
blocked by ANY unresolved state).
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.file_lock import lock_exclusive, unlock  # noqa: E402

DATA_DIR = SCRIPTS_DIR / "data" / "spread-convergence"
BREAKER_STATE_PATH = DATA_DIR / "risk_state.json"

_API_ERROR_WINDOW_SEC = 600.0  # sliding window for the API-error breaker


# ── Limits (§8.2) ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class RiskLimits:
    max_open_pairs: int = 8
    max_total_notional_usd: float = 8000.0
    max_venue_notional_usd: float = 4000.0
    max_symbol_notional_usd: float = 2000.0
    max_single_leg_notional_usd: float = 1000.0
    max_loss_per_day_usd: float = 50.0
    max_loss_per_symbol_day_usd: float = 25.0
    max_unknown_orders: int = 3
    max_api_errors: int = 20
    max_slippage_bps: float = 50.0
    api_error_window_sec: float = _API_ERROR_WINDOW_SEC
    max_signal_age_sec: float = 15.0
    margin_check_enabled: bool = False
    margin_reserve_buffer_pct: float = 25.0


def limits_from_cfg(cfg: dict[str, Any] | None) -> RiskLimits:
    rm = (cfg or {}).get("riskManagement") or {}

    def _f(key: str, default: float) -> float:
        try:
            v = float(rm.get(key, default))
            return v if v > 0 else default
        except Exception:
            return default

    def _i(key: str, default: int) -> int:
        try:
            v = int(rm.get(key, default))
            return v if v > 0 else default
        except Exception:
            return default

    def _b(key: str, default: bool) -> bool:
        v = rm.get(key, default)
        try:
            return bool(int(v)) if isinstance(v, (int, float)) else bool(v)
        except Exception:
            return default

    return RiskLimits(
        max_open_pairs=_i("maxOpenPairs", 8),
        max_total_notional_usd=_f("maxTotalNotionalUsd", 8000.0),
        max_venue_notional_usd=_f("maxVenueNotionalUsd", 4000.0),
        max_symbol_notional_usd=_f("maxSymbolNotionalUsd", 2000.0),
        max_single_leg_notional_usd=_f("maxSingleLegNotionalUsd", 1000.0),
        max_loss_per_day_usd=_f("maxLossPerDayUsd", 50.0),
        max_loss_per_symbol_day_usd=_f("maxLossPerSymbolDayUsd", 25.0),
        max_unknown_orders=_i("maxUnknownOrders", 3),
        max_api_errors=_i("maxApiErrors", 20),
        max_slippage_bps=_f("maxSlippageBps", 50.0),
        api_error_window_sec=_f("apiErrorWindowSec", _API_ERROR_WINDOW_SEC),
        max_signal_age_sec=_f("maxSignalAgeSec", 15.0),
        margin_check_enabled=_b("marginCheck", False),
        margin_reserve_buffer_pct=_f("marginReserveBufferPct", 25.0),
    )


# ── Breaker state (shared JSON file) ────────────────────────────────────────
#
# The file is updated read-modify-write under an exclusive lock
# (core/file_lock.py) and replaced atomically (tmp + os.replace), so two
# writers — threads or processes — never lose each other's errors and a reader
# never sees a half-written file. The old lock-free version did lose them:
# two writers recording 50 errors each left 1 entry in the file, i.e. the
# §8.3 breaker was fed a small fraction of the real error count.
#
# Read side is fail-closed: a missing or empty file is a fresh state, but a
# file that exists and cannot be parsed raises BreakerStateUnreadable, and
# pre_trade_check then blocks entries instead of reading "0 errors".
#
# Write side is fail-safe: note_api_error() is called from exception handlers
# and must never raise. If the state cannot be persisted (disk full, lock
# unavailable, corrupt file kept as evidence) the error is flagged in
# breaker_persist_error() and counted in memory; pre_trade_check adds that
# count to the breaker tally for as long as this process lives.


class BreakerStateUnreadable(RuntimeError):
    """The shared breaker state exists but cannot be read or parsed."""


# API errors this process could not persist (timestamps), and the last reason.
_UNPERSISTED_ERRORS: list[float] = []
_UNPERSISTED_LOCK = threading.Lock()
_PERSIST_ERROR: str | None = None


def reset_unpersisted_api_errors() -> None:
    """Forget the in-process fallback counter (used by the test isolation fixture)."""
    global _PERSIST_ERROR
    with _UNPERSISTED_LOCK:
        _UNPERSISTED_ERRORS.clear()
        _PERSIST_ERROR = None


def unpersisted_api_errors(window_sec: float = _API_ERROR_WINDOW_SEC) -> list[float]:
    """Timestamps of API errors recorded in memory inside the window."""
    cutoff = time.time() - window_sec
    with _UNPERSISTED_LOCK:
        return [ts for ts in _UNPERSISTED_ERRORS if ts >= cutoff]


def breaker_persist_error() -> str | None:
    """Why the last attempt to persist an API error failed; None when it did not."""
    return _PERSIST_ERROR


def _note_persist_failure(error: BaseException, ts: float) -> None:
    global _PERSIST_ERROR
    with _UNPERSISTED_LOCK:
        _UNPERSISTED_ERRORS.append(ts)
        # keep some history, like the file does
        keep_from = ts - _API_ERROR_WINDOW_SEC * 4
        _UNPERSISTED_ERRORS[:] = [t for t in _UNPERSISTED_ERRORS if t >= keep_from]
        _PERSIST_ERROR = f"{type(error).__name__}: {error}"[:160]


def _load_breaker_state() -> dict[str, Any]:
    """Read the shared state. Missing/empty file = fresh state; anything that
    exists but cannot be parsed raises BreakerStateUnreadable."""
    try:
        raw = BREAKER_STATE_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"api_errors": []}
    except OSError as e:
        raise BreakerStateUnreadable(
            f"{BREAKER_STATE_PATH.name}: cannot read ({type(e).__name__}: {e})"
        ) from e
    if not raw.strip():
        return {"api_errors": []}
    try:
        state = json.loads(raw)
    except ValueError as e:
        raise BreakerStateUnreadable(
            f"{BREAKER_STATE_PATH.name}: corrupt JSON ({type(e).__name__})"
        ) from e
    if not isinstance(state, dict) or not isinstance(state.get("api_errors", []), list):
        raise BreakerStateUnreadable(
            f"{BREAKER_STATE_PATH.name}: unexpected structure "
            "(expected an object with an api_errors list)"
        )
    return state


def _save_breaker_state(state: dict[str, Any]) -> None:
    """Persist the state atomically. Raises on failure — the caller decides."""
    path = Path(BREAKER_STATE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


@contextmanager
def _breaker_locked():
    """Hold the exclusive lock on the breaker state for one read-modify-write."""
    lock_path = Path(BREAKER_STATE_PATH).with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = open(lock_path, "w")
    try:
        lock_exclusive(fd)
        yield
    finally:
        unlock(fd)
        fd.close()


def note_api_error(source: str = "", detail: str = "") -> None:
    """Record an API error for the §8.3 error-rate circuit breaker.

    Never raises: callers invoke it from their own exception handlers. An
    error that cannot be persisted is counted in memory (see the block
    comment above) and reported through breaker_persist_error().
    """
    now = time.time()
    try:
        with _breaker_locked():
            state = _load_breaker_state()
            errors = [e for e in state.get("api_errors", []) if isinstance(e, dict)]
            errors.append({"ts": now, "source": str(source)[:40],
                           "detail": str(detail)[:120]})
            cutoff = now - _API_ERROR_WINDOW_SEC * 4  # keep some history
            state["api_errors"] = [e for e in errors if float(e.get("ts", 0)) >= cutoff]
            _save_breaker_state(state)
    except Exception as e:
        _note_persist_failure(e, now)


def api_errors_in_window(window_sec: float = _API_ERROR_WINDOW_SEC) -> list[dict[str, Any]]:
    """API errors recorded in the shared state inside the window.

    Raises BreakerStateUnreadable when the state cannot be parsed: the caller
    must treat that as an unknown error count, never as zero.
    """
    state = _load_breaker_state()
    cutoff = time.time() - window_sec
    return [e for e in state.get("api_errors", [])
            if isinstance(e, dict) and float(e.get("ts", 0)) >= cutoff]


def _load_ledger_strict(path: Path) -> list[dict[str, Any]] | None:
    """Strict ledger read for the risk gate. None = unreadable (fail-closed).

    The shared loader (load_pure_futures_positions) tolerates corruption so a
    bad file never crashes the trading loop — but the RISK ENGINE must not
    treat an unreadable ledger as "no positions" (that would approve entries
    on top of unknown exposure). Missing file = fresh install = [].
    """
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return []
    except Exception:
        return None
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    return data


# ── Daily realized PnL (§8.2 max_loss_per_day accounting) ──────────────────


def _position_realized_pnl(pos: dict[str, Any]) -> float | None:
    """Best-available realized net PnL of ONE closed position, USD.

    demo ledger: exact net_pnl_usd from the demo accounting.
    real ledger: capture_pct (entry−exit executable spread) minus the
    round-trip taker fees stored at entry — the same estimator the watcher
    uses for net-loss transparency. Funding is NOT included (close-time
    estimate); this is a risk limit, not an accounting report.
    """
    ci = pos.get("close_info") or {}
    try:
        net = ci.get("net_pnl_usd")
        if net is not None:
            return float(net)
        capture = float(ci.get("capture_pct", 0) or 0)
        trade_usd = float(pos.get("trade_usd", 0) or 0)
        rt_fee = float((pos.get("signal") or {}).get("roundtrip_fee_pct", 0) or 0)
        if trade_usd <= 0:
            return None
        return (capture - rt_fee) / 100.0 * trade_usd
    except Exception:
        return None


def daily_realized_pnl(
    positions: list[dict[str, Any]], *, day: str | None = None, base: str | None = None
) -> float:
    """Sum of realized net PnL over positions closed on `day` (UTC YYYY-MM-DD).

    Only NEGATIVE contributions matter for the loss breaker, but the full sum
    is returned so botctl status can display it.
    """
    day = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    total = 0.0
    for p in positions:
        if p.get("status") != "closed":
            continue
        closed_at = float(p.get("closed_at", 0) or 0)
        if closed_at <= 0:
            continue
        day_str = datetime.fromtimestamp(closed_at / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
        if day_str != day:
            continue
        if base and str(p.get("base", "")).upper() != base.upper():
            continue
        pnl = _position_realized_pnl(p)
        if pnl is not None:
            total += pnl
    return total


# ── Exposure snapshot (§8.1) ───────────────────────────────────────────────


@dataclass
class Exposure:
    open_pairs: int = 0
    total_notional: float = 0.0
    venue_notional: dict[str, float] = field(default_factory=dict)
    symbol_notional: dict[str, float] = field(default_factory=dict)
    states: dict[str, int] = field(default_factory=dict)


def exposure_snapshot(positions: list[dict[str, Any]]) -> Exposure:
    """Aggregate the open ledger into the exposure numbers the engine checks.

    Per-venue notional counts BOTH legs (long venue and short venue each carry
    the pair's notional exposure on that exchange).
    """
    exp = Exposure()
    for p in positions:
        if p.get("status") != "open":
            continue
        exp.open_pairs += 1
        notional = float(p.get("trade_usd", 0) or 0)
        exp.total_notional += notional
        for key in ("long_venue", "short_venue"):
            v = str(p.get(key, "")).lower()
            if v:
                exp.venue_notional[v] = exp.venue_notional.get(v, 0.0) + notional
        sym = str(p.get("base", "")).upper()
        exp.symbol_notional[sym] = exp.symbol_notional.get(sym, 0.0) + notional
        st = str(p.get("state", "") or ("hedged" if p.get("status") == "open" else ""))
        exp.states[st] = exp.states.get(st, 0) + 1
    return exp


# ── Expected slippage from the signal (§8.1) ───────────────────────────────


def _expected_slippage_bps(signal: dict[str, Any] | None) -> float | None:
    """Worst-book-level VWAP vs the entry price, in bps, worst leg wins.

    The signal layer stores per-leg entry (top-of-book executable) and worst
    (full-size VWAP) prices — the gap IS the expected slippage of a taker
    open. Returns None when the signal lacks the fields.
    """
    if not signal:
        return None
    worst = 0.0
    try:
        for leg in ("long", "short"):
            entry = float(signal.get(f"{leg}_entry_price") or 0)
            leg_worst = float(signal.get(f"{leg}_worst_price") or 0)
            if entry > 0 and leg_worst > 0:
                worst = max(worst, abs(leg_worst - entry) / entry * 10000.0)
    except Exception:
        return None
    return worst if worst > 0 else None


# ── The decision ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class RiskCheckResult:
    approved: bool
    reasons: list[str]
    details: dict[str, Any] = field(default_factory=dict)


def pre_trade_check(
    cfg: dict[str, Any] | None,
    *,
    base: str,
    trade_usd: float,
    mode: str,
    signal: dict[str, Any] | None = None,
    positions: list[dict[str, Any]] | None = None,
    venues: tuple[str, ...] | list[str] = (),
    ledger_path: Path | None = None,
    margin_probe: Any | None = None,
) -> RiskCheckResult:
    """§8.1 pre-trade gate. Returns approved=False with reasons on ANY violation.

    `positions` lets the caller pass the ledger snapshot (avoids a re-read);
    otherwise it is loaded from `ledger_path` (default: the demo/real ledger
    for `mode`). Fail-closed: an unreadable ledger blocks the entry.

    `margin_probe`, when given, is a caller-supplied callable
    (`probe(venue_id) -> free margin USD or None`) run for BOTH legs when
    `riskManagement.marginCheck` is on. The engine itself stays offline: the
    probe is executed, not owned. A probe error/None is fail-closed.
    """
    from core.kill_switch import is_halted
    from core.trading_mode import ledger_path_for
    from execution.intent_journal import adverse_intents, pending_intents

    limits = limits_from_cfg(cfg)
    reasons: list[str] = []
    details: dict[str, Any] = {}

    # 0) Kill switch (§13.3) — the strongest gate.
    halt = is_halted()
    details["kill_switch"] = bool(halt)
    if halt:
        reasons.append(
            f"kill switch active since {halt.get('since', '?')}: {halt.get('reason', '')}"
        )

    # 1) Ledger snapshot — fail-closed on read errors.
    if positions is None:
        path = ledger_path or ledger_path_for(mode)
        positions = _load_ledger_strict(path)
        if positions is None:
            return RiskCheckResult(
                False,
                [f"ledger unreadable ({path.name}) — fail-closed"],
                {"ledger_path": str(path)},
            )

    exp = exposure_snapshot(positions or [])
    details["exposure"] = {
        "open_pairs": exp.open_pairs,
        "total_notional": round(exp.total_notional, 2),
        "venue_notional": {k: round(v, 2) for k, v in exp.venue_notional.items()},
        "states": exp.states,
    }

    # 2) Exposure limits (§8.1 / §8.2).
    sym = str(base).upper()
    if exp.open_pairs + 1 > limits.max_open_pairs:
        reasons.append(
            f"max_open_pairs {limits.max_open_pairs} would be exceeded "
            f"(open={exp.open_pairs})"
        )
    if exp.total_notional + trade_usd > limits.max_total_notional_usd:
        reasons.append(
            f"max_total_notional {limits.max_total_notional_usd} would be exceeded "
            f"(open={exp.total_notional:.0f} + {trade_usd:.0f})"
        )
    for v in venues:
        vn = exp.venue_notional.get(str(v).lower(), 0.0) + trade_usd
        if vn > limits.max_venue_notional_usd:
            reasons.append(
                f"max_venue_notional {limits.max_venue_notional_usd} would be exceeded "
                f"on {v} ({vn:.0f})"
            )
    sn = exp.symbol_notional.get(sym, 0.0) + trade_usd
    if sn > limits.max_symbol_notional_usd:
        reasons.append(
            f"max_symbol_notional {limits.max_symbol_notional_usd} would be exceeded "
            f"on {sym} ({sn:.0f})"
        )
    if trade_usd > limits.max_single_leg_notional_usd:
        reasons.append(
            f"single leg {trade_usd:.0f} > max_single_leg_notional "
            f"{limits.max_single_leg_notional_usd}"
        )

    # 2b) Unresolved ledger states (§8.1 "no orphan/naked/skewed" + §6.3: ANY
    #     unresolved state blocks new entries). A naked/skewed/legs_unverified
    #     position means the hedge is broken — opening a NEW pair while one is
    #     unresolved doubles the exposure nobody is watching.
    unresolved = {k: v for k, v in exp.states.items() if k not in ("hedged", "")}
    details["unresolved_states"] = unresolved
    if unresolved:
        reasons.append(
            "unresolved ledger states present ("
            + ", ".join(f"{k}={v}" for k, v in sorted(unresolved.items()))
            + ") — resolve before new entries (§6.3)"
        )

    # 3) Daily loss breakers (§8.3).
    pnl_today = daily_realized_pnl(positions or [])
    details["pnl_today"] = round(pnl_today, 4)
    if pnl_today <= -limits.max_loss_per_day_usd:
        reasons.append(
            f"daily loss breaker: {pnl_today:.2f} USD <= -{limits.max_loss_per_day_usd}"
        )
    pnl_sym = daily_realized_pnl(positions or [], base=sym)
    if pnl_sym <= -limits.max_loss_per_symbol_day_usd:
        reasons.append(
            f"daily {sym} loss breaker: {pnl_sym:.2f} USD "
            f"<= -{limits.max_loss_per_symbol_day_usd}"
        )

    # 4) Unknown-order breaker (§8.3): too many unresolved intents.
    try:
        pending = pending_intents(mode=mode)
    except Exception as e:
        pending = []
        reasons.append(f"pending intents unreadable ({e}) — fail-closed")
    details["pending_intents"] = len(pending)
    if len(pending) >= limits.max_unknown_orders:
        reasons.append(
            f"unknown-order breaker: {len(pending)} pending intents "
            f">= max_unknown_orders {limits.max_unknown_orders}"
        )

    # 4b) Adverse recovery outcomes on THIS symbol (§6.3/§7.1): a resolved
    #     position_exists/manual_review intent means the venue may hold a
    #     position without a ledger entry — the operator must clear it via
    #     `botctl clear-intents` after verifying the venue.
    try:
        adverse = adverse_intents(mode=mode, base=sym)
    except Exception as e:
        adverse = []
        reasons.append(f"adverse intents unreadable ({e}) — fail-closed")
    details["adverse_intents"] = [str(a.get("intent_id", "")) for a in adverse]
    for a in adverse[:3]:
        reasons.append(
            f"unresolved recovery fact on {sym}: {a.get('intent_id')} "
            f"({a.get('outcome')}) — verify the venue, then `botctl clear-intents`"
        )

    # 4c) Signal latency (§8 latency limit): a signal computed too long ago no
    #     longer describes the book the order will hit. The runner stamps each
    #     signal with `sig_ts` at computation time; entries iterate AFTER the
    #     scan, so a stalled loop / huge watchlist cannot trade on stale data.
    if signal and limits.max_signal_age_sec > 0:
        sig_ts = float(signal.get("sig_ts") or 0)
        if sig_ts > 0:
            age = time.time() - sig_ts
            details["signal_age_sec"] = round(age, 2)
            if age > limits.max_signal_age_sec:
                reasons.append(
                    f"signal too old: {age:.1f}s > max_signal_age_sec "
                    f"{limits.max_signal_age_sec:.0f}s"
                )

    # 4d) Margin reserve (§8.1 "free margin with reserve buffer") — optional
    #     live probe supplied by the caller; fail-closed on error/None.
    if limits.margin_check_enabled and margin_probe is not None and venues:
        required = trade_usd * (1.0 + limits.margin_reserve_buffer_pct / 100.0)
        margin_state: dict[str, Any] = {"required_per_venue": round(required, 2)}
        for v in venues:
            try:
                raw = margin_probe(str(v))
            except Exception as e:
                reasons.append(f"margin probe failed on {v} ({e}) — fail-closed")
                continue
            try:
                free = float(raw) if raw is not None else None
            except Exception:
                free = None
            if free is None or free != free:  # None / NaN → unknown, fail-closed
                reasons.append(f"margin probe unavailable on {v} — fail-closed")
                continue
            margin_state[str(v)] = round(free, 2)
            if free < required:
                reasons.append(
                    f"insufficient free margin on {v}: {free:.2f} < required "
                    f"{required:.2f} (trade {trade_usd:.0f} + "
                    f"{limits.margin_reserve_buffer_pct:.0f}% reserve)"
                )
        details["margin"] = margin_state

    # 5) API error-rate breaker (§8.3). Fail-closed on an unreadable state, and
    #    API errors this process could not persist are added from memory —
    #    otherwise a full disk would silently disarm the breaker.
    try:
        api_errors = api_errors_in_window(limits.api_error_window_sec)
    except BreakerStateUnreadable as e:
        api_errors = []
        reasons.append(f"breaker state unreadable ({e}) — fail-closed")
    unpersisted = unpersisted_api_errors(limits.api_error_window_sec)
    api_error_count = len(api_errors) + len(unpersisted)
    details["api_errors_in_window"] = api_error_count
    if unpersisted:
        details["api_errors_unpersisted"] = len(unpersisted)
    if api_error_count >= limits.max_api_errors:
        reasons.append(
            f"API error breaker: {api_error_count} errors in "
            f"{limits.api_error_window_sec:.0f}s >= {limits.max_api_errors}"
        )

    # 6) Expected slippage (§8.1) — from the signal's own book data.
    slip = _expected_slippage_bps(signal)
    if slip is not None:
        details["expected_slippage_bps"] = round(slip, 1)
        if slip > limits.max_slippage_bps:
            reasons.append(
                f"expected slippage {slip:.1f} bps > max {limits.max_slippage_bps}"
            )

    return RiskCheckResult(not reasons, reasons, details)
