#!/usr/bin/env python3
"""Hermetic tests for the two trading modes (demo / real) — no network."""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import market.spread_signal as spread_signal_module  # noqa: E402
from core.demo_account import (  # noqa: E402
    compute_close_pnl,
    demo_account_path,
    demo_summary,
    load_demo_account,
    record_demo_close,
    reset_demo_account,
)
from core.trading_mode import (  # noqa: E402
    MODE_DEMO,
    MODE_REAL,
    ledger_path_for,
    missing_credentials,
    mode_dry_run,
    position_mode,
    resolve_mode,
)
from execution.spread_convergence_executor import (  # noqa: E402
    close_spread_pair,
    open_spread_pair,
)
from execution.spread_watcher import watch_once  # noqa: E402
from execution.pure_futures_executor import (  # noqa: E402
    load_pure_futures_positions,
)

TMP = Path(tempfile.gettempdir()) / "funding-arb-test-modes"


class FakeFuturesVenue:
    """Minimal futures venue: rules + ticker + simulated fills."""

    def __init__(self, venue_id: str, price: float = 1.0, min_trade_usdt: float = 5.0):
        self.venue_id = venue_id
        self.price = price
        self.min_trade_usdt = min_trade_usdt
        self.trades: list[dict] = []

    def fetch_futures_symbol_rules(self, pair: str, cache_sec: int = 3600):
        return {
            "symbol": pair,
            "quantity_precision": 4,
            "quote_precision": 2,
            "min_trade_usdt": self.min_trade_usdt,
            "min_trade_base": 0.0,
        }

    def fetch_symbol_rules(self, pair: str, cache_sec: int = 3600):
        return self.fetch_futures_symbol_rules(pair, cache_sec)

    def get_futures_ticker(self, pair: str):
        return self.price

    def get_ticker(self, pair: str):
        return self.price

    def execute_trades(self, trades, market, dry_run=True):
        out = []
        for t in trades:
            self.trades.append(dict(t, dry_run=dry_run))
            out.append(
                {
                    "symbol": t["symbol"],
                    "type": t["type"],
                    "status": "simulated" if dry_run else "filled",
                    "exec_qty": t["amount_base"],
                    "exec_price": t.get("amount_usdt", 0) / t["amount_base"]
                    if t.get("amount_base")
                    else self.price,
                }
            )
        return out


def _clean_tmp():
    if TMP.exists():
        for f in TMP.iterdir():
            f.unlink()
    TMP.mkdir(parents=True, exist_ok=True)


def _cfg(mode=None, dry_run=None, fees=None) -> dict:
    cfg: dict = {
        "spreadConvergence": {
            "venues": ["aster", "bybit"],
            "takerFeePct": fees or {"aster": 0.04, "bybit": 0.055},
        }
    }
    if mode is not None:
        cfg["mode"] = mode
    if dry_run is not None:
        cfg["dry_run"] = dry_run
    return cfg


# ── resolve_mode ────────────────────────────────────────────────────────────


def test_resolve_mode_defaults_to_demo():
    r = resolve_mode({})
    assert r["mode"] == MODE_DEMO and "default" in r["source"]


def test_resolve_mode_legacy_dry_run():
    assert resolve_mode({"dry_run": True})["mode"] == MODE_DEMO
    assert resolve_mode({"dry_run": False})["mode"] == MODE_REAL


def test_resolve_mode_field_beats_dry_run():
    assert resolve_mode({"mode": "real", "dry_run": True})["mode"] == MODE_REAL
    assert resolve_mode({"mode": "demo", "dry_run": False})["mode"] == MODE_DEMO
    assert "config mode" in resolve_mode({"mode": "real"})["source"]


def test_resolve_mode_env_overrides_everything(monkeypatch):
    monkeypatch.setenv("FARB_MODE", "real")
    assert resolve_mode({"mode": "demo"})["mode"] == MODE_REAL
    assert resolve_mode({"dry_run": False})["mode"] == MODE_REAL
    monkeypatch.setenv("FARB_MODE", "demo")
    assert resolve_mode({"mode": "real"})["mode"] == MODE_DEMO
    # legacy env switches still work when FARB_MODE unset
    monkeypatch.delenv("FARB_MODE")
    monkeypatch.setenv("FARB_LIVE", "1")
    assert resolve_mode({"mode": "demo"})["mode"] == MODE_REAL
    monkeypatch.delenv("FARB_LIVE")
    monkeypatch.setenv("FARB_DRY_RUN", "1")
    assert resolve_mode({"mode": "real"})["mode"] == MODE_DEMO


def test_resolve_mode_invalid_values_fall_through():
    assert resolve_mode({"mode": "PAPER"})["mode"] == MODE_DEMO
    assert resolve_mode({"mode": ""})["source"].startswith("default")


def test_mode_dry_run_mapping():
    assert mode_dry_run(MODE_DEMO) is True
    assert mode_dry_run(MODE_REAL) is False


def test_position_mode_explicit_and_legacy():
    assert position_mode({"mode": "demo"}) == MODE_DEMO
    assert position_mode({"mode": "real"}) == MODE_REAL
    # legacy records: dry_run boolean decides; missing → demo (safe default)
    assert position_mode({"dry_run": True}) == MODE_DEMO
    assert position_mode({"dry_run": False}) == MODE_REAL
    assert position_mode({}) == MODE_DEMO


def test_ledger_paths_distinct():
    d = ledger_path_for(MODE_DEMO)
    r = ledger_path_for(MODE_REAL)
    assert d != r
    assert d.name == "positions.demo.json" and r.name == "positions.json"


def test_missing_credentials_reports_env_names(monkeypatch):
    monkeypatch.delenv("ASTER_API_KEY", raising=False)
    monkeypatch.delenv("ASTER_API_SECRET", raising=False)
    missing = missing_credentials("aster")
    assert "ASTER_API_KEY" in missing and "ASTER_API_SECRET" in missing
    # unknown venues need no creds (public-data-only venues)
    assert missing_credentials("nonexistent_venue") == []


# ── demo account ────────────────────────────────────────────────────────────


def test_compute_close_pnl_hand_computed():
    pos = {
        "qty": 100.0,
        "long_venue": "aster",
        "short_venue": "bybit",
        "long_price": 1.00,
        "short_price": 1.01,
    }
    close_info = {"long_price": 1.005, "short_price": 1.005}
    cfg = _cfg(fees={"aster": 0.04, "bybit": 0.055})
    pnl = compute_close_pnl(pos, close_info, cfg)
    # gross = 100*(1.005-1.00) + 100*(1.01-1.005) = 0.5 + 0.5
    assert abs(pnl["gross_pnl_usd"] - 1.0) < 1e-9
    # fees = (100+100.5)*0.0004 + (101+100.5)*0.00055 = 0.0802 + 0.110825
    assert abs(pnl["fees_usd"] - 0.191025) < 1e-9
    assert abs(pnl["net_pnl_usd"] - (1.0 - 0.191025)) < 1e-9


def test_compute_close_pnl_falls_back_to_entry_prices():
    pos = {"qty": 10.0, "long_venue": "aster", "short_venue": "bybit",
           "long_price": 2.0, "short_price": 2.0}
    pnl = compute_close_pnl(pos, {}, _cfg())
    assert pnl["gross_pnl_usd"] == 0.0
    assert pnl["fees_usd"] > 0  # closing still pays fees
    assert pnl["net_pnl_usd"] == -pnl["fees_usd"]


def test_record_demo_close_updates_account_and_summary():
    _clean_tmp()
    cfg = _cfg()
    pos = {"id": "sc-T-1", "base": "TEST", "qty": 100.0,
           "long_venue": "aster", "short_venue": "bybit",
           "long_price": 1.00, "short_price": 1.01}
    pnl1 = record_demo_close(pos, {"long_price": 1.005, "short_price": 1.005},
                             cfg, data_dir=TMP)
    acc = load_demo_account(cfg, data_dir=TMP)
    assert abs(acc["balance_usdt"] - (10000.0 + pnl1["net_pnl_usd"])) < 1e-6
    assert acc["trades_closed"] == 1 and acc["wins"] == 1 and acc["losses"] == 0
    assert len(acc["history"]) == 1
    # a losing close
    pos2 = dict(pos, id="sc-T-2", long_price=1.00, short_price=1.001)
    pnl2 = record_demo_close(pos2, {"long_price": 1.02, "short_price": 1.02},
                             cfg, data_dir=TMP)
    assert pnl2["net_pnl_usd"] < 0
    acc = load_demo_account(cfg, data_dir=TMP)
    assert acc["losses"] == 1 and acc["trades_closed"] == 2
    s = demo_summary(acc)
    assert s["winrate_pct"] == 50.0
    assert abs(s["balance_usdt"] - (10000.0 + pnl1["net_pnl_usd"] + pnl2["net_pnl_usd"])) < 1e-6


def test_demo_account_starting_balance_sticky_against_config_changes():
    _clean_tmp()
    load_demo_account(_cfg(), data_dir=TMP)  # creates with default 10000
    # config now says 500 — must NOT rewrite the existing account
    acc = load_demo_account(_cfg(), data_dir=TMP)
    assert acc["starting_balance_usdt"] == 10000.0
    # explicit reset does change it
    reset_demo_account(500.0, data_dir=TMP)
    assert load_demo_account(data_dir=TMP)["balance_usdt"] == 500.0


def test_demo_account_corrupt_file_recreated():
    _clean_tmp()
    demo_account_path(TMP).write_text("not json", encoding="utf-8")
    acc = load_demo_account(_cfg(), data_dir=TMP)
    assert acc["balance_usdt"] == 10000.0


# ── executor: demo open/close with fake venues ──────────────────────────────


def _signal(qty: float = 100.0) -> dict:
    return {
        "ok": True,
        "direction": "forward",
        "long_venue": "aster",
        "short_venue": "bybit",
        "long_entry_price": 1.00,
        "short_entry_price": 1.01,
        "gross_entry_spread_pct": 0.5,
        "qty_base_fillable": qty,
        "qty_base_target": qty,
        "depth_shortfall": False,
    }


def test_demo_open_records_mode_and_ledger_isolation():
    _clean_tmp()
    lv, sv = FakeFuturesVenue("aster", 1.00), FakeFuturesVenue("bybit", 1.01)
    ledger = TMP / "positions.demo.json"
    res = open_spread_pair(
        "TEST", "aster", "bybit", 100.0, mode=MODE_DEMO, signal=_signal(),
        entry_spread_pct=0.5, config=_cfg(), long_venue=lv, short_venue=sv,
        positions_path=ledger,
    )
    assert res.ok and res.state == "simulated"
    rows = load_pure_futures_positions(ledger)
    assert len(rows) == 1
    assert rows[0]["mode"] == MODE_DEMO and rows[0]["dry_run"] is True
    # demo balance line present in logs
    assert any("[DEMO] balance=" in line for line in res.logs)
    # the real ledger was NOT touched
    assert not (TMP / "positions.json").exists()


def test_demo_open_below_minimum_warns_but_opens():
    _clean_tmp()
    lv = FakeFuturesVenue("aster", 1.00, min_trade_usdt=50.0)
    sv = FakeFuturesVenue("bybit", 1.01)
    res = open_spread_pair(
        "TEST", "aster", "bybit", 1.0, mode=MODE_DEMO, signal=_signal(),
        entry_spread_pct=0.5, config=_cfg(), long_venue=lv, short_venue=sv,
        positions_path=TMP / "positions.demo.json",
    )
    assert res.ok  # demo never blocks on minimums
    assert any("below minimum" in line for line in res.logs)


def test_real_open_below_minimum_aborts():
    _clean_tmp()
    lv = FakeFuturesVenue("aster", 1.00, min_trade_usdt=50.0)
    sv = FakeFuturesVenue("bybit", 1.01)
    res = open_spread_pair(
        "TEST", "aster", "bybit", 1.0, mode=MODE_REAL, signal=_signal(),
        entry_spread_pct=0.5, config=_cfg(), long_venue=lv, short_venue=sv,
        positions_path=TMP / "positions.json",
    )
    assert not res.ok and res.state == "aborted"


def test_demo_close_books_pnl_into_account():
    _clean_tmp()
    cfg = _cfg()
    lv, sv = FakeFuturesVenue("aster", 1.00), FakeFuturesVenue("bybit", 1.01)
    ledger = TMP / "positions.demo.json"
    res = open_spread_pair(
        "TEST", "aster", "bybit", 100.0, mode=MODE_DEMO, signal=_signal(),
        entry_spread_pct=0.5, config=cfg, long_venue=lv, short_venue=sv,
        positions_path=ledger,
    )
    pid = res.position_id
    # deterministic exit books: long exits 1.005 (bid), short exits 1.005 (ask)
    now = int(time.time() * 1000)

    def fake_books(venues, base, quote="USDT", limit=50):
        return {
            "aster": {"book": {"bids": [[1.005, 1000.0]], "asks": [[1.006, 1000.0]]},
                      "fetched_at_ms": now},
            "bybit": {"book": {"bids": [[1.004, 1000.0]], "asks": [[1.005, 1000.0]]},
                      "fetched_at_ms": now},
        }

    orig = spread_signal_module.fetch_books
    spread_signal_module.fetch_books = fake_books
    try:
        res_close = close_spread_pair(
            pid, mode=MODE_DEMO, config=cfg, positions_path=ledger,
            exit_reason="test_convergence",
        )
    finally:
        spread_signal_module.fetch_books = orig
    assert res_close.ok
    rows = load_pure_futures_positions(ledger)
    assert rows[0]["status"] == "closed"
    ci = rows[0]["close_info"]
    # entry: long 1.00 / short 1.01 (signal prices); exit: 1.005 / 1.005
    # gross = 100*(1.005-1.00) + 100*(1.01-1.005) = 1.0
    assert abs(ci["gross_pnl_usd"] - 1.0) < 1e-6
    assert ci["fees_usd"] > 0
    assert abs(ci["net_pnl_usd"] - (1.0 - ci["fees_usd"])) < 1e-6
    acc = load_demo_account(cfg, data_dir=TMP)
    assert abs(acc["balance_usdt"] - (10000.0 + ci["net_pnl_usd"])) < 1e-6
    assert acc["trades_closed"] == 1
    # legacy dry_run flag still set for backward compatibility
    assert ci["dry_run"] is True and ci["mode"] == MODE_DEMO


def test_old_dry_run_position_closes_as_demo():
    """A legacy position (dry_run=True, no mode field) must be accounted as demo."""
    _clean_tmp()
    cfg = _cfg()
    ledger = TMP / "positions.demo.json"
    lv, sv = FakeFuturesVenue("aster", 1.00), FakeFuturesVenue("bybit", 1.01)
    res = open_spread_pair(
        "TEST", "aster", "bybit", 100.0, dry_run=True, signal=_signal(),
        entry_spread_pct=0.5, config=cfg, long_venue=lv, short_venue=sv,
        positions_path=ledger,
    )
    # legacy open → no mode field, but position_mode() must still say demo
    rows = load_pure_futures_positions(ledger)
    assert position_mode(rows[0]) == MODE_DEMO
    now = int(time.time() * 1000)

    def fake_books(venues, base, quote="USDT", limit=50):
        return {
            "aster": {"book": {"bids": [[1.0, 1000.0]], "asks": [[1.001, 1000.0]]},
                      "fetched_at_ms": now},
            "bybit": {"book": {"bids": [[1.0, 1000.0]], "asks": [[1.001, 1000.0]]},
                      "fetched_at_ms": now},
        }

    orig = spread_signal_module.fetch_books
    spread_signal_module.fetch_books = fake_books
    try:
        res_close = close_spread_pair(
            res.position_id, dry_run=True, config=cfg, positions_path=ledger,
            exit_reason="legacy",
        )
    finally:
        spread_signal_module.fetch_books = orig
    assert res_close.ok
    ci = load_pure_futures_positions(ledger)[0]["close_info"]
    assert "net_pnl_usd" in ci  # demo accounting applied
    assert load_demo_account(cfg, data_dir=TMP)["trades_closed"] == 1


# ── watcher: demo positions skip venue leg checks ───────────────────────────


def test_watcher_skips_leg_checks_for_demo_positions():
    _clean_tmp()
    cfg = _cfg()
    cfg["spreadConvergence"]["exitThresholdPct"] = 0.2
    cfg["spreadConvergence"]["watcherCheckLegs"] = True
    lv, sv = FakeFuturesVenue("aster", 1.00), FakeFuturesVenue("bybit", 1.01)
    ledger = TMP / "positions.demo.json"
    open_spread_pair(
        "TEST", "aster", "bybit", 100.0, mode=MODE_DEMO, signal=_signal(),
        entry_spread_pct=0.5, config=cfg, long_venue=lv, short_venue=sv,
        positions_path=ledger,
    )
    import execution.spread_watcher as watcher_module

    calls = []

    def _no_fetch(venue_id, quote="USDT"):
        calls.append(venue_id)
        return []

    now = int(time.time() * 1000)

    def fake_books(venues, base, quote="USDT", limit=50):
        return {
            "aster": {"book": {"bids": [[1.0, 1000.0]], "asks": [[1.001, 1000.0]]},
                      "fetched_at_ms": now},
            "bybit": {"book": {"bids": [[1.0, 1000.0]], "asks": [[1.001, 1000.0]]},
                      "fetched_at_ms": now},
        }

    orig_fetch = watcher_module._fetch_positions_from_venue
    orig_books = spread_signal_module.fetch_books
    watcher_module._fetch_positions_from_venue = _no_fetch
    spread_signal_module.fetch_books = fake_books
    try:
        actions = watch_once(cfg, positions_path=ledger)
    finally:
        watcher_module._fetch_positions_from_venue = orig_fetch
        spread_signal_module.fetch_books = orig_books

    # demo position: NO venue position API was queried (virtual legs)
    assert calls == []
    # exit spread (0.0) <= exit threshold (0.2) → auto-close booked into demo
    assert any(a["action"] == "close" for a in actions)
    ci = load_pure_futures_positions(ledger)[0]["close_info"]
    assert "net_pnl_usd" in ci
