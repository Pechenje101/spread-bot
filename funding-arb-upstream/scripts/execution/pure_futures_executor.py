#!/usr/bin/env python3
"""Pure futures cross-venue executor — perp + perp funding rate spread arbitrage executor.

MVP scope:
  - open: long_venue open_long + short_venue open_short
  - close: short leg close_short + long leg close_long
  - dry-run / live share an independent ledger: scripts/data/pure-futures/positions.json
  - Best-effort rollback on leg failure; naked state if rollback fails, requires manual handling.

Note: Cross-exchange execution has no true atomicity. This module only handles engineering-level
two-leg rollback and recording; it does not address cross-venue margin migration,
liquidation monitoring, or funding period mismatch (Phase 2 risk controls)."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.file_lock import lock_exclusive, unlock  # noqa: E402
from core.notify import send_notification  # noqa: E402
from core.trading_mode import assert_not_real_mode  # noqa: E402
from execution.cross_venue_executor import (  # noqa: E402
    CrossVenueResult,
    _exec_qty,
    _filled,
    _floor_qty,
    _leg_market,
)
from venues import get_venue  # noqa: E402

POSITIONS_PATH = SCRIPTS_DIR / "data" / "pure-futures" / "positions.json"
MAX_MARK_PRICE_SPREAD_PCT = 1.0
MARGIN_BUFFER = 1.05

# Venue symbol tokens that carry no base-asset meaning (position matching).
# Same semantics as execution/spread_convergence_executor._sym_is_base — kept
# local to avoid a circular import; both must stay in sync (regression tests
# pin both: a prefix match like SOLVUSDT for base SOL must never match).
_QUOTE_TOKENS = {"", "SWAP", "PERP", "USD", "USDT", "USDC"}
_QTY_EPS = 1e-9


def _sym_is_base(sym: str, base: str) -> bool:
    """Match a venue position symbol to the bot's base symbol (no prefix collisions)."""
    s = str(sym).upper()
    b = base.upper()
    if not s or not s.startswith(b):
        return False
    rest = s[len(b):]
    tokens = [t for t in re.split(r"[^A-Z0-9]", rest) if t]
    return all(t in _QUOTE_TOKENS for t in tokens)


def load_pure_futures_positions(path: Path = POSITIONS_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_positions(
    positions: list[dict[str, Any]], path: Path = POSITIONS_PATH
) -> None:
    """Atomic write: write to temp file then rename (crash-safe)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(positions, ensure_ascii=False, separators=(",", ":"))
    fd, tmp_path = tempfile.mkstemp(
        dir=str(path.parent), prefix=".positions-", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
        os.replace(tmp_path, str(path))
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _with_position_lock(path: Path):
    """Acquire exclusive lock on position file for safe concurrent access."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    lock_fd = open(lock_path, "w")
    try:
        lock_exclusive(lock_fd)
    except BaseException:
        lock_fd.close()
        raise
    return lock_fd


def _persist_event(kind: str, *, position_id: str | None = None,
                   base: str | None = None, venue: str | None = None,
                   mode: str | None = None, detail: dict[str, Any] | None = None) -> None:
    """Phase E: §13.1 audit event + position mirror sync (best-effort)."""
    try:
        from core.persistence import record_event

        record_event(kind, position_id=position_id, base=base, venue=venue,
                     mode=mode, detail=detail)
    except Exception:
        pass


def _record_position(record: dict[str, Any], path: Path = POSITIONS_PATH) -> None:
    lock_fd = _with_position_lock(path)
    try:
        positions = load_pure_futures_positions(path)
        positions.append(record)
        _save_positions(positions, path)
    finally:
        unlock(lock_fd)
        lock_fd.close()
    _persist_event(
        "position_opened",
        position_id=str(record.get("id", "")) or None,
        base=record.get("base"),
        mode=record.get("mode"),
        detail={"strategy": record.get("strategy"),
                "long_venue": record.get("long_venue"),
                "short_venue": record.get("short_venue"),
                "trade_usd": record.get("trade_usd"),
                "dry_run": record.get("dry_run")},
    )
    from core.persistence import upsert_position

    upsert_position(record)


def _mark_closed(
    position_id: str, close_info: dict[str, Any], path: Path = POSITIONS_PATH
) -> bool:
    lock_fd = _with_position_lock(path)
    closed_row: dict[str, Any] | None = None
    try:
        positions = load_pure_futures_positions(path)
        for p in positions:
            if p.get("id") == position_id and p.get("status") == "open":
                p["status"] = "closed"
                p["closed_at"] = int(time.time() * 1000)
                p["close_info"] = close_info
                _save_positions(positions, path)
                closed_row = p
                return True
        return False
    finally:
        unlock(lock_fd)
        lock_fd.close()
        if closed_row is not None:
            _persist_event(
                "position_closed",
                position_id=position_id,
                base=closed_row.get("base"),
                mode=closed_row.get("mode"),
                detail={"exit_reason": (close_info or {}).get("exit_reason"),
                        "net_pnl_usd": (close_info or {}).get("net_pnl_usd"),
                        "capture_pct": (close_info or {}).get("capture_pct")},
            )
            from core.persistence import upsert_position

            upsert_position(closed_row)


def _get_open_position(
    position_id: str, path: Path = POSITIONS_PATH
) -> dict[str, Any] | None:
    for p in load_pure_futures_positions(path):
        if p.get("id") == position_id and p.get("status") == "open":
            return p
    return None


def _update_position(
    position_id: str, updates: dict[str, Any], path: Path = POSITIONS_PATH
) -> bool:
    lock_fd = _with_position_lock(path)
    updated_row: dict[str, Any] | None = None
    try:
        positions = load_pure_futures_positions(path)
        for p in positions:
            if p.get("id") == position_id and p.get("status") == "open":
                p.update(updates)
                _save_positions(positions, path)
                updated_row = p
                return True
        return False
    finally:
        unlock(lock_fd)
        lock_fd.close()
        if updated_row is not None:
            _persist_event(
                "position_updated",
                position_id=position_id,
                base=updated_row.get("base"),
                mode=updated_row.get("mode"),
                detail=updates,
            )
            from core.persistence import upsert_position

            upsert_position(updated_row)


def _venue(venue_id: str, injected: Any = None):
    return injected or get_venue({"venue": {"type": venue_id}})


def _check_futures_margin(
    venue: Any, venue_id: str, quote: str, required_usd: float, logs: list[str]
) -> bool:
    """Verify futures USDT >= required; if insufficient, attempt earn->spot->futures chain.

    Chain: futures low -> transfer from spot -> spot low -> redeem from earn -> transfer again.
    Returns False if margin is confirmed insufficient (should abort opening).
    On balance API errors, skip verification (don't block trades on transient API failures).
    """
    try:
        balances = venue.fetch_usdt_account_balances()
    except Exception as e:
        logs.append(f"{venue_id}: margin query failed, skipping check ({e})")
        return True
    futures_avail = float(balances.get("futures", 0) or 0)
    if futures_avail >= required_usd:
        return True
    shortfall = required_usd - futures_avail
    spot_avail = float(balances.get("spot", 0) or 0)

    # Step 1: earn → spot (Bitget only, only when spot is insufficient)
    if spot_avail < shortfall and venue_id == "bitget":
        earn_shortfall = shortfall - spot_avail
        earn_redeemed = _redeem_bitget_earn(quote, earn_shortfall, logs)
        if earn_redeemed > 0:
            import time as _t

            _t.sleep(1.0)
            spot_avail += earn_redeemed

    # Step 2: spot → futures
    if spot_avail >= shortfall:
        try:
            if venue.transfer_asset(quote, shortfall, "spot", "futures"):
                logs.append(f"{venue_id}: spot->futures transfer {shortfall:.2f} {quote}")
                return True
        except Exception as e:
            logs.append(f"{venue_id}: transfer failed ({e})")
    logs.append(
        f"{venue_id}: insufficient margin futures={futures_avail:.2f} "
        f"spot={spot_avail:.2f} need {required_usd:.2f}"
    )
    return False


_EARN_PRODUCTS = {"USDT": "964334561256718336"}
_MIN_REDEEM_USDT = 1.0


def _redeem_bitget_earn(coin: str, amount: float, logs: list[str]) -> float:
    """Redeem from Bitget flexible earn. Returns redeemed amount on success, 0 on failure."""
    pid = _EARN_PRODUCTS.get(coin)
    if not pid:
        return 0.0
    if amount < _MIN_REDEEM_USDT:
        return 0.0
    try:
        from venues.bitget import _api_call as _bitget_api

        # Query earn balance
        data = _bitget_api("GET", "/api/v2/earn/account/assets")
        earn_bal = 0.0
        for a in data.get("data", []):
            if a.get("coin") == coin:
                earn_bal = float(a.get("amount", "0"))
                break
        if earn_bal < _MIN_REDEEM_USDT:
            logs.append(f"bitget earn: {coin} earn balance {earn_bal:.2f}, no need to redeem")
            return 0.0
        redeem_amt = min(amount, earn_bal)
        # Redeem
        result = _bitget_api(
            "POST",
            "/api/v2/earn/savings/redeem",
            body={
                "productId": pid,
                "periodType": "flexible",
                "amount": f"{redeem_amt:.2f}",
            },
        )
        if result.get("code") == "00000":
            logs.append(f"bitget earn: redeemed {redeem_amt:.2f} {coin} to spot")
            return redeem_amt
        else:
            logs.append(f"bitget earn: redeem failed {result.get('msg', '')}")
            return 0.0
    except Exception as e:
        logs.append(f"bitget earn: redeem exception ({e})")
        return 0.0


def _make_futures_trade(
    base: str, typ: str, qty: float, px: float, qprec: int, reason: str
) -> dict[str, Any]:
    return {
        "symbol": base,
        "type": typ,
        "amount_base": qty,
        "amount_usdt": round(qty * px, 4),
        "quantity_precision": qprec,
        "reason": reason,
    }


def open_pure_futures_pair(
    base: str,
    long_venue_id: str,
    short_venue_id: str,
    trade_usd: float,
    *,
    dry_run: bool = True,
    quote: str = "USDT",
    direction: str = "forward",
    max_mark_spread_pct: float = MAX_MARK_PRICE_SPREAD_PCT,
    config: dict[str, Any] | None = None,
    long_venue: Any = None,
    short_venue: Any = None,
    positions_path: Path = POSITIONS_PATH,
    capital_buffer_pct: float = 0.0,
) -> CrossVenueResult:
    """Open a pure futures funding-spread pair: long perp on one venue, short perp on another.

    capital_buffer_pct: additional margin reservation recommended by settle-mismatch planner
    (% of notional), factored into pre-open balance check.
    """
    # Legacy executor is DEMO-ONLY (review report §4 P0.1): the real-mode guard
    # lives HERE, inside the executor, so a direct call (manual CLI, script,
    # future refactor) cannot bypass the launcher-level safety gate.
    assert_not_real_mode("demo" if dry_run else "real")

    logs: list[str] = []
    executed: list[dict[str, Any]] = []
    lv = _venue(long_venue_id, long_venue)
    sv = _venue(short_venue_id, short_venue)

    long_mkt = _leg_market(lv, base, quote, futures=True)
    short_mkt = _leg_market(sv, base, quote, futures=True)
    long_px = float(long_mkt.get("price") or 0.0)
    short_px = float(short_mkt.get("price") or 0.0)
    if long_px <= 0 or short_px <= 0:
        return CrossVenueResult(
            False, "aborted", logs=[f"perp price unavailable long={long_px} short={short_px}"]
        )

    mark_spread_pct = abs(long_px - short_px) / max(long_px, short_px) * 100.0
    if mark_spread_pct > max_mark_spread_pct:
        return CrossVenueResult(
            False,
            "aborted",
            logs=[
                f"Inter-venue perp mark spread {mark_spread_pct:.2f}% > {max_mark_spread_pct}%, rejecting open"
            ],
        )

    qty_prec = min(
        int(long_mkt["quantity_precision"]), int(short_mkt["quantity_precision"])
    )
    ref_px = max(long_px, short_px)
    base_amount = _floor_qty(trade_usd / ref_px, qty_prec)
    if base_amount <= 0:
        return CrossVenueResult(
            False, "aborted", logs=["Quantity floored to 0, trade_usd too small"]
        )
    for leg_name, mkt in (("long", long_mkt), ("short", short_mkt)):
        if trade_usd < mkt["min_trade_usdt"] or base_amount < mkt["min_trade_base"]:
            return CrossVenueResult(
                False,
                "aborted",
                logs=[
                    f"{leg_name} leg below minimum: trade_usd={trade_usd} "
                    f"(min {mkt['min_trade_usdt']}), base={base_amount} (min {mkt['min_trade_base']})"
                ],
            )

    position_id = f"pf-{base.upper()}-{long_venue_id}-{short_venue_id}-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    reason = (
        f"Pure-futures spread open {base}: long@{long_venue_id} short@{short_venue_id}"
    )
    long_trade = _make_futures_trade(
        base, "open_long", base_amount, long_px, qty_prec, reason
    )
    short_trade = _make_futures_trade(
        base, "open_short", base_amount, short_px, qty_prec, reason
    )
    long_market = {base: long_mkt}
    short_market = {base: short_mkt}

    if dry_run:
        executed.extend(lv.execute_trades([long_trade], long_market, dry_run=True))
        executed.extend(sv.execute_trades([short_trade], short_market, dry_run=True))
        _record_position(
            {
                "id": position_id,
                "status": "open",
                "strategy": "pure_futures_spread",
                "dry_run": True,
                "base": base,
                "direction": direction,
                "quote": quote,
                "long_venue": long_venue_id,
                "short_venue": short_venue_id,
                "qty": base_amount,
                "long_price": long_px,
                "short_price": short_px,
                "trade_usd": trade_usd,
                "mark_spread_pct": round(mark_spread_pct, 6),
                "opened_at": int(time.time() * 1000),
            },
            positions_path,
        )
        logs.append(
            f"[DRY-RUN] open pure-futures {base} qty={base_amount} long@{long_venue_id} short@{short_venue_id}"
        )
        return CrossVenueResult(True, "simulated", position_id, executed, logs)

    # Order book depth pre-check: skip if insufficient depth within deviation window
    # (small-cap slippage can eat multiple periods of spread profit).
    # Only enabled when config contains pureFuturesArbitrage (injected venue tests skip network).
    pfa_cfg = (config or {}).get("pureFuturesArbitrage") or {}
    if pfa_cfg and bool(pfa_cfg.get("depthCheckEnabled", True)):
        from market.futures_depth import check_pair_depth

        depth_ok, depth_detail = check_pair_depth(
            long_venue_id,
            short_venue_id,
            base,
            trade_usd,
            quote=quote,
            max_dev_pct=float(pfa_cfg.get("depthMaxDevPct", 0.3)),
            min_multiple=float(pfa_cfg.get("depthMinMultiple", 3.0)),
            fail_open=bool(pfa_cfg.get("depthCheckFailOpen", True)),
        )
        logs.append(f"depth check: {depth_detail}")
        if not depth_ok:
            return CrossVenueResult(False, "aborted", logs=logs)

    margin_usd = (
        trade_usd * MARGIN_BUFFER + trade_usd * max(capital_buffer_pct, 0.0) / 100.0
    )
    ok_long = _check_futures_margin(lv, long_venue_id, quote, margin_usd, logs)
    ok_short = _check_futures_margin(sv, short_venue_id, quote, margin_usd, logs)
    if not (ok_long and ok_short):
        # Abort before first order to avoid single-leg fill and rollback
        return CrossVenueResult(False, "aborted", "", executed, logs)
    for venue, mkt in ((lv, long_mkt), (sv, short_mkt)):
        try:
            venue.initialize_futures_symbol(mkt["pair"])
        except Exception:
            pass

    parallel_legs = bool((config or {}).get("parallelLegs", True))

    if parallel_legs:
        # Submit both legs in parallel — saves ~400ms vs sequential.
        # Accept tiny qty mismatch (handled by post-fill rebalance if needed).
        target_qty = _floor_qty(base_amount, qty_prec)
        short_trade["amount_base"] = target_qty
        short_trade["amount_usdt"] = round(target_qty * short_px, 4)

        def _submit_long() -> tuple[str, list[dict[str, Any]]]:
            return "long", lv.execute_trades([long_trade], long_market, dry_run=False)

        def _submit_short() -> tuple[str, list[dict[str, Any]]]:
            return "short", sv.execute_trades(
                [short_trade], short_market, dry_run=False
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

        long_ok = _filled(res_long)
        short_ok = _filled(res_short)

        if long_ok and short_ok:
            exec_qty = _floor_qty(_exec_qty(res_long, target_qty), qty_prec)
            short_qty = _exec_qty(res_short, target_qty)
            logs.append(f"Parallel both legs filled: long={exec_qty} short={short_qty} {base}")
            _record_position(
                {
                    "id": position_id,
                    "status": "open",
                    "strategy": "pure_futures_spread",
                    "dry_run": False,
                    "base": base,
                    "direction": direction,
                    "quote": quote,
                    "long_venue": long_venue_id,
                    "short_venue": short_venue_id,
                    "qty": min(exec_qty, short_qty),
                    "long_qty": exec_qty,
                    "short_qty": short_qty,
                    "long_price": res_long[0].get("exec_price", long_px),
                    "short_price": res_short[0].get("exec_price", short_px),
                    "trade_usd": trade_usd,
                    "mark_spread_pct": round(mark_spread_pct, 6),
                    "opened_at": int(time.time() * 1000),
                    "parallel_legs": True,
                },
                positions_path,
            )
            return CrossVenueResult(True, "filled", position_id, executed, logs)
        elif long_ok and not short_ok:
            logs.append("Parallel mode: long filled but short failed, rolling back long")
            rollback = _make_futures_trade(
                base,
                "close_long",
                target_qty,
                long_px,
                qty_prec,
                "ROLLBACK: parallel-legs short failed",
            )
            res_rb = lv.execute_trades([rollback], long_market, dry_run=False)
            executed.extend(res_rb)
            if _filled(res_rb):
                logs.append("Rollback succeeded, no naked position")
                return CrossVenueResult(False, "rolled_back", "", executed, logs)
            logs.append("Rollback failed! Long leg naked, requires manual handling")
            send_notification(
                "NAKED PURE FUTURES POSITION",
                f"Pure-futures parallel rollback failed: {long_venue_id} long {target_qty} {base} unhedged",
                config,
            )
            return CrossVenueResult(False, "naked", "", executed, logs)
        elif short_ok and not long_ok:
            logs.append("Parallel mode: short filled but long failed, rolling back short")
            rollback = _make_futures_trade(
                base,
                "close_short",
                target_qty,
                short_px,
                qty_prec,
                "ROLLBACK: parallel-legs long failed",
            )
            res_rb = sv.execute_trades([rollback], short_market, dry_run=False)
            executed.extend(res_rb)
            if _filled(res_rb):
                logs.append("Rollback succeeded, no naked position")
                return CrossVenueResult(False, "rolled_back", "", executed, logs)
            logs.append("Rollback failed! Short leg naked, requires manual handling")
            send_notification(
                "NAKED PURE FUTURES POSITION",
                f"Pure-futures parallel rollback failed: {short_venue_id} short {target_qty} {base} unhedged",
                config,
            )
            return CrossVenueResult(False, "naked", "", executed, logs)
        else:
            logs.append("Parallel mode: both legs unfilled")
            return CrossVenueResult(False, "aborted", "", executed, logs)

    # === Original sequential logic follows ===
    res_long = lv.execute_trades([long_trade], long_market, dry_run=False)
    executed.extend(res_long)
    if not _filled(res_long):
        logs.append(
            f"Long leg failed: {res_long[0].get('error') if res_long else 'no result'}"
        )
        return CrossVenueResult(False, "aborted", "", executed, logs)
    exec_qty = _floor_qty(_exec_qty(res_long, base_amount), qty_prec)
    logs.append(f"Long leg filled {long_venue_id} open_long {exec_qty} {base}")

    short_trade["amount_base"] = exec_qty
    short_trade["amount_usdt"] = round(exec_qty * short_px, 4)
    res_short = sv.execute_trades([short_trade], short_market, dry_run=False)
    executed.extend(res_short)
    if _filled(res_short):
        short_qty = _exec_qty(res_short, exec_qty)
        logs.append(f"Short leg filled {short_venue_id} open_short {short_qty} {base}")
        _record_position(
            {
                "id": position_id,
                "status": "open",
                "strategy": "pure_futures_spread",
                "dry_run": False,
                "base": base,
                "direction": direction,
                "quote": quote,
                "long_venue": long_venue_id,
                "short_venue": short_venue_id,
                "qty": min(exec_qty, short_qty),
                "long_qty": exec_qty,
                "short_qty": short_qty,
                "long_price": res_long[0].get("exec_price", long_px),
                "short_price": res_short[0].get("exec_price", short_px),
                "trade_usd": trade_usd,
                "mark_spread_pct": round(mark_spread_pct, 6),
                "opened_at": int(time.time() * 1000),
            },
            positions_path,
        )
        return CrossVenueResult(True, "filled", position_id, executed, logs)

    # Short leg failed → close long leg.
    logs.append(
        f"Short leg failed: {res_short[0].get('error') if res_short else 'no result'}, rolling back long leg"
    )
    rollback = _make_futures_trade(
        base,
        "close_long",
        exec_qty,
        long_px,
        qty_prec,
        "ROLLBACK: pure-futures short leg failed",
    )
    send_notification(
        "Pure Futures Leg Failure",
        f"{short_venue_id} open_short {base} failed; rolling back {long_venue_id} close_long {exec_qty}",
        config,
    )
    res_rb = lv.execute_trades([rollback], long_market, dry_run=False)
    executed.extend(res_rb)
    if _filled(res_rb):
        logs.append("Rollback succeeded, no naked position")
        return CrossVenueResult(False, "rolled_back", "", executed, logs)

    logs.append("Rollback failed! Long leg naked, requires manual handling")
    send_notification(
        "NAKED PURE FUTURES POSITION",
        f"Pure-futures rollback failed: {long_venue_id} long {exec_qty} {base} unhedged",
        config,
    )
    return CrossVenueResult(False, "naked", "", executed, logs)


def close_pure_futures_pair(
    position_id: str,
    *,
    dry_run: bool | None = None,
    quote: str = "USDT",
    config: dict[str, Any] | None = None,
    long_venue: Any = None,
    short_venue: Any = None,
    positions_path: Path = POSITIONS_PATH,
    warn_spread_widen_pct: float = 0.5,
) -> CrossVenueResult:
    """Close an open pure futures pair. Short leg first; rollback by reopening short if long close fails."""
    pos = _get_open_position(position_id, positions_path)
    if pos is None:
        return CrossVenueResult(
            False, "aborted", logs=[f"open position not found {position_id}"]
        )
    base = str(pos["base"])
    long_id = str(pos["long_venue"])
    short_id = str(pos["short_venue"])
    if dry_run is None:
        dry_run = bool(pos.get("dry_run", True))

    # Same demo-only guard as open (review report §4 P0.1): a legacy close on
    # REAL funds is refused here regardless of the caller (CLI --live, legacy
    # watcher, future refactor). A stranded real legacy position is closed
    # manually on the exchange; the source-of-truth reconciliation then
    # self-heals the ledger (verified flat on both venues).
    assert_not_real_mode("demo" if dry_run else "real")

    lv = _venue(long_id, long_venue)
    sv = _venue(short_id, short_venue)
    long_mkt = _leg_market(lv, base, quote, futures=True)
    short_mkt = _leg_market(sv, base, quote, futures=True)
    long_px = float(long_mkt.get("price") or pos.get("long_price") or 0.0)
    short_px = float(short_mkt.get("price") or pos.get("short_price") or 0.0)
    qty = float(
        pos.get("qty")
        or min(float(pos.get("long_qty", 0)), float(pos.get("short_qty", 0)))
    )
    qty_prec = min(
        int(long_mkt["quantity_precision"]), int(short_mkt["quantity_precision"])
    )
    qty = _floor_qty(qty, qty_prec)
    if qty <= 0:
        return CrossVenueResult(False, "aborted", position_id, logs=["invalid position quantity"])

    # Pre-close spread check (warning only; does not block close)
    open_mark_spread = float(pos.get("mark_spread_pct", 0.0))
    close_mark_spread = round(
        abs(long_px - short_px) / max(long_px, short_px) * 100.0, 6
    )
    logs: list[str] = []
    if open_mark_spread > 0 and warn_spread_widen_pct > 0:
        spread_widen = round(close_mark_spread - open_mark_spread, 4)
        if spread_widen > warn_spread_widen_pct:
            logs.append(
                f"WARN spread widened: entry {open_mark_spread:.2f}% → close {close_mark_spread:.2f}% "
                f"(widened {spread_widen:.2f}%, threshold {warn_spread_widen_pct}%)",
            )
    # ---------- end spread check ----------

    reason = f"Pure-futures spread close {position_id}"
    short_close = _make_futures_trade(
        base, "close_short", qty, short_px, qty_prec, reason
    )
    long_close = _make_futures_trade(base, "close_long", qty, long_px, qty_prec, reason)
    short_market = {base: short_mkt}
    long_market = {base: long_mkt}
    executed: list[dict[str, Any]] = []

    if dry_run:
        executed.extend(sv.execute_trades([short_close], short_market, dry_run=True))
        executed.extend(lv.execute_trades([long_close], long_market, dry_run=True))
        _mark_closed(
            position_id,
            {
                "dry_run": True,
                "open_mark_spread": open_mark_spread,
                "close_mark_spread": close_mark_spread,
            },
            positions_path,
        )
        logs.append(f"[DRY-RUN] close pure-futures {base} qty={qty}")
        return CrossVenueResult(True, "simulated", position_id, executed, logs)

    res_short = sv.execute_trades([short_close], short_market, dry_run=False)
    executed.extend(res_short)
    if not _filled(res_short):
        logs.append(
            f"Short close failed: {res_short[0].get('error') if res_short else 'no result'}"
        )
        return CrossVenueResult(False, "aborted", position_id, executed, logs)
    closed_short_qty = _exec_qty(res_short, qty)
    logs.append(f"Short leg closed {short_id} close_short {closed_short_qty} {base}")

    long_close["amount_base"] = _floor_qty(closed_short_qty, qty_prec)
    res_long = lv.execute_trades([long_close], long_market, dry_run=False)
    executed.extend(res_long)
    if _filled(res_long):
        logs.append(
            f"Long leg closed {long_id} close_long {long_close['amount_base']} {base}"
        )
        _mark_closed(
            position_id,
            {
                "short_price": res_short[0].get("exec_price"),
                "long_price": res_long[0].get("exec_price"),
                "open_mark_spread": open_mark_spread,
                "close_mark_spread": close_mark_spread,
            },
            positions_path,
        )
        return CrossVenueResult(True, "filled", position_id, executed, logs)

    # Long close failed → re-open short to restore hedge.
    logs.append("Long close failed; re-opening short to restore hedge")
    reopen = _make_futures_trade(
        base,
        "open_short",
        closed_short_qty,
        short_px,
        qty_prec,
        "ROLLBACK: pure-futures long close failed",
    )
    send_notification(
        "Pure Futures Close Rollback",
        f"{long_id} close_long {base} failed; re-opening {short_id} open_short {closed_short_qty}",
        config,
    )
    res_rb = sv.execute_trades([reopen], short_market, dry_run=False)
    executed.extend(res_rb)
    if _filled(res_rb):
        logs.append("Re-hedged; position remains open")
        return CrossVenueResult(False, "rolled_back", position_id, executed, logs)

    logs.append("Re-hedge failed! Long leg is naked and requires manual handling")
    send_notification(
        "NAKED PURE FUTURES POSITION",
        f"Pure-futures close rollback failed: {long_id} long {base} exposure unhedged",
        config,
    )
    return CrossVenueResult(False, "naked", position_id, executed, logs)


def close_pure_futures_leg(
    position_id: str,
    leg: str,
    *,
    quote: str = "USDT",
    config: dict[str, Any] | None = None,
    long_venue: Any = None,
    short_venue: Any = None,
    positions_path: Path = POSITIONS_PATH,
    close_reason: str = "single_leg_close",
) -> CrossVenueResult:
    """Close only the specified leg (emergency handling when the other leg has been liquidated/disappeared).

    Placing a close order on a disappeared leg opens a new opposite position, so when both-leg
    state is abnormal, only submit orders for the leg that is still alive. leg ∈ {"long", "short"}.
    """
    if leg not in ("long", "short"):
        return CrossVenueResult(False, "aborted", logs=[f"invalid leg={leg!r}"])
    pos = _get_open_position(position_id, positions_path)
    if pos is None:
        return CrossVenueResult(
            False, "aborted", logs=[f"open position not found {position_id}"]
        )
    base = str(pos["base"])
    venue_id = str(pos[f"{leg}_venue"])
    v = _venue(venue_id, long_venue if leg == "long" else short_venue)
    mkt = _leg_market(v, base, quote, futures=True)
    px = float(mkt.get("price") or pos.get(f"{leg}_price") or 0.0)
    side = "long" if leg == "long" else "short"

    # Verify BEFORE ordering (review C2): the leg "disappeared" precisely
    # because something abnormal happened, so the ledger qty may disagree
    # with the venue. The exchange position (when readable) is the source
    # of truth: close exactly what is really held to avoid orphan residue.
    logs: list[str] = []
    actual = _verify_leg_qty(v, base, side, quote)
    qty = float(pos.get(f"{leg}_qty", 0) or pos.get("qty", 0))
    if actual is not None:
        if actual <= _QTY_EPS:
            logs.append(
                f"{venue_id} close_{leg}: venue position verified FLAT — "
                f"marking closed without an order"
            )
            _mark_closed(
                position_id,
                {
                    "single_leg": leg,
                    "reason": close_reason,
                    "verified": "already_flat",
                },
                positions_path,
            )
            return CrossVenueResult(True, "filled", position_id, [], logs)
        if abs(actual - qty) > _QTY_EPS:
            logs.append(
                f"{venue_id} close_{leg}: ledger qty {qty} != venue qty {actual} "
                f"— using venue qty"
            )
        qty = actual

    qprec = int(mkt["quantity_precision"])
    qty = _floor_qty(qty, qprec)
    if qty <= 0:
        return CrossVenueResult(False, "aborted", position_id, logs, ["invalid leg quantity"])

    trade = _make_futures_trade(
        base, f"close_{leg}", qty, px, qprec, f"{close_reason} {position_id}"
    )
    res = v.execute_trades([trade], {base: mkt}, dry_run=False)
    if not _filled(res):
        logs.append(
            f"{venue_id} close_{leg} failed: "
            f"{res[0].get('error') if res else 'no result'}"
        )
        send_notification(
            "Single Leg Close Failed",
            f"Position {position_id} {base}: close_{leg}@{venue_id} failed, "
            f"exposure remains unhedged",
            config,
        )
        return CrossVenueResult(False, "naked", position_id, res, logs)

    # Verify AFTER ordering: an order response alone is never proof of flat.
    residual = _verify_leg_qty(v, base, side, quote)
    if residual is not None and residual > _QTY_EPS:
        logs.append(
            f"{venue_id} close_{leg}: order filled but venue still holds "
            f"{residual} {base} — position kept open, residual must be closed"
        )
        send_notification(
            "Single Leg Close RESIDUAL",
            f"Position {position_id} {base}: close_{leg}@{venue_id} filled but "
            f"{residual} {base} remains on the venue — manual check required",
            config,
        )
        return CrossVenueResult(False, "naked", position_id, res, logs)
    verified_note = "verified_flat" if residual == 0.0 else "verification_unavailable"
    logs.append(f"{venue_id} close_{leg} {qty} {base} closed (other leg disappeared, {verified_note})")
    _mark_closed(
        position_id,
        {
            "single_leg": leg,
            "reason": close_reason,
            "verified": verified_note,
            f"{leg}_price": res[0].get("exec_price"),
        },
        positions_path,
    )
    return CrossVenueResult(True, "filled", position_id, res, logs)


def _verify_leg_qty(
    venue: Any, base: str, side: str, quote: str = "USDT"
) -> float | None:
    """Actual |qty| of one leg from the exchange positions API.

    0.0  = VERIFIED FLAT (symbol absent / zero size)
    >0   = verified position size (same-side; an opposite-side position is
           not counted here)
    None = verification unavailable (API error or venue without the method)

    Single source of truth for emergency-close decisions: an order response
    is never trusted as proof of a flat position.
    """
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
    total = 0.0
    for p in positions:
        if not _sym_is_base(str(p.get("symbol", "")), base):
            continue
        p_side = str(p.get("side", "")).lower()
        if p_side and p_side != side:
            continue
        total += abs(float(p.get("qty", 0) or p.get("amount", 0) or 0))
    return total


def _leg_qty_from_venue(
    venue: Any, base: str, side: str, quote: str = "USDT"
) -> float | None:
    """Read the actual position quantity for a leg from the exchange API; return None on failure or when not found."""
    try:
        positions = venue.fetch_futures_positions(quote)
    except Exception:
        return None
    if positions is None:
        # Review report §5.2: None = UNKNOWN, never an empty (verified flat).
        return None
    for p in positions:
        if not _sym_is_base(str(p.get("symbol", "")), base):
            continue
        p_side = str(p.get("side", "")).lower()
        if p_side and p_side != side:
            continue
        return abs(float(p.get("qty", 0) or p.get("amount", 0) or 0))
    return None


def rebalance_pure_futures_pair(
    position_id: str,
    *,
    dry_run: bool | None = None,
    quote: str = "USDT",
    config: dict[str, Any] | None = None,
    long_venue: Any = None,
    short_venue: Any = None,
    positions_path: Path = POSITIONS_PATH,
    long_qty: float | None = None,
    short_qty: float | None = None,
) -> CrossVenueResult:
    """When the two legs have mismatched quantities (partial liquidation/ADL), reduce the larger leg to restore delta neutrality.

    Only trim the oversized leg: partially close the larger leg until it matches the smaller one.
    Do not add to the smaller leg（avoiding extra margin requirements and amplifying slippage/exposure risk）。

    long_qty / short_qty can be injected explicitly (for tests or when an upper layer has already queried);
    otherwise live mode reads from the exchange API, while dry-run uses the position record.
    """
    pos = _get_open_position(position_id, positions_path)
    if pos is None:
        return CrossVenueResult(
            False, "aborted", logs=[f"open position not found {position_id}"]
        )
    base = str(pos["base"])
    long_id = str(pos["long_venue"])
    short_id = str(pos["short_venue"])
    if dry_run is None:
        dry_run = bool(pos.get("dry_run", True))

    lv = _venue(long_id, long_venue)
    sv = _venue(short_id, short_venue)
    long_mkt = _leg_market(lv, base, quote, futures=True)
    short_mkt = _leg_market(sv, base, quote, futures=True)
    qty_prec = min(
        int(long_mkt["quantity_precision"]), int(short_mkt["quantity_precision"])
    )

    rec_lq = float(pos.get("long_qty", 0) or pos.get("qty", 0))
    rec_sq = float(pos.get("short_qty", 0) or pos.get("qty", 0))
    lq = long_qty if long_qty is not None else rec_lq
    sq = short_qty if short_qty is not None else rec_sq
    if not dry_run:
        if long_qty is None:
            api_lq = _leg_qty_from_venue(lv, base, "long", quote)
            if api_lq is not None:
                lq = api_lq
        if short_qty is None:
            api_sq = _leg_qty_from_venue(sv, base, "short", quote)
            if api_sq is not None:
                sq = api_sq

    logs: list[str] = [f"leg qty: long={lq} short={sq}"]
    executed: list[dict[str, Any]] = []

    if lq <= 0 or sq <= 0:
        # One leg has completely disappeared; rebalance is not meaningful, use emergency close instead
        return CrossVenueResult(
            False,
            "aborted",
            position_id,
            executed,
            logs + ["One leg quantity is 0; handle with close/emergency close"],
        )

    trim_qty = _floor_qty(abs(lq - sq), qty_prec)
    if trim_qty <= 0:
        return CrossVenueResult(
            True, "balanced", position_id, executed, logs + ["Both leg quantities match; no rebalance needed"]
        )

    if lq > sq:
        trim_venue, trim_id, trim_mkt = lv, long_id, long_mkt
        trade_type = "close_long"
    else:
        trim_venue, trim_id, trim_mkt = sv, short_id, short_mkt
        trade_type = "close_short"
    px = float(trim_mkt.get("price") or 0.0)
    trade = _make_futures_trade(
        base,
        trade_type,
        trim_qty,
        px,
        qty_prec,
        f"REBALANCE: trim oversized leg {position_id}",
    )
    market = {base: trim_mkt}

    if dry_run:
        executed.extend(trim_venue.execute_trades([trade], market, dry_run=True))
        logs.append(f"[DRY-RUN] rebalance {trim_id} {trade_type} {trim_qty} {base}")
        return CrossVenueResult(True, "simulated", position_id, executed, logs)

    res = trim_venue.execute_trades([trade], market, dry_run=False)
    executed.extend(res)
    if not _filled(res):
        logs.append(f"Rebalance failed: {res[0].get('error') if res else 'no result'}")
        send_notification(
            "Pure Futures Rebalance Failed",
            f"Position {position_id} {base}: {trim_id} {trade_type} {trim_qty} failed; "
            f"legs remain skewed (long={lq} short={sq})",
            config,
        )
        return CrossVenueResult(False, "aborted", position_id, executed, logs)

    trimmed = _exec_qty(res, trim_qty)
    new_qty = _floor_qty(min(lq, sq), qty_prec)
    logs.append(f"Rebalance filled {trim_id} {trade_type} {trimmed} {base} → qty={new_qty}")
    _update_position(
        position_id,
        {
            "qty": new_qty,
            "long_qty": new_qty,
            "short_qty": new_qty,
            "last_rebalance": {
                "ts": int(time.time() * 1000),
                "venue": trim_id,
                "type": trade_type,
                "trim_qty": trimmed,
                "before": {"long_qty": lq, "short_qty": sq},
            },
        },
        positions_path,
    )
    return CrossVenueResult(True, "filled", position_id, executed, logs)
