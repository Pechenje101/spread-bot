#!/usr/bin/env python3
"""Phase D tests — risk engine (report v3 §8), kill switch (§13.3) and the
runner gate wiring. All state lives in tmp paths (no real ledger touched)."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import core.kill_switch as ks  # noqa: E402
import core.risk_engine as re_  # noqa: E402
from core.risk_engine import (  # noqa: E402
    RiskCheckResult,
    daily_realized_pnl,
    exposure_snapshot,
    limits_from_cfg,
    note_api_error,
    pre_trade_check,
)


@pytest.fixture(autouse=True)
def _tmp_risk_state(tmp_path, monkeypatch):
    """Isolate the kill-switch and breaker state files per test."""
    monkeypatch.setattr(ks, "KILL_SWITCH_PATH", tmp_path / "killswitch.json")
    monkeypatch.setattr(ks, "HISTORY_PATH", tmp_path / "killswitch.history.jsonl")
    monkeypatch.setattr(re_, "BREAKER_STATE_PATH", tmp_path / "risk_state.json")
    yield


BASE_CFG = {
    "riskManagement": {
        "maxOpenPairs": 2,
        "maxTotalNotionalUsd": 3000,
        "maxVenueNotionalUsd": 2000,
        "maxSymbolNotionalUsd": 1500,
        "maxSingleLegNotionalUsd": 1000,
        "maxLossPerDayUsd": 50,
        "maxLossPerSymbolDayUsd": 25,
        "maxUnknownOrders": 2,
        "maxApiErrors": 5,
        "maxSlippageBps": 100,
    }
}


def _pos(**kw):
    p = {"status": "open", "strategy": "spread_convergence", "base": "DOOD",
         "trade_usd": 1000.0, "long_venue": "aster", "short_venue": "bybit",
         "state": "hedged"}
    p.update(kw)
    return p


# ── Limits parsing ─────────────────────────────────────────────────────────


def test_limits_defaults_and_overrides() -> None:
    d = limits_from_cfg({})
    assert d.max_open_pairs == 8 and d.max_total_notional_usd == 8000.0
    c = limits_from_cfg(BASE_CFG)
    assert c.max_open_pairs == 2 and c.max_api_errors == 5
    # zero/negative → fall back to the documented default (never disables)
    broken = limits_from_cfg({"riskManagement": {"maxOpenPairs": 0,
                                                 "maxLossPerDayUsd": -5}})
    assert broken.max_open_pairs == 8 and broken.max_loss_per_day_usd == 50.0


# ── Exposure snapshot ──────────────────────────────────────────────────────


def test_exposure_snapshot_counts_both_legs() -> None:
    exp = exposure_snapshot([
        _pos(), _pos(base="ERA", long_venue="bitget"),
        _pos(status="closed"),  # ignored
    ])
    assert exp.open_pairs == 2
    assert exp.total_notional == 2000.0
    assert exp.venue_notional == {"aster": 1000.0, "bybit": 2000.0,
                                  "bitget": 1000.0}
    assert exp.symbol_notional == {"DOOD": 1000.0, "ERA": 1000.0}
    assert exp.states == {"hedged": 2}


# ── Daily realized PnL ─────────────────────────────────────────────────────


def test_daily_pnl_prefers_demo_net_and_filters_day() -> None:
    now_ms = int(time.time() * 1000)
    yesterday_ms = now_ms - 100_000_000  # > a day back (clock-safe margin)
    positions = [
        _pos(status="closed", closed_at=now_ms,
             close_info={"net_pnl_usd": -10.0}),
        _pos(status="closed", closed_at=now_ms,
             close_info={"net_pnl_usd": 4.0}),
        _pos(status="closed", closed_at=yesterday_ms,
             close_info={"net_pnl_usd": -999.0}),  # another day — ignored
        _pos(),  # open — ignored
    ]
    assert daily_realized_pnl(positions) == pytest.approx(-6.0)
    # real-mode estimate: (capture − roundtrip fees) / 100 × trade_usd
    real = _pos(status="closed", closed_at=now_ms, trade_usd=1000.0,
                signal={"roundtrip_fee_pct": 0.19},
                close_info={"capture_pct": 0.4})
    assert daily_realized_pnl([real]) == pytest.approx(2.1)


# ── pre_trade_check: the §8.1 gate ─────────────────────────────────────────


def test_check_approved_on_clean_state() -> None:
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[])
    assert r.approved is True and r.reasons == []


def test_check_kill_switch_blocks() -> None:
    ks.halt("maintenance")
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[])
    assert not r.approved
    assert any("kill switch" in x for x in r.reasons)


def test_check_max_open_pairs() -> None:
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[_pos(), _pos(base="ERA")])
    assert not r.approved and any("max_open_pairs" in x for x in r.reasons)


def test_check_total_and_venue_notional() -> None:
    # 1100 open + 1000 new = 2100 > 3000? no — but venue aster:
    # 1100 + 1000 = 2100 > 2000 cap, and total 2100 > ... total cap is 3000 →
    # only the venue limit trips here. Use a bigger new size to trip both:
    r = pre_trade_check(BASE_CFG, base="ERA", trade_usd=2000.0, mode="demo",
                        positions=[_pos(trade_usd=1100.0)],
                        venues=("aster", "bybit"))
    assert not r.approved
    assert any("max_total_notional" in x for x in r.reasons)
    assert any("max_venue_notional" in x for x in r.reasons)


def test_check_symbol_notional() -> None:
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[_pos(status="closed")])  # closed doesn't count
    assert r.approved
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=600.0, mode="demo",
                        positions=[_pos(trade_usd=1000.0)])
    assert not r.approved and any("max_symbol_notional" in x for x in r.reasons)


def test_check_single_leg_notional() -> None:
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1500.0, mode="demo",
                        positions=[])
    assert not r.approved and any("max_single_leg_notional" in x for x in r.reasons)


def test_check_daily_loss_breaker() -> None:
    now_ms = int(time.time() * 1000)
    positions = [
        _pos(status="closed", closed_at=now_ms, close_info={"net_pnl_usd": -40.0}),
        _pos(status="closed", closed_at=now_ms, base="ERA",
             close_info={"net_pnl_usd": -30.0}),
    ]
    # total -70 <= -50 → blocked
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=positions)
    assert not r.approved and any("daily loss breaker" in x for x in r.reasons)
    # per-symbol breaker alone: ERA -30 <= -25 → blocked
    r2 = pre_trade_check(BASE_CFG, base="ERA", trade_usd=1000.0, mode="demo",
                         positions=[positions[1]])
    assert not r2.approved and any("daily ERA loss breaker" in x for x in r2.reasons)


def test_check_unknown_orders_breaker(monkeypatch) -> None:
    monkeypatch.setattr(
        "execution.intent_journal.pending_intents",
        lambda mode=None, path=None: [{"intent_id": f"i{i}"} for i in range(2)],
    )
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[])
    assert not r.approved and any("unknown-order breaker" in x for x in r.reasons)


def test_check_api_error_breaker() -> None:
    for i in range(5):
        note_api_error(source="test", detail=f"e{i}")
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[])
    assert not r.approved and any("API error breaker" in x for x in r.reasons)


# ── Breaker state: concurrent writers, failing writes, unreadable state ────


def _write_errors(count: int, barrier=None) -> None:
    """Record `count` API errors; `barrier` (if given) lines writers up per iteration."""
    for i in range(count):
        if barrier is not None:
            barrier.wait(timeout=10)
        note_api_error(source="writer", detail=f"e{i}")


def _recorded_errors() -> list[dict]:
    state = json.loads(re_.BREAKER_STATE_PATH.read_text(encoding="utf-8"))
    return state.get("api_errors", [])


def test_note_api_error_two_threads_lose_no_updates() -> None:
    """Two writers × 50 errors leave exactly 100 entries in the shared state."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    barrier = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writers = [pool.submit(_write_errors, 50, barrier) for _ in range(2)]
        for w in writers:
            w.result(timeout=60)
    errors = _recorded_errors()
    assert len(errors) == 100
    assert {e["detail"] for e in errors} == {f"e{i}" for i in range(50)}


#: body of an independent writer process: waits for a common start time, then
#: records 50 API errors into the state file given on the command line
_CHILD_WRITER = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import core.risk_engine as re_
re_.BREAKER_STATE_PATH = Path(sys.argv[2])
start_at = float(sys.argv[3])
while time.time() < start_at:
    time.sleep(0.001)
for i in range(50):
    re_.note_api_error(source="process", detail=f"e{i}")
"""


def test_note_api_error_two_processes_lose_no_updates() -> None:
    """The lock is cross-process: two independent writer processes, started at
    the same moment, record 50 errors each and leave exactly 100 entries."""
    import subprocess

    scripts_dir = Path(__file__).resolve().parent.parent
    start_at = time.time() + 1.5
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _CHILD_WRITER, str(scripts_dir),
             str(re_.BREAKER_STATE_PATH), str(start_at)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        for _ in range(2)
    ]
    for p in procs:
        _, err = p.communicate(timeout=60)
        assert p.returncode == 0, err.decode()
    errors = _recorded_errors()
    assert len(errors) == 100
    assert {e["source"] for e in errors} == {"process"}


def test_readers_never_see_a_partial_state_file() -> None:
    """The state is replaced atomically: a concurrent reader sees the old or the
    new file, never a torn one (a torn read would surface as a parse failure)."""
    import threading

    failures: list[str] = []
    stop = threading.Event()

    def reader() -> None:
        while not stop.is_set():
            try:
                re_.api_errors_in_window()
            except Exception as e:  # the defect under test, whatever its type
                failures.append(f"{type(e).__name__}: {e}")
                return

    t = threading.Thread(target=reader)
    t.start()
    try:
        _write_errors(200)
    finally:
        stop.set()
        t.join(timeout=10)
    assert not t.is_alive()
    assert failures == []


def test_note_api_error_write_failure_is_counted_in_memory(monkeypatch) -> None:
    """A failing write must not raise (note_api_error runs inside exception
    handlers) and must not be lost: the error is flagged and counted by the
    risk gate from the in-process fallback counter."""

    def _disk_full(state) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(re_, "_save_breaker_state", _disk_full)
    for i in range(5):  # == maxApiErrors in BASE_CFG
        note_api_error(source="net", detail=f"e{i}")
    assert re_.breaker_persist_error() is not None

    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[])
    assert not r.approved and any("API error breaker" in x for x in r.reasons)
    assert r.details["api_errors_in_window"] == 5
    assert r.details["api_errors_unpersisted"] == 5


def test_note_api_error_single_write_failure_does_not_arm_breaker(monkeypatch) -> None:
    """One unpersisted error is below the threshold: the gate approves and still
    reports it, so the count is visible before the breaker trips."""
    def _disk_full(state) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(re_, "_save_breaker_state", _disk_full)
    note_api_error(source="net", detail="e0")
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[])
    assert r.approved
    assert r.details["api_errors_in_window"] == 1
    assert r.details["api_errors_unpersisted"] == 1


@pytest.mark.parametrize("payload", [
    '{"api_errors": [ {"ts": 1',   # torn write
    "[]",                          # not an object
    '{"api_errors": 5}',           # wrong field type
    "null",
])
def test_unreadable_breaker_state_raises_instead_of_returning_zero(payload) -> None:
    """A state that exists but cannot be parsed is NOT "zero errors happened"."""
    re_.BREAKER_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    re_.BREAKER_STATE_PATH.write_text(payload, encoding="utf-8")
    with pytest.raises(re_.BreakerStateUnreadable):
        re_.api_errors_in_window()


def test_missing_breaker_state_is_a_fresh_state() -> None:
    """No file yet = nothing recorded; an empty file is tolerated the same way."""
    assert re_.api_errors_in_window() == []
    re_.BREAKER_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    re_.BREAKER_STATE_PATH.write_text("", encoding="utf-8")
    assert re_.api_errors_in_window() == []


def test_pre_trade_check_blocks_on_corrupt_breaker_state() -> None:
    re_.BREAKER_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    re_.BREAKER_STATE_PATH.write_text("{not json", encoding="utf-8")
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[])
    assert not r.approved
    assert any("breaker state unreadable" in x for x in r.reasons)


def test_note_api_error_keeps_corrupt_state_as_evidence() -> None:
    """A corrupt file is the operator's evidence: the writer neither overwrites
    it nor raises — the new error goes to the in-process fallback counter."""
    re_.BREAKER_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    re_.BREAKER_STATE_PATH.write_text("{not json", encoding="utf-8")
    note_api_error(source="net", detail="e0")
    assert re_.BREAKER_STATE_PATH.read_text(encoding="utf-8") == "{not json"
    assert re_.breaker_persist_error() is not None
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[])
    assert not r.approved
    assert any("breaker state unreadable" in x for x in r.reasons)
    assert r.details["api_errors_unpersisted"] == 1


def test_breaker_state_lock_failure_does_not_raise(monkeypatch) -> None:
    """If the lock itself cannot be taken the error is still counted in memory."""

    def _lock_busy(fd, **kw) -> bool:
        raise OSError("lock unavailable")

    monkeypatch.setattr(re_, "lock_exclusive", _lock_busy)
    note_api_error(source="net", detail="e0")
    assert not re_.BREAKER_STATE_PATH.exists()
    assert re_.breaker_persist_error() is not None
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[])
    assert r.details["api_errors_unpersisted"] == 1


def test_check_expected_slippage_gate() -> None:
    sig = {"long_entry_price": 1.0, "long_worst_price": 1.02,   # 200 bps
           "short_entry_price": 1.0, "short_worst_price": 1.001}
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[], signal=sig)
    assert not r.approved and any("expected slippage" in x for x in r.reasons)
    ok = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                         positions=[],
                         signal={"long_entry_price": 1.0,
                                 "long_worst_price": 1.005})  # 50 bps
    assert ok.approved


def test_check_fail_closed_on_unreadable_ledger(tmp_path) -> None:
    # missing file = fresh install = no positions → approved
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=None,
                        ledger_path=tmp_path / "sub" / "missing.json")
    assert r.approved


def test_check_fail_closed_on_corrupt_ledger(tmp_path) -> None:
    bad = tmp_path / "corrupt.json"
    bad.write_text("{not json", encoding="utf-8")
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=None, ledger_path=bad)
    assert not r.approved and any("fail-closed" in x for x in r.reasons)
    # a non-list payload is equally unreadable for risk purposes
    bad2 = tmp_path / "notalist.json"
    bad2.write_text("{\"x\": 1}", encoding="utf-8")
    r2 = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                         positions=None, ledger_path=bad2)
    assert not r2.approved


# ── §6.3 gates: unresolved states + adverse recovery outcomes ───────────────


def test_check_unresolved_ledger_state_blocks() -> None:
    # ANY naked/skewed/legs_unverified ledger position blocks NEW entries
    # everywhere (§6.3: entries blocked by ANY unresolved state).
    r = pre_trade_check(BASE_CFG, base="ERA", trade_usd=1000.0, mode="demo",
                        positions=[_pos(base="DOOD", state="naked")])
    assert not r.approved
    assert any("unresolved ledger states" in x for x in r.reasons)
    # hedged-only ledger stays clean
    ok = pre_trade_check(BASE_CFG, base="ERA", trade_usd=1000.0, mode="demo",
                         positions=[_pos()])
    assert ok.approved


def test_check_adverse_intent_blocks_symbol(monkeypatch) -> None:
    monkeypatch.setattr(
        "execution.intent_journal.adverse_intents",
        lambda mode=None, base=None, path=None: (
            [{"intent_id": "p:edgex:open_long:1", "outcome": "position_exists"}]
            if base == "DOOD" else []
        ),
    )
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="real",
                        positions=[])
    assert not r.approved and any("clear-intents" in x for x in r.reasons)
    # another symbol is NOT affected by DOOD's adverse fact
    ok = pre_trade_check(BASE_CFG, base="ERA", trade_usd=1000.0, mode="real",
                         positions=[])
    assert ok.approved


def test_adverse_intent_journal_roundtrip(tmp_path) -> None:
    from execution.intent_journal import (
        adverse_intents,
        clear_intent,
        record_intent,
        resolve_intent,
    )

    jp = tmp_path / "intents.jsonl"
    record_intent(position_id="p1", venue="bybit", base="ERA",
                  trade_type="open_long", qty=100.0, client_oid="sc01",
                  mode="real", path=jp)
    resolve_intent("p1:bybit:open_long:1", "position_exists",
                   detail="venue holds 100 ERA", path=jp)
    adv = adverse_intents(mode="real", base="ERA", path=jp)
    assert len(adv) == 1 and adv[0]["outcome"] == "position_exists"
    # a different symbol does not see it
    assert adverse_intents(mode="real", base="DOOD", path=jp) == []
    # operator clears → the fact stops blocking, journal stays append-only
    assert clear_intent("p1:bybit:open_long:1", by="alice", path=jp) is True
    assert adverse_intents(mode="real", base="ERA", path=jp) == []
    assert clear_intent("p1:bybit:open_long:1", path=jp) is False  # unknown id


# ── §8 latency + margin limits ─────────────────────────────────────────────


def test_check_signal_age_gate() -> None:
    fresh = {"long_entry_price": 1.0, "sig_ts": time.time()}
    r = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                        positions=[], signal=fresh)
    assert r.approved
    stale = {"long_entry_price": 1.0, "sig_ts": time.time() - 60}
    r2 = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                         positions=[], signal=stale)
    assert not r2.approved and any("signal too old" in x for x in r2.reasons)
    # no timestamp → nothing to check (signal-level freshness owns that case)
    assert pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                           positions=[], signal={"long_entry_price": 1.0}).approved


def test_check_margin_probe() -> None:
    cfg = json.loads(json.dumps(BASE_CFG))
    cfg["riskManagement"]["marginCheck"] = True
    cfg["riskManagement"]["marginReserveBufferPct"] = 50
    # 1000 trade + 50% reserve = 1500 required per venue
    ok = pre_trade_check(cfg, base="DOOD", trade_usd=1000.0, mode="demo",
                         positions=[], venues=("aster", "bybit"),
                         margin_probe=lambda v: 2000.0)
    assert ok.approved and ok.details["margin"]["required_per_venue"] == 1500.0
    low = pre_trade_check(cfg, base="DOOD", trade_usd=1000.0, mode="demo",
                          positions=[], venues=("aster", "bybit"),
                          margin_probe=lambda v: 1000.0)
    assert not low.approved
    assert any("insufficient free margin on aster" in x for x in low.reasons)
    # fail-closed: probe error / None / NaN
    for bad in (lambda v: None, lambda v: float("nan"),
                lambda v: (_ for _ in ()).throw(RuntimeError("api down"))):
        r = pre_trade_check(cfg, base="DOOD", trade_usd=1000.0, mode="demo",
                            positions=[], venues=("aster", "bybit"),
                            margin_probe=bad)
        assert not r.approved
    # disabled by default: no probe needed
    off = pre_trade_check(BASE_CFG, base="DOOD", trade_usd=1000.0, mode="demo",
                          positions=[], venues=("aster", "bybit"),
                          margin_probe=lambda v: 0.0)
    assert off.approved and "margin" not in off.details


def test_limits_new_fields() -> None:
    c = limits_from_cfg({"riskManagement": {
        "maxSignalAgeSec": 30, "marginCheck": True,
        "marginReserveBufferPct": 40, "apiErrorWindowSec": 300}})
    assert c.max_signal_age_sec == 30.0
    assert c.margin_check_enabled is True
    assert c.margin_reserve_buffer_pct == 40.0
    assert c.api_error_window_sec == 300.0
    d = limits_from_cfg({})
    assert d.max_signal_age_sec == 15.0 and d.margin_check_enabled is False
    assert d.api_error_window_sec == 600.0


# ── Kill switch (§13.3) ────────────────────────────────────────────────────


def test_kill_switch_halt_resume_cycle() -> None:
    assert ks.is_halted() is None
    info = ks.halt("risk off for the weekend", by="alice")
    assert info["halted"] is True and info["by"] == "alice"
    assert ks.is_halted()["reason"] == "risk off for the weekend"
    # idempotent: second halt keeps the EARLIEST one
    ks.halt("different reason", by="bob")
    assert ks.is_halted()["reason"] == "risk off for the weekend"
    assert ks.is_halted()["by"] == "alice"
    ks.resume(by="alice")
    assert ks.is_halted() is None
    # audit trail: the first halt + the resume (the idempotent second halt
    # keeps the original switch — no duplicate halt event)
    hist = ks.HISTORY_PATH.read_text(encoding="utf-8").strip().splitlines()
    events = [json.loads(x)["event"] for x in hist]
    assert events == ["halt", "resume"]


def test_kill_switch_file_is_atomic_and_tolerant() -> None:
    ks.halt("x")
    raw = json.loads(ks.KILL_SWITCH_PATH.read_text(encoding="utf-8"))
    assert raw["halted"] is True
    # Fail-closed on a corrupt file (audit fix): an unreadable switch means we
    # cannot KNOW whether we are halted, so entries stop. Exits never consult
    # the switch, so closing positions stays possible either way.
    ks.KILL_SWITCH_PATH.write_text("{broken", encoding="utf-8")
    halt = ks.is_halted()
    assert halt is not None and halt.get("halted") is True
    assert halt.get("synthetic") is True
    # a real halt overwrites the corrupt file (idempotency is by EXISTENCE)
    info = ks.halt("operator halt over corrupt file", by="alice")
    assert info.get("synthetic") is None and info["by"] == "alice"
    assert ks.is_halted()["reason"] == "operator halt over corrupt file"
    ks.resume(by="alice")
    assert ks.is_halted() is None
    # normal-not-halted case: missing file is NOT synthetic
    assert ks.is_halted() is None


# ── Runner wiring: entry pass honors the gate ──────────────────────────────


def test_runner_entry_skipped_under_kill_switch(monkeypatch, tmp_path) -> None:
    import execution.run_spread_convergence as R

    ks.halt("integration test")
    sig = {
        "base": "DOOD", "open": True, "depth_shortfall": False,
        "net_edge_pct": 1.2, "gross_entry_spread_pct": 1.39,
        "long_venue": "aster", "short_venue": "bybit",
        "qty_base_target": 1000.0, "long_entry_price": 0.001,
        "short_entry_price": 0.001,
    }
    monkeypatch.setattr(R, "entry_decision", lambda *a, **k: sig)
    monkeypatch.setattr(R, "send_notification", lambda *a, **k: None)
    monkeypatch.setattr(R, "watch_once", lambda *a, **k: [])
    monkeypatch.setattr(
        R, "open_spread_positions", lambda *a, **k: []
    )
    opened = []

    class _Res:
        ok = True
        state = "simulated"
        logs: list[str] = []

        def to_dict(self):
            return {}

    def _fake_open(*a, **k):
        opened.append(a)
        return _Res()

    monkeypatch.setattr(R, "open_spread_pair", _fake_open)

    cfg = json.loads(
        (SCRIPTS_DIR.parent / "templates" / "config.spread_convergence.json").read_text()
    )
    cfg["spreadConvergence"]["symbols"] = ["DOODUSDT"]
    cfg["spreadConvergence"]["maxConcurrentPairs"] = 1
    journal = R.run_once(cfg, verbose=False,
                         positions_path=tmp_path / "ledger.demo.json")
    skips = [e for e in journal["entries"] if "skipped" in e]
    assert skips and any("risk engine" in str(e.get("skipped"))
                         and "kill switch" in str(e.get("skipped")) for e in skips)
    assert not opened, "risk engine must run BEFORE open_spread_pair"


def test_runner_entry_open_passes_clean_gate(monkeypatch, tmp_path) -> None:
    import execution.run_spread_convergence as R

    sig = {
        "base": "DOOD", "open": True, "depth_shortfall": False,
        "net_edge_pct": 1.2, "gross_entry_spread_pct": 1.39,
        "long_venue": "aster", "short_venue": "bybit",
        "qty_base_target": 1000.0, "long_entry_price": 0.001,
        "short_entry_price": 0.001,
    }
    monkeypatch.setattr(R, "entry_decision", lambda *a, **k: sig)
    monkeypatch.setattr(R, "send_notification", lambda *a, **k: None)
    monkeypatch.setattr(R, "watch_once", lambda *a, **k: [])
    monkeypatch.setattr(R, "open_spread_positions", lambda *a, **k: [])
    opened = []

    class _Res:
        ok = True
        state = "simulated"
        logs: list[str] = []

        def to_dict(self):
            return {}

    monkeypatch.setattr(
        R, "open_spread_pair", lambda *a, **k: (opened.append(a) or _Res())
    )
    cfg = json.loads(
        (SCRIPTS_DIR.parent / "templates" / "config.spread_convergence.json").read_text()
    )
    cfg["spreadConvergence"]["symbols"] = ["DOODUSDT"]
    cfg["spreadConvergence"]["maxConcurrentPairs"] = 1
    journal = R.run_once(cfg, verbose=False,
                         positions_path=tmp_path / "ledger.demo.json")
    assert opened, "clean gate must not block the entry"
    assert not any("risk engine" in str(e.get("skipped", ""))
                   for e in journal["entries"])
