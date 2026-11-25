#!/usr/bin/env python3
"""Spread-convergence executor — two-leg taker execution for price-spread arbitrage.

Adapted from pure_futures_executor for the spread_convergence strategy:
the entry/exit signal is the executable cross-venue PRICE spread (bid/ask),
not the funding differential.

Execution contract (per spec):
  1. Verify quote freshness            (done by signal layer, max_quote_age_sec)
  2. Verify margin on both venues      (spot->futures transfer chain)
  3. Size by the worst liquidity       (min precision, min notional, depth check)
  4. Open the first leg
  5. Verify the actual fill            (exec_qty + exec_price from the venue)
  6. Immediately open the second leg
  7. Reconcile actual quantities       (rebalance trim if legs mismatch)
  8. Partial second leg -> rebalance / emergency close
  9. Persist REAL executed prices      (never assume order = fill)

Order sending is NOT treated as a fill: only venue-confirmed exec_qty/exec_price
are recorded. Cross-exchange execution is not atomic — best-effort rollback,
naked state raises a notification and requires manual handling.
"""

from __future__ import annotations

import re
import math
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.demo_account import (  # noqa: E402
    load_demo_account,
    record_demo_close,
)
from core.notify import send_notification  # noqa: E402
from core.order_result import (  # noqa: E402
    ADVERSE_STATES,
    STATE_FILLED,
    STATE_PARTIAL,
    STATE_UNKNOWN,
    fill_state,
    results_to_order_result,
)
from core.risk_engine import note_api_error  # noqa: E402
from core.strategy_lock import LockBusy, execution_lock  # noqa: E402
from core.trading_mode import (  # noqa: E402
    MODE_DEMO,
    MODE_REAL,
    assert_live_ready_venues,
    mode_dry_run,
    normalize_mode,
)
from execution.intent_journal import (  # noqa: E402
    mark_submitted_unknown,
    new_client_oid,
    record_intent,
    resolve_intent,
)
from execution.cross_venue_executor import (  # noqa: E402
    CrossVenueResult,
    _exec_qty,
    _floor_qty,
    _leg_market,
)
from execution.pure_futures_executor import (  # noqa: E402
    _check_futures_margin,
    _get_open_position,
    _make_futures_trade,
    _mark_closed,
    _record_position,
    _update_position,
    _venue,
    rebalance_pure_futures_pair,
)
from venues import get_venue  # noqa: E402


def resolve_base_amount(
    trade_usd: float,
    long_px: float,
    short_px: float,
    qty_prec: int,
    signal: dict[str, Any] | None = None,
) -> tuple[float, str]:
    """Position size in base units + provenance note for the logs.

    The signal layer sizes by the CHEAP venue's top ask (qty = trade_usd / min(ask)),
    and that is the size the user saw in the signal/UI/journal — the executor must
    open exactly it, otherwise the recorded entry_spread/qty no longer match the
    signal. Falls back to the executor's own estimate (trade_usd / max leg price)
    only when the signal carries no qty (e.g. manual open without a signal).
    """
    sig_qty = float((signal or {}).get("qty_base_target") or 0.0)
    if sig_qty > 0:
        return _floor_qty(sig_qty, qty_prec), (
            f"sizing from signal: qty_base_target={sig_qty:.6f} "
            f"(trade_usd={trade_usd})"
        )
    ref_px = max(long_px, short_px)
    return _floor_qty(trade_usd / ref_px, qty_prec), (
        f"sizing fallback (max leg px): {trade_usd}/{ref_px}"
    )

POSITIONS_PATH = SCRIPTS_DIR / "data" / "spread-convergence" / "positions.json"
MARGIN_BUFFER = 1.05
_QTY_EPS = 1e-9

# Venue symbol tokens that carry no base-asset meaning (position matching)
_QUOTE_TOKENS = {"", "SWAP", "PERP", "USD", "USDT", "USDC"}


def _sym_is_base(sym: str, base: str) -> bool:
    """Match a venue position symbol to the bot's base symbol.

    Handles WLDUSDT / WLD-USDT-SWAP / WLD-PERP / WLD without prefix
    collisions (WLD vs WLDA-like tickers are rejected via the token check).
    """
    s = str(sym).upper()
    b = base.upper()
    if not s.startswith(b):
        return False
    rest = s[len(b):]
    tokens = [t for t in re.split(r"[^A-Z0-9]", rest) if t]
    return all(t in _QUOTE_TOKENS for t in tokens)


def _verify_leg_qty(venue: Any, base: str, side: str, quote: str = "USDT") -> float | None:
    """Actual |qty| of one leg from the exchange positions API.

    0.0  = VERIFIED FLAT (symbol absent / zero size)
    >0   = verified position size (same-side; an opposite-side position is
           not counted here — it surfaces as a leftover/skew instead)
    None = verification unavailable (API error or venue without the method)

    This is the single source of truth for close/rollback decisions: an order
    response is never trusted as proof of a flat position (review P0.4/P0.6).
    """
    fn = getattr(venue, "fetch_futures_positions", None)
    if fn is None:
        return None
    try:
        positions = fn(quote)
    except Exception:
        return None
    if positions is None:
        # Review report §5.2: None means the state is UNKNOWN (malformed
        # adapter response) — never iterate it as an empty (= verified flat).
        return None
    total = 0.0
    for p in positions:
        if not _sym_is_base(str(p.get("symbol", "")), base):
            continue
        p_side = str(p.get("side", "")).lower()
        if p_side and p_side != side:
            continue
        total += abs(float(p.get("qty", 0) or p.get("amount", 0) or 0))
    return total


def _verify_legs(
    lv: Any, sv: Any, base: str, quote: str, logs: list[str]
) -> tuple[float | None, float | None]:
    """Verify both legs; log which side (if any) could not be verified."""
    lq = _verify_leg_qty(lv, base, "long", quote)
    sq = _verify_leg_qty(sv, base, "short", quote)
    if lq is None:
        logs.append(f"{getattr(lv, 'venue_id', '?')}: long-leg position verification unavailable")
    if sq is None:
        logs.append(f"{getattr(sv, 'venue_id', '?')}: short-leg position verification unavailable")
    return lq, sq


def _verified_rollback_leg(
    venue: Any,
    base: str,
    quote: str,
    side: str,
    qty: float,
    qty_prec: int,
    market: dict[str, Any],
    *,
    reason: str,
    config: dict[str, Any] | None,
    logs: list[str],
    executed: list[dict[str, Any]],
    position_id: str = "",
    mode: str = MODE_REAL,
) -> str:
    """Close one leg, then VERIFY the position is actually gone.

    Returns "rolled_back" | "naked" | "unknown". The order response alone is
    never accepted as proof (review P0.6): verification unavailable → UNKNOWN
    (operator must check the venue), leftover position → NAKED + notification.
    """
    mkt = market.get(base) or next(iter(market.values()), {})
    trade_type = "close_long" if side == "long" else "close_short"
    trade = _make_futures_trade(
        base, trade_type, qty, float(mkt.get("price") or 0.0), qty_prec,
        f"ROLLBACK: {reason}",
    )
    # Phase E: rollback lifecycle events (§13.1) → rollback success ratio.
    from core.persistence import record_event

    record_event("rollback_started", position_id=position_id or None, venue=str(getattr(venue, "venue_id", "?")),
                 base=base, detail={"side": side, "qty": qty, "reason": reason[:120]})
    res = _exec_with_intent(
        venue, trade, market,
        position_id=position_id, mode=mode, logs=logs, attempt=9,
    )
    executed.extend(res)
    time.sleep(0.2)  # give the positions endpoint a moment to reflect the fill
    held = _verify_leg_qty(venue, base, side, quote)
    vid = getattr(venue, "venue_id", "?")
    if held is None:
        record_event("rollback_failed", position_id=position_id or None, venue=vid,
                     base=base, detail={"outcome": "unknown", "reason": reason[:120]})
        send_notification(
            "SPREAD ROLLBACK UNKNOWN",
            f"{position_id} {base}: rollback sent to {vid} ({reason}) but the position "
            f"check is unavailable — verify the {side} leg manually",
            config,
        )
        logs.append(f"Rollback order sent ({fill_state(res)}) but position check unavailable — UNKNOWN")
        return "unknown"
    if held <= _QTY_EPS:
        record_event("rollback_verified", position_id=position_id or None, venue=vid,
                     base=base, detail={"side": side, "reason": reason[:120]})
        logs.append(f"Rollback VERIFIED flat: {vid} {side} (order state {fill_state(res)})")
        return "rolled_back"
    record_event("rollback_failed", position_id=position_id or None, venue=vid,
                 base=base, detail={"outcome": "naked", "held": held, "reason": reason[:120]})
    send_notification(
        "NAKED SPREAD POSITION",
        f"{position_id} {base}: {vid} {side} {held} left after rollback ({reason}) "
        f"— manual action required",
        config,
    )
    logs.append(f"Rollback sent but venue still holds {held} {base} — NAKED")
    return "naked"


def _leg_qty_match(a: float, b: float, tolerance_pct: float) -> bool:
    """True when two leg quantities are within tolerance (default 0.1%)."""
    ref = max(abs(a), abs(b))
    if ref <= 0:
        return True
    return abs(a - b) / ref * 100.0 <= tolerance_pct


def _exec_with_intent(
    venue: Any,
    trade: dict[str, Any],
    market: dict[str, Any],
    *,
    position_id: str,
    mode: str,
    logs: list[str],
    attempt: int = 1,
) -> list[dict[str, Any]]:
    """Send ONE real order through the durable intent journal (review P1.3).

    Sequence: persist intent (deterministic client_oid) → send → journal the
    outcome. A crash between send and ledger-write leaves a PENDING intent
    that startup recovery resolves via the venue — a retry can never create
    a duplicate order because the client id is deterministic.
    """
    vid = str(getattr(venue, "venue_id", "?"))
    typ = str(trade.get("type", ""))
    intent: dict[str, Any] | None = None
    if mode == MODE_REAL:
        client_oid = new_client_oid(position_id, vid, typ, attempt)
        trade["client_oid"] = client_oid
        intent = record_intent(
            position_id=position_id,
            venue=vid,
            base=str(trade.get("symbol", "")),
            trade_type=typ,
            qty=float(trade.get("amount_base", 0) or 0),
            client_oid=client_oid,
            mode=mode,
            attempt=attempt,
        )
    res = venue.execute_trades([trade], market, dry_run=False)
    if intent is not None:
        # Phase C contract: the intent decision is made ONLY on the normalized
        # OrderResult, never on an adapter-specific status string (report §5.1).
        outcome = results_to_order_result(res, venue=vid)
        # Phase E: one row per real submission in the SQLite mirror (§12).
        try:
            from core.persistence import record_order

            record_order(
                mode=mode,
                position_id=position_id,
                venue=vid,
                base=str(trade.get("symbol", "")),
                trade_type=typ,
                client_oid=client_oid,
                state=outcome.state,
                requested_qty=float(outcome.requested_qty or 0) or None,
                executed_qty=float(outcome.executed_qty or 0) or None,
                average_price=float(outcome.average_price) if outcome.average_price else None,
                fee=float(outcome.fee) if outcome.fee else None,
                reduce_only=outcome.reduce_only,
                exchange_ts_ms=outcome.exchange_ts_ms,
                raw_status=outcome.raw_status,
                error=outcome.error,
                detail={"sig_ts": trade.get("sig_ts")} if trade.get("sig_ts") else None,
            )
        except Exception:
            pass
        if outcome.state in ("filled", "partial"):
            resolve_intent(
                intent["intent_id"], outcome.state,
                detail=f"exec_qty={outcome.executed_qty}",
            )
        elif outcome.state == STATE_UNKNOWN:
            # unresolved order state — keep PENDING for startup recovery
            mark_submitted_unknown(intent["intent_id"])
            # §8.3 API-error breaker: a lost order reply is exactly the
            # timeout/network symptom the breaker must count — cycle-level
            # exception handlers never see it (the adapter swallowed it).
            note_api_error(
                source=f"order:{vid}:{typ}",
                detail=str(outcome.error or "unknown order state")[:120],
            )
            logs.append(
                f"INTENT PENDING {intent['intent_id']}: order state unknown — "
                "startup recovery will resolve it (no auto-retry)"
            )
        else:
            note_api_error(
                source=f"order:{vid}:{typ}",
                detail=str(outcome.error or "order rejected")[:120],
            )
            resolve_intent(
                intent["intent_id"], "failed",
                detail=str(outcome.error or "")[:200],
            )
    return res


# ── §maker: post-only entry for the FIRST leg ────────────────────────────────
# Goal (worklog ERA finding): thin books make taker friction (~1.4% round trip
# on ERA) larger than the capturable edge (~0.4%). Entering leg 1 as a maker
# order at the best bid removes the taker fee + half-spread on that leg. The
# hedge leg stays TAKER: it must fill immediately against the real book.

MAKER_POLL_SEC = 1.0

# ── Terminal maker statuses, shared by the entry and the exit helper ──────────
# Spellings differ per adapter: aster is uppercase ("CANCELED",
# "EXPIRED_IN_MATCH"), bybit is camelCase ("Cancelled",
# "PartiallyFilledCanceled" — the terminal state of a canceled maker order
# WITH a partial fill, venues/bybit.py _FUT_TERMINAL_DEAD), bitget uses
# "filled_partial"/"cancelled". Comparison is normalized (lowercase, no
# separators) so a new variant spelling still matches its family; a status
# NOT in the set is treated as working/unknown — never as terminal.
_MAKER_TERMINAL_NORMALIZED = {
    "filled", "filledpartial", "filledpartialcanceled",
    "partiallyfilledcanceled", "partiallycanceled", "cancelled", "canceled",
    "rejected", "deactivated", "expired", "expiredinmatch",
}


def _maker_terminal(st: str) -> bool:
    """True if an order status is terminal for the maker poll loops."""
    s = str(st or "").lower().replace("_", "").replace("-", "").replace(" ", "")
    return s in _MAKER_TERMINAL_NORMALIZED


def maker_settings(sc_cfg: dict[str, Any]) -> tuple[list[str], float]:
    """(makerEntryVenues lowercased, makerTimeoutSec) with safe defaults.

    A plain string ("aster") is one venue — never iterated per character
    (review report §6.4).
    """
    raw = sc_cfg.get("makerEntryVenues") or []
    if isinstance(raw, str):
        raw = [raw]
    venues: list[str] = []
    for v in raw:
        if not isinstance(v, str):
            continue  # 123 / None / dicts are junk, not venue ids
        s = v.strip().lower()
        if s:
            venues.append(s)
    timeout = float(sc_cfg.get("makerTimeoutSec", 20) or 20)
    return venues, max(timeout, 1.0)


def maker_offset_bps(sc_cfg: dict[str, Any]) -> float:
    """makerOffsetBps with a hard sanity clamp: 0 (join best bid) .. 50 bps.

    Joining the best bid can sit behind a long queue; improving the price
    jumps the queue while a post-only order still can not cross the spread.
    Junk (negative, non-numeric, absurd) is clamped, never trusted.
    """
    try:
        off = float(sc_cfg.get("makerOffsetBps", 0) or 0)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(off, 50.0))


def maker_exit_settings(sc_cfg: dict[str, Any]) -> tuple[list[str], float]:
    """(makerExitVenues lowercased, makerExitTimeoutSec) with safe defaults.

    The exit window defaults SHORTER than the entry window (15s vs 20s): a
    slow close keeps the WHOLE spread position at market risk, while a slow
    entry only delays the second leg.
    """
    raw = sc_cfg.get("makerExitVenues") or []
    if isinstance(raw, str):
        raw = [raw]
    venues: list[str] = []
    for v in raw:
        if not isinstance(v, str):
            continue  # 123 / None / dicts are junk, not venue ids
        s = v.strip().lower()
        if s:
            venues.append(s)
    timeout = float(sc_cfg.get("makerExitTimeoutSec", 15) or 15)
    return venues, max(timeout, 1.0)


def _maker_limit_price(
    book: dict[str, Any],
    *,
    is_sell: bool,
    off_bps: float,
    quote_precision: int,
) -> float | None:
    """Post-only limit price that JOINS the passive top and improves it by
    off_bps WITHOUT ever crossing (§maker-offset, mirrored for the close side).

    SELL (close_long): improve DOWN from the best ask — never at/below the
    best bid; BUY (close_short): improve UP from the best bid — never at/above
    the best ask. Rounded to the venue tick away from the crossing side.
    None → no safe improvement (or one-sided book) → caller joins raw top.
    """
    bids = book.get("bids") or []
    asks = book.get("asks") or []
    if not bids or not asks:
        return None
    best_bid = float(bids[0][0])
    best_ask = float(asks[0][0])
    scale = 10 ** max(0, int(quote_precision or 2))
    if is_sell:
        raw = best_ask * (1 - off_bps / 10_000)
        lo = math.floor(raw * scale) / scale  # toward the bid — must stay above
        hi = math.ceil(raw * scale) / scale   # toward the ask — safe but slower
        if lo > best_bid:
            return lo
        if best_bid < hi <= best_ask:
            return hi
        return None
    raw = best_bid * (1 + off_bps / 10_000)
    lo = math.floor(raw * scale) / scale
    hi = math.ceil(raw * scale) / scale
    if hi < best_ask:
        return hi
    if best_bid <= lo < best_ask:
        return lo
    return None


def _maker_close_leg(
    venue: Any,
    trade: dict[str, Any],
    market: dict[str, Any],
    *,
    base: str,
    quote: str,
    sc_cfg: dict[str, Any],
    position_id: str,
    mode: str,
    logs: list[str],
    executed: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Post-only close for ONE leg (§maker-exit). Returns the leg's FINAL
    ledger result (single primary record for fill_state/_exec_qty) and has
    already appended every per-order audit row to `executed`.

    Flow: fresh book → join/improve the passive top (never crossing) →
    post-only reduce-only order → poll to the deadline → cancel remainder →
      • full fill       → done (no taker fees on this leg);
      • partial fill    → remainder goes TAKER immediately (a half-closed
        spread stays at market risk — close must finish, unlike entry);
      • reject/zero/no-book → full taker close (attempt=2);
      • unreadable after cancel → fail-closed UNKNOWN (never a taker
        fallback on top of a possibly-resting order).
    Intent discipline: maker intent (client_oid, attempt=1) BEFORE the
    order; the taker fallback/remainder runs through _exec_with_intent with
    attempt=2 (fresh deterministic id — no collision).
    """
    vid = str(getattr(venue, "venue_id", "?"))
    typ = str(trade.get("type", "close_long"))
    is_sell = typ == "close_long"  # closing a long = SELL; closing a short = BUY
    pair = str((market.get(base) or {}).get("pair") or f"{base.upper()}USDT")
    target = float(trade.get("amount_base", 0) or 0)
    _, maker_timeout = maker_exit_settings(sc_cfg)
    off_bps = maker_offset_bps(sc_cfg)
    client_oid = new_client_oid(position_id, vid, typ, 1)
    intent = record_intent(
        position_id=position_id,
        venue=vid,
        base=base,
        trade_type=typ,
        qty=target,
        client_oid=client_oid,
        mode=mode,
        attempt=1,
    )
    mkt = market.get(base) or {}

    def _mirror(res: list[dict[str, Any]]) -> None:
        try:
            from core.persistence import record_order

            outcome = results_to_order_result(res, venue=vid)
            record_order(
                mode=mode,
                position_id=position_id,
                venue=vid,
                base=base,
                trade_type=typ,
                client_oid=client_oid,
                state=outcome.state,
                requested_qty=float(outcome.requested_qty or 0) or None,
                executed_qty=float(outcome.executed_qty or 0) or None,
                average_price=float(outcome.average_price) if outcome.average_price else None,
                fee=None,
                reduce_only=True,
                exchange_ts_ms=outcome.exchange_ts_ms,
                raw_status=outcome.raw_status,
                error=outcome.error,
                detail={"maker_exit": True},
            )
        except Exception:
            pass

    def _taker_full(attempt: int) -> list[dict[str, Any]]:
        t = dict(trade)
        t.pop("post_only", None)
        t.pop("limit_price", None)
        t["amount_base"] = target
        t["amount_usdt"] = round(target * float(mkt.get("price") or 0), 4)
        res = _exec_with_intent(
            venue, t, market, position_id=position_id, mode=mode,
            logs=logs, attempt=attempt,
        )
        executed.extend(res)
        return res

    final_state = "unknown"
    detail = "maker exit lifecycle finished"
    maker_cum = 0.0
    maker_px = 0.0
    try:
        from market.spread_signal import fetch_books

        books = fetch_books(
            [vid], base, quote, limit=int(sc_cfg.get("bookLimit", 50))
        )
        book = (books.get(vid) or {}).get("book") or {}
        prec = int(mkt.get("quote_precision", 2) or 2)
        top = (book.get("asks") if is_sell else book.get("bids")) or []
        join_px = float(top[0][0]) if top else 0.0
        if off_bps > 0:
            # None → no safe improvement (one-sided book / would cross) → join
            limit_px = _maker_limit_price(
                book, is_sell=is_sell, off_bps=off_bps, quote_precision=prec
            ) or join_px
        else:
            limit_px = join_px
        if limit_px <= 0:
            logs.append(f"MAKER-EXIT {vid}: book unavailable — full taker close")
            final_state = "failed"
            detail = "book unavailable for maker exit"
            return _taker_full(2)
        trade["client_oid"] = client_oid
        trade["post_only"] = True
        trade["limit_price"] = limit_px
        ok, sub = venue.place_futures_order(
            pair,
            "SELL" if is_sell else "BUY",
            target,
            int(mkt.get("quantity_precision", 3) or 3),
            ref_price=limit_px,
            client_oid=client_oid,
            post_only=True,
            limit_price=limit_px,
            reduce_only=True,
        )
        if not ok:
            err = str(sub.get("error", "post-only close rejected"))
            res = [dict(trade, status="failed", order_id=None, error=err,
                        exec_qty=0.0, exec_price=0.0)]
            executed.extend(res)
            _mirror(res)
            final_state = "failed"
            detail = err[:200]
            logs.append(
                f"MAKER-EXIT {vid}: post-only rejected ({err[:80]}) — full taker close"
            )
            return _taker_full(2)

        deadline = time.time() + maker_timeout
        st = ""
        od: dict[str, Any] | None = None
        while True:
            time.sleep(MAKER_POLL_SEC)
            od = venue.query_futures_order_by_client(pair, client_oid)
            if od:
                st = str(od.get("orderStatus") or od.get("status") or "")
                maker_cum = float(od.get("cumExecQty") or od.get("executedQty") or 0)
                if _maker_terminal(st):
                    break
            if time.time() >= deadline:
                break
        if not _maker_terminal(st):
            cancel_err = ""
            for _ in range(3):
                ok_c, cancel_err = venue.cancel_futures_order(pair, client_oid)
                if ok_c:
                    break
                time.sleep(0.5)
            time.sleep(0.3)
            od = venue.query_futures_order_by_client(pair, client_oid) or od
            if od:
                st = str(od.get("orderStatus") or od.get("status") or "")
                maker_cum = float(od.get("cumExecQty") or od.get("executedQty") or 0)
        if od is None or not _maker_terminal(st):
            # Unreadable, or the cancel did NOT land and the order still
            # works → fail-closed UNKNOWN (positions-API resolve), never a
            # taker fallback that could double-close on a later fill.
            mark_submitted_unknown(intent["intent_id"])
            note_api_error(
                source=f"maker-exit:{vid}",
                detail="maker close not confirmed terminal before fallback",
            )
            res = [dict(trade, status="unknown", order_id=None,
                        error="maker close not terminal after cancel (fail-closed)",
                        exec_qty=maker_cum, exec_price=0.0)]
            executed.extend(res)
            _mirror(res)
            logs.append(
                "MAKER-EXIT: not terminal after cancel — UNKNOWN, positions-API resolve"
            )
            final_state = "unknown"
            detail = "maker close not terminal after cancel"
            return res

        maker_px = (
            (float(od.get("avgPrice") or 0) or float(od.get("price") or 0) or limit_px)
            if maker_cum else 0.0
        )
        maker_rec = dict(trade)
        maker_rec.update({
            "order_id": str(od.get("orderId", "?")),
            "exec_qty": maker_cum,
            "exec_price": maker_px,
            "ref_price": float(mkt.get("price") or limit_px),
            "order_status": st,
            "requested_qty": target,
            "post_only": True,
            "limit_price": limit_px,
            "reduce_only": True,
            "dry_run": False,
            "venue": vid,
        })
        remaining = target - maker_cum

        if remaining <= _QTY_EPS:
            # Full maker fill — the leg closed without taker fees.
            maker_rec["status"] = "filled"
            final_state = "filled"
            detail = f"maker exit exec_qty={maker_cum} @ {maker_px}"
            logs.append(f"MAKER-EXIT {vid}: closed {maker_cum} @ {limit_px:.10g} (post-only)")
            executed.extend([maker_rec])
            return [maker_rec]

        if maker_cum > 0:
            maker_rec["status"] = "partial"
            logs.append(
                f"MAKER-EXIT {vid}: partial {maker_cum}/{target} @ {limit_px:.10g} "
                "— remainder goes taker immediately"
            )
            executed.extend([maker_rec])
        else:
            maker_rec["status"] = "failed"
            maker_rec["error"] = (
                f"post-only close not filled within {maker_timeout:g}s (last state: {st})"
            )
            logs.append("MAKER-EXIT: no fill — full taker close")
            executed.extend([maker_rec])
            final_state = "failed"
            detail = "no fill in maker exit window"
            return _taker_full(2)

        # §maker-exit asymmetry: a partial CLOSE must be FINISHED. Close the
        # remainder as taker (attempt=2 — fresh deterministic id).
        rem_trade = dict(trade)
        rem_trade.pop("post_only", None)
        rem_trade.pop("limit_price", None)
        rem_trade["amount_base"] = remaining
        rem_trade["amount_usdt"] = round(
            remaining * float(mkt.get("price") or limit_px), 4
        )
        rem_res = _exec_with_intent(
            venue, rem_trade, market,
            position_id=position_id, mode=mode, logs=logs, attempt=2,
        )
        executed.extend(rem_res)
        rem_st = fill_state(rem_res)
        rem_qty = _exec_qty(rem_res, 0.0) if rem_st not in ADVERSE_STATES else 0.0
        if rem_st == STATE_UNKNOWN:
            # Taker remainder unreadable → the leg is UNKNOWN even though
            # the maker part is real: fail-closed, verification decides.
            final_state = "unknown"
            detail = f"maker exit {maker_cum}; taker remainder state unknown"
            merged = dict(maker_rec, status="unknown",
                          error="taker remainder state unknown (fail-closed)")
            executed.extend([merged])
            return [merged]
        total = maker_cum + rem_qty
        final_state = "filled" if total >= target * (1 - 1e-6) else "partial"
        vwap = ((maker_cum * maker_px + rem_qty * float(
            (rem_res[0].get("exec_price") or 0) or limit_px
        )) / total) if total > 0 else limit_px
        detail = f"maker exit {maker_cum} + taker remainder {rem_qty} = {total}"
        merged = dict(maker_rec, status=final_state, exec_qty=total,
                      exec_price=vwap)
        executed.extend([merged])
        return [merged]
    finally:
        if intent is not None and final_state in ("filled", "partial"):
            resolve_intent(intent["intent_id"], final_state, detail=detail)
        elif intent is not None and final_state == "failed":
            resolve_intent(intent["intent_id"], "failed", detail=detail)
        # unknown stays PENDING — startup recovery resolves via the venue


def _maker_open_long(
    lv: Any,
    *,
    base: str,
    quote: str,
    long_venue_id: str,
    trade: dict[str, Any],
    market: dict[str, Any],
    sc_cfg: dict[str, Any],
    position_id: str,
    mode: str,
    logs: list[str],
    executed: list[dict[str, Any]],
    base_amount: float,
    qty_prec: int,
) -> list[dict[str, Any]] | None:
    """Post-only entry for the FIRST leg (§maker). None → caller uses taker.

    Journal discipline mirrors _exec_with_intent: intent (deterministic
    client_oid, attempt=1) BEFORE the order, one orders-mirror row, terminal
    resolve. Differences from a market order:
      • the order rests → the helper polls until makerTimeoutSec, then
        cancels the remainder and re-reads the FINAL fill;
      • whatever the maker gathered by the deadline IS the position — the
        second leg sizes to the ACTUAL first-leg qty, so a partial maker fill
        trades smaller and never leaves a naked leg;
      • zero fill (or a definitive post-only reject) → contract record kept
        for audit and None returned so the caller re-submits as taker with
        attempt=2 (a fresh deterministic client_oid — no id collision);
      • unreadable state at any point → status "unknown" returned as a REAL
        result: the caller's ADVERSE_STATES path resolves it via the
        positions API instead of firing more orders.
    """
    vid = str(getattr(lv, "venue_id", long_venue_id))
    typ = str(trade.get("type", "open_long"))
    pair = str((market.get(base) or {}).get("pair") or f"{base.upper()}USDT")
    client_oid = new_client_oid(position_id, vid, typ, 1)
    intent = record_intent(
        position_id=position_id,
        venue=vid,
        base=base,
        trade_type=typ,
        qty=float(trade.get("amount_base", base_amount) or base_amount),
        client_oid=client_oid,
        mode=mode,
        attempt=1,
    )
    _, maker_timeout = maker_settings(sc_cfg)

    def _mirror(res: list[dict[str, Any]]) -> None:
        try:
            from core.persistence import record_order

            outcome = results_to_order_result(res, venue=vid)
            record_order(
                mode=mode,
                position_id=position_id,
                venue=vid,
                base=base,
                trade_type=typ,
                client_oid=client_oid,
                state=outcome.state,
                requested_qty=float(outcome.requested_qty or 0) or None,
                executed_qty=float(outcome.executed_qty or 0) or None,
                average_price=float(outcome.average_price) if outcome.average_price else None,
                fee=None,
                reduce_only=outcome.reduce_only,
                exchange_ts_ms=outcome.exchange_ts_ms,
                raw_status=outcome.raw_status,
                error=outcome.error,
                detail=None,
            )
        except Exception:
            pass

    final_state = "unknown"
    detail = "maker lifecycle finished"
    try:
        # Join the CURRENT best bid: the signal's book may be maxQuoteAgeSec
        # old, and a maker price from a stale top is how you cross accidentally.
        from market.spread_signal import fetch_books

        books = fetch_books(
            [long_venue_id], base, quote, limit=int(sc_cfg.get("bookLimit", 50))
        )
        book = (books.get(long_venue_id) or {}).get("book") or {}
        bids = book.get("bids") or []
        if not bids:
            logs.append("MAKER: book unavailable — falling back to taker")
            return None
        limit_px = float(bids[0][0])
        # §maker-offset: improve the join price by makerOffsetBps (queue
        # priority). Only when the ask side is visible — without an ask we
        # cannot prove the improved price does not cross. Rounded DOWN to
        # the venue tick and capped strictly below the best ask: the adapter
        # formats the price with round-half-even, which could otherwise push
        # a BUY onto the ask and turn the post-only into a reject.
        off_bps = maker_offset_bps(sc_cfg)
        if off_bps > 0:
            asks = book.get("asks") or []
            if asks:
                best_bid = limit_px
                best_ask = float(asks[0][0])
                scale = 10 ** max(0, int((market.get(base) or {}).get("quote_precision", 2) or 2))
                improved = math.floor(best_bid * (1 + off_bps / 10_000) * scale) / scale
                if best_bid < improved < best_ask:
                    limit_px = improved
                    logs.append(
                        f"MAKER: offset +{off_bps:g}bps: {best_bid:.10g} → {limit_px:.10g}"
                    )
        trade["client_oid"] = client_oid
        trade["post_only"] = True
        trade["limit_price"] = limit_px
        ok, sub = lv.place_futures_order(
            pair,
            "BUY" if typ in ("open_long", "close_short") else "SELL",
            base_amount,
            qty_prec,
            ref_price=limit_px,
            client_oid=client_oid,
            post_only=True,
            limit_price=limit_px,
        )
        if not ok:
            err = str(sub.get("error", "post-only rejected"))
            res = [dict(trade, status="failed", order_id=None, error=err,
                        exec_qty=0.0, exec_price=0.0)]
            executed.extend(res)
            _mirror(res)
            final_state = "failed"
            detail = err[:200]
            logs.append(f"MAKER: post-only rejected ({err[:80]}) — falling back to taker")
            return None

        deadline = time.time() + maker_timeout
        cum = 0.0
        st = ""
        od: dict[str, Any] | None = None
        while True:
            time.sleep(MAKER_POLL_SEC)
            od = lv.query_futures_order_by_client(pair, client_oid)
            if od:
                st = str(od.get("orderStatus") or od.get("status") or "")
                cum = float(od.get("cumExecQty") or od.get("executedQty") or 0)
                if _maker_terminal(st):
                    break
            if time.time() >= deadline:
                break
        if not _maker_terminal(st):
            # Still working (or unreadable) — cancel the remainder. A taker
            # fallback is ONLY allowed once the maker order is verified
            # terminal: a resting order that later fills on top of a fallback
            # taker order would double the position. Cancel is retried: a
            # single transient cancel failure must not escalate to UNKNOWN.
            cancel_err = ""
            for _ in range(3):
                ok_c, cancel_err = lv.cancel_futures_order(pair, client_oid)
                if ok_c:
                    break
                time.sleep(0.5)
            time.sleep(0.3)
            od = lv.query_futures_order_by_client(pair, client_oid) or od
            if od:
                st = str(od.get("orderStatus") or od.get("status") or "")
                cum = float(od.get("cumExecQty") or od.get("executedQty") or 0)
        if od is None or not _maker_terminal(st):
            # Unreadable status, or the cancel did NOT land and the order is
            # still working → the venue may fill it at any moment: fail-closed
            # UNKNOWN (positions-API resolve), never a taker fallback.
            mark_submitted_unknown(intent["intent_id"])
            note_api_error(
                source=f"maker:{vid}",
                detail="maker order not confirmed terminal before fallback",
            )
            res = [dict(trade, status="unknown", order_id=None,
                        error="maker order not terminal after cancel (fail-closed)",
                        exec_qty=0.0, exec_price=0.0)]
            executed.extend(res)
            _mirror(res)
            logs.append("MAKER: not terminal after cancel — UNKNOWN, positions-API resolve")
            return res
        exec_px = (float(od.get("avgPrice") or 0) or float(od.get("price") or 0) or limit_px) if cum else 0.0
        record = dict(trade)
        record.update({
            "order_id": str(od.get("orderId", "?")),
            "exec_qty": cum,
            "exec_price": exec_px,
            "ref_price": float((market.get(base) or {}).get("price") or limit_px),
            "order_status": st,
            "requested_qty": base_amount,
            "post_only": True,
            "limit_price": limit_px,
            "dry_run": False,
            "venue": vid,
        })
        if cum >= base_amount * (1 - 1e-6):
            record["status"] = "filled"
            final_state = "filled"
            detail = f"exec_qty={cum} @ {exec_px}"
            logs.append(f"MAKER: filled {cum} @ {limit_px:.10g}")
        elif cum > 0:
            record["status"] = "partial"
            final_state = "partial"
            detail = f"exec_qty={cum} @ {exec_px} (remainder cancelled)"
            logs.append(f"MAKER: partial {cum}/{base_amount} @ {limit_px:.10g} — remainder cancelled")
        else:
            record["status"] = "failed"
            record["error"] = f"post-only not filled within {maker_timeout:g}s (last state: {st})"
            final_state = "failed"
            detail = "no fill in maker window"
            logs.append("MAKER: no fill — falling back to taker")
        res = [record]
        executed.extend(res)
        _mirror(res)
        if final_state == "failed":
            return None
        return res
    finally:
        if intent is not None and final_state in ("filled", "partial"):
            resolve_intent(intent["intent_id"], final_state, detail=detail)
        elif intent is not None and final_state == "failed":
            resolve_intent(intent["intent_id"], "failed", detail=detail)
        # unknown stays PENDING — startup recovery resolves via the venue


def open_spread_pair(
    base: str,
    long_venue_id: str,
    short_venue_id: str,
    *args: Any,
    **kwargs: Any,
) -> "CrossVenueResult":
    """Lock wrapper: serialize the whole open lifecycle per symbol (P1.2)."""
    resolved = normalize_mode(kwargs.get("mode"))
    if resolved is None:
        resolved = MODE_DEMO if kwargs.get("dry_run", True) else MODE_REAL
    if mode_dry_run(resolved):
        return _open_spread_pair_impl(base, long_venue_id, short_venue_id, *args, **kwargs)
    try:
        with execution_lock(base, mode=resolved):
            return _open_spread_pair_impl(base, long_venue_id, short_venue_id, *args, **kwargs)
    except LockBusy as e:
        return CrossVenueResult(False, "aborted", logs=[str(e)])


def close_spread_pair(
    position_id: str,
    *args: Any,
    **kwargs: Any,
) -> "CrossVenueResult":
    """Lock wrapper: serialize the whole close lifecycle per symbol (P1.2)."""
    resolved = normalize_mode(kwargs.get("mode"))
    pos = None
    if resolved is None:
        pos = _get_open_position(position_id, kwargs.get("positions_path", POSITIONS_PATH))
        if pos is not None:
            resolved = normalize_mode(pos.get("mode")) or (
                MODE_DEMO if bool(pos.get("dry_run", True)) else MODE_REAL
            )
    if resolved is None:
        resolved = MODE_DEMO if kwargs.get("dry_run", True) else MODE_REAL
    if mode_dry_run(resolved):
        return _close_spread_pair_impl(position_id, *args, **kwargs)
    base = str((pos or {}).get("base", "")) or position_id.split("-")[1] if position_id else ""
    try:
        with execution_lock(base or "GLOBAL", mode=resolved):
            return _close_spread_pair_impl(position_id, *args, **kwargs)
    except LockBusy as e:
        return CrossVenueResult(False, "aborted", position_id, logs=[str(e)])


def _open_spread_pair_impl(
    base: str,
    long_venue_id: str,
    short_venue_id: str,
    trade_usd: float,
    *,
    dry_run: bool = True,
    mode: str | None = None,
    quote: str = "USDT",
    signal: dict[str, Any] | None = None,
    entry_spread_pct: float = 0.0,
    config: dict[str, Any] | None = None,
    long_venue: Any = None,
    short_venue: Any = None,
    positions_path: Path = POSITIONS_PATH,
    qty_tolerance_pct: float = 0.1,
) -> CrossVenueResult:
    """Open a spread-convergence pair: long perp on the cheap venue + short perp
    on the expensive venue.

    mode: "demo" (paper fills from real books, virtual balance, any amounts) or
    "real" (live orders). Explicit `mode` wins; otherwise it is derived from the
    legacy `dry_run` flag for backward compatibility.

    signal: dict from market/spread_signal.compute_entry_signal — stored in the
    ledger for audit; entry_spread_pct is the gross taker spread captured at open.
    """
    logs: list[str] = []
    executed: list[dict[str, Any]] = []
    resolved = normalize_mode(mode)
    if resolved is None:
        resolved = MODE_DEMO if dry_run else MODE_REAL
    mode = resolved
    dry_run = mode_dry_run(mode)
    if mode == MODE_REAL:
        # Defense in depth (review Phase A-2): even if a caller forgets the
        # runner-level gate, the executor itself refuses live orders on
        # venues without the proven safety contract. Demo is unaffected.
        assert_live_ready_venues(
            (long_venue_id, short_venue_id), context="spread open (real)"
        )
    lv = _venue(long_venue_id, long_venue)
    sv = _venue(short_venue_id, short_venue)

    sc_cfg = (config or {}).get("spreadConvergence") or {}

    # ── Step 3: size by the worst liquidity of the two books ──────────────
    long_mkt = _leg_market(lv, base, quote, futures=True)
    short_mkt = _leg_market(sv, base, quote, futures=True)
    long_px = float(long_mkt.get("price") or 0.0)
    short_px = float(short_mkt.get("price") or 0.0)
    if long_px <= 0 or short_px <= 0:
        return CrossVenueResult(
            False, "aborted", logs=[f"perp price unavailable long={long_px} short={short_px}"]
        )

    qty_prec = min(int(long_mkt["quantity_precision"]), int(short_mkt["quantity_precision"]))
    base_amount, sizing_note = resolve_base_amount(
        trade_usd, long_px, short_px, qty_prec, signal
    )
    logs.append(sizing_note)
    if base_amount <= 0:
        return CrossVenueResult(False, "aborted", logs=["Quantity floored to 0, trade_usd too small"])
    # Exchange minimums: hard abort in real mode; demo only warns (the point
    # of demo is testing ANY amounts, even below exchange minimums).
    for leg_name, mkt in (("long", long_mkt), ("short", short_mkt)):
        if trade_usd < mkt["min_trade_usdt"] or base_amount < mkt["min_trade_base"]:
            msg = (
                f"{leg_name} leg below minimum: trade_usd={trade_usd} "
                f"(min {mkt['min_trade_usdt']}), base={base_amount} (min {mkt['min_trade_base']})"
            )
            if mode == MODE_REAL:
                return CrossVenueResult(False, "aborted", logs=[msg])
            logs.append(f"[DEMO warning] {msg} — a real order would be rejected")

    position_id = (
        f"sc-{base.upper()}-{long_venue_id}-{short_venue_id}-"
        f"{int(time.time())}-{uuid.uuid4().hex[:6]}"
    )
    reason = (
        f"Spread-convergence open {base}: long@{long_venue_id} short@{short_venue_id} "
        f"entry_spread={entry_spread_pct:.4f}%"
    )
    long_trade = _make_futures_trade(base, "open_long", base_amount, long_px, qty_prec, reason)
    short_trade = _make_futures_trade(base, "open_short", base_amount, short_px, qty_prec, reason)
    # §13.2 signal-to-submit latency: the risk engine's signal timestamp rides
    # on the trade dict into the orders mirror (adapters ignore extra keys).
    if signal and signal.get("sig_ts"):
        long_trade["sig_ts"] = float(signal["sig_ts"])
        short_trade["sig_ts"] = float(signal["sig_ts"])
    long_market = {base: long_mkt}
    short_market = {base: short_mkt}

    # ── Dry-run: simulate both legs and persist the intended state ────────
    if dry_run:
        # Paper mode: record the SIGNAL's executable VWAP prices (bid/ask),
        # not last price — keeps paper fills comparable to live fills.
        sim_long_px = float((signal or {}).get("long_entry_price") or long_px)
        sim_short_px = float((signal or {}).get("short_entry_price") or short_px)
        sim_qty = _floor_qty(
            float((signal or {}).get("qty_base_fillable") or base_amount), qty_prec
        ) or base_amount
        executed.extend(lv.execute_trades([long_trade], long_market, dry_run=True))
        executed.extend(sv.execute_trades([short_trade], short_market, dry_run=True))
        _record_position(
            {
                "id": position_id,
                "status": "open",
                "strategy": "spread_convergence",
                "mode": mode,
                "dry_run": True,
                "base": base,
                "direction": (signal or {}).get("direction", "forward"),
                "quote": quote,
                "long_venue": long_venue_id,
                "short_venue": short_venue_id,
                "qty": sim_qty,
                "long_qty": sim_qty,
                "short_qty": sim_qty,
                "long_price": sim_long_px,
                "short_price": sim_short_px,
                "trade_usd": trade_usd,
                "entry_spread_pct": entry_spread_pct,
                "signal": signal or {},
                "opened_at": int(time.time() * 1000),
            },
            positions_path,
        )
        if mode == MODE_DEMO:
            self_log_demo_balance(config, positions_path, logs)
        logs.append(
            f"[{mode.upper()}] open spread-convergence {base} qty={base_amount} "
            f"long@{long_venue_id} short@{short_venue_id} entry_spread={entry_spread_pct:.4f}%"
        )
        return CrossVenueResult(True, "simulated", position_id, executed, logs)

    # ── Step 2: margin on both venues BEFORE the first order ──────────────
    margin_usd = trade_usd * MARGIN_BUFFER
    ok_long = _check_futures_margin(lv, long_venue_id, quote, margin_usd, logs)
    ok_short = _check_futures_margin(sv, short_venue_id, quote, margin_usd, logs)
    if not (ok_long and ok_short):
        return CrossVenueResult(False, "aborted", "", executed, logs)
    for venue, mkt in ((lv, long_mkt), (sv, short_mkt)):
        try:
            venue.initialize_futures_symbol(mkt["pair"])
        except Exception:
            pass

    parallel_legs = bool(sc_cfg.get("parallelLegs", False))

    def _reconcile(lq: float, sq: float) -> str:
        """Step 7/8: legs mismatched → trim the oversized leg once; escalate if it fails.

        The rebalance order is never trusted: after it, BOTH legs are verified
        via the positions API and the ledger is updated with the actual sizes.

        Returns the FINAL reconciled state so the caller can reflect it in the
        CrossVenueResult (review P1.1: "ok=True" must mean verified-hedged,
        not "both orders were accepted"):
          "hedged" | "skewed" | "naked" | "legs_unverified"
        """
        if _leg_qty_match(lq, sq, qty_tolerance_pct):
            return "hedged"
        logs.append(f"Leg qty mismatch: long={lq} short={sq} → rebalance trim")
        rb = rebalance_pure_futures_pair(
            position_id,
            positions_path=positions_path,
            long_qty=lq,
            short_qty=sq,
            config=config,
            long_venue=lv,
            short_venue=sv,
        )
        executed.extend(rb.executed)
        logs.extend(rb.logs)
        time.sleep(0.2)
        lq_v, sq_v = _verify_legs(lv, sv, base, quote, logs)
        if lq_v is None or sq_v is None:
            send_notification(
                "SPREAD PAIR LEGS SKEWED",
                f"{position_id} {base}: rebalance sent but verification unavailable "
                f"(was long={lq} short={sq}) — manual check required",
                config,
            )
            _update_position(
                position_id,
                {"state": "skewed", "legs_unverified": True},
                positions_path,
            )
            return "legs_unverified"
        lq_f, sq_f = _floor_qty(lq_v, qty_prec), _floor_qty(sq_v, qty_prec)
        if lq_f <= 0 or sq_f <= 0:
            send_notification(
                "NAKED SPREAD POSITION",
                f"{position_id} {base}: after rebalance a leg is flat "
                f"(long={lq_v} short={sq_v}) — manual action required",
                config,
            )
            _update_position(
                position_id,
                {"state": "naked", "long_qty": lq_f, "short_qty": sq_f,
                 "qty": max(lq_f, sq_f)},
                positions_path,
            )
            return "naked"
        if _leg_qty_match(lq_v, sq_v, qty_tolerance_pct * 2):
            _update_position(
                position_id,
                {"long_qty": lq_f, "short_qty": sq_f, "qty": _floor_qty(min(lq_v, sq_v), qty_prec),
                 "state": "hedged"},
                positions_path,
            )
            logs.append(f"Rebalance VERIFIED: long={lq_v} short={sq_v}")
            return "hedged"
        else:
            send_notification(
                "SPREAD PAIR LEGS SKEWED",
                f"{position_id} {base}: legs still skewed after rebalance "
                f"(long={lq_v} short={sq_v}) — manual action required",
                config,
            )
            _update_position(
                position_id,
                {"long_qty": lq_f, "short_qty": sq_f, "qty": _floor_qty(min(lq_v, sq_v), qty_prec),
                 "state": "skewed"},
                positions_path,
            )
            return "skewed"

    # ── Parallel mode: submit both legs at once, rollback the filled one ──
    if parallel_legs:
        target_qty = _floor_qty(base_amount, qty_prec)
        short_trade["amount_base"] = target_qty
        short_trade["amount_usdt"] = round(target_qty * short_px, 4)

        def _submit_long():
            return "long", _exec_with_intent(
                lv, long_trade, long_market,
                position_id=position_id, mode=mode, logs=logs, attempt=1,
            )

        def _submit_short():
            return "short", _exec_with_intent(
                sv, short_trade, short_market,
                position_id=position_id, mode=mode, logs=logs, attempt=1,
            )

        leg_results: dict[str, list[dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_long = pool.submit(_submit_long)
            f_short = pool.submit(_submit_short)
            for fut in as_completed([f_long, f_short]):
                try:
                    leg, res = fut.result()
                    leg_results[leg] = res
                except Exception as e:
                    logs.append(f"Parallel order exception: {e}")

        res_long = leg_results.get("long", [])
        res_short = leg_results.get("short", [])
        executed.extend(res_long)
        executed.extend(res_short)
        # Phase C contract (report §5.1): parallel mode is real-mode only (the
        # dry_run path returned earlier), so decisions use the normalized
        # OrderResult. A venue-confirmed PARTIAL is a REAL position on the
        # exchange — the leg counts as present and _reconcile trims to the
        # smaller side. The old status-string check treated partial as
        # "unfilled" and left the partial leg hanging (report §15.2).
        long_or = results_to_order_result(res_long, venue=long_venue_id)
        short_or = results_to_order_result(res_short, venue=short_venue_id)
        long_ok = long_or.state in (STATE_FILLED, STATE_PARTIAL)
        short_ok = short_or.state in (STATE_FILLED, STATE_PARTIAL)

        if long_or.state == STATE_UNKNOWN or short_or.state == STATE_UNKNOWN:
            # UNKNOWN ≠ failed: an unreadable order state is never rolled back
            # or aborted past — firing MORE orders on top of an unknown is what
            # creates duplicates. Return unknown; the reconciliation pass and
            # the operator resolve it via the positions API.
            logs.append(
                f"Parallel order state unknown: long={long_or.state} short={short_or.state} "
                "— no further orders, resolve via positions API"
            )
            return CrossVenueResult(False, "unknown", "", executed, logs)

        if long_ok and short_ok:
            lq = _exec_qty(res_long, target_qty)
            sq = _exec_qty(res_short, target_qty)
            pos_qty = _floor_qty(min(lq, sq), qty_prec)
            _record_position(
                {
                    "id": position_id,
                    "status": "open",
                    "strategy": "spread_convergence",
                    "mode": mode,
                    "dry_run": False,
                    "base": base,
                    "direction": (signal or {}).get("direction", "forward"),
                    "quote": quote,
                    "long_venue": long_venue_id,
                    "short_venue": short_venue_id,
                    "qty": pos_qty,
                    "long_qty": lq,
                    "short_qty": sq,
                    "long_price": res_long[0].get("exec_price", long_px),
                    "short_price": res_short[0].get("exec_price", short_px),
                    "trade_usd": trade_usd,
                    "entry_spread_pct": entry_spread_pct,
                    "signal": signal or {},
                    "opened_at": int(time.time() * 1000),
                    "parallel_legs": True,
                },
                positions_path,
            )
            recon_state = _reconcile(lq, sq)
            # P1.1: the ledger may now be naked/skewed/unverified — the result
            # must say so too, never an unconditional success.
            if recon_state != "hedged":
                if recon_state == "legs_unverified":
                    return CrossVenueResult(False, "unknown", position_id, executed, logs)
                return CrossVenueResult(False, recon_state, position_id, executed, logs)
            logs.append(f"Parallel both legs filled: long={lq} short={sq} {base}")
            return CrossVenueResult(True, "filled", position_id, executed, logs)

        if long_ok and not short_ok:
            logs.append("Parallel: long filled but short failed, rolling back long")
            outcome = _verified_rollback_leg(
                lv, base, quote, "long", target_qty, qty_prec, long_market,
                reason="parallel-legs short failed",
                config=config, logs=logs, executed=executed, position_id=position_id,
            )
            if outcome == "rolled_back":
                return CrossVenueResult(False, "rolled_back", "", executed, logs)
            if outcome == "unknown":
                return CrossVenueResult(False, "unknown", "", executed, logs)
            return CrossVenueResult(False, "naked", "", executed, logs)

        if short_ok and not long_ok:
            logs.append("Parallel: short filled but long failed, rolling back short")
            outcome = _verified_rollback_leg(
                sv, base, quote, "short", target_qty, qty_prec, short_market,
                reason="parallel-legs long failed",
                config=config, logs=logs, executed=executed, position_id=position_id,
            )
            if outcome == "rolled_back":
                return CrossVenueResult(False, "rolled_back", "", executed, logs)
            if outcome == "unknown":
                return CrossVenueResult(False, "unknown", "", executed, logs)
            return CrossVenueResult(False, "naked", "", executed, logs)

        logs.append("Parallel mode: both legs unfilled")
        return CrossVenueResult(False, "aborted", "", executed, logs)

    # ── Sequential mode (default): first leg → verify → second leg ────────
    # Step 4: open the first leg. §maker: on makerEntryVenues the leg is
    # attempted as a post-only order at the best bid first; zero fill or a
    # definitive reject falls back to the standard taker submit (attempt=2
    # client_oid — the maker attempt kept attempt=1).
    maker_venues, _ = maker_settings(sc_cfg)
    maker_res: list[dict[str, Any]] | None = None
    maker_attempted = False
    if (
        mode == MODE_REAL
        and not parallel_legs
        and str(long_venue_id).lower() in maker_venues
    ):
        maker_attempted = True
        maker_res = _maker_open_long(
            lv,
            base=base,
            quote=quote,
            long_venue_id=long_venue_id,
            trade=long_trade,
            market=long_market,
            sc_cfg=sc_cfg,
            position_id=position_id,
            mode=mode,
            logs=logs,
            executed=executed,
            base_amount=base_amount,
            qty_prec=qty_prec,
        )
    res_long = maker_res if maker_res is not None else _exec_with_intent(
        lv, long_trade, long_market,
        position_id=position_id, mode=mode, logs=logs,
        attempt=2 if maker_attempted else 1,
    )
    executed.extend(res_long)
    long_state = fill_state(res_long)
    long_fill_px = float(res_long[0].get("exec_price") or 0.0) if res_long else 0.0

    if long_state in ADVERSE_STATES:
        # A failed/timeout reply is NOT proof the order did not land — resolve
        # via the positions API before declaring a clean abort (review P0.2).
        time.sleep(0.3)
        held = _verify_leg_qty(lv, base, "long", quote)
        if held is None:
            send_notification(
                "SPREAD OPEN UNKNOWN",
                f"{position_id} {base}: long order failed on {long_venue_id} and the "
                f"position check is unavailable — verify manually before trading",
                config,
            )
            return CrossVenueResult(
                False, "unknown", "", executed,
                logs + ["Long leg failed AND position verification unavailable — UNKNOWN state"],
            )
        if held <= _QTY_EPS:
            logs.append(
                f"Long leg failed (verified flat): {res_long[0].get('error') if res_long else 'no result'}"
            )
            return CrossVenueResult(False, "aborted", "", executed, logs)
        logs.append(f"Long order reported failure but venue holds {held} {base} — treating as partial fill")
        long_state = STATE_PARTIAL
        exec_qty = _floor_qty(held, qty_prec)
        long_fill_px = float(res_long[0].get("exec_price") or long_px) if res_long else long_px
    else:
        exec_qty = _floor_qty(_exec_qty(res_long, base_amount), qty_prec)
        if exec_qty <= _QTY_EPS:
            # "filled" verdict with no quantity — resolve via positions API
            held = _verify_leg_qty(lv, base, "long", quote)
            exec_qty = _floor_qty(held, qty_prec) if held is not None else 0.0
            if exec_qty <= _QTY_EPS:
                logs.append("Long leg reported filled but exec_qty/position are zero — UNKNOWN")
                return CrossVenueResult(False, "unknown", "", executed, logs)
    if long_fill_px <= 0:
        long_fill_px = long_px
    logs.append(
        f"Step 4-5: long leg {long_state} {long_venue_id} open_long {exec_qty} @ {long_fill_px}"
    )

    def _rollback_long(why: str) -> CrossVenueResult:
        outcome = _verified_rollback_leg(
            lv, base, quote, "long", exec_qty, qty_prec, long_market,
            reason=why, config=config, logs=logs, executed=executed,
            position_id=position_id,
        )
        if outcome == "rolled_back":
            return CrossVenueResult(False, "rolled_back", "", executed, logs)
        if outcome == "unknown":
            return CrossVenueResult(False, "unknown", "", executed, logs)
        return CrossVenueResult(False, "naked", "", executed, logs)

    # Price protection (review P0.7): the hedge decision uses the ACTUAL first
    # fill, not the pre-trade signal. Gate 1 — fill vs the worst book level the
    # signal was sized against; Gate 2 — re-project the hedge spread from the
    # CURRENT short book when the fill slipped: hedging into a negative gross
    # spread locks in a guaranteed loss → roll back instead.
    max_dev_pct = float(sc_cfg.get("maxFillDeviationPct", 0.5) or 0.0)
    if max_dev_pct > 0 and signal:
        worst = float(signal.get("long_worst_price") or 0.0)
        if worst > 0 and long_fill_px > worst * (1.0 + max_dev_pct / 100.0):
            logs.append(
                f"PRICE PROTECTION: long fill {long_fill_px} is worse than the worst "
                f"book level {worst} by >{max_dev_pct}% — rolling back"
            )
            return _rollback_long("long fill worse than worst book level")

    # Gate 2 (review C3 — runs ALWAYS, not only when the first leg slipped):
    # re-project the hedge gross spread from the CURRENT short book right
    # before the hedge order. The expensive venue's bids can collapse during
    # the ~1s between signal and hedge — hedging into a negative gross spread
    # locks in a guaranteed loss → roll back instead.
    if max_dev_pct > 0 and signal:
        try:
            from market.spread_signal import fetch_books, vwap_fill

            books = fetch_books(
                [short_venue_id], base, quote,
                limit=int(sc_cfg.get("bookLimit", 50)),
            )
            sb = (books.get(short_venue_id) or {}).get("book")
            if sb and sb.get("bids"):
                hedge_fill = vwap_fill(sb["bids"], exec_qty)
                projected = (hedge_fill["avg_price"] - long_fill_px) / long_fill_px * 100.0
                if projected <= 0:
                    logs.append(
                        f"PRICE PROTECTION: re-projected hedge gross {projected:.4f}% ≤ 0 "
                        f"(edge gone) — rolling back"
                    )
                    return _rollback_long("edge gone before hedge order")
                logs.append(f"Re-projected hedge gross {projected:.4f}% — proceeding")
            else:
                logs.append("Hedge edge re-check skipped (short book unavailable) — proceeding on pre-trade signal")
        except Exception as e:  # noqa: BLE001 — re-check is best-effort
            logs.append(f"Hedge edge re-check skipped ({e}) — proceeding on pre-trade signal")

    # Step 6: immediately open the second leg with the ACTUAL first-leg qty.
    short_trade["amount_base"] = exec_qty
    short_trade["amount_usdt"] = round(exec_qty * short_px, 4)
    res_short = _exec_with_intent(
        sv, short_trade, short_market,
        position_id=position_id, mode=mode, logs=logs, attempt=1,
    )
    executed.extend(res_short)
    short_state = fill_state(res_short)

    if short_state in ADVERSE_STATES:
        # timeout ≠ rejected — resolve the short leg via positions first; a
        # blind rollback here is what creates naked positions (review P0.8).
        time.sleep(0.3)
        held_s = _verify_leg_qty(sv, base, "short", quote)
        if held_s is None:
            send_notification(
                "SPREAD OPEN UNKNOWN",
                f"{position_id} {base}: short order failed on {short_venue_id}, long leg "
                f"{exec_qty} is OPEN, position check unavailable — verify manually",
                config,
            )
            return CrossVenueResult(
                False, "unknown", "", executed,
                logs + ["Short leg failed AND position verification unavailable — UNKNOWN; long leg is open"],
            )
        if held_s > _QTY_EPS:
            logs.append(f"Short order reported failure but venue holds {held_s} {base} — treating as partial fill")
            short_state = STATE_PARTIAL
            res_short_qty = _floor_qty(held_s, qty_prec)
        else:
            logs.append("Short leg failed (verified flat) — rolling back long leg")
            send_notification(
                "Spread Pair Leg Failure",
                f"{short_venue_id} open_short {base} failed; rolling back {long_venue_id} close_long {exec_qty}",
                config,
            )
            return _rollback_long("spread-convergence short leg failed")
    else:
        res_short_qty = _floor_qty(_exec_qty(res_short, exec_qty), qty_prec)

    short_fill_px = float(res_short[0].get("exec_price") or short_px) if res_short else short_px
    if short_fill_px <= 0:
        short_fill_px = short_px
    logs.append(
        f"Step 6-7: short leg {short_state} {short_venue_id} open_short {res_short_qty} @ {short_fill_px}"
    )
    if short_state == "partial":
        send_notification(
            "SPREAD OPEN PARTIAL LEG",
            f"{position_id} {base}: short leg partial {res_short_qty}/{exec_qty} — "
            f"reconciling to the smaller leg",
            config,
        )

    # Step 9: persist REAL executed prices and the captured spread.
    real_entry_spread = (short_fill_px - long_fill_px) / long_fill_px * 100.0
    if real_entry_spread <= 0:
        # Both legs are open and hedged, but the captured gross spread is
        # negative — the short venue's book moved inside the execution gap.
        # Closing immediately realizes a loss; the operator decides (stop-loss
        # / max-hold apply from here on).
        send_notification(
            "SPREAD OPEN NEGATIVE",
            f"{position_id} {base}: both legs filled at a NEGATIVE gross spread "
            f"{real_entry_spread:.4f}% (long@{long_venue_id} {long_fill_px}, "
            f"short@{short_venue_id} {short_fill_px}) — consider manual close",
            config,
        )
    _record_position(
        {
            "id": position_id,
            "status": "open",
            "strategy": "spread_convergence",
            "mode": mode,
            "dry_run": False,
            "base": base,
            "direction": (signal or {}).get("direction", "forward"),
            "quote": quote,
            "long_venue": long_venue_id,
            "short_venue": short_venue_id,
            "qty": _floor_qty(min(exec_qty, res_short_qty), qty_prec),
            "long_qty": exec_qty,
            "short_qty": res_short_qty,
            "long_price": long_fill_px,
            "short_price": short_fill_px,
            "trade_usd": trade_usd,
            "entry_spread_pct": round(real_entry_spread, 6),
            "signal": signal or {},
            "opened_at": int(time.time() * 1000),
            "state": "hedged",
            "partial_legs": short_state == "partial" or long_state == "partial",
        },
        positions_path,
    )
    # Step 7: reconcile actual quantities (verified inside). The result must
    # reflect the FINAL state: naked/skewed/unverified → ok=False (review P1.1).
    recon_state = _reconcile(exec_qty, res_short_qty)
    if recon_state != "hedged":
        if recon_state == "legs_unverified":
            return CrossVenueResult(False, "unknown", position_id, executed, logs)
        return CrossVenueResult(False, recon_state, position_id, executed, logs)
    return CrossVenueResult(True, "filled", position_id, executed, logs)


def self_log_demo_balance(
    config: dict[str, Any] | None,
    positions_path: Path,
    logs: list[str],
) -> None:
    """Demo-mode helper: log the virtual balance and free margin after a change.

    Free margin = balance − Σ(2 × trade_usd) over open demo pairs (margin locked
    1x per leg). Negative free margin does NOT block paper trading (any amounts
    is the point of demo), it just means the setup is unrealistic for live.
    """
    try:
        from execution.pure_futures_executor import load_pure_futures_positions

        acc = load_demo_account(config, data_dir=positions_path.parent)
        locked = sum(
            2.0 * float(p.get("trade_usd", 0) or 0)
            for p in load_pure_futures_positions(positions_path)
            if p.get("status") == "open" and normalize_mode(p.get("mode")) == MODE_DEMO
        )
        free = float(acc["balance_usdt"]) - locked
        logs.append(
            f"[DEMO] balance={acc['balance_usdt']:.2f} USDT, locked={locked:.2f}, "
            f"free={free:.2f}"
            + ("  (⚠ free margin negative — unrealistic for live)" if free < 0 else "")
        )
    except Exception as e:  # demo accounting must never block paper trading
        logs.append(f"[DEMO] balance info unavailable: {e}")


def _close_spread_pair_impl(
    position_id: str,
    *,
    dry_run: bool | None = None,
    mode: str | None = None,
    quote: str = "USDT",
    config: dict[str, Any] | None = None,
    long_venue: Any = None,
    short_venue: Any = None,
    positions_path: Path = POSITIONS_PATH,
    exit_reason: str = "spread_converged",
) -> CrossVenueResult:
    """Close an open spread-convergence pair (short leg first; re-hedge if the
    long close fails). Persists the realized exit spread and capture.

    Demo-mode positions additionally book virtual PnL (gross − taker fees)
    into the demo account.
    """
    pos = _get_open_position(position_id, positions_path)
    if pos is None:
        return CrossVenueResult(
            False, "aborted", logs=[f"open position not found {position_id}"]
        )
    base = str(pos["base"])
    long_id = str(pos["long_venue"])
    short_id = str(pos["short_venue"])
    if mode is not None and normalize_mode(mode):
        dry_run = mode_dry_run(normalize_mode(mode))
    if dry_run is None:
        dry_run = bool(pos.get("dry_run", True))
    # Accounting mode comes from the position record (an old demo position
    # must close as demo even if the caller passed a different mode override).
    pos_mode = normalize_mode(pos.get("mode")) or (
        MODE_DEMO if dry_run else MODE_REAL
    )

    lv = _venue(long_id, long_venue)
    sv = _venue(short_id, short_venue)
    long_mkt = _leg_market(lv, base, quote, futures=True)
    short_mkt = _leg_market(sv, base, quote, futures=True)
    long_px = float(long_mkt.get("price") or pos.get("long_price") or 0.0)
    short_px = float(short_mkt.get("price") or pos.get("short_price") or 0.0)

    qty = float(
        pos.get("qty") or min(float(pos.get("long_qty", 0)), float(pos.get("short_qty", 0)))
    )
    qty_prec = min(int(long_mkt["quantity_precision"]), int(short_mkt["quantity_precision"]))
    qty = _floor_qty(qty, qty_prec)
    if qty <= 0:
        return CrossVenueResult(False, "aborted", position_id, logs=["invalid position quantity"])

    logs: list[str] = []
    reason = f"Spread-convergence close {position_id} ({exit_reason})"
    short_close = _make_futures_trade(base, "close_short", qty, short_px, qty_prec, reason)
    long_close = _make_futures_trade(base, "close_long", qty, long_px, qty_prec, reason)
    short_market = {base: short_mkt}
    long_market = {base: long_mkt}
    executed: list[dict[str, Any]] = []

    if dry_run:
        # Paper mode: record a simulated exit spread from the live books so the
        # ledger captures "signal vs reality" for strategy evaluation.
        sim_exit_spread = None
        try:
            from market.spread_signal import compute_exit_signal

            books = {}
            from market.spread_signal import fetch_books as _fb

            books = _fb([long_id, short_id], base, quote,
                        limit=int(((config or {}).get("spreadConvergence") or {}).get("bookLimit", 50)))
            esig = compute_exit_signal(pos, books)
            if esig.get("ok"):
                sim_exit_spread = esig["exit_spread_pct"]
        except Exception:
            pass
        close_info: dict[str, Any] = {
            "dry_run": True,
            "mode": pos_mode,
            "exit_reason": exit_reason,
        }
        if sim_exit_spread is not None:
            entry_spread0 = float(pos.get("entry_spread_pct", 0.0) or 0.0)
            close_info.update({
                "exit_spread_pct": sim_exit_spread,
                "entry_spread_pct": entry_spread0,
                "capture_pct": round(entry_spread0 - sim_exit_spread, 6),
            })
            if esig.get("long_exit_price") and esig.get("short_exit_price"):
                close_info["long_price"] = float(esig["long_exit_price"])
                close_info["short_price"] = float(esig["short_exit_price"])
        executed.extend(sv.execute_trades([short_close], short_market, dry_run=True))
        executed.extend(lv.execute_trades([long_close], long_market, dry_run=True))
        if pos_mode == MODE_DEMO:
            pnl = record_demo_close(pos, close_info, config, data_dir=positions_path.parent)
            close_info.update({
                "gross_pnl_usd": round(pnl["gross_pnl_usd"], 6),
                "fees_usd": round(pnl["fees_usd"], 6),
                "net_pnl_usd": round(pnl["net_pnl_usd"], 6),
                "balance_after_usdt": pnl["balance_after_usdt"],
            })
            logs.append(
                f"[DEMO] net PnL {pnl['net_pnl_usd']:+.4f} USD "
                f"(gross {pnl['gross_pnl_usd']:+.4f} − fees {pnl['fees_usd']:.4f}) | "
                f"balance {pnl['balance_after_usdt']:.2f} USDT"
            )
        _mark_closed(position_id, close_info, positions_path)
        logs.append(f"[{pos_mode.upper()}] close spread-convergence {base} qty={qty} ({exit_reason})")
        return CrossVenueResult(True, "simulated", position_id, executed, logs)

    # ── Real close: verify the ACTUAL legs first (review P0.4) ────────────
    # The ledger record may drift from reality (partial closes, manual
    # actions, delayed fills) — the exchange is the source of truth.
    sc_cfg = (config or {}).get("spreadConvergence") or {}
    qty_tolerance_pct = float(sc_cfg.get("qtyTolerancePct", 0.1) or 0.1)
    long_left, short_left = _verify_legs(lv, sv, base, quote, logs)
    if long_left is None or short_left is None:
        # Fail-closed: without verified leg sizes no order is safe here.
        send_notification(
            "SPREAD CLOSE UNVERIFIED",
            f"{position_id} {base}: position check unavailable — close refused, "
            f"verify both venues manually",
            config,
        )
        _update_position(position_id, {"state": "close_unverified"}, positions_path)
        return CrossVenueResult(
            False, "unknown", position_id, executed,
            logs + ["Position verification unavailable — close refused (fail-closed)"],
        )

    if long_left <= _QTY_EPS and short_left <= _QTY_EPS:
        # Already flat on both venues (previous partial close / manual close):
        # self-heal the ledger instead of sending doomed reduce-only orders.
        _mark_closed(
            position_id,
            {"exit_reason": exit_reason, "note": "verified already flat on both venues"},
            positions_path,
        )
        logs.append("VERIFIED already flat on both venues — ledger closed")
        return CrossVenueResult(True, "filled", position_id, executed, logs)

    logs.append(
        f"Verified legs: long={long_left} short={short_left} (record qty={qty})"
    )
    close_short_qty = _floor_qty(short_left, qty_prec)
    close_long_qty = _floor_qty(long_left, qty_prec)

    # Short leg first (it is the riskier leg to leave open).
    maker_exit_venues, _ = maker_exit_settings(sc_cfg)
    closed_short = 0.0
    res_short: list[dict[str, Any]] = []
    if close_short_qty > _QTY_EPS:
        short_close["amount_base"] = close_short_qty
        short_close["amount_usdt"] = round(close_short_qty * short_px, 4)
        if str(short_id).lower() in maker_exit_venues:
            # §maker-exit: post-only close first; the helper finishes the leg
            # itself (taker remainder / full fallback) and appends every
            # audit row to `executed`.
            res_short = _maker_close_leg(
                sv, short_close, short_market,
                base=base, quote=quote, sc_cfg=sc_cfg,
                position_id=position_id, mode=MODE_REAL, logs=logs,
                executed=executed,
            )
        else:
            res_short = _exec_with_intent(
                sv, short_close, short_market,
                position_id=position_id, mode=MODE_REAL, logs=logs, attempt=1,
            )
            executed.extend(res_short)
        st_short = fill_state(res_short)
        closed_short = _exec_qty(res_short, 0.0) if st_short not in ADVERSE_STATES else 0.0
        logs.append(
            f"Short close {short_id}: {st_short} {closed_short}/{close_short_qty} {base}"
        )
    else:
        logs.append(f"Short leg verified flat — no short close order needed")

    # Long leg — for its ACTUAL size, independent of the short outcome.
    closed_long = 0.0
    res_long: list[dict[str, Any]] = []
    if close_long_qty > _QTY_EPS:
        long_close["amount_base"] = close_long_qty
        long_close["amount_usdt"] = round(close_long_qty * long_px, 4)
        if str(long_id).lower() in maker_exit_venues:
            res_long = _maker_close_leg(
                lv, long_close, long_market,
                base=base, quote=quote, sc_cfg=sc_cfg,
                position_id=position_id, mode=MODE_REAL, logs=logs,
                executed=executed,
            )
        else:
            res_long = _exec_with_intent(
                lv, long_close, long_market,
                position_id=position_id, mode=MODE_REAL, logs=logs, attempt=1,
            )
            executed.extend(res_long)
        st_long = fill_state(res_long)
        closed_long = _exec_qty(res_long, 0.0) if st_long not in ADVERSE_STATES else 0.0
        logs.append(
            f"Long close {long_id}: {st_long} {closed_long}/{close_long_qty} {base}"
        )
    else:
        logs.append(f"Long leg verified flat — no long close order needed")

    # ── Verify the ACTUAL outcome on both venues before touching the ledger ──
    time.sleep(0.2)
    lq_v, sq_v = _verify_legs(lv, sv, base, quote, logs)
    if lq_v is None or sq_v is None:
        send_notification(
            "SPREAD CLOSE UNVERIFIED",
            f"{position_id} {base}: close orders sent but the post-close position "
            f"check is unavailable — state UNKNOWN, verify both venues manually",
            config,
        )
        _update_position(
            position_id,
            {
                "state": "close_unverified",
                "last_close_attempt": {
                    "ts": int(time.time() * 1000),
                    "exit_reason": exit_reason,
                    "closed_short": closed_short,
                    "closed_long": closed_long,
                },
            },
            positions_path,
        )
        return CrossVenueResult(
            False, "unknown", position_id, executed,
            logs + ["Post-close position verification unavailable — UNKNOWN state"],
        )

    if lq_v <= _QTY_EPS and sq_v <= _QTY_EPS:
        # VERIFIED flat on both venues — only now may the ledger be closed.
        short_exit_px = float(res_short[0].get("exec_price") or short_px) if res_short else short_px
        long_exit_px = float(res_long[0].get("exec_price") or long_px) if res_long else long_px
        exit_spread = (short_exit_px - long_exit_px) / long_exit_px * 100.0
        entry_spread = float(pos.get("entry_spread_pct", 0.0) or 0.0)
        _mark_closed(
            position_id,
            {
                "exit_reason": exit_reason,
                "short_price": short_exit_px,
                "long_price": long_exit_px,
                "entry_spread_pct": entry_spread,
                "exit_spread_pct": round(exit_spread, 6),
                "capture_pct": round(entry_spread - exit_spread, 6),
                "closed_short_qty": closed_short,
                "closed_long_qty": closed_long,
                "verified": True,
            },
            positions_path,
        )
        logs.append(
            f"CLOSE VERIFIED flat: exit_spread={exit_spread:.4f}% "
            f"capture={entry_spread - exit_spread:.4f}%"
        )
        return CrossVenueResult(True, "filled", position_id, executed, logs)

    if lq_v > _QTY_EPS and sq_v > _QTY_EPS:
        # Both legs remain → still hedged (sizes may differ). Keep the
        # position open with the ACTUAL remaining sizes; the watcher retries.
        lq_f, sq_f = _floor_qty(lq_v, qty_prec), _floor_qty(sq_v, qty_prec)
        _update_position(
            position_id,
            {
                "long_qty": lq_f,
                "short_qty": sq_f,
                "qty": _floor_qty(min(lq_v, sq_v), qty_prec),
                "state": "hedged" if _leg_qty_match(lq_v, sq_v, qty_tolerance_pct * 2) else "skewed",
                "last_close_attempt": {
                    "ts": int(time.time() * 1000),
                    "exit_reason": exit_reason,
                    "closed_short": closed_short,
                    "closed_long": closed_long,
                    "outcome": "partial",
                },
            },
            positions_path,
        )
        send_notification(
            "SPREAD CLOSE PARTIAL",
            f"{position_id} {base}: close incomplete, position remains hedged "
            f"(long={lq_v} short={sq_v}) — the watcher will retry",
            config,
        )
        return CrossVenueResult(False, "partial", position_id, executed, logs)

    # One leg flat, the other remains → NAKED: re-open the closed leg (re-hedge),
    # then verify the hedge actually exists.
    if lq_v > _QTY_EPS:
        hedge_side, hedge_venue, hedge_market, hedge_px = "short", sv, short_market, short_px
        remaining = _floor_qty(lq_v, qty_prec)
        naked_desc = f"{long_id} long {lq_v} {base} unhedged"
    else:
        hedge_side, hedge_venue, hedge_market, hedge_px = "long", lv, long_market, long_px
        remaining = _floor_qty(sq_v, qty_prec)
        naked_desc = f"{short_id} short {sq_v} {base} unhedged"

    logs.append(
        f"Naked after close ({naked_desc}) — re-opening {hedge_side} {remaining} to restore hedge"
    )
    send_notification(
        "Spread Pair Close Rollback",
        f"{position_id} {base}: re-opening {getattr(hedge_venue, 'venue_id', '?')} "
        f"open_{hedge_side} {remaining} to restore the hedge",
        config,
    )
    hedge_trade = _make_futures_trade(
        base, f"open_{hedge_side}", remaining, hedge_px, qty_prec,
        "RE-HEDGE: spread-convergence close left a naked leg",
    )
    res_rb = _exec_with_intent(
        hedge_venue, hedge_trade, hedge_market,
        position_id=position_id, mode=MODE_REAL, logs=logs, attempt=2,
    )
    executed.extend(res_rb)
    time.sleep(0.2)
    lq_v2, sq_v2 = _verify_legs(lv, sv, base, quote, logs)
    if lq_v2 is not None and sq_v2 is not None and lq_v2 > _QTY_EPS and sq_v2 > _QTY_EPS:
        lq_f2, sq_f2 = _floor_qty(lq_v2, qty_prec), _floor_qty(sq_v2, qty_prec)
        _update_position(
            position_id,
            {
                "long_qty": lq_f2,
                "short_qty": sq_f2,
                "qty": _floor_qty(min(lq_v2, sq_v2), qty_prec),
                "state": "hedged",
                "last_close_attempt": {
                    "ts": int(time.time() * 1000),
                    "exit_reason": exit_reason,
                    "outcome": "re_hedged",
                    "closed_short": closed_short,
                    "closed_long": closed_long,
                },
            },
            positions_path,
        )
        logs.append(
            f"RE-HEDGE VERIFIED: long={lq_v2} short={sq_v2} — position remains open"
        )
        return CrossVenueResult(False, "rolled_back", position_id, executed, logs)

    send_notification(
        "NAKED SPREAD POSITION",
        f"Spread-convergence close rollback failed: {naked_desc} — manual action required",
        config,
    )
    if lq_v2 is not None and sq_v2 is not None:
        _update_position(
            position_id,
            {
                "state": "naked",
                "long_qty": _floor_qty(lq_v2, qty_prec),
                "short_qty": _floor_qty(sq_v2, qty_prec),
                "qty": _floor_qty(max(lq_v2, sq_v2), qty_prec),
            },
            positions_path,
        )
    else:
        _update_position(position_id, {"state": "naked"}, positions_path)
    logs.append("Re-hedge failed or unverifiable — position NAKED, requires manual handling")
    return CrossVenueResult(False, "naked", position_id, executed, logs)
