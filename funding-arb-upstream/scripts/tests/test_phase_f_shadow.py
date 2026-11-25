#!/usr/bin/env python3
"""Phase F tests — parameter freeze, shadow mode, shadow report, walk-forward.

All state in tmp paths: shadow ledger/journal are monkeypatched per test;
network is blocked by conftest; entry/exit decisions are scripted.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import core.param_freeze as pf  # noqa: E402
import execution.shadow_runner as sh  # noqa: E402
from core.param_freeze import check_frozen, freeze_params, read_freeze  # noqa: E402


@pytest.fixture(autouse=True)
def _tmp_shadow_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(sh, "SHADOW_LEDGER", tmp_path / "positions.shadow.json")
    monkeypatch.setattr(sh, "SHADOW_JOURNAL", tmp_path / "shadow.jsonl")
    monkeypatch.setattr(pf, "FREEZE_PATH", tmp_path / "param_freeze.json")
    yield


BASE_CFG = {
    "spreadConvergence": {
        "venues": ["aster", "bybit"], "symbols": ["DOODUSDT"],
        "entryThresholdPct": 0.5, "exitThresholdPct": 0.2,
        "tradeUsdPerPair": 1000.0, "maxConcurrentPairs": 1,
    },
    "riskManagement": {"maxTotalNotionalUsd": 8000},
}


def _entry_sig(base: str = "DOOD", spread: float = 0.6, edge: float = 0.4) -> dict[str, Any]:
    return {
        "base": base, "ok": True, "open": True, "depth_shortfall": False,
        "direction": "forward", "long_venue": "aster", "short_venue": "bybit",
        "long_entry_price": 1.0, "short_entry_price": 1.005,
        "long_worst_price": 1.001, "short_worst_price": 1.006,
        "gross_entry_spread_pct": spread, "net_edge_pct": edge,
        "qty_base_target": 1000.0, "qty_base_fillable": 1000.0,
        "roundtrip_fee_pct": 0.19,
    }


def _exit_sig(capture: float = 0.45, exit_spread: float = 0.05) -> dict[str, Any]:
    return {
        "ok": True, "close": True, "capture_pct": capture,
        "exit_spread_pct": exit_spread, "long_exit_price": 1.0,
        "short_exit_price": 1.0005, "qty_base_fillable": 1000.0,
    }


# ── parameter freeze ───────────────────────────────────────────────────────


def test_param_freeze_roundtrip_and_chain(tmp_path) -> None:
    assert check_frozen(BASE_CFG)["frozen"] is False
    info = freeze_params(BASE_CFG, by="alice")
    assert info["previous_hash"] == ""
    verdict = check_frozen(BASE_CFG)
    assert verdict["frozen"] and verdict["match"]
    # ANY strategy param change → mismatch (the shadow runner refuses)
    cfg2 = json.loads(json.dumps(BASE_CFG))
    cfg2["spreadConvergence"]["entryThresholdPct"] = 0.4
    mismatch = check_frozen(cfg2)
    assert not mismatch["match"] and "re-freeze" in mismatch["reason"]
    # a risk param change is equally frozen
    cfg3 = json.loads(json.dumps(BASE_CFG))
    cfg3["riskManagement"]["maxTotalNotionalUsd"] = 9000
    assert not check_frozen(cfg3)["match"]
    # non-frozen sections may change freely
    cfg4 = json.loads(json.dumps(BASE_CFG))
    cfg4["notify"] = {"telegram": "x"}
    assert check_frozen(cfg4)["match"]
    # re-freeze keeps the hash chain for the audit
    info2 = freeze_params(cfg2, by="bob")
    assert info2["previous_hash"] == info["hash"]


def test_shadow_runner_refuses_unfrozen(tmp_path, monkeypatch, capsys) -> None:
    cfg_file = tmp_path / "cfg.json"
    cfg_file.write_text(json.dumps(BASE_CFG), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["shadow_runner.py", "--config", str(cfg_file), "--once"])
    with pytest.raises(SystemExit) as ei:
        sh.main()
    assert ei.value.code == 3
    # frozen → the gate passes: runner starts and completes one cycle
    freeze_params(BASE_CFG)
    monkeypatch.setattr(sh, "entry_decision", lambda *a, **k: {"ok": True, "open": False})
    monkeypatch.setattr(sh, "exit_decision", lambda *a, **k: {"ok": False})
    sh.main()  # --once → one cycle, no refusal, clean exit
    assert "runner started" in capsys.readouterr().out


# ── shadow cycle ───────────────────────────────────────────────────────────


def test_shadow_cycle_entry_exit_and_journal(tmp_path, monkeypatch) -> None:
    calls = {"n": 0}

    def fake_entry(base, venues, **kw):
        calls["n"] += 1
        return _entry_sig(base)

    def fake_exit(pos, **kw):
        # first exit pass: spread widened (no close); second: converged
        if len(sh._load_shadow(sh.SHADOW_LEDGER)) and calls["n"] >= 2:
            return _exit_sig()
        return {"ok": True, "close": False, "exit_spread_pct": 0.7,
                "long_exit_price": 1.0, "short_exit_price": 1.007}

    monkeypatch.setattr(sh, "entry_decision", fake_entry)
    monkeypatch.setattr(sh, "exit_decision", fake_exit)

    c1 = sh.shadow_cycle(BASE_CFG, verbose=True)
    assert len(c1["entries"]) == 1 and c1["open"] == 1
    rows = sh._load_shadow(sh.SHADOW_LEDGER)
    assert rows[0]["mode"] == "shadow" and rows[0]["status"] == "open"
    assert rows[0]["marks"], "entry stamp recorded"
    # entry event is in the Phase E store (conftest redirects _db_file)
    import sqlite3

    from core.persistence import _db_file

    with sqlite3.connect(str(_db_file)) as conn:
        kinds = [r[0] for r in conn.execute("SELECT kind FROM events").fetchall()]
    assert "shadow_entry" in kinds

    calls["n"] = 2  # unlock the convergence branch
    c2 = sh.shadow_cycle(BASE_CFG)
    assert len(c2["exits"]) == 1
    rows = sh._load_shadow(sh.SHADOW_LEDGER)
    assert rows[0]["status"] == "closed"
    ci = rows[0]["close_info"]
    assert ci["paper"] is True and "net_pnl_usd" in ci
    # gross = trade_usd * capture / 100; fees = trade_usd * roundtrip / 100
    assert ci["gross_pnl_usd"] == pytest.approx(1000.0 * 0.45 / 100.0)
    assert ci["net_pnl_usd"] == pytest.approx(
        ci["gross_pnl_usd"] - 1000.0 * 0.19 / 100.0)
    # shadow journal has both cycles
    journal = [json.loads(x) for x in
               sh.SHADOW_JOURNAL.read_text(encoding="utf-8").strip().splitlines()]
    assert len(journal) == 2 and journal[0]["entries"]


def test_shadow_max_hold_close(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sh, "entry_decision", lambda *a, **k: _entry_sig())
    monkeypatch.setattr(sh, "exit_decision", lambda *a, **k: {"ok": False})
    sh.shadow_cycle(BASE_CFG)
    rows = sh._load_shadow(sh.SHADOW_LEDGER)
    rows[0]["opened_at"] = int(time.time() * 1000) - 49 * 3_600_000  # 49h old
    sh._save_shadow(rows, sh.SHADOW_LEDGER)
    cfg = json.loads(json.dumps(BASE_CFG))
    cfg["spreadConvergence"]["shadowMaxHoldHours"] = 48
    c2 = sh.shadow_cycle(cfg)
    assert len(c2["exits"]) == 1
    assert "max_hold" in c2["exits"][0]["reason"]
    assert sh._load_shadow(sh.SHADOW_LEDGER)[0]["status"] == "closed"


# ── shadow report ──────────────────────────────────────────────────────────


def test_shadow_report_stats_and_mfe_mae() -> None:
    from cli.shadow_report import build_report

    def _pos(entry: float, exit_capture: float, marks: list[float], pnl: float) -> dict:
        now = int(time.time() * 1000)
        return {
            "id": f"shadow-T-{now}", "base": "T", "status": "closed",
            "entry_spread_pct": entry, "trade_usd": 1000.0,
            "opened_at": now,
            "marks": [{"ts": now + i, "long_price": 1.0,
                       "short_price": 1.0 + s / 100.0} for i, s in enumerate(marks)],
            "close_info": {"net_pnl_usd": pnl, "exit_reason": "convergence",
                           "paper": True},
        }

    rows = [
        # entry spread 0.5 → spread dropped to 0.2 (MFE 30 bps), rose to 0.8 (MAE 30 bps)
        _pos(0.5, 0.45, [0.5, 0.2, 0.8, 0.3], +2.6),
        _pos(0.5, 0.40, [0.5, 0.3, 0.9, 0.4], +2.1),
        _pos(0.5, 0.10, [0.5, 1.2, 1.4, 1.0], -0.9),
    ]
    rep = build_report(rows)
    assert rep["closed"] == 3 and rep["win_rate"] == pytest.approx(2 / 3, abs=1e-3)
    assert rep["net_pnl_usd"] == pytest.approx(3.8)
    assert rep["median_mfe_bps"] == pytest.approx(30.0, abs=10)
    assert rep["max_mae_bps"] == pytest.approx(90.0, abs=10)
    assert rep["exit_reasons"] == {"convergence": 3}


# ── walk-forward harness ───────────────────────────────────────────────────


def test_walk_forward_guard_and_split() -> None:
    import backtest.walk_forward as wf

    # too few snapshots → refuse (§15.1: weeks, not hours)
    with pytest.raises(SystemExit):
        wf.walk_forward([{"ts": i} for i in range(10)],
                        grid_min_spread=[0.05], grid_exit_edge=[0.01],
                        grid_max_hold=[24])
    # time-ordered 60/20/20 split
    rows = [{"ts": i, "x": i} for i in range(100)]
    tr = wf._slice_by_time(rows, 0.0, 0.6)
    va = wf._slice_by_time(rows, 0.6, 0.8)
    oos = wf._slice_by_time(rows, 0.8, 1.0)
    assert [len(tr), len(va), len(oos)] == [60, 20, 20]
    assert tr[0]["x"] == 0 and oos[-1]["x"] == 99
