#!/usr/bin/env python3
"""Spread Convergence runner — scan -> decide -> execute -> journal.

Main loop of the spread_convergence strategy (price-spread arbitrage between
two venues, entry on divergence / exit on convergence). Defaults to dry-run.

  python3 scripts/execution/run_spread_convergence.py \
    --config templates/config.spread_convergence.json --once --verbose

  # daemon mode, 10s cycle:
  python3 scripts/execution/run_spread_convergence.py \
    --config templates/config.spread_convergence.json --interval 10

Live requires dry_run=false in the config or FARB_LIVE=1. Always confirm the
signal quality with `cli/spread_trade.py signal` first.

Cycle:
  1. Exit pass: evaluate open positions (convergence / stop-loss / max-hold /
     leg health) — same code path as the watcher (spread_watcher.watch_once).
  2. Entry pass: for EVERY symbol in the watchlist (config `symbols` list, or
     single `symbol`) fetch both books → executable net edge → rank all
     triggered symbols by net_edge → open the best ones while free slots
     (maxConcurrentPairs) remain. A symbol with an already-open pair is
     skipped (no duplicate exposure on the same coin).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.notify import send_notification  # noqa: E402
from core.risk_engine import note_api_error, pre_trade_check  # noqa: E402
from core.trading_mode import (  # noqa: E402
    MODE_REAL,
    assert_real_mode_ready,
    ledger_path_for,
    mode_dry_run,
    resolve_mode,
)
from execution.intent_journal import recover_pending_intents  # noqa: E402
from execution.pure_futures_executor import (  # noqa: E402
    load_pure_futures_positions,
)
from execution.reconcile import detect_orphans, reconcile_real_positions  # noqa: E402
from execution.spread_convergence_executor import (  # noqa: E402
    POSITIONS_PATH,
    open_spread_pair,
)
from execution.spread_watcher import (  # noqa: E402
    open_spread_positions,
    watch_once,
)
from market.spread_signal import entry_decision  # noqa: E402
from market import ws_books  # noqa: E402
from core.credentials import ensure_env  # noqa: E402

TZ = timezone(timedelta(hours=8))
DATA_DIR = SCRIPTS_DIR / "data" / "spread-convergence"
JOURNAL_PATH = DATA_DIR / "journal.jsonl"

# Symbols whose last OPEN ended naked/unknown (in-process; reset on restart).
# The venue may still hold a real position — never re-open on top of it until
# the operator resolves it (a notification is sent at the moment of blocking).
_OPEN_BLOCKED: set[str] = set()

# Lazily-built venue futures-margin probe for the risk engine's §8.1 margin
# reserve check. The engine never touches the network itself — it calls this
# only when riskManagement.marginCheck is on. Cached: one adapter per venue
# per process; a probe error propagates to the engine, which is fail-closed.
_MARGIN_PROBE_VENUES: dict[str, Any] = {}


def _get_margin_probe() -> Any:
    def _probe(venue_id: str) -> float | None:
        from venues import get_venue

        v = _MARGIN_PROBE_VENUES.get(venue_id)
        if v is None:
            v = get_venue({"venue": {"type": venue_id}})
            _MARGIN_PROBE_VENUES[venue_id] = v
        balances = v.fetch_usdt_account_balances()
        return float(balances.get("futures", 0) or 0)

    return _probe

_SIG_KEYS = ("ok", "open", "reason", "direction", "long_venue", "short_venue",
             "long_entry_price", "short_entry_price", "gross_entry_spread_pct",
             "roundtrip_fee_pct", "net_edge_pct", "qty_base_target",
             "qty_base_fillable", "depth_shortfall", "entry_threshold_pct",
             "quote_sources")


def _ts_str() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _dry_run(cfg: dict[str, Any]) -> bool:
    """Legacy helper kept for backward compatibility (tests / external callers).
    New code should use core.trading_mode.resolve_mode()."""
    if os.environ.get("FARB_LIVE") == "1":
        return False
    if os.environ.get("FARB_DRY_RUN") == "1":
        return True
    return bool(cfg.get("dry_run", True))


def _split_symbol(symbol: str, quote: str) -> str:
    """'DOODUSDT' + 'USDT' → 'DOOD'; already-base input passes through."""
    s = str(symbol).strip().upper()
    q = str(quote).strip().upper()
    return s[: -len(q)] if s.endswith(q) and len(s) > len(q) else s


def _resolve_bases(sc: dict[str, Any], quote: str) -> list[str]:
    """Watchlist of bases to scan.

    `symbols`: ["DOODUSDT", "SOLUSDT", ...] (any coins you want to trade)
    wins over the single `symbol` field. Both accept full tickers or bases.
    """
    raw = sc.get("symbols")
    if isinstance(raw, list) and raw:
        out: list[str] = []
        for s in raw:
            b = _split_symbol(str(s), quote)
            if b and b not in out:
                out.append(b)
        return out
    sym = _split_symbol(str(sc.get("symbol", "")), quote)
    return [sym] if sym else []


_EMERGENCY_EXIT_REASONS = ("stop_loss", "max_hold")


def _emergency_close_ts(positions: list[dict[str, Any]], base: str) -> float:
    """Latest closed_at (ms) of an emergency (stop_loss / max_hold) close for the symbol.

    Used for the re-entry cooldown: after an adverse exit the spread is WIDER than
    at entry, so net_edge is still above the entry threshold — without a cooldown
    the bot would immediately re-enter the same losing setup. Convergence closes
    (the normal cycle) never trigger the cooldown. Stateless: derived from the
    ledger, no extra state file. Returns 0.0 when there is no such close.
    """
    latest = 0.0
    base_u = str(base).upper()
    for p in positions:
        if str(p.get("base", "")).upper() != base_u or p.get("status") != "closed":
            continue
        exit_reason = str((p.get("close_info") or {}).get("exit_reason", ""))
        if exit_reason not in _EMERGENCY_EXIT_REASONS:
            continue
        ts = float(p.get("closed_at", 0) or 0)
        if ts > latest:
            latest = ts
    return latest


def run_once(
    cfg: dict[str, Any],
    *,
    verbose: bool = False,
    positions_path: Path = POSITIONS_PATH,
) -> dict[str, Any]:
    sc = cfg.get("spreadConvergence") or {}
    quote = str(sc.get("quote") or cfg.get("cash", "USDT")).upper()
    bases = _resolve_bases(sc, quote)
    venues = [str(v).lower() for v in sc.get("venues", [])]
    if len(venues) != 2 or not bases:
        raise ValueError(
            "spreadConvergence.venues must list exactly 2 exchanges and "
            "symbol/symbols must be set"
        )
    if venues[0] == venues[1]:
        raise ValueError("the two venues must differ")

    entry_thr = float(sc.get("entryThresholdPct", 0.5))
    trade_usd = float(sc.get("tradeUsdPerPair", 1000.0))
    max_pairs = int(sc.get("maxConcurrentPairs", 1))
    fees = {k.lower(): float(v) for k, v in (sc.get("takerFeePct") or {}).items()}
    slip_buf = float(sc.get("slippageBufferPct", 0.0) or 0.0)
    fund_buf = float(sc.get("fundingBufferPct", 0.0) or 0.0)
    max_age = float(sc.get("maxQuoteAgeSec", 3.0))
    book_limit = int(sc.get("bookLimit", 50))
    auto_direction = bool(sc.get("autoDirection", True))
    fixed_long = str(sc.get("fixedLongVenue", "") or "").lower()
    reentry_cooldown_sec = float(sc.get("reentryCooldownSec", 0) or 0)
    mode_info = resolve_mode(cfg)
    mode = mode_info["mode"]
    if mode == "real":
        assert_real_mode_ready(cfg)
    dry_run = mode_dry_run(mode)
    journal: dict[str, Any] = {
        "ts": _ts_str(),
        "mode": mode,
        "dry_run": dry_run,
        "symbols": bases,
        "venues": venues,
        "entry_threshold_pct": entry_thr,
    }

    # ── 1) Exit pass (shared logic with the standalone watcher) ───────────
    exits = watch_once(cfg, verbose=verbose, positions_path=positions_path)
    if exits:
        journal["exits"] = exits

    # ── 2) Entry pass: scan the whole watchlist ───────────────────────────
    active = open_spread_positions(positions_path)
    journal["open_positions"] = len(active)
    free_slots = max_pairs - len(active)
    active_bases = {str(p.get("base", "")).upper() for p in active}
    # re-entry cooldown (stateless): ledger holds the emergency closes
    all_ledger_positions = (
        load_pure_futures_positions(positions_path) if reentry_cooldown_sec > 0 else []
    )
    now_ms = time.time() * 1000.0

    signals: list[dict[str, Any]] = []
    for base in bases:
        try:
            sig = entry_decision(
                base,
                venues,
                trade_usd=trade_usd,
                entry_threshold_pct=entry_thr,
                quote=quote,
                taker_fee_pct=fees,
                slippage_buffer_pct=slip_buf,
                funding_buffer_pct=fund_buf,
                max_quote_age_sec=max_age,
                book_limit=book_limit,
            )
        except Exception as e:  # one bad symbol must not kill the cycle
            sig = {"ok": False, "open": False, "reason": f"signal error: {e}"}
        sig["base"] = base
        sig["sig_ts"] = time.time()  # risk engine's §8 signal-latency gate
        signals.append(sig)
        if verbose:
            print(
                f"[{_ts_str()}] signal {base}: "
                f"spread={sig.get('gross_entry_spread_pct', 0):.4f}% "
                f"net_edge={sig.get('net_edge_pct', 0):.4f}% "
                f"(thr {entry_thr:.2f}%) open={sig.get('open')} — {sig.get('reason', '')}"
            )

    journal["signals"] = [
        {k: v for k, v in s.items() if k in _SIG_KEYS or k == "base"} for s in signals
    ]

    entries: list[dict[str, Any]] = []
    if free_slots <= 0:
        entries.append({"skipped": "max_concurrent_pairs reached"})
    else:
        # Best opportunity first, then fill remaining slots.
        triggered = [
            s for s in signals
            if s.get("open") and not s.get("depth_shortfall")
        ]
        triggered.sort(
            key=lambda s: float(s.get("net_edge_pct", 0) or 0), reverse=True
        )
        for sig in triggered:
            base = str(sig["base"])
            if base in _OPEN_BLOCKED:
                # A previous open on this symbol ended naked/unknown — the
                # venue may still hold a position. Keep the block until the
                # operator resolves it (notification already sent).
                entries.append({"base": base,
                                "skipped": "open blocked: previous attempt ended naked/unknown — resolve manually"})
                continue
            if base in active_bases:
                entries.append({"base": base,
                                "skipped": "position already open for this symbol"})
                continue
            if reentry_cooldown_sec > 0:
                last_ts = _emergency_close_ts(all_ledger_positions, base)
                if last_ts > 0:
                    elapsed = (now_ms - last_ts) / 1000.0
                    if elapsed < reentry_cooldown_sec:
                        entries.append({
                            "base": base,
                            "skipped": (
                                f"reentry cooldown: {reentry_cooldown_sec - elapsed:.0f}s left "
                                f"after emergency close (stop_loss/max_hold)"
                            ),
                        })
                        continue
            if not auto_direction and fixed_long and sig.get("long_venue") != fixed_long:
                entries.append({
                    "base": base,
                    "skipped": (
                        f"auto_direction=false: signal wants long@{sig.get('long_venue')}, "
                        f"fixed_long_venue={fixed_long}"
                    ),
                })
                continue
            # Phase D (report §8.1): EVERY entry passes the independent risk
            # engine — exposure limits, daily-loss/unknown-order/API-error
            # breakers, kill switch. Demo runs the same gate on purpose: the
            # paper loop must exercise the exact logic that protects real
            # money. A rejection lands in the journal (audit trail) and the
            # symbol is simply skipped this cycle.
            risk = pre_trade_check(
                cfg,
                base=base,
                trade_usd=trade_usd,
                mode=mode,
                signal=sig,
                ledger_path=positions_path,
                venues=(str(sig["long_venue"]), str(sig["short_venue"])),
                margin_probe=_get_margin_probe(),
            )
            if not risk.approved:
                entries.append({
                    "base": base,
                    "skipped": "risk engine: " + "; ".join(risk.reasons),
                })
                continue
            res = open_spread_pair(
                base,
                str(sig["long_venue"]),
                str(sig["short_venue"]),
                trade_usd,
                mode=mode,
                dry_run=dry_run,
                quote=quote,
                signal=sig,
                entry_spread_pct=float(sig["gross_entry_spread_pct"]),
                config=cfg,
                positions_path=positions_path,
            )
            entries.append({"base": base, "result": res.to_dict()})
            if verbose:
                print(f"[{_ts_str()}] open {base}: state={res.state}")
                for line in res.logs:
                    print(f"    {line}")
            if res.ok:
                free_slots -= 1
                active_bases.add(base)
                send_notification(
                    "Spread Pair Opened",
                    f"{base} long@{sig['long_venue']} short@{sig['short_venue']} "
                    f"spread={sig['gross_entry_spread_pct']:.4f}% "
                    f"net_edge={sig['net_edge_pct']:.4f}% dry_run={dry_run}",
                    cfg,
                )
            elif res.state in ("naked", "unknown"):
                # Never re-open blindly on top of a possibly-live position.
                _OPEN_BLOCKED.add(base)
                send_notification(
                    "SPREAD OPEN BLOCKED",
                    f"{base}: further entries blocked after open ended in state "
                    f"'{res.state}' — resolve the venue position manually",
                    cfg,
                )
            if free_slots <= 0:
                break
    journal["entries"] = entries

    _append_jsonl(JOURNAL_PATH, journal)
    return journal


def _startup_safety_pass(
    cfg: dict[str, Any], venues: list[str], positions_path: Path, *, verbose: bool
) -> None:
    """Real-mode startup: resolve leftover intents + reconcile open positions
    BEFORE any new decision is made (review P1.3 / P1.7). Demo skips it."""
    mode_info = resolve_mode(cfg)
    if mode_info["mode"] != MODE_REAL:
        return
    from venues import get_venue as _gv

    venue_map: dict[str, Any] = {}
    for v in venues:
        try:
            venue_map[v] = _gv({"venue": {"type": v}})
        except Exception:
            pass
    quote = str(cfg.get("cash", "USDT") or "USDT").upper()
    for line in recover_pending_intents(
        venue_map,
        quote=quote,
        mode=MODE_REAL,
        notify=lambda t, b: send_notification(t, b, cfg),
        log=lambda m: print(f"[{_ts_str()}] {m}"),
    ):
        if verbose:
            print(f"    {line}")
    findings = reconcile_real_positions(cfg, positions_path, verbose=verbose)
    for f in findings:
        print(f"[{_ts_str()}] reconcile: {f['position_id']} {f['base']} → {f['outcome']}")
    orphans = detect_orphans(cfg, positions_path, quote=quote, verbose=verbose)
    if orphans:
        print(
            f"[{_ts_str()}] reconcile: {len(orphans)} ORPHAN exchange position(s) — "
            "alert sent, resolve manually",
            file=sys.stderr,
        )


def main() -> None:
    ap = argparse.ArgumentParser(description="Spread-convergence strategy runner")
    ap.add_argument("--config", required=True, help="path to config JSON")
    ap.add_argument("--interval", type=float, default=None,
                    help="cycle interval seconds (overrides config)")
    ap.add_argument("--once", action="store_true", help="one cycle and exit")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    sc = cfg.get("spreadConvergence") or {}
    # Load stored credentials (keyring / systemd-creds / age / credentials.json)
    # into os.environ BEFORE any venue adapter reads them. Env vars already set
    # keep the highest priority; without this, real mode fails-fast on keyring
    # stored keys (review H3).
    ensure_env()
    mode_info = resolve_mode(cfg)
    mode = mode_info["mode"]
    if mode == "real":
        assert_real_mode_ready(cfg)
    positions_path = ledger_path_for(mode)
    interval = float(args.interval if args.interval is not None
                     else sc.get("pollIntervalSec", 10))

    print(f"[{_ts_str()}] spread-convergence runner started: "
          f"mode={mode.upper()} ({mode_info['source']}) "
          f"ledger={positions_path.name} "
          f"symbols={_resolve_bases(sc, str(sc.get('quote') or cfg.get('cash', 'USDT')).upper())} "
          f"venues={sc.get('venues')} "
          f"entry={sc.get('entryThresholdPct', 0.5)}% exit={sc.get('exitThresholdPct', 0.2)}% "
          f"preSettlement={sc.get('preSettlementCloseMin', 0) or 0}min@"
          f"{sc.get('preSettlementVenue') or 'off'} "
          f"quotes={'ws' if sc.get('quoteStream', True) else 'rest'}")
    try:
        # Startup safety pass + periodic reconciliation (real mode only):
        # resolve leftover intents and verify every open position against the
        # venues BEFORE trading (review P1.3 / P1.7).
        _startup_safety_pass(cfg, [str(v).lower() for v in sc.get("venues", [])],
                             positions_path, verbose=args.verbose)
        reconcile_interval = float(sc.get("reconcileIntervalSec", 300) or 0)
        last_reconcile = time.monotonic()
        while True:
            try:
                ws_books.ensure_started_for_cfg(cfg, positions_path=positions_path)
                run_once(cfg, verbose=args.verbose, positions_path=positions_path)
                if (
                    reconcile_interval > 0
                    and time.monotonic() - last_reconcile >= reconcile_interval
                ):
                    last_reconcile = time.monotonic()
                    try:
                        findings = reconcile_real_positions(
                            cfg, positions_path, verbose=args.verbose
                        )
                        for f in findings:
                            if f["outcome"] != "hedged":
                                print(
                                    f"[{_ts_str()}] reconcile: {f['position_id']} "
                                    f"{f['base']} → {f['outcome']}"
                                )
                    except Exception as e:  # reconcile must not kill the loop
                        print(f"[{_ts_str()}] reconcile error: {e}", file=sys.stderr)
            except KeyboardInterrupt:
                print(f"[{_ts_str()}] stopped by user")
                break
            except Exception as e:
                note_api_error(source="runner_cycle", detail=str(e))
                print(f"[{_ts_str()}] runner cycle error: {e}", file=sys.stderr)
                send_notification("Spread Runner Error", str(e), cfg)
            if args.once:
                break
            time.sleep(interval)
    finally:
        ws_books.stop_all()


if __name__ == "__main__":
    main()
