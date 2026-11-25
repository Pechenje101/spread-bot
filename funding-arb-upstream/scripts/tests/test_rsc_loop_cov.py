#!/usr/bin/env python3
"""Coverage tests for the runner loop of run_spread_convergence.py.

Socket-free unit coverage of the pieces the older suite does not touch:
the real-mode startup safety pass, main()'s daemon loop (periodic
reconcile, error handling, KeyboardInterrupt), the margin probe, the
legacy _dry_run helper and the entry-filter branches in run_once
(autoDirection, risk-engine rejection, naked-open block).
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from execution import run_spread_convergence as R  # noqa: E402
from market import ws_books as wb  # noqa: E402


# ── shared helpers ─────────────────────────────────────────────────────────


def _run_cfg(bases, max_pairs=1, **extra):
    sc = {
        "symbols": bases,
        "venues": ["aster", "bybit"],
        "entryThresholdPct": 0.5,
        "exitThresholdPct": 0.2,
        "tradeUsdPerPair": 1000.0,
        "maxConcurrentPairs": max_pairs,
        "takerFeePct": {"aster": 0.04, "bybit": 0.055},
    }
    sc.update(extra)
    return {"dry_run": True, "spreadConvergence": sc}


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


def _fake_res(ok=True, state="filled", logs=None):
    return SimpleNamespace(ok=ok, state=state, logs=logs or [],
                           to_dict=lambda: {"state": state})


def _patch_loop(monkeypatch, tmp_path, active=None, sigs=None):
    """Isolate the loop's side effects: no exits, empty ledger, tmp journal."""
    monkeypatch.setattr(R, "watch_once", lambda *a, **kw: [])
    monkeypatch.setattr(R, "open_spread_positions", lambda *a, **kw: list(active or []))
    monkeypatch.setattr(R, "JOURNAL_PATH", tmp_path / "journal.jsonl")
    if sigs is not None:
        monkeypatch.setattr(R, "entry_decision", lambda base, venues, **kw: sigs[base])


def _main_cfg(tmp_path, sc_extra=None):
    sc = {"symbols": ["ERAUSDT"], "venues": ["aster", "bybit"],
          "entryThresholdPct": 0.5, "pollIntervalSec": 5}
    if sc_extra:
        sc.update(sc_extra)
    path = tmp_path / "cfg.json"
    path.write_text(json.dumps({"dry_run": True, "spreadConvergence": sc}),
                    encoding="utf-8")
    return path


# ── legacy _dry_run helper ──────────────────────────────────────────────────


def test_dry_run_env_switches(monkeypatch):
    monkeypatch.delenv("FARB_LIVE", raising=False)
    monkeypatch.delenv("FARB_DRY_RUN", raising=False)
    assert R._dry_run({}) is True  # default safe
    assert R._dry_run({"dry_run": False}) is False
    monkeypatch.setenv("FARB_DRY_RUN", "1")
    assert R._dry_run({"dry_run": False}) is True  # env forces dry
    monkeypatch.setenv("FARB_LIVE", "1")
    assert R._dry_run({}) is False  # FARB_LIVE wins over everything


# ── margin probe (risk engine §8.1 hook) ───────────────────────────────────


def test_margin_probe_caches_venue_adapter(monkeypatch):
    monkeypatch.setattr(R, "_MARGIN_PROBE_VENUES", {})
    calls = []

    def fake_gv(cfg):
        calls.append(cfg["venue"]["type"])
        return SimpleNamespace(
            fetch_usdt_account_balances=lambda: {"futures": "123.5"})

    monkeypatch.setattr("venues.get_venue", fake_gv)
    probe = R._get_margin_probe()
    assert probe("aster") == 123.5
    assert probe("aster") == 123.5  # second call → cached adapter
    assert calls == ["aster"]
    monkeypatch.setattr(
        R, "_MARGIN_PROBE_VENUES",
        {"bybit": SimpleNamespace(
            fetch_usdt_account_balances=lambda: {})})
    assert probe("bybit") == 0.0  # missing futures balance → 0


# ── re-entry cooldown ledger scan ──────────────────────────────────────────


def test_emergency_close_ts_filters_and_latest():
    t_stop, t_hold = 1000.0, 2000.0
    rows = [
        {"base": "BBB", "status": "closed",
         "close_info": {"exit_reason": "stop_loss"}, "closed_at": 9000.0},
        {"base": "AAA", "status": "open",
         "close_info": {"exit_reason": "stop_loss"}, "closed_at": t_stop},
        {"base": "AAA", "status": "closed",
         "close_info": {"exit_reason": "convergence"}, "closed_at": 8000.0},
        {"base": "AAA", "status": "closed",
         "close_info": {"exit_reason": "max_hold"}, "closed_at": t_hold},
        {"base": "AAA", "status": "closed",
         "close_info": {"exit_reason": "max_hold"}},  # no closed_at → ignored
    ]
    assert R._emergency_close_ts(rows, "AAA") == t_hold  # latest emergency only
    assert R._emergency_close_ts(rows, "aaa") == t_hold  # case-insensitive
    assert R._emergency_close_ts([], "AAA") == 0.0


# ── run_once validation ────────────────────────────────────────────────────


def test_run_once_validates_venues(tmp_path):
    bad = _run_cfg(["ERA"])
    bad["spreadConvergence"]["venues"] = ["aster"]
    with pytest.raises(ValueError):
        R.run_once(bad, positions_path=tmp_path / "p.json")
    same = _run_cfg(["ERA"])
    same["spreadConvergence"]["venues"] = ["aster", "aster"]
    with pytest.raises(ValueError):
        R.run_once(same, positions_path=tmp_path / "p.json")


# ── run_once entry-filter branches ─────────────────────────────────────────


def test_run_once_real_mode_full_path(monkeypatch, tmp_path, capsys):
    """mode=real: fail-fast gate runs, executor gets dry_run=False, exits land
    in the journal and the open is announced."""
    _patch_loop(monkeypatch, tmp_path,
                sigs={"AAA": _sig("AAA", 1.5)},
                )
    monkeypatch.setattr(
        R, "watch_once",
        lambda *a, **kw: [{"base": "OLD", "action": "close"}])
    monkeypatch.setattr(R, "resolve_mode",
                        lambda cfg: {"mode": "real", "source": "test"})
    checked = []
    monkeypatch.setattr(R, "assert_real_mode_ready",
                        lambda cfg: checked.append(cfg))
    monkeypatch.setattr(
        R, "pre_trade_check",
        lambda *a, **kw: SimpleNamespace(approved=True, reasons=[]))
    opened = []
    monkeypatch.setattr(
        R, "open_spread_pair",
        lambda base, lv, sv, usd, **kw:
        (opened.append((base, kw["mode"], kw["dry_run"])), _fake_res(logs=["long ok"]))[1])
    notes = []
    monkeypatch.setattr(
        R, "send_notification", lambda t, b, c=None: notes.append(t))
    journal = R.run_once(_run_cfg(["AAA"]), verbose=True,
                         positions_path=tmp_path / "p.json")
    assert checked  # fail-fast ran for real mode
    assert opened == [("AAA", "real", False)]
    assert notes == ["Spread Pair Opened"]
    assert journal["mode"] == "real" and journal["dry_run"] is False
    assert journal["exits"][0]["base"] == "OLD"
    out = capsys.readouterr().out
    assert "signal AAA:" in out and "open AAA: state=filled" in out


def test_run_once_fixed_long_mismatch_skips(monkeypatch, tmp_path):
    _patch_loop(monkeypatch, tmp_path, sigs={"AAA": _sig("AAA", 1.5)})
    opened = []
    monkeypatch.setattr(
        R, "open_spread_pair",
        lambda base, *a, **kw: (opened.append(base), _fake_res())[1])
    cfg = _run_cfg(["AAA"], autoDirection=False, fixedLongVenue="bybit")
    journal = R.run_once(cfg, positions_path=tmp_path / "p.json")
    assert opened == []
    assert "auto_direction=false" in journal["entries"][0]["skipped"]
    assert "long@aster" in journal["entries"][0]["skipped"]


def test_run_once_risk_rejection_skips_entry(monkeypatch, tmp_path):
    _patch_loop(monkeypatch, tmp_path, sigs={"AAA": _sig("AAA", 1.5)})
    monkeypatch.setattr(
        R, "pre_trade_check",
        lambda *a, **kw: SimpleNamespace(approved=False,
                                         reasons=["exposure cap", "daily loss"]))
    journal = R.run_once(_run_cfg(["AAA"]), positions_path=tmp_path / "p.json")
    assert journal["entries"][0]["skipped"] == \
        "risk engine: exposure cap; daily loss"


def test_run_once_naked_open_blocks_reopen(monkeypatch, tmp_path):
    """state=naked/unknown must block further opens for the symbol."""
    monkeypatch.setattr(R, "_OPEN_BLOCKED", set())
    _patch_loop(monkeypatch, tmp_path, sigs={"AAA": _sig("AAA", 1.5)})
    notes = []
    monkeypatch.setattr(
        R, "send_notification", lambda t, b, c=None: notes.append(t))
    monkeypatch.setattr(
        R, "open_spread_pair",
        lambda *a, **kw: _fake_res(ok=False, state="naked"))
    R.run_once(_run_cfg(["AAA"]), positions_path=tmp_path / "p.json")
    assert notes == ["SPREAD OPEN BLOCKED"]
    journal = R.run_once(_run_cfg(["AAA"]), positions_path=tmp_path / "p.json")
    assert "open blocked" in journal["entries"][0]["skipped"]


# ── startup safety pass ────────────────────────────────────────────────────


def test_startup_safety_pass_demo_is_noop(monkeypatch, tmp_path):
    def boom(*a, **kw):
        raise AssertionError("demo mode must not reconcile")

    monkeypatch.setattr(R, "resolve_mode",
                        lambda cfg: {"mode": "demo", "source": "test"})
    monkeypatch.setattr(R, "recover_pending_intents", boom)
    R._startup_safety_pass(_run_cfg(["ERA"]),
                           ["aster", "bybit"], tmp_path / "p.json",
                           verbose=False)


def test_startup_safety_pass_real(monkeypatch, tmp_path, capsys):
    """real mode: intents recovered, positions reconciled, orphans alerted."""
    monkeypatch.setattr(R, "resolve_mode",
                        lambda cfg: {"mode": "real", "source": "test"})

    def fake_gv(cfg):
        if cfg["venue"]["type"] == "bybit":
            raise RuntimeError("adapter down")
        return SimpleNamespace()

    monkeypatch.setattr("venues.get_venue", fake_gv)
    seen = {}

    def fake_recover(venue_map, **kw):
        seen["venues"] = sorted(venue_map)
        seen["kw"] = kw
        kw["log"]("pending intent resolved")  # exercise the log callback
        return ["intent #1 resolved"]

    monkeypatch.setattr(R, "recover_pending_intents", fake_recover)
    monkeypatch.setattr(
        R, "reconcile_real_positions",
        lambda *a, **kw: [{"position_id": "p1", "base": "ERA",
                           "outcome": "naked"}])
    monkeypatch.setattr(R, "detect_orphans",
                        lambda *a, **kw: [{"position_id": "x"}])
    R._startup_safety_pass(_run_cfg(["ERA"]),
                           ["aster", "bybit"], tmp_path / "p.json",
                           verbose=True)
    out = capsys.readouterr()
    assert seen["venues"] == ["aster"]  # broken adapter skipped, no crash
    assert seen["kw"]["mode"] == "real" and seen["kw"]["quote"] == "USDT"
    assert "pending intent resolved" in out.out
    assert "intent #1 resolved" in out.out
    assert "reconcile: p1 ERA → naked" in out.out
    assert "ORPHAN exchange position(s)" in out.err


# ── main(): one-shot demo cycle ────────────────────────────────────────────


def test_main_once_demo(monkeypatch, tmp_path, capsys):
    cfg_path = _main_cfg(tmp_path)
    monkeypatch.setattr(sys, "argv", ["run_sc", "--config", str(cfg_path), "--once"])
    monkeypatch.setattr(R, "ensure_env", lambda: None)
    monkeypatch.setattr(R, "resolve_mode",
                        lambda cfg: {"mode": "demo", "source": "test"})
    started = []
    monkeypatch.setattr(
        wb, "ensure_started_for_cfg",
        lambda cfg, positions_path=None: started.append(positions_path))
    ran = []
    monkeypatch.setattr(R, "run_once", lambda cfg, **kw: ran.append(cfg))
    R.main()
    out = capsys.readouterr().out
    assert "spread-convergence runner started" in out
    assert "mode=DEMO" in out
    assert len(ran) == 1
    assert len(started) == 1  # ws layer refreshed before the cycle


# ── main(): real mode startup pass + periodic reconcile branch ─────────────


def test_main_real_mode_startup_and_periodic_reconcile(monkeypatch, tmp_path, capsys):
    cfg_path = _main_cfg(tmp_path, {"reconcileIntervalSec": 300})
    monkeypatch.setattr(sys, "argv",
                        ["run_sc", "--config", str(cfg_path), "--once", "--verbose"])
    monkeypatch.setattr(R, "ensure_env", lambda: None)
    monkeypatch.setattr(R, "resolve_mode",
                        lambda cfg: {"mode": "real", "source": "test"})
    monkeypatch.setattr(R, "assert_real_mode_ready", lambda cfg: None)
    monkeypatch.setattr(R, "ledger_path_for",
                        lambda mode: tmp_path / "positions.json")
    monkeypatch.setattr(
        "venues.get_venue",
        lambda cfg: (_ for _ in ()).throw(RuntimeError("adapter down")))
    monkeypatch.setattr(R, "recover_pending_intents",
                        lambda venue_map, **kw: ["intent #1 resolved"])
    monkeypatch.setattr(
        R, "reconcile_real_positions",
        lambda *a, **kw: [{"position_id": "p1", "base": "ERA", "outcome": "naked"},
                          {"position_id": "p2", "base": "SOL", "outcome": "hedged"}])
    monkeypatch.setattr(R, "detect_orphans",
                        lambda *a, **kw: [{"position_id": "x"}])
    monkeypatch.setattr(wb, "ensure_started_for_cfg",
                        lambda cfg, positions_path=None: None)
    monkeypatch.setattr(R, "run_once", lambda cfg, **kw: None)
    # monotonic ticks: startup stamp → loop check (500s elapsed → reconcile)
    # → stamp reset; the reconcile prints p1 (naked) but stays silent on hedged.
    ticks = iter([0.0, 1000.0, 1000.0])
    monkeypatch.setattr(time, "monotonic", lambda: next(ticks, 9999.0))
    R.main()
    out = capsys.readouterr()
    assert "mode=REAL" in out.out
    assert "intent #1 resolved" in out.out  # startup pass ran (verbose)
    assert out.out.count("p1 ERA → naked") == 2  # startup pass + periodic pass
    assert "ORPHAN exchange position(s)" in out.err


# ── main(): errors never kill the loop, Ctrl-C stops it ────────────────────


def test_main_loop_survives_cycle_and_reconcile_errors(monkeypatch, tmp_path, capsys):
    cfg_path = _main_cfg(tmp_path, {"reconcileIntervalSec": 300})
    monkeypatch.setattr(sys, "argv", ["run_sc", "--config", str(cfg_path)])
    monkeypatch.setattr(R, "ensure_env", lambda: None)
    monkeypatch.setattr(R, "resolve_mode",
                        lambda cfg: {"mode": "demo", "source": "test"})
    monkeypatch.setattr(wb, "ensure_started_for_cfg",
                        lambda cfg, positions_path=None: None)
    notes = []
    monkeypatch.setattr(
        R, "send_notification", lambda t, b, c=None: notes.append(t))
    monkeypatch.setattr(
        R, "reconcile_real_positions",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("reconcile boom")))
    calls = {"n": 0}

    def fake_run(cfg, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            return None  # clean cycle → periodic reconcile runs (and fails)
        if calls["n"] == 2:
            raise RuntimeError("cycle boom")  # generic error → alert, keep going
        raise KeyboardInterrupt()  # operator stops the daemon

    monkeypatch.setattr(R, "run_once", fake_run)
    ticks = iter([0.0, 1000.0, 1000.0])
    monkeypatch.setattr(time, "monotonic", lambda: next(ticks, 9999.0))
    sleeps = []
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    R.main()
    captured = capsys.readouterr()
    err, out = captured.err, captured.out
    assert "reconcile error: reconcile boom" in err  # swallowed, loop lives on
    assert "runner cycle error: cycle boom" in err
    assert notes == ["Spread Runner Error"]
    assert sleeps == [5.0, 5.0]  # pollIntervalSec between the two full cycles
    assert "stopped by user" in out
