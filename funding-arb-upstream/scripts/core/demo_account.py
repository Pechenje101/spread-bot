#!/usr/bin/env python3
"""Demo account — virtual balance and PnL accounting for demo (paper) mode.

In demo mode fills are simulated from REAL order books (executable bid/ask
VWAP prices, same code path as live), but money is virtual:

  - starting balance: config `demoStartingBalanceUsdt` (default 10 000 USDT)
  - every demo close books: gross PnL (both legs) − taker fees (4 fills,
    fees from config `takerFeePct`) → net PnL
  - account state persists in data/spread-convergence/demo_account.json
    (atomic write, separate from the positions ledger)

Balance is "margin-locked at 1x" semantics: opening a $1000 pair on each leg
requires $2000 of demo balance. Nothing blocks overspending (testing any
amounts is the point of demo), but the runner logs a warning when free
margin goes negative so the user sees unrealistic setups.

Real mode never touches this module.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = SCRIPTS_DIR / "data" / "spread-convergence"
DEFAULT_STARTING_BALANCE = 10000.0
_HISTORY_CAP = 1000


def demo_account_path(data_dir: Path | None = None) -> Path:
    base = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
    return base / "demo_account.json"


def _new_account(starting_balance: float) -> dict[str, Any]:
    return {
        "mode": "demo",
        "starting_balance_usdt": round(float(starting_balance), 2),
        "balance_usdt": round(float(starting_balance), 2),
        "realized_gross_pnl_usdt": 0.0,
        "fees_paid_usdt": 0.0,
        "realized_net_pnl_usdt": 0.0,
        "trades_closed": 0,
        "wins": 0,
        "losses": 0,
        "created_at_ms": int(time.time() * 1000),
        "updated_at_ms": int(time.time() * 1000),
        "history": [],
    }


def load_demo_account(
    cfg: dict[str, Any] | None = None, data_dir: Path | None = None
) -> dict[str, Any]:
    """Load (or lazily create) the demo account.

    If the account exists but the config's starting balance differs, the
    stored balance wins (explicit --reset / --starting-balance to change it),
    so editing the config never silently rewrites trading history.
    """
    path = demo_account_path(data_dir)
    if path.exists():
        try:
            acc = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(acc, dict) and "balance_usdt" in acc:
                return acc
        except Exception:
            pass  # corrupted file → recreate below
    cfg = cfg or {}
    sc = cfg.get("spreadConvergence") or {}
    starting = float(
        sc.get("demoStartingBalanceUsdt", cfg.get("demoStartingBalanceUsdt", DEFAULT_STARTING_BALANCE))
    )
    acc = _new_account(starting)
    save_demo_account(acc, data_dir)
    return acc


def save_demo_account(acc: dict[str, Any], data_dir: Path | None = None) -> None:
    """Atomic write (crash-safe, same pattern as positions ledger)."""
    path = demo_account_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(acc, ensure_ascii=False, separators=(",", ":"))
    fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), prefix=".demo-", suffix=".tmp")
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


def reset_demo_account(
    starting_balance: float, data_dir: Path | None = None
) -> dict[str, Any]:
    acc = _new_account(starting_balance)
    save_demo_account(acc, data_dir)
    return acc


def venue_fee_pct(cfg: dict[str, Any] | None, venue_id: str) -> float:
    """Taker fee in % for a venue from config; 0.0 when not configured."""
    fees = ((cfg or {}).get("spreadConvergence") or {}).get("takerFeePct") or {}
    try:
        return float(fees.get(str(venue_id).lower(), fees.get(str(venue_id), 0.0)) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def compute_close_pnl(
    pos: dict[str, Any], close_info: dict[str, Any], cfg: dict[str, Any] | None = None
) -> dict[str, float]:
    """Net PnL of one closed spread pair.

    gross = long leg (exit − entry) + short leg (entry − exit), both × qty
    fees  = 4 taker fills: {entry,exit} × {long,short} × notional × fee%
    """
    qty = float(
        pos.get("qty")
        or min(float(pos.get("long_qty", 0) or 0), float(pos.get("short_qty", 0) or 0))
        or 0.0
    )
    long_in = float(pos.get("long_price", 0) or 0.0)
    short_in = float(pos.get("short_price", 0) or 0.0)
    long_out = float(close_info.get("long_price") or pos.get("long_price") or long_in)
    short_out = float(close_info.get("short_price") or pos.get("short_price") or short_in)

    pnl_long = qty * (long_out - long_in)
    pnl_short = qty * (short_in - short_out)
    gross = pnl_long + pnl_short

    fee_long = venue_fee_pct(cfg, str(pos.get("long_venue", ""))) / 100.0
    fee_short = venue_fee_pct(cfg, str(pos.get("short_venue", ""))) / 100.0
    fees = (
        (abs(qty * long_in) + abs(qty * long_out)) * fee_long
        + (abs(qty * short_in) + abs(qty * short_out)) * fee_short
    )
    return {
        "qty": qty,
        "long_entry": long_in,
        "long_exit": long_out,
        "short_entry": short_in,
        "short_exit": short_out,
        "gross_pnl_usd": gross,
        "fees_usd": fees,
        "net_pnl_usd": gross - fees,
        "long_pnl_usd": pnl_long,
        "short_pnl_usd": pnl_short,
    }


def record_demo_close(
    pos: dict[str, Any],
    close_info: dict[str, Any],
    cfg: dict[str, Any] | None = None,
    data_dir: Path | None = None,
) -> dict[str, float]:
    """Book one demo close into the account. Returns the computed PnL block
    (also intended to be merged into the position's close_info)."""
    pnl = compute_close_pnl(pos, close_info, cfg)
    acc = load_demo_account(cfg, data_dir)
    net = pnl["net_pnl_usd"]
    acc["balance_usdt"] = round(float(acc["balance_usdt"]) + net, 6)
    acc["realized_gross_pnl_usdt"] = round(
        float(acc["realized_gross_pnl_usdt"]) + pnl["gross_pnl_usd"], 6
    )
    acc["fees_paid_usdt"] = round(float(acc["fees_paid_usdt"]) + pnl["fees_usd"], 6)
    acc["realized_net_pnl_usdt"] = round(float(acc["realized_net_pnl_usdt"]) + net, 6)
    acc["trades_closed"] = int(acc["trades_closed"]) + 1
    if net >= 0:
        acc["wins"] = int(acc["wins"]) + 1
    else:
        acc["losses"] = int(acc["losses"]) + 1
    acc["updated_at_ms"] = int(time.time() * 1000)
    acc["history"].append(
        {
            "ts_ms": acc["updated_at_ms"],
            "position_id": pos.get("id"),
            "base": pos.get("base"),
            "qty": round(pnl["qty"], 10),
            "gross_usd": round(pnl["gross_pnl_usd"], 6),
            "fees_usd": round(pnl["fees_usd"], 6),
            "net_usd": round(net, 6),
            "balance_after": acc["balance_usdt"],
        }
    )
    if len(acc["history"]) > _HISTORY_CAP:
        acc["history"] = acc["history"][-_HISTORY_CAP:]
    pnl["balance_after_usdt"] = acc["balance_usdt"]
    save_demo_account(acc, data_dir)
    return pnl


def demo_summary(
    acc: dict[str, Any] | None = None,
    cfg: dict[str, Any] | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    acc = acc or load_demo_account(cfg, data_dir)
    trades = int(acc.get("trades_closed", 0))
    wins = int(acc.get("wins", 0))
    starting = float(acc.get("starting_balance_usdt", 0) or 0)
    return {
        "starting_balance_usdt": acc.get("starting_balance_usdt"),
        "balance_usdt": acc.get("balance_usdt"),
        "realized_gross_pnl_usdt": acc.get("realized_gross_pnl_usdt"),
        "fees_paid_usdt": acc.get("fees_paid_usdt"),
        "realized_net_pnl_usdt": acc.get("realized_net_pnl_usdt"),
        "trades_closed": trades,
        "wins": wins,
        "losses": int(acc.get("losses", 0)),
        "winrate_pct": round(wins / trades * 100.0, 2) if trades else None,
        "return_pct": (
            round((float(acc["balance_usdt"]) - starting) / starting * 100.0, 4)
            if starting > 0
            else None
        ),
        "updated_at_ms": acc.get("updated_at_ms"),
    }
