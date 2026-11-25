#!/usr/bin/env python3
"""Spread Watcher — daemon monitoring spread_convergence positions.

Responsibilities:
  1. Convergence exit: auto-close when the executable exit spread
     (bid/ask based) <= exit_threshold_pct
  2. Optional stop-loss: force-close when the spread widens beyond
     entry_spread + stop_loss_widen_pct (0 = disabled)
  3. Optional max holding time: force-close after max_hold_minutes (0 = disabled)
  4. Rebalance: trim the oversized leg when quantities mismatch
     (partial liquidation / ADL); auto_rebalance=false → alert only
  5. Single-leg liquidation detection: when one leg disappeared,
     immediately close the other

Difference from the runner:
  - Runner: periodic scan → decide → execute loop (open + close)
  - Watcher: pure monitoring process (exit / hedge / alert only), suitable
    as a systemd daemon; safe to run alongside the runner (shared file lock)

Usage:
  python3 scripts/execution/spread_watcher.py \
    --config templates/config.spread_convergence.json

  python3 scripts/execution/spread_watcher.py \
    --config templates/config.spread_convergence.json --interval 15 --verbose
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.notify import send_notification  # noqa: E402
from core.credentials import ensure_env  # noqa: E402
from core.kill_switch import is_halted  # noqa: E402
from core.risk_engine import note_api_error  # noqa: E402
from core.strategy_lock import LockBusy, execution_lock  # noqa: E402
from core.trading_mode import MODE_DEMO, MODE_REAL, ledger_path_for, position_mode, resolve_mode  # noqa: E402
from execution.pure_futures_executor import (  # noqa: E402
    close_pure_futures_leg,
    load_pure_futures_positions,
    rebalance_pure_futures_pair,
)
from execution.spread_convergence_executor import (  # noqa: E402
    POSITIONS_PATH,
    close_spread_pair,
)
from market.parallel_fetch import run_io_parallel  # noqa: E402
from market.spread_signal import exit_decision  # noqa: E402
from market.settlement_schedule import next_settlement_ts  # noqa: E402
from market import ws_books  # noqa: E402

TZ = timezone(timedelta(hours=8))
WATCHER_LOG = SCRIPTS_DIR / "data" / "spread-convergence" / "watcher.jsonl"


def _append_log(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _ts_str() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def _log_event(event: str, payload: dict[str, Any], verbose: bool = False) -> None:
    payload = {"ts": _ts_str(), "event": event, **payload}
    _append_log(WATCHER_LOG, payload)
    if verbose:
        print(f"[{_ts_str()}] {event}: {json.dumps(payload, ensure_ascii=False)[:300]}")


def open_spread_positions(
    path: Path = POSITIONS_PATH, strategy: str = "spread_convergence"
) -> list[dict[str, Any]]:
    """Open positions of this strategy from the shared ledger."""
    return [
        p
        for p in load_pure_futures_positions(path)
        if p.get("status") == "open"
        and str(p.get("strategy", "spread_convergence")) == strategy
    ]


# ── Leg health (single-leg liquidation / ADL detection) ────────────────────


def _fetch_positions_from_venue(
    venue_id: str, quote: str = "USDT"
) -> list[dict[str, Any]] | None:
    """Fetch all current perp positions from exchange API.

    Returns None on failure (distinct from empty list): caller must skip leg
    checks on None, otherwise a query failure would be mistaken for
    "leg gone" and trigger a wrongful close.
    """
    from venues import get_venue

    try:
        v = get_venue({"venue": {"type": venue_id}})
        return v.fetch_futures_positions(quote)
    except Exception as e:
        print(f"[{_ts_str()}] {venue_id} fetch positions error: {e}", file=sys.stderr)
        return None


def _base_from_venue_symbol(sym: str, quote: str = "USDT") -> str:
    """Normalize a venue position symbol to the bare base for EXACT matching.

    Handles the real-world formats across the supported venues:
      'SOLUSDT' / 'SOL-USDT-SWAP' / 'SOLUSDTSWAP' / 'SOL.PERP' / 'SOL' → 'SOL'
    Prefix collisions are the point: 'SOLVUSDT' normalizes to 'SOLV' and must
    NOT match a SOL leg (the old startswith() matcher wrongly matched it).
    Returns '' for empty/invalid input (caller treats it as unknown).
    """
    s = re.sub(r"[^A-Z0-9]", "", str(sym).strip().upper())
    if not s:
        return ""
    for suf in ("SWAP", "PERP"):
        if s.endswith(suf) and len(s) > len(suf):
            s = s[: -len(suf)]
            break
    # strip the quote suffix: config quote first, then the common stables —
    # protects against a venue product quoted differently than cfg quote
    for q in (str(quote).strip().upper(), "USDT", "USDC", "USD"):
        if q and s.endswith(q) and len(s) > len(q):
            s = s[: -len(q)]
            break
    return s


def _leg_qty_from_snapshot(
    venue_positions: dict[str, list[dict[str, Any]] | None],
    venue_id: str,
    base: str,
    side: str,
    quote: str = "USDT",
) -> float | None:
    """Extract actual leg qty from a venue position snapshot; None = unknown.

    Exact match after normalization (see _base_from_venue_symbol): a similar
    ticker on the same venue (SOLVUSDT vs SOLUSDT) must never be mistaken for
    the position's leg — a wrong match hides a real single-leg incident,
    a wrong miss triggers a wrongful emergency close.
    """
    rows = venue_positions.get(venue_id)
    if rows is None:
        return None
    want = str(base).upper()
    for p in rows:
        sym_base = _base_from_venue_symbol(str(p.get("symbol", "")), quote)
        if sym_base == want and str(p.get("side", "")).lower() == side:
            return abs(float(p.get("qty", 0) or p.get("amount", 0)))
    return 0.0


def check_legs(
    pos: dict[str, Any],
    quote: str,
    venue_positions: dict[str, list[dict[str, Any]] | None],
) -> tuple[str, str]:
    """Detect a disappeared leg. Returns (state, detail).

    state ∈ {"ok", "leg_missing_long", "leg_missing_short", "both_missing", "unknown"}
    Only an API-confirmed empty/absent position counts as missing; a failed
    query (None) yields "unknown" and never triggers an emergency close.
    """
    base = str(pos.get("base", "")).upper()
    long_venue = str(pos.get("long_venue", ""))
    short_venue = str(pos.get("short_venue", ""))
    lq = _leg_qty_from_snapshot(venue_positions, long_venue, base, "long", quote)
    sq = _leg_qty_from_snapshot(venue_positions, short_venue, base, "short", quote)
    if lq is None or sq is None:
        return "unknown", "leg qty unavailable (API query failed) — skipping leg actions"
    if lq <= 0 and sq <= 0:
        return "both_missing", f"both legs gone: long@{long_venue}={lq}, short@{short_venue}={sq}"
    if lq <= 0:
        return "leg_missing_long", f"long leg gone: long@{long_venue}={lq}, short@{short_venue}={sq}"
    if sq <= 0:
        return "leg_missing_short", f"short leg gone: long@{long_venue}={lq}, short@{short_venue}={sq}"
    return "ok", f"legs ok: long={lq} short={sq}"


# ── Exit conditions ────────────────────────────────────────────────────────


def evaluate_position(
    pos: dict[str, Any],
    sc_cfg: dict[str, Any],
    quote: str,
) -> dict[str, Any]:
    """Evaluate all exit conditions for one open position.

    Priority: leg health > pre-settlement close > convergence > stop-loss >
    max-hold.
    Returns {action: close|rebalance|none|alert, reason, exit_sig?}
    """
    verbose: dict[str, Any] = {"action": "none", "reason": ""}
    base = str(pos.get("base", ""))

    # 0) Pre-settlement close: exit both legs shortly BEFORE a funding
    #    settlement of the configured venue, so the held position never
    #    crosses the settlement instant (funding is credited/debited to
    #    positions open AT that instant). Backtest-validated on DOOD/ERA:
    #    closing in the last 2 minutes before a Bybit settlement avoids the
    #    payment entirely (Bybit rates on new listings reach -2% per event).
    #    This check needs no order book, so it fires even when quotes are
    #    stale/unavailable — a time-critical close must not depend on the
    #    market-data path.
    pre_min = float(sc_cfg.get("preSettlementCloseMin", 0) or 0)
    pre_venue = str(sc_cfg.get("preSettlementVenue", "") or "").lower()
    if pre_min > 0 and pre_venue:
        nxt = next_settlement_ts(pre_venue, base, quote)
        if nxt:
            secs_left = (nxt - time.time() * 1000) / 1000.0
            if 0 < secs_left <= pre_min * 60.0:
                verbose["action"] = "close"
                verbose["reason"] = (
                    f"pre_funding_close: {pre_venue} settlement in {secs_left:.0f}s "
                    f"(<={pre_min:.0f} min) — close before funding settlement"
                )
                return verbose

    # 1) Convergence exit (executable bid/ask spread).
    exit_thr = float(sc_cfg.get("exitThresholdPct", 0.2))
    max_age = float(sc_cfg.get("maxQuoteAgeSec", 3.0))
    book_limit = int(sc_cfg.get("bookLimit", 50))
    esig = exit_decision(pos, exit_threshold_pct=exit_thr, quote=quote,
                         max_quote_age_sec=max_age, book_limit=book_limit)
    verbose["exit_sig"] = {k: v for k, v in esig.items() if k != "reason"}

    if esig.get("ok") and esig.get("close"):
        verbose["action"] = "close"
        reason = f"convergence: {esig['reason']}"
        # Net-loss transparency (review H1): a convergence close is expected
        # to be profitable; when the captured spread no longer covers the
        # round-trip fees stored at entry, mark it explicitly so the ledger,
        # the log and the Telegram alert cannot disguise a losing close as a
        # winning one. We still close — holding a converged position has no
        # edge — but the operator sees the truth.
        rt_fee = float((pos.get("signal") or {}).get("roundtrip_fee_pct", 0) or 0)
        cap = float(esig.get("capture_pct", 0) or 0)
        if rt_fee > 0 and cap - rt_fee < 0:
            reason += (
                f" [NET LOSS: capture {cap:.4f}% < roundtrip fees {rt_fee:.4f}%]"
            )
        verbose["reason"] = reason
        return verbose

    # 2) Stop-loss: spread widened beyond entry + allowed widening.
    sl = float(sc_cfg.get("stopLossWidenPct", 0.0) or 0.0)
    if sl > 0 and esig.get("ok"):
        entry_spread = float(pos.get("entry_spread_pct", 0.0) or 0.0)
        cur = float(esig.get("exit_spread_pct", 0.0))
        if cur >= entry_spread + sl:
            verbose["action"] = "close"
            verbose["reason"] = (
                f"stop_loss: exit_spread {cur:.4f}% >= entry {entry_spread:.4f}% + {sl:.4f}%"
            )
            return verbose

    # 3) Max holding time.
    mh = float(sc_cfg.get("maxHoldMinutes", 0.0) or 0.0)
    if mh > 0:
        opened_at = float(pos.get("opened_at", 0) or 0)
        if opened_at > 0:
            held_min = (time.time() * 1000 - opened_at) / 60000.0
            if held_min >= mh:
                verbose["action"] = "close"
                verbose["reason"] = f"max_hold: held {held_min:.1f} min >= {mh:.0f} min"
                return verbose

    # 4) Quantity skew → rebalance (trim oversized leg).
    skew_pct = float(sc_cfg.get("rebalanceSkewPct", 1.0) or 0.0)
    auto_rb = bool(sc_cfg.get("autoRebalance", False))
    if skew_pct > 0:
        lq = float(pos.get("long_qty", 0) or pos.get("qty", 0))
        sq = float(pos.get("short_qty", 0) or pos.get("qty", 0))
        ref = max(lq, sq)
        if ref > 0 and abs(lq - sq) / ref * 100.0 > skew_pct:
            if auto_rb:
                verbose["action"] = "rebalance"
                verbose["reason"] = f"qty skew {abs(lq - sq) / ref * 100:.2f}% > {skew_pct}%"
            else:
                verbose["action"] = "alert"
                verbose["reason"] = (
                    f"qty skew {abs(lq - sq) / ref * 100:.2f}% > {skew_pct}% "
                    f"(autoRebalance=false)"
                )
            return verbose

    verbose["reason"] = esig.get("reason", "") if esig.get("ok") else esig.get("reason", "")
    return verbose


# ── Main loop ──────────────────────────────────────────────────────────────


def watch_once(
    cfg: dict[str, Any],
    *,
    verbose: bool = False,
    positions_path: Path = POSITIONS_PATH,
) -> list[dict[str, Any]]:
    """One watcher cycle over all open spread-convergence positions."""
    sc = cfg.get("spreadConvergence") or {}
    quote = str(sc.get("quote") or cfg.get("cash", "USDT")).upper()
    check_legs_enabled = bool(sc.get("watcherCheckLegs", True))

    actions: list[dict[str, Any]] = []
    positions = open_spread_positions(positions_path)
    if not positions:
        return actions

    # Demo positions are virtual: no real orders exist on the exchanges, so
    # venue leg-health checks would false-trigger "both_missing" and wrongly
    # close them. Leg checks run for REAL positions only; demo positions go
    # straight to exit-condition evaluation (ledger-based skew check works).
    real_positions = [p for p in positions if position_mode(p) != MODE_DEMO]

    # Bulk-fetch exchange-side position snapshots once per cycle (leg health).
    venue_positions: dict[str, list[dict[str, Any]] | None] = {}
    if check_legs_enabled and real_positions:
        venue_ids = sorted(
            {str(p.get("long_venue", "")) for p in real_positions}
            | {str(p.get("short_venue", "")) for p in real_positions}
        )

        def _fetch(vid: str):
            return vid, _fetch_positions_from_venue(vid, quote)

        results = run_io_parallel(venue_ids, _fetch, max_workers=max(2, len(venue_ids)),
                                  swallow_errors=True)
        venue_positions = {vid: rows for vid, rows in results.items()}

    for pos in positions:
        pid = str(pos.get("id"))
        base = str(pos.get("base"))
        is_demo = position_mode(pos) == MODE_DEMO

        # 1) Leg health first (a missing leg is more urgent than an exit signal).
        if check_legs_enabled and not is_demo:
            state, detail = check_legs(pos, quote, venue_positions)
            if state in ("leg_missing_long", "leg_missing_short"):
                surviving = "short" if state == "leg_missing_long" else "long"
                send_notification(
                    "SPREAD PAIR SINGLE LEG GONE",
                    f"{pid} {base}: {detail} → closing surviving {surviving} leg",
                    cfg,
                )
                res = close_pure_futures_leg(
                    pid,
                    surviving,
                    quote=quote,
                    config=cfg,
                    positions_path=positions_path,
                    close_reason="other_leg_disappeared",
                )
                actions.append({"position_id": pid, "action": f"close_leg_{surviving}",
                                "result": res.to_dict()})
                _log_event("single_leg_close",
                           {"position_id": pid, "state": state, "detail": detail,
                            "result": res.to_dict()}, verbose)
                continue
            if state == "both_missing":
                # Nothing to close on the exchanges — mark closed to unblock the ledger.
                from execution.pure_futures_executor import _mark_closed

                _mark_closed(pid, {"exit_reason": "both_legs_disappeared"}, positions_path)
                actions.append({"position_id": pid, "action": "mark_closed", "result": None})
                _log_event("both_legs_gone", {"position_id": pid, "detail": detail}, verbose)
                continue
            # state in ("ok", "unknown") → keep evaluating

        # 2) Exit conditions (convergence / stop-loss / max-hold / skew).
        ev = evaluate_position(pos, sc, quote)
        if ev["action"] == "close":
            reason = ev["reason"]
            dry_run = bool(pos.get("dry_run", True))
            res = close_spread_pair(
                pid,
                dry_run=dry_run,
                quote=quote,
                config=cfg,
                positions_path=positions_path,
                exit_reason=reason.split(":")[0],
            )
            actions.append({"position_id": pid, "action": "close",
                            "reason": reason, "result": res.to_dict()})
            _log_event("close", {"position_id": pid, "reason": reason,
                                 "result": res.to_dict()}, verbose)
            if "[NET LOSS" in reason:
                send_notification(
                    "SPREAD PAIR CLOSED AT NET LOSS",
                    f"{pid} {base}: convergence close with capture below round-trip "
                    f"fees — {reason}",
                    cfg,
                )
            if not res.ok:
                send_notification(
                    "SPREAD PAIR CLOSE FAILED",
                    f"{pid} {base}: close failed ({res.state}) — {reason}",
                    cfg,
                )
        elif ev["action"] == "rebalance":
            # The rebalance sends real orders — serialize per symbol like
            # open/close do (review P1.2), so a runner cycle can't trade the
            # same coin under the rebalance. Demo positions skip the lock.
            if position_mode(pos) == MODE_DEMO:
                res = rebalance_pure_futures_pair(pid, config=cfg, positions_path=positions_path)
            else:
                try:
                    with execution_lock(base, mode=position_mode(pos)):
                        res = rebalance_pure_futures_pair(pid, config=cfg, positions_path=positions_path)
                except LockBusy as e:
                    _log_event("rebalance", {"position_id": pid, "error": str(e)}, verbose)
                    continue
            actions.append({"position_id": pid, "action": "rebalance", "result": res.to_dict()})
            _log_event("rebalance", {"position_id": pid, "reason": ev["reason"],
                                     "result": res.to_dict()}, verbose)
        elif ev["action"] == "alert":
            send_notification(
                "SPREAD PAIR QTY SKEW",
                f"{pid} {base}: {ev['reason']}",
                cfg,
            )
            _log_event("skew_alert", {"position_id": pid, "reason": ev["reason"]}, verbose)
        else:
            _log_event("hold", {"position_id": pid, "reason": ev["reason"],
                                "exit_spread_pct": (ev.get("exit_sig") or {}).get("exit_spread_pct")},
                       verbose)
    return actions


def main() -> None:
    ap = argparse.ArgumentParser(description="Spread-convergence position watcher")
    ap.add_argument("--config", required=True, help="path to config JSON")
    ap.add_argument("--interval", type=float, default=None,
                    help="polling interval in seconds (overrides config)")
    ap.add_argument("--once", action="store_true", help="run a single cycle and exit")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    sc = cfg.get("spreadConvergence") or {}
    # Credentials (review H3) — same contract as the runner: load stored
    # credentials into os.environ before any venue adapter reads them.
    ensure_env()
    # Follow the runner's mode resolution: a demo config must watch the demo
    # ledger, not the real one (review M1).
    mode = str(resolve_mode(cfg).get("mode", "demo"))
    positions_path = ledger_path_for(mode)
    interval = float(args.interval if args.interval is not None
                     else sc.get("pollIntervalSec", 10))

    print(f"[{_ts_str()}] spread watcher started: mode={mode.upper()} "
          f"ledger={positions_path.name} interval={interval}s "
          f"exitThreshold={sc.get('exitThresholdPct', 0.2)}% "
          f"stopLoss={'off' if not sc.get('stopLossWidenPct') else sc.get('stopLossWidenPct')}% "
          f"preSettlement={sc.get('preSettlementCloseMin', 0) or 0}min@"
          f"{sc.get('preSettlementVenue') or 'off'} "
          f"quotes={'ws' if sc.get('quoteStream', True) else 'rest'}")
    halt = is_halted()
    if halt:
        # Visibility only: the watcher performs exits/emergency closes, which
        # stay ALLOWED under halt (report §13.3) — new entries are blocked in
        # the runner's risk engine.
        print(f"[{_ts_str()}] KILL SWITCH ACTIVE: {halt.get('reason', '')} "
              f"(since {halt.get('since', '?')}) — entries blocked, exits still allowed",
              file=sys.stderr)
    # Real-mode startup: resolve leftover intents + verify open positions
    # against the venues BEFORE acting (review P1.3 / P1.7).
    if mode == MODE_REAL:
        try:
            from execution.intent_journal import recover_pending_intents
            from execution.reconcile import detect_orphans, reconcile_real_positions
            from venues import get_venue as _gv

            venue_map: dict[str, Any] = {}
            for v in (str(x).lower() for x in (sc.get("venues") or [])):
                try:
                    venue_map[v] = _gv({"venue": {"type": v}})
                except Exception:
                    pass
            quote = str(cfg.get("cash", "USDT") or "USDT").upper()
            recover_pending_intents(
                venue_map, quote=quote, mode=MODE_REAL,
                notify=lambda t, b: send_notification(t, b, cfg),
                log=lambda m: print(f"[{_ts_str()}] {m}", file=sys.stderr),
            )
            reconcile_real_positions(cfg, positions_path, verbose=args.verbose)
            detect_orphans(cfg, positions_path, quote=quote, verbose=args.verbose)
        except Exception as e:
            print(f"[{_ts_str()}] startup safety pass error: {e}", file=sys.stderr)
    try:
        while True:
            try:
                ws_books.ensure_started_for_cfg(cfg, positions_path=positions_path)
                actions = watch_once(cfg, verbose=args.verbose,
                                     positions_path=positions_path)
                if args.verbose and actions:
                    print(f"[{_ts_str()}] actions: {len(actions)}")
            except KeyboardInterrupt:
                print(f"[{_ts_str()}] stopped by user")
                break
            except Exception as e:
                note_api_error(source="watcher_cycle", detail=str(e))
                print(f"[{_ts_str()}] watcher cycle error: {e}", file=sys.stderr)
            if args.once:
                break
            time.sleep(interval)
    finally:
        ws_books.stop_all()


if __name__ == "__main__":
    main()
