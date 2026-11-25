#!/usr/bin/env python3
"""Hermetic tests for spread_watcher.watch_once and main (no network).

Covers the daemon behavior end to end with FakeVenues, a tmp ledger and
scripted executors:
  - demo positions skip venue leg checks and evaluate ledger-based exits
  - real positions run leg-health checks: single-leg emergency close,
    both-legs mark-closed, failed query → unknown → never wrongful-close
  - exit conditions: pre-settlement close, convergence (incl. net-loss
    annotation), stop-loss, max-hold, qty-skew rebalance (auto/alert),
    hold event
  - watch-loop actions: close / close-failed notification / rebalance under
    the per-symbol execution lock (incl. LockBusy abort)
  - main(): demo startup, kill-switch visibility, cycle error handling,
    real-mode startup safety pass, loop exit paths
"""

from __future__ import annotations

import json
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import execution.pure_futures_executor as pfe  # noqa: E402
import execution.spread_watcher as sw  # noqa: E402
import venues as venues_pkg  # noqa: E402
from core.strategy_lock import LockBusy  # noqa: E402


class FakeVenue:
    """Scriptable venue exposing only the position-verification surface."""

    def __init__(self, venue_id: str, *, positions: list[dict] | None = None,
                 positions_error: bool = False):
        self.venue_id = venue_id
        self.positions_error = positions_error
        self._positions = list(positions or [])

    def fetch_futures_positions(self, quote: str = "USDT"):
        if self.positions_error:
            raise RuntimeError("positions api down")
        return list(self._positions)


class _FakeWsBooks:
    """Records ws lifecycle calls without touching any stream."""

    def __init__(self):
        self.started: list = []
        self.stopped = False

    def ensure_started_for_cfg(self, cfg, positions_path=None):
        self.started.append(positions_path)

    def stop_all(self):
        self.stopped = True


def _pos(mode: str = "demo", **overrides) -> dict:
    """Open spread-convergence position, long@aster / short@bybit."""
    pos = {
        "id": "sc-WLD-test-1",
        "status": "open",
        "strategy": "spread_convergence",
        "mode": mode,
        "dry_run": mode == "demo",
        "base": "WLD",
        "direction": "forward",
        "quote": "USDT",
        "long_venue": "aster",
        "short_venue": "bybit",
        "qty": 10.0,
        "long_qty": 10.0,
        "short_qty": 10.0,
        "long_price": 100.0,
        "short_price": 100.5,
        "trade_usd": 1000.0,
        "entry_spread_pct": 0.5,
        "opened_at": int(time.time() * 1000),
    }
    pos.update(overrides)
    return pos


def _write_ledger(path: Path, positions: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(positions), encoding="utf-8")
    return path


def _sc_cfg(**overrides) -> dict:
    sc = {
        "venues": ["aster", "bybit"],
        "exitThresholdPct": 0.2,
        "stopLossWidenPct": 0.0,
        "maxHoldMinutes": 0,
        "rebalanceSkewPct": 0.0,
        "watcherCheckLegs": True,
        "pollIntervalSec": 10,
    }
    sc.update(overrides)
    return {"spreadConvergence": sc}


def _res(ok: bool = True, state: str = "filled"):
    return SimpleNamespace(ok=ok, state=state, logs=[],
                           to_dict=lambda: {"ok": ok, "state": state})


class Harness:
    """Scripted fakes for one watch_once/main test run."""

    def __init__(self, monkeypatch, tmp_path):
        self.venues = {
            "aster": FakeVenue("aster"),
            "bybit": FakeVenue("bybit"),
        }
        self.notified: list[tuple] = []
        self.calls = {"close_pair": [], "close_leg": [], "rebalance": [],
                      "locks": []}
        self.ledger = tmp_path / "positions.json"

        monkeypatch.setattr(sw, "WATCHER_LOG", tmp_path / "watcher.jsonl")
        monkeypatch.setattr(
            venues_pkg, "get_venue",
            lambda cfg: self.venues[cfg["venue"]["type"]],
        )
        monkeypatch.setattr(
            sw, "send_notification",
            lambda title, body, cfg=None: self.notified.append((title, body)),
        )
        monkeypatch.setattr(
            sw, "close_pure_futures_leg",
            lambda pos_id, leg, **kw: (
                self.calls["close_leg"].append((pos_id, leg, kw)) or _res()
            ),
        )
        monkeypatch.setattr(
            sw, "close_spread_pair",
            lambda pos_id, **kw: (
                self.calls["close_pair"].append((pos_id, kw)) or _res()
            ),
        )
        monkeypatch.setattr(
            sw, "rebalance_pure_futures_pair",
            lambda pos_id, **kw: (
                self.calls["rebalance"].append((pos_id, kw)) or _res()
            ),
        )
        monkeypatch.setattr(sw, "exit_decision",
                            lambda *a, **kw: {"ok": False, "reason": "no book"})

    def set_positions(self, *rows: dict) -> Path:
        return _write_ledger(self.ledger, list(rows))

    def snap(self, long_rows: list[dict], short_rows: list[dict]) -> None:
        self.venues["aster"]._positions = list(long_rows)
        self.venues["bybit"]._positions = list(short_rows)

    def lock_recorder(self, monkeypatch):
        @contextmanager
        def fake_lock(key, *, mode="real", **kw):
            self.calls["locks"].append((key, mode))
            yield 0

        monkeypatch.setattr(sw, "execution_lock", fake_lock)

    def lock_busy(self, monkeypatch):
        @contextmanager
        def busy_lock(key, *, mode="real", **kw):
            raise LockBusy(f"execution lock busy: {key}")
            yield 0  # pragma: no cover

        monkeypatch.setattr(sw, "execution_lock", busy_lock)

    def log_events(self) -> list[dict]:
        if not sw.WATCHER_LOG.exists():
            return []
        return [json.loads(line)
                for line in sw.WATCHER_LOG.read_text().splitlines()]


# ── watch_once: ledger / demo handling ────────────────────────────────────────


def test_watch_once_no_positions_returns_empty(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path)
    h.set_positions()
    assert sw.watch_once(_sc_cfg(), positions_path=h.ledger) == []


def test_watch_once_ignores_other_strategy_rows(monkeypatch, tmp_path):
    """Rows of another strategy in the shared ledger are not watched."""
    h = Harness(monkeypatch, tmp_path)
    other = _pos()
    other["id"] = "pf-OTHER-1"
    other["strategy"] = "pure_futures"
    h.set_positions(other)
    assert sw.watch_once(_sc_cfg(), positions_path=h.ledger) == []


def test_watch_once_demo_close_on_convergence(monkeypatch, tmp_path):
    """Demo position: no leg checks, direct close via exit signal."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos())
    monkeypatch.setattr(
        sw, "exit_decision",
        lambda *a, **kw: {"ok": True, "close": True, "capture_pct": 0.45,
                          "exit_spread_pct": 0.1,
                          "reason": "exit_spread 0.1000% <= threshold 0.2000%"},
    )
    actions = sw.watch_once(_sc_cfg(), positions_path=h.ledger)
    assert [a["action"] for a in actions] == ["close"]
    pid, kw = h.calls["close_pair"][0]
    assert pid == "sc-WLD-test-1"
    assert kw["dry_run"] is True  # demo position → simulated close
    assert kw["exit_reason"] == "convergence"
    assert h.calls["close_leg"] == []
    events = h.log_events()
    assert events[0]["event"] == "close"


def test_watch_once_net_loss_close_notifies(monkeypatch, tmp_path):
    """Convergence close with capture below round-trip fees → explicit alert."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos(signal={"roundtrip_fee_pct": 0.5}))
    monkeypatch.setattr(
        sw, "exit_decision",
        lambda *a, **kw: {"ok": True, "close": True, "capture_pct": 0.1,
                          "exit_spread_pct": 0.1, "reason": "converged"},
    )
    actions = sw.watch_once(_sc_cfg(), positions_path=h.ledger)
    assert actions[0]["action"] == "close"
    assert "[NET LOSS" in actions[0]["reason"]
    assert h.notified and h.notified[0][0] == "SPREAD PAIR CLOSED AT NET LOSS"


def test_watch_once_close_failure_notifies(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos())
    monkeypatch.setattr(
        sw, "exit_decision",
        lambda *a, **kw: {"ok": True, "close": True, "capture_pct": 0.4,
                          "reason": "converged"},
    )

    def failing_close(pos_id, **kw):
        h.calls["close_pair"].append((pos_id, kw))
        return _res(ok=False, state="aborted")

    monkeypatch.setattr(sw, "close_spread_pair", failing_close)
    sw.watch_once(_sc_cfg(), positions_path=h.ledger)
    assert h.notified and h.notified[0][0] == "SPREAD PAIR CLOSE FAILED"


def test_watch_once_hold_event_logged(monkeypatch, tmp_path):
    """Legs healthy, no exit condition → hold event with the exit spread."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos(mode="real"))
    h.snap([{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}],
           [{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}])
    monkeypatch.setattr(
        sw, "exit_decision",
        lambda *a, **kw: {"ok": True, "close": False, "exit_spread_pct": 0.45,
                          "reason": "exit_spread 0.4500% > threshold 0.2000%"},
    )
    actions = sw.watch_once(_sc_cfg(), positions_path=h.ledger, verbose=True)
    assert actions == []
    assert h.calls["close_pair"] == []
    ev = h.log_events()[0]
    assert ev["event"] == "hold" and ev["exit_spread_pct"] == 0.45


# ── watch_once: leg health on real positions ──────────────────────────────────


def test_watch_once_leg_gone_closes_surviving_leg(monkeypatch, tmp_path):
    """Long leg liquidated → close the surviving short leg, notify."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos(mode="real"))
    h.snap([], [{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}])
    actions = sw.watch_once(_sc_cfg(), positions_path=h.ledger)
    assert [a["action"] for a in actions] == ["close_leg_short"]
    pid, leg, kw = h.calls["close_leg"][0]
    assert (pid, leg) == ("sc-WLD-test-1", "short")
    assert kw["close_reason"] == "other_leg_disappeared"
    assert h.notified and h.notified[0][0] == "SPREAD PAIR SINGLE LEG GONE"
    assert h.calls["close_pair"] == []  # never both legs on a single-leg incident
    assert h.log_events()[0]["event"] == "single_leg_close"


def test_watch_once_both_legs_gone_marks_ledger_closed(monkeypatch, tmp_path):
    """Both legs vanished → nothing to close, ledger row is freed."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos(mode="real"))
    h.snap([], [])
    actions = sw.watch_once(_sc_cfg(), positions_path=h.ledger)
    assert actions == [{"position_id": "sc-WLD-test-1", "action": "mark_closed",
                        "result": None}]
    assert h.calls["close_leg"] == [] and h.calls["close_pair"] == []
    row = json.loads(h.ledger.read_text())[0]
    assert row["status"] == "closed"
    assert row["close_info"]["exit_reason"] == "both_legs_disappeared"
    assert h.log_events()[0]["event"] == "both_legs_gone"


def test_watch_once_failed_query_is_unknown_never_closes(monkeypatch, tmp_path):
    """API query failure must not be mistaken for a missing leg."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos(mode="real"))
    h.venues["aster"].positions_error = True
    h.snap([], [{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}])
    monkeypatch.setattr(
        sw, "exit_decision",
        lambda *a, **kw: {"ok": True, "close": False, "exit_spread_pct": 0.45,
                          "reason": "not converged"},
    )
    actions = sw.watch_once(_sc_cfg(), positions_path=h.ledger)
    assert actions == []  # no emergency close, just evaluation
    assert h.calls["close_leg"] == [] and h.calls["close_pair"] == []


def test_watch_once_leg_checks_disabled_for_real(monkeypatch, tmp_path):
    """watcherCheckLegs=false → no venue snapshot fetch at all."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos(mode="real"))
    monkeypatch.setattr(
        sw, "exit_decision",
        lambda *a, **kw: {"ok": True, "close": False, "exit_spread_pct": 0.45,
                          "reason": "not converged"},
    )
    sw.watch_once(_sc_cfg(watcherCheckLegs=False), positions_path=h.ledger)
    assert h.calls["close_pair"] == [] and h.calls["close_leg"] == []


# ── watch_once: rebalance paths ───────────────────────────────────────────────


def test_watch_once_demo_rebalance_skips_lock(monkeypatch, tmp_path):
    """Demo rebalance sends no real orders → no per-symbol lock needed."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos(mode="demo", short_qty=9.0))
    actions = sw.watch_once(_sc_cfg(rebalanceSkewPct=1.0, autoRebalance=True),
                            positions_path=h.ledger)
    assert [a["action"] for a in actions] == ["rebalance"]
    pid, kw = h.calls["rebalance"][0]
    assert pid == "sc-WLD-test-1" and kw["positions_path"] == h.ledger
    assert h.calls["locks"] == []


def test_watch_once_real_rebalance_holds_symbol_lock(monkeypatch, tmp_path):
    """Real rebalance serializes per symbol under the execution lock."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos(mode="real", short_qty=9.0))
    h.snap([{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}],
           [{"symbol": "WLDUSDT", "side": "short", "qty": 9.0}])
    h.lock_recorder(monkeypatch)
    actions = sw.watch_once(_sc_cfg(rebalanceSkewPct=1.0, autoRebalance=True),
                            positions_path=h.ledger)
    assert [a["action"] for a in actions] == ["rebalance"]
    assert h.calls["locks"] == [("WLD", "real")]
    assert h.calls["rebalance"][0][0] == "sc-WLD-test-1"
    assert h.log_events()[0]["event"] == "rebalance"


def test_watch_once_lock_busy_aborts_rebalance(monkeypatch, tmp_path):
    """Runner holding the symbol lock → rebalance aborted for this cycle."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos(mode="real", short_qty=9.0))
    h.snap([{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}],
           [{"symbol": "WLDUSDT", "side": "short", "qty": 9.0}])
    h.lock_busy(monkeypatch)
    actions = sw.watch_once(_sc_cfg(rebalanceSkewPct=1.0, autoRebalance=True),
                            positions_path=h.ledger, verbose=True)
    assert actions == []
    assert h.calls["rebalance"] == []
    ev = h.log_events()[0]
    assert ev["event"] == "rebalance" and "lock busy" in ev["error"]


def test_watch_once_skew_alert_when_auto_rebalance_off(monkeypatch, tmp_path):
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos(mode="real", short_qty=9.0))
    h.snap([{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}],
           [{"symbol": "WLDUSDT", "side": "short", "qty": 9.0}])
    actions = sw.watch_once(_sc_cfg(rebalanceSkewPct=1.0, autoRebalance=False),
                            positions_path=h.ledger)
    assert actions == []
    assert h.notified and h.notified[0][0] == "SPREAD PAIR QTY SKEW"
    assert h.log_events()[0]["event"] == "skew_alert"


# ── watch_once: pre-settlement close ──────────────────────────────────────────


def test_watch_once_pre_settlement_close(monkeypatch, tmp_path):
    """Settlement inside the guard window → close before funding is charged."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos())
    monkeypatch.setattr(
        sw, "next_settlement_ts",
        lambda venue, base, quote: int(time.time() * 1000) + 30_000,
    )
    actions = sw.watch_once(_sc_cfg(preSettlementCloseMin=5.0,
                                    preSettlementVenue="bybit"),
                            positions_path=h.ledger)
    assert [a["action"] for a in actions] == ["close"]
    assert "pre_funding_close" in actions[0]["reason"]
    assert h.calls["close_pair"][0][1]["exit_reason"] == "pre_funding_close"


def test_watch_once_pre_settlement_outside_window_holds(monkeypatch, tmp_path):
    """Next settlement far away → no pre-settlement action."""
    h = Harness(monkeypatch, tmp_path)
    h.set_positions(_pos())
    monkeypatch.setattr(
        sw, "next_settlement_ts",
        lambda venue, base, quote: int(time.time() * 1000) + 6 * 3600_000,
    )
    monkeypatch.setattr(
        sw, "exit_decision",
        lambda *a, **kw: {"ok": True, "close": False, "exit_spread_pct": 0.45,
                          "reason": "not converged"},
    )
    actions = sw.watch_once(_sc_cfg(preSettlementCloseMin=5.0,
                                    preSettlementVenue="bybit"),
                            positions_path=h.ledger)
    assert actions == []


# ── evaluate_position: unit-level branches ────────────────────────────────────


def test_evaluate_pre_settlement_needs_venue_and_window(monkeypatch):
    """No configured venue/window, or unknown settlement → never pre-closes."""
    monkeypatch.setattr(sw, "next_settlement_ts",
                        lambda venue, base, quote: None)
    pos = _pos()
    ev = sw.evaluate_position(pos, _sc_cfg(preSettlementCloseMin=5.0,
                                           preSettlementVenue="bybit")["spreadConvergence"],
                              "USDT")
    assert ev["action"] == "none"
    # no venue configured → settlement lookup never consulted
    ev2 = sw.evaluate_position(pos, _sc_cfg()["spreadConvergence"], "USDT")
    assert ev2["action"] == "none"


def test_evaluate_stop_loss_widened_spread(monkeypatch):
    monkeypatch.setattr(
        sw, "exit_decision",
        lambda *a, **kw: {"ok": True, "close": False, "exit_spread_pct": 1.4,
                          "reason": "widened"},
    )
    ev = sw.evaluate_position(_pos(entry_spread_pct=0.5),
                              _sc_cfg(stopLossWidenPct=0.8)["spreadConvergence"],
                              "USDT")
    assert ev["action"] == "close" and "stop_loss" in ev["reason"]


def test_evaluate_stop_loss_needs_fresh_signal():
    """Book unavailable (ok=False) → stop-loss comparison skipped, not closed."""
    ev = sw.evaluate_position(_pos(entry_spread_pct=0.5),
                              _sc_cfg(stopLossWidenPct=0.8)["spreadConvergence"],
                              "USDT")
    assert ev["action"] == "none"


def test_evaluate_max_hold_forces_close():
    pos = _pos(opened_at=int((time.time() - 2 * 3600) * 1000))
    ev = sw.evaluate_position(pos, _sc_cfg(maxHoldMinutes=60.0)["spreadConvergence"],
                              "USDT")
    assert ev["action"] == "close" and "max_hold" in ev["reason"]


def test_evaluate_max_hold_ignores_missing_open_time():
    pos = _pos(opened_at=0)
    ev = sw.evaluate_position(pos, _sc_cfg(maxHoldMinutes=60.0)["spreadConvergence"],
                              "USDT")
    assert ev["action"] == "none"


def test_evaluate_qty_skew_alert_and_rebalance(monkeypatch):
    monkeypatch.setattr(sw, "exit_decision",
                        lambda *a, **kw: {"ok": False, "reason": "no book"})
    sc = _sc_cfg(rebalanceSkewPct=1.0)["spreadConvergence"]
    ev_alert = sw.evaluate_position(_pos(short_qty=9.0), sc, "USDT")
    assert ev_alert["action"] == "alert"
    assert "qty skew" in ev_alert["reason"] and "autoRebalance=false" in ev_alert["reason"]
    sc_auto = _sc_cfg(rebalanceSkewPct=1.0, autoRebalance=True)["spreadConvergence"]
    ev_rb = sw.evaluate_position(_pos(short_qty=9.0), sc_auto, "USDT")
    assert ev_rb["action"] == "rebalance"


def test_check_legs_both_missing():
    pos = _pos()
    snap = {"aster": [], "bybit": []}
    state, detail = sw.check_legs(pos, "USDT", snap)
    assert state == "both_missing" and "both legs gone" in detail
    # symbol normalization: SWAP/perp and alternate quote suffixes still match
    snap2 = {"aster": [{"symbol": "WLD-USDT-SWAP", "side": "long", "qty": 10.0}],
             "bybit": [{"symbol": "WLD.PERP", "side": "short", "qty": 10.0}]}
    state2, _ = sw.check_legs(pos, "USDT", snap2)
    assert state2 == "ok"
    # prefix collision must not be mistaken for the leg
    snap3 = {"aster": [{"symbol": "WLDXUSDT", "side": "long", "qty": 10.0}],
             "bybit": [{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}]}
    state3, _ = sw.check_legs(pos, "USDT", snap3)
    assert state3 == "leg_missing_long"


# ── main(): startup, kill switch, loop exits, real-mode safety pass ───────────


def _main_argv(cfg_file: Path, *extra: str) -> None:
    sys.argv = ["spread_watcher.py", "--config", str(cfg_file), *extra]


def _write_cfg(tmp_path: Path, cfg: dict) -> Path:
    p = tmp_path / "config.spread.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _patch_main_defaults(monkeypatch, h):
    monkeypatch.setattr(sw, "ensure_env", lambda *a, **kw: None)
    monkeypatch.setattr(sw, "ws_books", _FakeWsBooks())


def test_main_once_demo_startup(monkeypatch, tmp_path, capsys):
    cfg_file = _write_cfg(tmp_path, _sc_cfg())
    h = Harness(monkeypatch, tmp_path)
    _patch_main_defaults(monkeypatch, h)
    monkeypatch.setattr(sw, "watch_once",
                        lambda cfg, **kw: [{"position_id": "p1", "action": "hold"}])
    _main_argv(cfg_file, "--once", "--verbose")
    sw.main()
    out = capsys.readouterr().out
    assert "spread watcher started: mode=DEMO" in out
    assert "exitThreshold=0.2%" in out and "preSettlement=0min@off" in out
    ws = sw.ws_books
    assert ws.started and ws.stopped  # stream lifecycle ran for the cycle


def test_main_kill_switch_active_is_visible(monkeypatch, tmp_path, capsys):
    """Halt does not stop the watcher: exits stay allowed under halt."""
    cfg_file = _write_cfg(tmp_path, _sc_cfg())
    h = Harness(monkeypatch, tmp_path)
    _patch_main_defaults(monkeypatch, h)
    monkeypatch.setattr(sw, "is_halted",
                        lambda: {"reason": "risk breaker tripped", "since": "2026-01-01"})
    monkeypatch.setattr(sw, "watch_once", lambda cfg, **kw: [])
    _main_argv(cfg_file, "--once")
    sw.main()
    err = capsys.readouterr().err
    assert "KILL SWITCH ACTIVE: risk breaker tripped" in err
    assert "exits still allowed" in err


def test_main_cycle_error_recorded_and_continues(monkeypatch, tmp_path, capsys):
    cfg_file = _write_cfg(tmp_path, _sc_cfg())
    h = Harness(monkeypatch, tmp_path)
    _patch_main_defaults(monkeypatch, h)
    monkeypatch.setattr(sw, "watch_once",
                        lambda cfg, **kw: (_ for _ in ()).throw(RuntimeError("ws down")))
    _main_argv(cfg_file, "--once")
    sw.main()  # error path must not raise out of main
    assert "watcher cycle error: ws down" in capsys.readouterr().err
    import core.risk_engine as re_

    assert re_.BREAKER_STATE_PATH.exists()  # note_api_error persisted


def test_main_keyboard_interrupt_stops_cleanly(monkeypatch, tmp_path, capsys):
    cfg_file = _write_cfg(tmp_path, _sc_cfg())
    h = Harness(monkeypatch, tmp_path)
    _patch_main_defaults(monkeypatch, h)
    monkeypatch.setattr(sw, "watch_once",
                        lambda cfg, **kw: (_ for _ in ()).throw(KeyboardInterrupt()))
    _main_argv(cfg_file)
    sw.main()
    assert "stopped by user" in capsys.readouterr().out
    assert sw.ws_books.stopped


def test_main_polling_loop_sleeps_between_cycles(monkeypatch, tmp_path, capsys):
    """Non---once mode polls: sleep(interval) between cycles, then Ctrl+C."""
    cfg_file = _write_cfg(tmp_path, _sc_cfg())
    h = Harness(monkeypatch, tmp_path)
    _patch_main_defaults(monkeypatch, h)
    state = {"n": 0}

    def cycle(cfg, **kw):
        state["n"] += 1
        if state["n"] == 2:
            raise KeyboardInterrupt
        return []

    monkeypatch.setattr(sw, "watch_once", cycle)
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s))
    _main_argv(cfg_file, "--interval", "5")
    sw.main()
    assert slept == [5.0]
    assert state["n"] == 2


def test_main_real_mode_startup_safety_pass(monkeypatch, tmp_path, capsys):
    """Real mode resolves intents + reconciles ledger vs venues at startup."""
    cfg_file = _write_cfg(tmp_path, _sc_cfg())
    h = Harness(monkeypatch, tmp_path)
    _patch_main_defaults(monkeypatch, h)
    monkeypatch.setenv("FARB_LIVE", "1")
    calls = {"recover": [], "reconcile": [], "orphans": []}
    monkeypatch.setattr(
        "execution.intent_journal.recover_pending_intents",
        lambda venue_map, **kw: calls["recover"].append((dict(venue_map), kw)),
    )
    monkeypatch.setattr(
        "execution.reconcile.reconcile_real_positions",
        lambda cfg, path, **kw: calls["reconcile"].append(path),
    )
    monkeypatch.setattr(
        "execution.reconcile.detect_orphans",
        lambda cfg, path, **kw: calls["orphans"].append(path),
    )
    monkeypatch.setattr(sw, "watch_once", lambda cfg, **kw: [])
    _main_argv(cfg_file, "--once")
    sw.main()
    out = capsys.readouterr().out
    assert "mode=REAL" in out
    assert calls["recover"] and calls["recover"][0][1]["mode"] == "real"
    assert calls["reconcile"] == calls["orphans"]
    assert "startup safety pass error" not in out


def test_main_real_mode_safety_pass_failure_is_swallowed(monkeypatch, tmp_path, capsys):
    """A startup reconciliation failure must not crash the daemon."""
    cfg_file = _write_cfg(tmp_path, _sc_cfg())
    h = Harness(monkeypatch, tmp_path)
    _patch_main_defaults(monkeypatch, h)
    monkeypatch.setenv("FARB_LIVE", "1")
    monkeypatch.setattr(
        "execution.intent_journal.recover_pending_intents",
        lambda venue_map, **kw: (_ for _ in ()).throw(RuntimeError("journal corrupt")),
    )
    monkeypatch.setattr(sw, "watch_once", lambda cfg, **kw: [])
    _main_argv(cfg_file, "--once")
    sw.main()
    assert "startup safety pass error: journal corrupt" in capsys.readouterr().err


def test_main_real_mode_venue_bootstrap_failure_is_tolerated(monkeypatch, tmp_path, capsys):
    """get_venue failing for a configured venue still completes the safety pass."""
    cfg_file = _write_cfg(tmp_path, _sc_cfg())
    h = Harness(monkeypatch, tmp_path)
    _patch_main_defaults(monkeypatch, h)
    monkeypatch.setenv("FARB_LIVE", "1")

    def broken_get_venue(cfg):
        raise RuntimeError("adapter import failed")

    recovered: list = []
    monkeypatch.setattr(venues_pkg, "get_venue", broken_get_venue)
    monkeypatch.setattr(
        "execution.intent_journal.recover_pending_intents",
        lambda venue_map, **kw: recovered.append(dict(venue_map)),
    )
    monkeypatch.setattr(
        "execution.reconcile.reconcile_real_positions", lambda cfg, path, **kw: None
    )
    monkeypatch.setattr(
        "execution.reconcile.detect_orphans", lambda cfg, path, **kw: None
    )
    monkeypatch.setattr(sw, "watch_once", lambda cfg, **kw: [])
    _main_argv(cfg_file, "--once")
    sw.main()
    assert recovered and recovered[0] == {}  # venue_map stayed empty, no crash
