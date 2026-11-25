#!/usr/bin/env python3
"""Hermetic tests for the spread_convergence strategy (no network)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from execution.spread_convergence_executor import _leg_qty_match  # noqa: E402
from execution.spread_watcher import check_legs, evaluate_position  # noqa: E402
from market.spread_signal import (  # noqa: E402
    books_fresh,
    compute_entry_signal,
    compute_exit_signal,
    decide_entry,
    decide_exit,
    vwap_fill,
)


def _book(bid: float, ask: float, qty: float = 100.0, levels: int = 5, step: float = 0.01):
    """Synthetic book: asks ascending from `ask`, bids descending from `bid`."""
    asks = [(ask + i * step, qty) for i in range(levels)]
    bids = [(bid - i * step, qty) for i in range(levels)]
    return {"bids": bids, "asks": asks}


def _books(pa: float, pb: float, qty: float = 100.0):
    """Two venues mid-priced at pa / pb with a tight 0.02 spread each."""
    a = {"book": _book(pa - 0.01, pa + 0.01, qty=qty), "fetched_at_ms": int(time.time() * 1000)}
    b = {"book": _book(pb - 0.01, pb + 0.01, qty=qty), "fetched_at_ms": int(time.time() * 1000)}
    return {"aster": a, "bybit": b}


# ── vwap_fill ───────────────────────────────────────────────────────────────


def test_vwap_top_of_book():
    r = vwap_fill([(100.0, 5.0), (100.1, 5.0)], qty_base=3.0)
    assert r["avg_price"] == 100.0
    assert r["filled_qty"] == 3.0
    assert r["worst_price"] == 100.0


def test_vwap_multi_level_and_worst_price():
    r = vwap_fill([(100.0, 2.0), (100.2, 2.0), (100.4, 2.0)], qty_base=4.0)
    assert abs(r["avg_price"] - (100.0 * 2 + 100.2 * 2) / 4) < 1e-9
    assert r["worst_price"] == 100.2


def test_vwap_depth_shortfall():
    r = vwap_fill([(100.0, 1.0)], qty_base=10.0)
    assert r["filled_qty"] == 1.0
    assert r["avg_price"] == 100.0  # fills what it can


def test_vwap_empty_side():
    r = vwap_fill([], qty_base=1.0)
    assert r["avg_price"] == 0.0 and r["filled_qty"] == 0.0


# ── entry signal ────────────────────────────────────────────────────────────


def test_entry_direction_auto_aster_cheaper():
    books = _books(100.0, 101.0)  # aster cheap → long aster
    sig = compute_entry_signal(
        "DOOD", books, trade_usd=1000.0,
        taker_fee_pct={"aster": 0.04, "bybit": 0.055},
    )
    assert sig["ok"]
    assert sig["long_venue"] == "aster" and sig["short_venue"] == "bybit"
    assert sig["direction"] == "forward"
    # gross spread ≈ (101.0+0.01 bid ... ) check exact: long entry ask=100.01,
    # short entry bid=101.0-0.01=100.99 → (100.99-100.01)/100.01*100
    expected = (100.99 - 100.01) / 100.01 * 100
    assert abs(sig["gross_entry_spread_pct"] - expected) < 1e-6
    assert abs(sig["roundtrip_fee_pct"] - 2 * (0.04 + 0.055)) < 1e-9
    expected_edge = expected - 2 * (0.04 + 0.055)
    assert abs(sig["net_edge_pct"] - expected_edge) < 1e-6


def test_entry_direction_auto_bybit_cheaper_reversed():
    books = _books(101.0, 100.0)  # bybit cheap → long bybit
    sig = compute_entry_signal(
        "DOOD", books, trade_usd=1000.0,
        taker_fee_pct={"aster": 0.04, "bybit": 0.055},
    )
    assert sig["ok"]
    assert sig["long_venue"] == "bybit" and sig["short_venue"] == "aster"
    assert sig["direction"] == "reverse"


def test_entry_threshold_decision():
    books = _books(100.0, 101.0)
    sig = compute_entry_signal("DOOD", books, trade_usd=1000.0,
                               taker_fee_pct={"aster": 0.04, "bybit": 0.055})
    net = sig["net_edge_pct"]
    d1 = decide_entry(sig, entry_threshold_pct=round(net, 6))
    assert d1["open"] is True
    d2 = decide_entry(sig, entry_threshold_pct=round(net, 6) + 0.01)
    assert d2["open"] is False


def test_entry_missing_book_rejected():
    books = _books(100.0, 101.0)
    books["bybit"]["book"] = None
    sig = compute_entry_signal("DOOD", books, trade_usd=1000.0)
    assert not sig["ok"]


def test_books_fresh_logic():
    books = _books(100.0, 101.0)
    ok, why = books_fresh(books, max_age_sec=3.0)
    assert ok and why == "ok"
    books["aster"]["fetched_at_ms"] -= int(10 * 1000)
    ok, why = books_fresh(books, max_age_sec=3.0)
    assert not ok and "stale" in why


# ── exit signal ─────────────────────────────────────────────────────────────


def _pos(entry_spread: float = 0.5):
    return {
        "id": "sc-TEST",
        "base": "DOOD",
        "long_venue": "aster",
        "short_venue": "bybit",
        "qty": 10.0,
        "long_qty": 10.0,
        "short_qty": 10.0,
        "entry_spread_pct": entry_spread,
        "opened_at": int(time.time() * 1000),
    }


def test_exit_convergence_closes():
    # Position long@aster/short@bybit. Exit spread uses aster BID and bybit ASK.
    books = _books(100.0, 100.05)  # nearly converged
    esig = compute_exit_signal(_pos(), books)
    assert esig["ok"]
    # aster bid=99.99, bybit ask=100.06 → (100.06-99.99)/99.99*100 ≈ 0.07%
    expected = (100.06 - 99.99) / 99.99 * 100
    assert abs(esig["exit_spread_pct"] - expected) < 1e-6
    d = decide_exit(esig, exit_threshold_pct=0.2)
    assert d["close"] is True


def test_exit_not_converged_holds():
    books = _books(100.0, 101.0)  # still diverged
    esig = compute_exit_signal(_pos(entry_spread=1.0), books)
    d = decide_exit(esig, exit_threshold_pct=0.2)
    assert d["close"] is False


# ── watcher: stop-loss / max-hold / leg health ──────────────────────────────


def test_evaluate_stop_loss_triggers(monkeypatch):
    # Entry 0.5%, exit spread widened to 1.4% → with stopLossWidenPct=0.8 must close.
    sc = {"exitThresholdPct": 0.2, "stopLossWidenPct": 0.8,
          "maxHoldMinutes": 0, "rebalanceSkewPct": 0}
    pos = _pos(entry_spread=0.5)
    monkeypatch.setattr(
        "execution.spread_watcher.exit_decision",
        lambda *a, **kw: {"ok": True, "close": False, "exit_spread_pct": 1.4,
                          "reason": "test"},
    )
    ev = evaluate_position(pos, sc, "USDT")
    assert ev["action"] == "close"
    assert "stop_loss" in ev["reason"]


def test_evaluate_convergence_has_priority(monkeypatch):
    # Convergence hit and stop-loss hit at once → still a close (either reason).
    sc = {"exitThresholdPct": 0.2, "stopLossWidenPct": 0.8,
          "maxHoldMinutes": 0, "rebalanceSkewPct": 0}
    pos = _pos(entry_spread=0.5)
    monkeypatch.setattr(
        "execution.spread_watcher.exit_decision",
        lambda *a, **kw: {"ok": True, "close": True, "exit_spread_pct": 0.1,
                          "reason": "exit_spread 0.1000% <= threshold 0.2000%"},
    )
    ev = evaluate_position(pos, sc, "USDT")
    assert ev["action"] == "close"
    assert "convergence" in ev["reason"]


def test_evaluate_hold_when_no_condition(monkeypatch):
    sc = {"exitThresholdPct": 0.2, "stopLossWidenPct": 0.0,
          "maxHoldMinutes": 0, "rebalanceSkewPct": 0}
    pos = _pos(entry_spread=0.5)
    monkeypatch.setattr(
        "execution.spread_watcher.exit_decision",
        lambda *a, **kw: {"ok": True, "close": False, "exit_spread_pct": 0.45,
                          "reason": "exit_spread 0.4500% > threshold 0.2000%"},
    )
    ev = evaluate_position(pos, sc, "USDT")
    assert ev["action"] == "none"


def test_leg_qty_match_tolerance():
    assert _leg_qty_match(100.0, 100.05, 0.1) is True
    assert _leg_qty_match(100.0, 100.5, 0.1) is False
    assert _leg_qty_match(0.0, 0.0, 0.1) is True


def test_check_legs_missing_short():
    pos = _pos()
    snap = {"aster": [{"symbol": "DOODUSDT", "side": "long", "qty": 10.0}],
            "bybit": [{"symbol": "DOODUSDT", "side": "long", "qty": 10.0}]}
    state, _ = check_legs(pos, "USDT", snap)
    assert state == "leg_missing_short"  # bybit has no short position


def test_check_legs_query_failure_is_unknown_not_missing():
    pos = _pos()
    snap = {"aster": None, "bybit": None}
    state, _ = check_legs(pos, "USDT", snap)
    assert state == "unknown"


def test_evaluate_max_hold_triggers(monkeypatch):
    sc = {"exitThresholdPct": 0.2, "stopLossWidenPct": 0.0,
          "maxHoldMinutes": 60.0, "rebalanceSkewPct": 0}
    pos = _pos()
    pos["opened_at"] = int((time.time() - 3600 * 2) * 1000)  # held 2h
    monkeypatch.setattr(
        "execution.spread_watcher.exit_decision",
        lambda *a, **kw: {"ok": True, "close": False, "exit_spread_pct": 0.45,
                          "reason": "exit_spread 0.4500% > threshold 0.2000%"},
    )
    ev = evaluate_position(pos, sc, "USDT")
    assert ev["action"] == "close"
    assert "max_hold" in ev["reason"]


# ── multi-symbol watchlist (run_once) ──────────────────────────────────────

from types import SimpleNamespace  # noqa: E402

from execution import run_spread_convergence as R  # noqa: E402


def test_resolve_bases_symbols_list_wins():
    sc = {"symbols": ["DOODUSDT", "SOL", "HYPEUSDT", "SOLUSDT"], "symbol": "BTCUSDT"}
    assert R._resolve_bases(sc, "USDT") == ["DOOD", "SOL", "HYPE"]  # dedup + base form


def test_resolve_bases_fallback_to_symbol():
    assert R._resolve_bases({"symbols": [], "symbol": "DOODUSDT"}, "USDT") == ["DOOD"]
    assert R._resolve_bases({"symbol": "SOL"}, "USDT") == ["SOL"]
    assert R._resolve_bases({}, "USDT") == []


def _run_cfg(bases, max_pairs=1):
    return {
        "dry_run": True,
        "spreadConvergence": {
            "symbols": bases,
            "venues": ["aster", "bybit"],
            "entryThresholdPct": 0.5,
            "exitThresholdPct": 0.2,
            "tradeUsdPerPair": 1000.0,
            "maxConcurrentPairs": max_pairs,
            "takerFeePct": {"aster": 0.04, "bybit": 0.055},
        },
    }


def _sig(base, net_edge, open_=True):
    return {
        "ok": True, "open": open_, "reason": "test", "direction": "forward",
        "long_venue": "aster", "short_venue": "bybit",
        "long_entry_price": 1.0, "short_entry_price": 1.01,
        "gross_entry_spread_pct": net_edge + 0.17, "roundtrip_fee_pct": 0.17,
        "net_edge_pct": net_edge, "qty_base_target": 10.0,
        "qty_base_fillable": 10.0, "depth_shortfall": False,
        "entry_threshold_pct": 0.5, "base": base,
    }


def _fake_res():
    return SimpleNamespace(ok=True, state="filled", logs=[],
                           to_dict=lambda: {"state": "filled"})


def _patch_runner(monkeypatch, tmp_path, active=None, sigs=None):
    monkeypatch.setattr(R, "watch_once", lambda *a, **kw: [])
    monkeypatch.setattr(R, "open_spread_positions", lambda *a, **kw: active or [])
    monkeypatch.setattr(R, "JOURNAL_PATH", tmp_path / "journal.jsonl")
    if sigs is not None:
        monkeypatch.setattr(
            R, "entry_decision", lambda base, venues, **kw: sigs[base]
        )


def test_run_once_opens_best_edge_first(monkeypatch, tmp_path):
    _patch_runner(monkeypatch, tmp_path,
                  sigs={"AAA": _sig("AAA", 0.6), "BBB": _sig("BBB", 1.2)})
    opened = []
    monkeypatch.setattr(R, "open_spread_pair",
                        lambda base, *a, **kw: (opened.append(base), _fake_res())[1])
    journal = R.run_once(_run_cfg(["AAA", "BBB"], max_pairs=1),
                         positions_path=tmp_path / "p.json")
    assert opened == ["BBB"]  # higher net_edge wins the single slot
    assert journal["entries"][0]["base"] == "BBB"


def test_run_once_skips_symbol_with_open_position(monkeypatch, tmp_path):
    _patch_runner(monkeypatch, tmp_path, active=[{"base": "AAA", "id": "x"}],
                  sigs={"AAA": _sig("AAA", 1.5), "BBB": _sig("BBB", 0.9)})
    opened = []
    monkeypatch.setattr(R, "open_spread_pair",
                        lambda base, *a, **kw: (opened.append(base), _fake_res())[1])
    journal = R.run_once(_run_cfg(["AAA", "BBB"], max_pairs=2),
                         positions_path=tmp_path / "p.json")
    assert opened == ["BBB"]  # no duplicate exposure on AAA
    assert any("already open" in e.get("skipped", "")
               for e in journal["entries"] if "skipped" in e)


def test_run_once_respects_max_concurrent(monkeypatch, tmp_path):
    _patch_runner(monkeypatch, tmp_path, active=[{"base": "CCC", "id": "x"}],
                  sigs={"AAA": _sig("AAA", 1.0)})
    opened = []
    monkeypatch.setattr(R, "open_spread_pair",
                        lambda base, *a, **kw: (opened.append(base), _fake_res())[1])
    journal = R.run_once(_run_cfg(["AAA"], max_pairs=1),
                         positions_path=tmp_path / "p.json")
    assert opened == []
    assert journal["entries"][0]["skipped"] == "max_concurrent_pairs reached"


def test_run_once_bad_symbol_does_not_kill_cycle(monkeypatch, tmp_path):
    _patch_runner(monkeypatch, tmp_path)  # no sigs map — patched below
    def bad_signal(base, venues, **kw):
        if base == "BAD":
            raise RuntimeError("boom")
        return _sig(base, 1.0)
    monkeypatch.setattr(R, "entry_decision", bad_signal)
    opened = []
    monkeypatch.setattr(R, "open_spread_pair",
                        lambda base, *a, **kw: (opened.append(base), _fake_res())[1])
    journal = R.run_once(_run_cfg(["BAD", "GOOD"]),
                         positions_path=tmp_path / "p.json")
    assert opened == ["GOOD"]
    bad_rows = [s for s in journal["signals"] if s["base"] == "BAD"]
    assert bad_rows and not bad_rows[0]["ok"] and "boom" in bad_rows[0]["reason"]


def test_run_once_depth_shortfall_never_opens(monkeypatch, tmp_path):
    s = _sig("AAA", 2.0)
    s["depth_shortfall"] = True
    _patch_runner(monkeypatch, tmp_path, sigs={"AAA": s})
    opened = []
    monkeypatch.setattr(R, "open_spread_pair",
                        lambda base, *a, **kw: (opened.append(base), _fake_res())[1])
    R.run_once(_run_cfg(["AAA"]), positions_path=tmp_path / "p.json")
    assert opened == []


def test_run_once_single_symbol_backward_compat(monkeypatch, tmp_path):
    _patch_runner(monkeypatch, tmp_path)
    monkeypatch.setattr(R, "entry_decision",
                        lambda base, venues, **kw: _sig(base, 0.0, open_=False))
    cfg = _run_cfg([])
    cfg["spreadConvergence"]["symbols"] = []
    cfg["spreadConvergence"]["symbol"] = "DOODUSDT"
    journal = R.run_once(cfg, positions_path=tmp_path / "p.json")
    assert journal["symbols"] == ["DOOD"]
    assert journal["entries"] == []


# ── re-entry cooldown after emergency close (fix A) ─────────────────────────

import time as _time  # noqa: E402

from execution.spread_convergence_executor import (  # noqa: E402
    resolve_base_amount,
)
from execution.spread_watcher import (  # noqa: E402
    _base_from_venue_symbol,
    check_legs,
)


def _closed_pos(base, exit_reason, age_sec):
    return {
        "id": f"sc-{base}-closed",
        "status": "closed",
        "base": base,
        "closed_at": int((_time.time() - age_sec) * 1000),
        "close_info": {"exit_reason": exit_reason},
    }


def test_run_once_reentry_cooldown_blocks_entry(monkeypatch, tmp_path):
    _patch_runner(monkeypatch, tmp_path, sigs={"AAA": _sig("AAA", 1.5)})
    ledger = [_closed_pos("AAA", "stop_loss", age_sec=60)]
    monkeypatch.setattr(R, "load_pure_futures_positions", lambda *a, **kw: ledger)
    opened = []
    monkeypatch.setattr(R, "open_spread_pair",
                        lambda base, *a, **kw: (opened.append(base), _fake_res())[1])
    cfg = _run_cfg(["AAA"])
    cfg["spreadConvergence"]["reentryCooldownSec"] = 300
    journal = R.run_once(cfg, positions_path=tmp_path / "p.json")
    assert opened == []
    assert any("reentry cooldown" in e.get("skipped", "")
               for e in journal["entries"] if "skipped" in e)


def test_run_once_reentry_cooldown_expires(monkeypatch, tmp_path):
    _patch_runner(monkeypatch, tmp_path, sigs={"AAA": _sig("AAA", 1.5)})
    ledger = [_closed_pos("AAA", "stop_loss", age_sec=400)]
    monkeypatch.setattr(R, "load_pure_futures_positions", lambda *a, **kw: ledger)
    opened = []
    monkeypatch.setattr(R, "open_spread_pair",
                        lambda base, *a, **kw: (opened.append(base), _fake_res())[1])
    cfg = _run_cfg(["AAA"])
    cfg["spreadConvergence"]["reentryCooldownSec"] = 300
    R.run_once(cfg, positions_path=tmp_path / "p.json")
    assert opened == ["AAA"]  # cooldown passed — entry allowed again


def test_run_once_convergence_close_never_triggers_cooldown(monkeypatch, tmp_path):
    _patch_runner(monkeypatch, tmp_path, sigs={"AAA": _sig("AAA", 1.5)})
    ledger = [_closed_pos("AAA", "convergence", age_sec=5)]
    monkeypatch.setattr(R, "load_pure_futures_positions", lambda *a, **kw: ledger)
    opened = []
    monkeypatch.setattr(R, "open_spread_pair",
                        lambda base, *a, **kw: (opened.append(base), _fake_res())[1])
    cfg = _run_cfg(["AAA"])
    cfg["spreadConvergence"]["reentryCooldownSec"] = 300
    R.run_once(cfg, positions_path=tmp_path / "p.json")
    assert opened == ["AAA"]  # normal cycle close — no cooldown


def test_run_once_no_cooldown_by_default(monkeypatch, tmp_path):
    _patch_runner(monkeypatch, tmp_path, sigs={"AAA": _sig("AAA", 1.5)})
    ledger = [_closed_pos("AAA", "stop_loss", age_sec=1)]
    monkeypatch.setattr(R, "load_pure_futures_positions", lambda *a, **kw: ledger)
    opened = []
    monkeypatch.setattr(R, "open_spread_pair",
                        lambda base, *a, **kw: (opened.append(base), _fake_res())[1])
    R.run_once(_run_cfg(["AAA"]), positions_path=tmp_path / "p.json")  # no key → off
    assert opened == ["AAA"]


# ── sizing from the signal (fix B) ──────────────────────────────────────────

def test_resolve_base_amount_prefers_signal_qty():
    qty, note = resolve_base_amount(1000.0, 0.99, 1.01, 3, {"qty_base_target": 1010.1})
    assert qty == 1010.1  # signal qty wins over trade_usd/max_px (1000/1.01≈990)
    assert "signal" in note


def test_resolve_base_amount_fallback_without_signal():
    qty, note = resolve_base_amount(1000.0, 0.99, 1.01, 3, None)
    assert qty == 990.099  # 1000 / max(0.99, 1.01)
    assert "fallback" in note


def test_resolve_base_amount_zero_signal_qty_uses_fallback():
    qty, _ = resolve_base_amount(1000.0, 2.0, 2.0, 3, {"qty_base_target": 0})
    assert qty == 500.0


# ── exact leg matching (fix C) ──────────────────────────────────────────────

def test_base_from_venue_symbol_formats():
    f = _base_from_venue_symbol
    assert f("SOLUSDT") == "SOL"
    assert f("SOL-USDT-SWAP") == "SOL"
    assert f("SOLUSDTSWAP") == "SOL"
    assert f("SOL.PERP") == "SOL"
    assert f("SOL") == "SOL"
    assert f("sol-usdt-swap") == "SOL"  # case-insensitive
    assert f("SOLUSDC", quote="USDC") == "SOL"
    assert f("SOLUSDC", quote="USDT") == "SOL"  # quote mismatch still stripped
    assert f("") == ""
    assert f("SOLVUSDT") == "SOLV"  # different coin, NOT SOL


def test_check_legs_prefix_collision_is_not_ok(monkeypatch):
    # A SOLVUSDT position on the venue must NOT be mistaken for the SOL leg:
    # the SOL long leg is really gone → leg_missing_long (old code returned ok)
    pos = {"base": "SOL", "long_venue": "bybit", "short_venue": "aster"}
    snaps = {
        "bybit": [{"symbol": "SOLVUSDT", "side": "long", "qty": 12.0}],
        "aster": [{"symbol": "SOLUSDT", "side": "short", "qty": 12.0}],
    }
    state, detail = check_legs(pos, "USDT", snaps)
    assert state == "leg_missing_long", detail


def test_check_legs_okx_dash_format_ok():
    pos = {"base": "SOL", "long_venue": "okx", "short_venue": "aster"}
    snaps = {
        "okx": [{"symbol": "SOL-USDT-SWAP", "side": "long", "qty": 5.0}],
        "aster": [{"symbol": "SOLUSDT", "side": "short", "qty": 5.0}],
    }
    state, detail = check_legs(pos, "USDT", snaps)
    assert state == "ok", detail


def test_check_legs_still_detects_missing_short():
    pos = {"base": "ERA", "long_venue": "aster", "short_venue": "bybit"}
    snaps = {
        "aster": [{"symbol": "ERAUSDT", "side": "long", "qty": 12000.0}],
        "bybit": [],
    }
    state, _ = check_legs(pos, "USDT", snaps)
    assert state == "leg_missing_short"


# ── Pre-settlement close (preSettlementCloseMin / preSettlementVenue) ──────


def _pre_sc(pre_min=2.0, venue="bybit", **extra):
    sc = {"exitThresholdPct": 0.2, "stopLossWidenPct": 0.0,
          "maxHoldMinutes": 0, "rebalanceSkewPct": 0,
          "preSettlementCloseMin": pre_min, "preSettlementVenue": venue}
    sc.update(extra)
    return sc


def test_pre_funding_close_triggers_inside_window(monkeypatch):
    # Settlement 60s away, window 2 min → must close with pre_funding_close,
    # even though the books are BROKEN (the check must not depend on quotes).
    monkeypatch.setattr(
        "execution.spread_watcher.next_settlement_ts",
        lambda v, b, q="USDT": int(time.time() * 1000) + 60_000,
    )
    monkeypatch.setattr(
        "execution.spread_watcher.exit_decision",
        lambda *a, **kw: {"ok": False, "close": False, "reason": "books down"},
    )
    ev = evaluate_position(_pos(), _pre_sc(), "USDT")
    assert ev["action"] == "close"
    assert ev["reason"].startswith("pre_funding_close")


def test_pre_funding_close_no_trigger_outside_window(monkeypatch):
    # Settlement 30 min away → far outside the 2-min window; broken books must
    # NOT close by themselves (no convergence signal, no other conditions).
    monkeypatch.setattr(
        "execution.spread_watcher.next_settlement_ts",
        lambda v, b, q="USDT": int(time.time() * 1000) + 1_800_000,
    )
    monkeypatch.setattr(
        "execution.spread_watcher.exit_decision",
        lambda *a, **kw: {"ok": False, "close": False, "reason": "books down"},
    )
    ev = evaluate_position(_pos(), _pre_sc(), "USDT")
    assert ev["action"] == "none"


def test_pre_funding_close_no_trigger_when_already_past(monkeypatch):
    # ts in the past (settlement just happened; stale cache) → 0 < secs_left
    # is false → must not fire (the next refetch returns the next settlement).
    monkeypatch.setattr(
        "execution.spread_watcher.next_settlement_ts",
        lambda v, b, q="USDT": int(time.time() * 1000) - 5_000,
    )
    monkeypatch.setattr(
        "execution.spread_watcher.exit_decision",
        lambda *a, **kw: {"ok": False, "close": False, "reason": "books down"},
    )
    ev = evaluate_position(_pos(), _pre_sc(), "USDT")
    assert ev["action"] == "none"


def test_pre_funding_close_disabled_by_default(monkeypatch):
    # No preSettlementCloseMin / empty venue (e.g. an old config) → the
    # schedule must not even be queried; convergence path works as before.
    monkeypatch.setattr(
        "execution.spread_watcher.next_settlement_ts",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not be called")),
    )
    monkeypatch.setattr(
        "execution.spread_watcher.exit_decision",
        lambda *a, **kw: {"ok": True, "close": False, "exit_spread_pct": 0.45,
                          "reason": "test"},
    )
    sc = {"exitThresholdPct": 0.2, "stopLossWidenPct": 0.0,
          "maxHoldMinutes": 0, "rebalanceSkewPct": 0}
    ev = evaluate_position(_pos(), sc, "USDT")
    assert ev["action"] == "none"


def test_pre_funding_close_unknown_schedule_holds(monkeypatch):
    # next_settlement_ts None (API failure) → skip the check, never guess.
    monkeypatch.setattr(
        "execution.spread_watcher.next_settlement_ts",
        lambda v, b, q="USDT": None,
    )
    monkeypatch.setattr(
        "execution.spread_watcher.exit_decision",
        lambda *a, **kw: {"ok": False, "close": False, "reason": "books down"},
    )
    ev = evaluate_position(_pos(), _pre_sc(), "USDT")
    assert ev["action"] == "none"


def test_pre_funding_close_not_a_cooldown_trigger(monkeypatch, tmp_path):
    # The runner's re-entry cooldown applies to stop_loss/max_hold only —
    # a pre_funding_close must NOT block immediate re-entry (no blackout).
    import execution.run_spread_convergence as R

    pos = _pos()
    pos["status"] = "closed"
    pos["close_info"] = {"exit_reason": "pre_funding_close"}
    pos["closed_at"] = time.time() * 1000
    assert R._emergency_close_ts([pos], "DOOD") == 0.0
    pos["close_info"] = {"exit_reason": "stop_loss"}
    assert R._emergency_close_ts([pos], "DOOD") > 0.0
