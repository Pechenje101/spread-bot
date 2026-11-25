#!/usr/bin/env python3
"""Shadow mode runner (report v3 §14 Phase F).

Shadow is the third run mode between demo and live: REAL order books, REAL
signals — but structurally NO orders. Every decision the strategy WOULD make
is recorded as a virtual paper position and compared with the actual market
movement afterwards (MFE/MAE of the spread, realized paper capture).

Differences from demo mode (paper trading):
  - requires FROZEN parameters (core/param_freeze.py) — a shadow run with
    tunable params produces unfalsifiable statistics;
  - the shadow ledger is a separate file (positions.shadow.json) — demo/real
    ledgers are never touched;
  - every decision is an audit event (shadow_entry / shadow_exit / shadow_skip)
    in the Phase E SQLite store, so `botctl metrics` sees the ratios;
  - each cycle stamps book marks (both legs' prices) into the open shadow
    position — the raw material for the movement comparison in
    `cli/shadow_report.py`.

Usage:
  python3 scripts/cli/botctl.py freeze-params --config templates/config.spread_convergence.json
  python3 scripts/execution/shadow_runner.py --config templates/config.spread_convergence.json --interval 30
  python3 scripts/execution/shadow_runner.py --config ... --once --verbose
  python3 scripts/cli/shadow_report.py --config ...
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.param_freeze import check_frozen  # noqa: E402
from core.persistence import record_event  # noqa: E402
from market.spread_signal import entry_decision, exit_decision  # noqa: E402

SHADOW_LEDGER = SCRIPTS_DIR / "data" / "spread-convergence" / "positions.shadow.json"
SHADOW_JOURNAL = SCRIPTS_DIR / "data" / "spread-convergence" / "shadow.jsonl"

#: a shadow pair older than this is force-closed in paper (the strategy has
#: max-hold in real trading; shadow must terminate virtual positions too)
DEFAULT_MAX_HOLD_HOURS = 48.0


def _load_shadow(path: Path) -> list[dict[str, Any]]:
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        return rows if isinstance(rows, list) else []
    except FileNotFoundError:
        return []
    except Exception:
        return []


def _save_shadow(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _append_journal(row: dict[str, Any]) -> None:
    try:
        with SHADOW_JOURNAL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _snapshot_mark(pos: dict[str, Any], sig_long: float, sig_short: float) -> None:
    """Stamp a book mark into the position (MFE/MAE material)."""
    marks = pos.setdefault("marks", [])
    marks.append({
        "ts": int(time.time() * 1000),
        "long_price": sig_long,
        "short_price": sig_short,
    })


def shadow_cycle(
    cfg: dict[str, Any],
    *,
    verbose: bool = False,
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    """One shadow cycle: entries + exits, all virtual, no orders anywhere.

    `ledger_path` resolved at CALL time (tests redirect the module attribute;
    a default-argument binding would capture the original path forever).
    """
    from core.trading_mode import resolve_mode  # deferred: reporting only

    ledger = ledger_path or SHADOW_LEDGER

    sc = cfg.get("spreadConvergence") or {}
    quote = str(sc.get("quote") or cfg.get("cash", "USDT")).upper()
    bases = sc.get("symbols") or ([sc.get("symbol")] if sc.get("symbol") else [])
    bases = [str(b).upper() for b in bases if b]
    venues = [str(v).lower() for v in (sc.get("venues") or [])]
    trade_usd = float(sc.get("tradeUsdPerPair", 1000.0))
    entry_thr = float(sc.get("entryThresholdPct", 0.5))
    exit_thr = float(sc.get("exitThresholdPct", 0.2))
    fees = {k.lower(): float(v) for k, v in (sc.get("takerFeePct") or {}).items()}
    slip_buf = float(sc.get("slippageBufferPct", 0.0) or 0.0)
    fund_buf = float(sc.get("fundingBufferPct", 0.0) or 0.0)
    max_age = float(sc.get("maxQuoteAgeSec", 3.0))
    max_pairs = int(sc.get("maxConcurrentPairs", 1))
    max_hold_h = float(sc.get("shadowMaxHoldHours", DEFAULT_MAX_HOLD_HOURS))
    mode_info = resolve_mode(cfg)  # display only — shadow NEVER trades live

    cycle: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "mode_seen": mode_info["mode"],
        "entries": [], "exits": [], "skips": [],
    }

    # 1) Exits: evaluate every open shadow position against current books.
    rows = _load_shadow(ledger)
    now_ms = int(time.time() * 1000)
    changed = False
    for pos in rows:
        if pos.get("status") != "open":
            continue
        base = str(pos.get("base", ""))
        pvenues = [str(pos.get("long_venue", "")), str(pos.get("short_venue", ""))]
        dec = exit_decision(
            pos, exit_threshold_pct=exit_thr, quote=quote,
            max_quote_age_sec=max_age, book_limit=int(sc.get("bookLimit", 50)),
        ) if pvenues[0] and pvenues[1] else {"ok": False, "close": False,
                                             "reason": "position missing venue fields"}
        # stamp the mark from the exit books (movement comparison material)
        if dec.get("ok"):
            _snapshot_mark(pos, float(dec.get("long_exit_price") or 0),
                           float(dec.get("short_exit_price") or 0))
            changed = True
        held_h = (now_ms - int(pos.get("opened_at", 0))) / 3_600_000.0
        close_now = False
        reason = ""
        if dec.get("close"):
            close_now, reason = True, f"convergence: {dec.get('exit_spread_pct', 0):.4f}%"
        elif held_h >= max_hold_h:
            close_now, reason = True, f"max_hold {max_hold_h:.0f}h reached (paper)"
        if not close_now:
            continue
        pos["status"] = "closed"
        pos["closed_at"] = now_ms
        pos["close_info"] = {
            "exit_reason": reason.split(":")[0] if ":" in reason else "shadow_exit",
            "exit_spread_pct": dec.get("exit_spread_pct"),
            "capture_pct": dec.get("capture_pct", pos.get("entry_spread_pct", 0.0)),
            "gross_pnl_usd": round(
                float(pos.get("trade_usd", trade_usd))
                * float(dec.get("capture_pct", pos.get("entry_spread_pct", 0.0))) / 100.0, 4),
            "fees_usd": round(
                float(pos.get("trade_usd", trade_usd))
                * float(pos.get("signal", {}).get("roundtrip_fee_pct", 0.0)) / 100.0, 4),
            "paper": True,
        }
        ci = pos["close_info"]
        ci["net_pnl_usd"] = round(ci["gross_pnl_usd"] - ci["fees_usd"], 4)
        cycle["exits"].append({"base": base, "reason": reason,
                               "net_pnl_usd": ci["net_pnl_usd"]})
        record_event("shadow_exit", base=base, position_id=pos.get("id"),
                     detail={"reason": reason, "net_pnl_usd": ci["net_pnl_usd"]})
        changed = True
        if verbose:
            print(f"[shadow] exit {base}: {reason} net={ci['net_pnl_usd']} USD")

    # 2) Entries: real books → real signal → virtual entry.
    open_bases = {str(p.get("base", "")).upper() for p in rows if p.get("status") == "open"}
    free_slots = max_pairs - len(open_bases)
    for base in bases:
        if free_slots <= 0:
            cycle["skips"].append({"base": base, "reason": "max_concurrent_pairs"})
            continue
        try:
            sig = entry_decision(
                base, venues, trade_usd=trade_usd,
                entry_threshold_pct=entry_thr, quote=quote, taker_fee_pct=fees,
                slippage_buffer_pct=slip_buf, funding_buffer_pct=fund_buf,
                max_quote_age_sec=max_age, book_limit=int(sc.get("bookLimit", 50)),
            )
        except Exception as e:
            sig = {"ok": False, "open": False, "reason": f"signal error: {e}"}
        sig["base"] = base
        sig["sig_ts"] = time.time()
        if not (sig.get("ok") and sig.get("open")):
            cycle["skips"].append({"base": base, "reason": str(sig.get("reason", ""))[:120]})
            continue
        pos_id = f"shadow-{base}-{int(time.time())}"
        pos = {
            "id": pos_id,
            "status": "open",
            "strategy": "spread_convergence",
            "mode": "shadow",
            "base": base,
            "direction": sig.get("direction", "forward"),
            "quote": quote,
            "long_venue": sig["long_venue"],
            "short_venue": sig["short_venue"],
            "qty": float(sig.get("qty_base_fillable") or 0),
            "long_price": float(sig.get("long_entry_price") or 0),
            "short_price": float(sig.get("short_entry_price") or 0),
            "trade_usd": trade_usd,
            "entry_spread_pct": float(sig.get("gross_entry_spread_pct", 0.0)),
            "entry_threshold_pct": entry_thr,
            "signal": sig,
            "marks": [{"ts": now_ms, "long_price": float(sig.get("long_entry_price") or 0),
                       "short_price": float(sig.get("short_entry_price") or 0)}],
            "opened_at": now_ms,
        }
        rows.append(pos)
        free_slots -= 1
        changed = True
        cycle["entries"].append({
            "base": base, "id": pos_id,
            "spread": pos["entry_spread_pct"], "net_edge": sig.get("net_edge_pct"),
        })
        record_event("shadow_entry", base=base, position_id=pos_id,
                     detail={"spread": pos["entry_spread_pct"],
                             "net_edge": sig.get("net_edge_pct"),
                             "venues": [sig["long_venue"], sig["short_venue"]]})
        if verbose:
            print(f"[shadow] entry {base}: spread={pos['entry_spread_pct']:.4f}% "
                  f"net={sig.get('net_edge_pct'):.4f}% long@{sig['long_venue']} "
                  f"short@{sig['short_venue']}")

    if changed:
        _save_shadow(rows, ledger)
    cycle["open"] = sum(1 for p in rows if p.get("status") == "open")
    cycle["closed"] = sum(1 for p in rows if p.get("status") == "closed")
    _append_journal(cycle)
    return cycle


def main() -> None:
    ap = argparse.ArgumentParser(description="Shadow mode runner (no orders, frozen params)")
    ap.add_argument("--config", required=True, help="path to config JSON")
    ap.add_argument("--interval", type=float, default=None,
                    help="cycle interval seconds (overrides config)")
    ap.add_argument("--once", action="store_true", help="one cycle and exit")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    verdict = check_frozen(cfg)
    if not verdict["frozen"] or not verdict["match"]:
        print(f"REFUSED: {verdict['reason']}", file=sys.stderr)
        if verdict["freeze"]:
            print(f"frozen at {verdict['freeze'].get('frozen_at')} "
                  f"hash={verdict['freeze'].get('hash', '')[:16]}…",
                  file=sys.stderr)
        sys.exit(3)

    sc = cfg.get("spreadConvergence") or {}
    interval = float(args.interval if args.interval is not None
                     else sc.get("pollIntervalSec", 10))
    print(f"[shadow] runner started: interval={interval}s "
          f"frozen={verdict['freeze']['frozen_at']} "
          f"hash={verdict['freeze']['hash'][:16]}… ledger={SHADOW_LEDGER.name}")
    try:
        while True:
            try:
                cycle = shadow_cycle(cfg, verbose=args.verbose)
                if args.verbose:
                    print(f"[shadow] cycle: entries={len(cycle['entries'])} "
                          f"exits={len(cycle['exits'])} open={cycle['open']}")
            except KeyboardInterrupt:
                print("[shadow] stopped by user")
                break
            except Exception as e:
                from core.risk_engine import note_api_error

                note_api_error(source="shadow_cycle", detail=str(e))
                print(f"[shadow] cycle error: {e}", file=sys.stderr)
            if args.once:
                break
            time.sleep(interval)
    finally:
        try:
            from market import ws_books

            ws_books.stop_all()
        except Exception:
            pass


if __name__ == "__main__":
    main()
