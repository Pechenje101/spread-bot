#!/usr/bin/env python3
"""Manual CLI for the spread_convergence strategy.

Commands:
  signal       — show the live executable spread / net edge for the configured pair
  check-symbol — pre-flight any coin on the venue pair
  open         — open a pair now (ignores the entry threshold unless --check;
                 ALWAYS passes the pre-trade risk engine — kill switch, limits,
                 breakers; `--force` waives only the threshold)
  list         — list open and closed positions from the mode's ledger
  close        — close one position by id (or all open with --all)
  demo         — demo account: balance, PnL, fees, winrate, last trades

TWO TRADING MODES:
  demo (default) — paper trading: real books, simulated fills, virtual balance;
                   any amounts (--trade-usd) and any coins; no keys needed.
  real           — live orders; requires exchange API keys.
Mode source: --demo / --live flag > config "mode" > config "dry_run" > demo.

Examples:
  python3 scripts/cli/spread_trade.py signal --config templates/config.spread_convergence.json
  python3 scripts/cli/spread_trade.py open --config ... --symbol ERA --trade-usd 500
  python3 scripts/cli/spread_trade.py list --config ...
  python3 scripts/cli/spread_trade.py demo --config ... --last 5
  python3 scripts/cli/spread_trade.py demo --config ... --reset --starting-balance 1000
  python3 scripts/cli/spread_trade.py close --all --config ...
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

from core.demo_account import (  # noqa: E402
    demo_account_path,
    demo_summary,
    load_demo_account,
    reset_demo_account,
)
from core.risk_engine import pre_trade_check  # noqa: E402
from core.trading_mode import (  # noqa: E402
    MODE_DEMO,
    MODE_REAL,
    assert_real_mode_ready,
    ledger_path_for,
    mode_dry_run,
    resolve_mode,
)
from execution.spread_convergence_executor import (  # noqa: E402
    POSITIONS_PATH,
    close_spread_pair,
    open_spread_pair,
)
from execution.spread_watcher import open_spread_positions  # noqa: E402
from market.futures_depth import depth_usd_within, fetch_futures_depth  # noqa: E402
from execution.run_spread_convergence import _resolve_bases  # noqa: E402
from market.spread_signal import entry_decision  # noqa: E402
from venues import get_venue  # noqa: E402

LEDGER_PATH = POSITIONS_PATH  # real-mode ledger (demo uses positions.demo.json)


def _mode_from_args(args: argparse.Namespace, cfg: dict[str, Any]) -> tuple[str, str]:
    """Mode override precedence: --live / --demo flags > config resolution."""
    wants_live = bool(getattr(args, "live", False))
    wants_demo = bool(getattr(args, "demo", False))
    if wants_live and wants_demo:
        raise SystemExit("--live and --demo are mutually exclusive")
    if wants_live:
        return MODE_REAL, "flag --live"
    if wants_demo:
        return MODE_DEMO, "flag --demo"
    info = resolve_mode(cfg)
    return info["mode"], info["source"]


def _ledger_for_mode(mode: str, override: str | None = None) -> Path:
    if override:
        m = override.strip().lower()
        if m not in (MODE_DEMO, MODE_REAL):
            raise SystemExit("--ledger must be 'demo' or 'real'")
        return ledger_path_for(m)
    return ledger_path_for(mode)


def _load_cfg(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _sc(cfg: dict[str, Any]) -> dict[str, Any]:
    sc = cfg.get("spreadConvergence") or {}
    if not sc:
        raise SystemExit("config has no spreadConvergence section")
    return sc


def _split_symbol(symbol: str, quote: str) -> str:
    s = str(symbol).strip().upper()
    q = str(quote).strip().upper()
    return s[: -len(q)] if s.endswith(q) and len(s) > len(q) else s


def _print_table(rows: list[dict[str, Any]]) -> None:
    if not rows:
        print("  (none)")
        return
    cols = ["id", "base", "direction", "long_venue", "short_venue", "qty",
            "entry_spread_pct", "status", "opened_at"]
    widths = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    print("  " + "  ".join(c.ljust(widths[c]) for c in cols))
    for r in rows:
        print("  " + "  ".join(str(r.get(c, "")).ljust(widths[c]) for c in cols))


def cmd_signal(args: argparse.Namespace) -> None:
    cfg = _load_cfg(args.config)
    sc = _sc(cfg)
    quote = str(sc.get("quote") or cfg.get("cash", "USDT")).upper()
    bases = _resolve_bases(sc, quote)
    venues = [str(v).lower() for v in sc.get("venues", [])]
    fees = {k.lower(): float(v) for k, v in (sc.get("takerFeePct") or {}).items()}
    entry_thr = float(sc.get("entryThresholdPct", 0.5))
    exit_thr = float(sc.get("exitThresholdPct", 0.2))

    for base in bases:
        sig = entry_decision(
            base,
            venues,
            trade_usd=float(sc.get("tradeUsdPerPair", 1000.0)),
            entry_threshold_pct=entry_thr,
            quote=quote,
            taker_fee_pct=fees,
            slippage_buffer_pct=float(sc.get("slippageBufferPct", 0.0) or 0.0),
            funding_buffer_pct=float(sc.get("fundingBufferPct", 0.0) or 0.0),
            max_quote_age_sec=float(sc.get("maxQuoteAgeSec", 3.0)),
            book_limit=int(sc.get("bookLimit", 50)),
        )
        print(f"=== spread signal {base} {' ↔ '.join(venues)} ===")
        if not sig.get("ok"):
            print(f"unavailable: {sig.get('reason')}")
            continue
        print(f"direction          : long@{sig['long_venue']} / short@{sig['short_venue']}")
        print(f"long entry (ask)   : {sig['long_entry_price']:.8g} (worst {sig['long_worst_price']:.8g})")
        print(f"short entry (bid)  : {sig['short_entry_price']:.8g} (worst {sig['short_worst_price']:.8g})")
        print(f"size target        : {sig['qty_base_target']:.6g} {base}"
              f" | fillable {sig['qty_base_fillable']:.6g}"
              + (" | DEPTH SHORTFALL" if sig.get("depth_shortfall") else ""))
        print(f"gross entry spread : {sig['gross_entry_spread_pct']:.4f}%")
        print(f"roundtrip fees     : -{sig['roundtrip_fee_pct']:.4f}%")
        if sig.get("slippage_buffer_pct"):
            print(f"slippage buffer    : -{sig['slippage_buffer_pct']:.4f}%")
        if sig.get("funding_buffer_pct"):
            print(f"funding buffer     : -{sig['funding_buffer_pct']:.4f}%")
        print(f"net edge           : {sig['net_edge_pct']:.4f}%  (entry threshold {entry_thr:.4f}%)")
        print(f"DECISION           : {'OPEN' if sig.get('open') else 'WAIT'} — {sig['reason']}")
    print(f"(exit threshold    : {exit_thr:.4f}% — close when the spread converges to it)")


def cmd_check_symbol(args: argparse.Namespace) -> None:
    """Pre-flight check for ANY coin on the configured venue pair:
    listing/order book, exchange rules (min notional, precision), liquidity
    depth and the live entry signal. Use it before adding a coin to `symbols`."""
    cfg = _load_cfg(args.config)
    sc = _sc(cfg)
    quote = str(sc.get("quote") or cfg.get("cash", "USDT")).upper()
    base = _split_symbol(args.symbol, quote)
    venues = [str(v).lower() for v in sc.get("venues", [])]
    fees = {k.lower(): float(v) for k, v in (sc.get("takerFeePct") or {}).items()}
    trade_usd = float(sc.get("tradeUsdPerPair", 1000.0))
    entry_thr = float(sc.get("entryThresholdPct", 0.5))
    exit_thr = float(sc.get("exitThresholdPct", 0.2))

    print(f"=== check {base} on {' ↔ '.join(venues)} "
          f"(trade_usd={trade_usd:.0f}, entry_thr={entry_thr:.2f}%) ===")
    problems: list[str] = []
    books_ok: dict[str, bool] = {}

    for v in venues:
        pair = f"{base}{quote}"
        # 1) order book (public, no keys)
        try:
            book = fetch_futures_depth(v, base, quote, limit=50)
            nb, na = len(book.get("bids") or []), len(book.get("asks") or [])
        except Exception as e:
            books_ok[v] = False
            problems.append(f"{v}: order book unavailable — {e}")
            print(f"  [{v}] book            : UNAVAILABLE ({e})")
            continue
        if nb == 0 or na == 0:
            books_ok[v] = False
            problems.append(f"{v}: empty book (not listed or no liquidity)")
            print(f"  [{v}] book            : EMPTY — not listed or no resting orders")
        else:
            books_ok[v] = True
            bid, ask = book["bids"][0][0], book["asks"][0][0]
            d_ask = depth_usd_within(book, "asks", 0.3)
            d_bid = depth_usd_within(book, "bids", 0.3)
            print(f"  [{v}] book            : ok — bid {bid:.8g} / ask {ask:.8g} "
                  f"({nb}x{na} levels)")
            print(f"  [{v}] depth ±0.3%     : asks ${d_ask:.0f} / bids ${d_bid:.0f} "
                  f"(need ≥ ${trade_usd:.0f} per leg)")
            if min(d_ask, d_bid) < trade_usd:
                problems.append(f"{v}: thin depth near top (${min(d_ask, d_bid):.0f} < "
                                f"${trade_usd:.0f})")
        # 2) exchange rules (min notional / precision)
        try:
            rules = get_venue({"venue": {"type": v}}).fetch_futures_symbol_rules(pair)
        except Exception as e:
            rules = None
            print(f"  [{v}] rules           : unavailable ({e})")
        if rules:
            print(f"  [{v}] rules           : min notional ${rules.get('min_trade_usdt', 0):g}, "
                  f"qty precision {rules.get('quantity_precision', '?')} dp")
            if float(rules.get("min_trade_usdt", 0) or 0) > trade_usd:
                problems.append(f"{v}: min notional "
                                f"${rules.get('min_trade_usdt'):g} > trade_usd ${trade_usd:.0f}")
        elif books_ok.get(v):
            problems.append(f"{v}: symbol not found in exchange rules")
            print(f"  [{v}] rules           : SYMBOL NOT FOUND in exchange rules")

    # 3) live signal through the production path
    sig = entry_decision(
        base, venues,
        trade_usd=trade_usd,
        entry_threshold_pct=entry_thr, quote=quote, taker_fee_pct=fees,
        slippage_buffer_pct=float(sc.get("slippageBufferPct", 0.0) or 0.0),
        funding_buffer_pct=float(sc.get("fundingBufferPct", 0.0) or 0.0),
        max_quote_age_sec=float(sc.get("maxQuoteAgeSec", 3.0)),
        book_limit=int(sc.get("bookLimit", 50)),
    )
    if not sig.get("ok"):
        print(f"  [signal] unavailable: {sig.get('reason')}")
        problems.append(f"signal: {sig.get('reason')}")
    else:
        print(f"  [signal] long@{sig['long_venue']} / short@{sig['short_venue']} | "
              f"gross {sig['gross_entry_spread_pct']:.4f}% | "
              f"net_edge {sig['net_edge_pct']:.4f}%")
        if sig.get("depth_shortfall"):
            problems.append("depth cannot cover the full trade_usd in the books")

    print("-" * 68)
    if not books_ok.get(venues[0]) or not books_ok.get(venues[1]):
        verdict = f"NOT TRADEABLE on this venue pair ({'; '.join(problems[:2])})"
    elif problems:
        verdict = "CAUTION — " + "; ".join(problems)
    elif sig.get("open"):
        verdict = "READY — signal fires NOW (net_edge >= entry threshold)"
    else:
        verdict = (f"OK — coin is tradeable; bot WAITs "
                   f"(net_edge {sig.get('net_edge_pct', 0):.4f}% < {entry_thr:.2f}%)")
    print(f"VERDICT: {verdict}")
    print(f"(exit threshold {exit_thr:.2f}% — applies once a position is open)")


def cmd_open(args: argparse.Namespace) -> None:
    cfg = _load_cfg(args.config)
    sc = _sc(cfg)
    quote = str(sc.get("quote") or cfg.get("cash", "USDT")).upper()
    bases = _resolve_bases(sc, quote)
    if args.symbol:
        base = _split_symbol(args.symbol, quote)
    elif bases:
        base = bases[0]
    else:
        raise SystemExit("no symbol/symbols in config; pass --symbol")
    venues = [str(v).lower() for v in sc.get("venues", [])]
    fees = {k.lower(): float(v) for k, v in (sc.get("takerFeePct") or {}).items()}
    entry_thr = float(sc.get("entryThresholdPct", 0.5))
    mode, mode_source = _mode_from_args(args, cfg)
    if mode == MODE_REAL:
        assert_real_mode_ready(cfg)
    dry_run = mode_dry_run(mode)
    trade_usd = (
        float(args.trade_usd) if args.trade_usd is not None
        else float(sc.get("tradeUsdPerPair", 1000.0))
    )
    ledger = _ledger_for_mode(mode)
    print(f"mode={mode.upper()} ({mode_source}) symbol={base} trade_usd={trade_usd:g} "
          f"ledger={ledger.name}")

    if args.check:
        sig = entry_decision(
            base, venues,
            trade_usd=trade_usd,  # same amount the pair will be opened with
            entry_threshold_pct=entry_thr, quote=quote, taker_fee_pct=fees,
            max_quote_age_sec=float(sc.get("maxQuoteAgeSec", 3.0)),
        )
        if not sig.get("open"):
            print(f"entry threshold not met: {sig.get('reason')}")
            if not args.force:
                return
            print("--force given, opening anyway")
    sig = entry_decision(
        base, venues,
        trade_usd=trade_usd,  # same amount the pair will be opened with
        entry_threshold_pct=-999.0, quote=quote, taker_fee_pct=fees,
        max_quote_age_sec=float(sc.get("maxQuoteAgeSec", 3.0)),
    ) if not args.check else sig
    if not sig.get("ok"):
        print(f"signal unavailable: {sig.get('reason')}")
        return

    # Phase D (report §13.3): a manual open is still an ENTRY — it passes the
    # same independent risk engine as the runner. `--force` only waives the
    # entry THRESHOLD, never the kill switch, the limits or the breakers: the
    # escape hatch under halt is `close`, not a forced new position.
    sig["sig_ts"] = time.time()
    risk = pre_trade_check(
        cfg,
        base=base,
        trade_usd=trade_usd,
        mode=mode,
        signal=sig,
        ledger_path=ledger,
        venues=(str(sig["long_venue"]), str(sig["short_venue"])),
    )
    if not risk.approved:
        print("BLOCKED by the risk engine (report §8):")
        for r in risk.reasons:
            print(f"  - {r}")
        return

    res = open_spread_pair(
        base, str(sig["long_venue"]), str(sig["short_venue"]),
        trade_usd,
        mode=mode, dry_run=dry_run, quote=quote, signal=sig,
        entry_spread_pct=float(sig.get("gross_entry_spread_pct", 0.0)),
        config=cfg, positions_path=ledger,
    )
    print(f"open {base} long@{sig['long_venue']} short@{sig['short_venue']} "
          f"mode={mode} → state={res.state}")
    for line in res.logs:
        print(f"  {line}")


def cmd_list(args: argparse.Namespace) -> None:
    cfg = _load_cfg(args.config)
    mode, mode_source = _mode_from_args(args, cfg)
    ledger = _ledger_for_mode(mode, getattr(args, "ledger", None))
    positions = json.loads(ledger.read_text(encoding="utf-8")) if ledger.exists() else []
    open_rows = [p for p in positions if p.get("status") == "open"]
    closed_rows = [p for p in positions if p.get("status") == "closed"]
    print(f"mode={mode.upper()} ({mode_source}) ledger={ledger}")
    print(f"=== open ({len(open_rows)}) ===")
    _print_table(open_rows)
    for p in open_rows:
        print(f"  {p['id']}: entry_spread={p.get('entry_spread_pct', 0):.4f}% "
              f"long@{p.get('long_price')} short@{p.get('short_price')} "
              f"opened={p.get('opened_at')} mode={p.get('mode', 'legacy')}")
    print(f"=== closed ({len(closed_rows)}) ===")
    _print_table(closed_rows)
    realized = [
        float((p.get("close_info") or {}).get("capture_pct", 0) or 0)
        for p in closed_rows
    ]
    if realized:
        print(f"total realized capture: {sum(realized):.4f}% over {len(realized)} closes")
    if mode == MODE_DEMO and (open_rows or closed_rows):
        s = demo_summary(cfg=cfg, data_dir=ledger.parent)
        print("--- demo account ---")
        print(f"balance {s['balance_usdt']:.2f} USDT (start {s['starting_balance_usdt']:.2f}) | "
              f"net PnL {s['realized_net_pnl_usdt']:+.2f} "
              f"(gross {s['realized_gross_pnl_usdt']:+.2f}, fees {s['fees_paid_usdt']:.2f}) | "
              f"trades {s['trades_closed']}"
              + (f", winrate {s['winrate_pct']:.1f}%" if s['winrate_pct'] is not None else ""))


def cmd_close(args: argparse.Namespace) -> None:
    cfg = _load_cfg(args.config)
    sc = _sc(cfg)
    quote = str(sc.get("quote") or cfg.get("cash", "USDT")).upper()
    mode, mode_source = _mode_from_args(args, cfg)
    dry_run = mode_dry_run(mode)
    ledger = _ledger_for_mode(mode)
    ids: list[str] = []
    if args.all:
        ids = [str(p["id"]) for p in open_spread_positions(ledger)]
        if not ids:
            print("no open positions")
            return
    elif args.id:
        ids = [args.id]
    else:
        raise SystemExit("specify --id <position_id> or --all")
    for pid in ids:
        res = close_spread_pair(
            pid, mode=mode, dry_run=dry_run, quote=quote, config=cfg,
            positions_path=ledger, exit_reason="manual",
        )
        print(f"close {pid} mode={mode} → state={res.state}")
        for line in res.logs:
            print(f"  {line}")


def cmd_demo(args: argparse.Namespace) -> None:
    """Demo account summary / reset. Real mode never touches this."""
    cfg = _load_cfg(args.config)
    ledger = _ledger_for_mode(MODE_DEMO)
    if args.starting_balance is not None:
        acc = reset_demo_account(float(args.starting_balance), data_dir=ledger.parent)
        print(f"demo account reset: starting balance {acc['starting_balance_usdt']:.2f} USDT")
    elif args.reset:
        acc = load_demo_account(cfg, data_dir=ledger.parent)
        acc = reset_demo_account(acc["starting_balance_usdt"], data_dir=ledger.parent)
        print(f"demo account reset to starting balance {acc['starting_balance_usdt']:.2f} USDT")
    acc = load_demo_account(cfg, data_dir=ledger.parent)
    s = demo_summary(acc)
    print(f"=== DEMO account ({demo_account_path(ledger.parent)}) ===")
    print(f"balance            : {s['balance_usdt']:.2f} USDT")
    print(f"starting balance   : {s['starting_balance_usdt']:.2f} USDT")
    print(f"return             : {s['return_pct']:+.2f}%")
    print(f"realized gross PnL : {s['realized_gross_pnl_usdt']:+.2f} USDT")
    print(f"fees paid          : {s['fees_paid_usdt']:.2f} USDT")
    print(f"realized net PnL   : {s['realized_net_pnl_usdt']:+.2f} USDT")
    wr = f"{s['winrate_pct']:.1f}%" if s["winrate_pct"] is not None else "n/a"
    print(f"trades closed      : {s['trades_closed']} (wins {s['wins']} / losses {s['losses']}, winrate {wr})")
    if args.last > 0 and acc.get("history"):
        print(f"--- last {min(args.last, len(acc['history']))} closes ---")
        for h in acc["history"][-args.last:]:
            ts = datetime.fromtimestamp(h["ts_ms"] / 1000, tz=timezone.utc).astimezone()
            print(f"  {ts:%m-%d %H:%M} {h['base']:<10} net {h['net_usd']:+8.4f} "
                  f"(gross {h['gross_usd']:+8.4f}, fees {h['fees_usd']:6.4f}) "
                  f"→ balance {h['balance_after']:.2f}")


def main() -> None:
    ap = argparse.ArgumentParser(description="spread_convergence manual CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", required=True, help="path to config JSON")

    p = sub.add_parser("signal", help="show live spread and net edge")
    add_common(p)
    p.set_defaults(fn=cmd_signal)

    p = sub.add_parser("check-symbol", help="check ANY coin: book, rules, depth, live signal")
    add_common(p)
    p.add_argument("--symbol", required=True,
                   help="ticker to check, e.g. HYPEUSDT or HYPE")
    p.set_defaults(fn=cmd_check_symbol)

    p = sub.add_parser("open", help="open a pair now")
    add_common(p)
    p.add_argument("--symbol", help="coin to open (default: first of the watchlist)")
    p.add_argument("--check", action="store_true",
                   help="respect the entry threshold (default: open regardless)")
    p.add_argument("--force", action="store_true",
                   help="with --check: open even if the threshold is not met")
    p.add_argument("--trade-usd", type=float, default=None,
                   help="override tradeUsdPerPair for this open (test any amount)")
    p.add_argument("--demo", action="store_true", help="force DEMO mode (paper trading)")
    p.add_argument("--live", action="store_true", help="force REAL mode (real orders)")
    p.set_defaults(fn=cmd_open)

    p = sub.add_parser("list", help="list ledger positions (mode's ledger by default)")
    add_common(p)
    p.add_argument("--ledger", choices=[MODE_DEMO, MODE_REAL], default=None,
                   help="show this ledger instead of the resolved mode's one")
    p.add_argument("--demo", action="store_true", help="show the demo ledger")
    p.add_argument("--live", action="store_true", help="show the real ledger")
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("demo", help="demo account: balance, PnL, fees, winrate")
    add_common(p)
    p.add_argument("--reset", action="store_true",
                   help="reset the demo account to its starting balance")
    p.add_argument("--starting-balance", type=float, default=None,
                   help="set a new starting balance (implies reset)")
    p.add_argument("--last", type=int, default=10,
                   help="how many last closed trades to show (0 = none)")
    p.set_defaults(fn=cmd_demo)

    p = sub.add_parser("close", help="close a position")
    add_common(p)
    p.add_argument("--id", help="position id")
    p.add_argument("--all", action="store_true", help="close all open positions")
    p.add_argument("--demo", action="store_true", help="force DEMO mode (paper close)")
    p.add_argument("--live", action="store_true", help="force REAL mode (real orders)")
    p.set_defaults(fn=cmd_close)

    args = ap.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
