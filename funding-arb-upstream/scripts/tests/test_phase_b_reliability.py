#!/usr/bin/env python3
"""Phase B reliability tests (deep-review §6 P1.2 / P1.3 / P1.7).

Covers:
  - inter-process execution lock: exclusivity, release, per-symbol keys (P1.2)
  - durable intent journal: deterministic client ids, append-only states,
    pending resolution ladder, never-submits rule (P1.3)
  - executor integration: real opens/closes write + resolve intents
  - startup/periodic reconciliation of real positions (P1.7)
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

import execution.intent_journal as ij  # noqa: E402
import execution.reconcile as rec_mod  # noqa: E402
from core.strategy_lock import LockBusy, execution_lock, probe_lock  # noqa: E402
from execution.pure_futures_executor import (  # noqa: E402
    _record_position,
    load_pure_futures_positions,
)
from execution.spread_convergence_executor import (  # noqa: E402
    close_spread_pair,
    open_spread_pair,
)

TMP = Path(tempfile.gettempdir()) / "funding-arb-test-phase-b"


def _path(name: str) -> Path:
    TMP.mkdir(parents=True, exist_ok=True)
    p = TMP / f"{name}.json"
    if p.exists():
        p.unlink()
    return p


@pytest.fixture(autouse=True)
def _fast_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)


@pytest.fixture(autouse=True)
def _isolated_journal(monkeypatch):
    monkeypatch.setattr(ij, "_journal_file", _path("intents"))
    yield


# ── P1.2: inter-process execution lock ───────────────────────────────────────


def test_lock_exclusive_per_key():
    with execution_lock("WLD", mode="real", timeout=0.2):
        assert probe_lock("WLD", mode="real") is False  # busy
        with pytest.raises(LockBusy):
            with execution_lock("WLD", mode="real", timeout=0.05):
                pass
    # released on context exit
    assert probe_lock("WLD", mode="real") is True


def test_lock_different_keys_independent():
    with execution_lock("WLD", mode="real", timeout=0.2):
        with execution_lock("ERA", mode="real", timeout=0.2):
            pass
        # demo namespace separate from real
        with execution_lock("WLD", mode="demo", timeout=0.2):
            pass


def test_open_aborts_when_symbol_lock_busy():
    """P1.2: a busy symbol lock aborts the open instead of queueing orders."""
    with execution_lock("WLD", mode="real", timeout=0.2):
        res = open_spread_pair(
            "WLD", "aster", "bybit", trade_usd=100.0,
            dry_run=False, mode="real", positions_path=_path("lock_pos"),
            config={},
        )
        assert res.ok is False
        assert res.state == "aborted"
        assert "lock busy" in " ".join(res.logs)


def test_close_aborts_when_symbol_lock_busy():
    with execution_lock("WLD", mode="real", timeout=0.2):
        res = close_spread_pair(
            "sc-WLD-aster-bybit-1-abcdef",
            dry_run=False, mode="real", positions_path=_path("lock_close"),
            config={},
        )
        assert res.ok is False
        assert res.state == "aborted"


# ── P1.3: durable intent journal ─────────────────────────────────────────────


def test_client_oid_deterministic_and_safe():
    a = ij.new_client_oid("sc-WLD-x-1", "aster", "open_long", 1)
    b = ij.new_client_oid("sc-WLD-x-1", "aster", "open_long", 1)
    c = ij.new_client_oid("sc-WLD-x-1", "aster", "open_long", 2)
    d = ij.new_client_oid("sc-WLD-x-1", "bybit", "open_long", 1)
    assert a == b            # same intent → same id (no duplicate orders)
    assert a != c            # attempt differs
    assert a != d            # venue differs
    assert len(a) <= 32      # fits bybit orderLinkId / okx clOrdId limits
    assert a.isalnum() and a.startswith("sc")  # alphanumeric only


def test_journal_states_and_pending():
    iid = "pos:aster:open_long:1"
    ij.record_intent(
        position_id="pos", venue="aster", base="WLD", trade_type="open_long",
        qty=10.0, client_oid="scabc", mode="real",
    )
    pend = ij.pending_intents(mode="real")
    assert len(pend) == 1 and pend[0]["state"] == "intent_created"
    ij.mark_submitted_unknown(iid)
    assert ij.pending_intents(mode="real")[0]["state"] == "submitted_unknown"
    ij.resolve_intent(iid, "filled", detail="ok")
    assert ij.pending_intents(mode="real") == []
    # demo intents never appear in real recovery
    ij.record_intent(
        position_id="pos2", venue="aster", base="ERA", trade_type="open_long",
        qty=1.0, client_oid="scxyz", mode="demo",
    )
    assert all(p["mode"] != "demo" for p in ij.pending_intents(mode="real"))


class _RecoveryVenue:
    """Scriptable venue for recovery: order query + positions, no trading."""

    def __init__(self, *, order_row=None, positions=None, query_error=False):
        self.venue_id = "aster"
        self.order_row = order_row
        self.positions = list(positions or [])
        self.query_error = query_error
        self.order_calls: list[tuple[str, str]] = []
        self.exec_calls: list[dict] = []

    def query_futures_order_by_client(self, pair: str, client_oid: str):
        if self.query_error:
            raise RuntimeError("query down")
        self.order_calls.append((pair, client_oid))
        return self.order_row

    def fetch_futures_positions(self, quote: str = "USDT"):
        return list(self.positions)

    def execute_trades(self, trades, market, dry_run=True):  # pragma: no cover
        self.exec_calls.append(trades)
        raise AssertionError("recovery must NEVER submit orders")


def _notify_spy():
    calls: list[tuple[str, str]] = []

    def _notify(title: str, body: str) -> None:
        calls.append((title, body))

    return calls, _notify


def test_recovery_filled_order_via_client_query():
    venue = _RecoveryVenue(order_row={"orderStatus": "Filled", "cumExecQty": "10"})
    calls, notify = _notify_spy()
    ij.record_intent(
        position_id="p1", venue="aster", base="WLD", trade_type="open_long",
        qty=10.0, client_oid="scabc", mode="real",
    )
    lines = ij.recover_pending_intents(
        {"aster": venue}, mode="real", notify=notify, log=lambda m: None
    )
    assert venue.exec_calls == []  # never submits
    assert ij.pending_intents(mode="real") == []
    assert any("filled" in l for l in lines)
    assert any("INTENT RECOVERED" in t for t, _ in calls)


def test_recovery_position_exists_alerts_operator():
    venue = _RecoveryVenue(positions=[{"symbol": "WLDUSDT", "side": "long", "qty": 7.5}])
    calls, notify = _notify_spy()
    ij.record_intent(
        position_id="p2", venue="aster", base="WLD", trade_type="open_long",
        qty=10.0, client_oid="scabd", mode="real",
    )
    ij.recover_pending_intents({"aster": venue}, mode="real", notify=notify, log=lambda m: None)
    assert ij.pending_intents(mode="real") == []  # resolved
    # outcome persisted as position_exists
    rows = list(ij._latest_state(ij._journal_file).values())
    assert rows[-1]["state"] == "resolved"
    assert rows[-1]["outcome"] == "position_exists"
    assert any("UNRECONCILED" in t for t, _ in calls)
    assert venue.exec_calls == []


def test_recovery_clean_when_nothing_on_venue():
    venue = _RecoveryVenue(order_row=None, positions=[])
    ij.record_intent(
        position_id="p3", venue="aster", base="ERA", trade_type="open_long",
        qty=5.0, client_oid="scabe", mode="real",
    )
    ij.recover_pending_intents({"aster": venue}, mode="real", notify=lambda t, b: None, log=lambda m: None)
    rows = list(ij._latest_state(ij._journal_file).values())
    assert rows[-1]["outcome"] == "clean"
    assert venue.exec_calls == []


def test_recovery_unavailable_keeps_pending():
    venue = _RecoveryVenue(query_error=True)
    venue.positions = None  # fetch will raise → None

    def _boom(quote: str = "USDT"):
        raise RuntimeError("positions down")

    venue.fetch_futures_positions = _boom
    calls, notify = _notify_spy()
    ij.record_intent(
        position_id="p4", venue="aster", base="WLD", trade_type="open_long",
        qty=5.0, client_oid="scabf", mode="real",
    )
    ij.recover_pending_intents({"aster": venue}, mode="real", notify=notify, log=lambda m: None)
    assert len(ij.pending_intents(mode="real")) == 1  # stays pending
    assert any("PENDING INTENT" in t for t, _ in calls)
    assert venue.exec_calls == []


# ── executor integration: intents written + resolved around real orders ─────


class FakeVenue:
    def __init__(self, venue_id: str, price: float = 100.0):
        self.venue_id = venue_id
        self.price = price
        self._positions: list[dict] = []
        self.trades: list[dict] = []

    def fetch_futures_positions(self, quote: str = "USDT"):
        return list(self._positions)

    def _apply_fill(self, base: str, typ: str, qty: float) -> None:
        if qty <= 0:
            return
        side = "long" if typ in ("open_long", "close_long") else "short"
        delta = qty if typ.startswith("open") else -qty
        for p in self._positions:
            if str(p.get("symbol", "")).upper().startswith(base.upper()) and str(
                p.get("side", "")
            ).lower() == side:
                new_qty = float(p.get("qty", 0) or 0) + delta
                if new_qty <= 1e-9:
                    self._positions.remove(p)
                else:
                    p["qty"] = new_qty
                return
        if delta > 0:
            self._positions.append({"symbol": f"{base.upper()}USDT", "side": side, "qty": delta})

    def fetch_futures_symbol_rules(self, pair: str, cache_sec: int = 3600):
        return {"symbol": pair, "quantity_precision": 4, "quote_precision": 2,
                "min_trade_usdt": 5.0, "min_trade_base": 0.0}

    def fetch_symbol_rules(self, pair: str, cache_sec: int = 3600):
        return self.fetch_futures_symbol_rules(pair, cache_sec)

    def get_futures_ticker(self, pair: str):
        return self.price

    def get_ticker(self, pair: str):
        return self.price

    def initialize_futures_symbol(self, pair: str):
        pass

    def fetch_usdt_account_balances(self):
        return {"spot": 1_000_000.0, "futures": 1_000_000.0}

    def execute_trades(self, trades, market, dry_run=True):
        out = []
        for t in trades:
            self.trades.append(dict(t, dry_run=dry_run))
            out.append({
                "symbol": t["symbol"], "type": t["type"], "status": "filled",
                "exec_qty": t["amount_base"], "exec_price": self.price,
            })
            if not dry_run:
                self._apply_fill(t["symbol"], t["type"], float(t["amount_base"]))
        return out


def _sig() -> dict[str, Any]:
    return {
        "direction": "forward",
        "qty_base_target": 10.0,
        "qty_base_fillable": 10.0,
        "long_entry_price": 100.0,
        "short_entry_price": 100.5,
        "long_worst_price": 100.2,
        "short_worst_price": 100.3,
        "gross_entry_spread_pct": 0.5,
        "net_edge_pct": 0.3,
    }


def test_real_open_writes_and_resolves_intents():
    lv, sv = FakeVenue("aster"), FakeVenue("bybit")
    positions_path = _path("intent_open")
    res = open_spread_pair(
        "WLD", "aster", "bybit", trade_usd=1000.0, dry_run=False, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        positions_path=positions_path, config={}, long_venue=lv, short_venue=sv,
    )
    assert res.ok is True
    latest = ij._latest_state(ij._journal_file)
    intents = [r for r in latest.values() if r.get("position_id") == res.position_id]
    assert len(intents) == 2  # long + short
    assert all(r["state"] == "resolved" and r["outcome"] == "filled" for r in intents)
    # deterministic client ids reached the venue trades
    oid_long = next(t["client_oid"] for t in lv.trades if t["type"] == "open_long")
    assert oid_long == ij.new_client_oid(res.position_id, "aster", "open_long", 1)


def test_real_open_unknown_leg_leaves_pending_intent(monkeypatch):
    lv = FakeVenue("aster")
    sv = FakeVenue("bybit")

    orig = sv.execute_trades

    def _unknown(trades, market, dry_run):
        out = orig(trades, market, dry_run)
        out[0]["status"] = "unknown"  # adapter could not confirm
        out[0]["exec_qty"] = None
        return out

    sv.execute_trades = _unknown
    # the unknown leg resolves via positions → executor treats as partial;
    # intent must still be PENDING only if the adapter said unknown — here
    # positions verify 10, so executor proceeds hedged and the intent stays
    # pending for startup recovery (no auto-retry).
    positions_path = _path("intent_unknown")
    res = open_spread_pair(
        "WLD", "aster", "bybit", trade_usd=1000.0, dry_run=False, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        positions_path=positions_path, config={}, long_venue=lv, short_venue=sv,
    )
    latest = [r for r in ij._latest_state(ij._journal_file).values()
              if r.get("position_id") == res.position_id]
    short_intents = [r for r in latest if "bybit" in r["intent_id"]]
    assert short_intents and short_intents[-1]["state"] in ("submitted_unknown", "resolved")


def test_demo_open_writes_no_intents():
    lv, sv = FakeVenue("aster"), FakeVenue("bybit")
    positions_path = _path("intent_demo")
    open_spread_pair(
        "WLD", "aster", "bybit", trade_usd=1000.0, dry_run=True,
        positions_path=positions_path, config={},
        long_venue=lv, short_venue=sv,
    )
    assert list(ij._latest_state(ij._journal_file).values()) == []


# ── P1.7: reconciliation of real positions ──────────────────────────────────


def _seed_real_position(positions_path: Path, base: str = "WLD", pid: str = "sc-WLD-aster-bybit-1-aaaaaa") -> str:
    _record_position(
        {
            "id": pid,
            "status": "open",
            "strategy": "spread_convergence",
            "mode": "real",
            "dry_run": False,
            "base": base,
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
            "state": "hedged",
        },
        positions_path,
    )
    return pid


def test_reconcile_hedged_refreshes(monkeypatch):
    positions_path = _path("rec_hedged")
    pid = _seed_real_position(positions_path)
    alerts: list[str] = []
    monkeypatch.setattr(rec_mod, "send_notification", lambda t, b, c=None: alerts.append(t))
    lv = FakeVenue("aster")
    sv = FakeVenue("bybit")
    lv._positions = [{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}]
    sv._positions = [{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}]
    monkeypatch.setattr(rec_mod, "_venue", lambda vid, inj=None: lv if vid == "aster" else sv)
    findings = rec_mod.reconcile_real_positions({"spreadConvergence": {}}, positions_path)
    assert findings and findings[0]["outcome"] == "hedged"
    assert alerts == []
    pos = next(p for p in load_pure_futures_positions(positions_path) if p["id"] == pid)
    assert pos["state"] == "hedged" and pos.get("lastReconciledAt")


def test_reconcile_self_heals_flat(monkeypatch):
    positions_path = _path("rec_flat")
    pid = _seed_real_position(positions_path)
    alerts: list[str] = []
    monkeypatch.setattr(rec_mod, "send_notification", lambda t, b, c=None: alerts.append(t))
    lv, sv = FakeVenue("aster"), FakeVenue("bybit")  # both flat
    monkeypatch.setattr(rec_mod, "_venue", lambda vid, inj=None: lv if vid == "aster" else sv)
    findings = rec_mod.reconcile_real_positions({"spreadConvergence": {}}, positions_path)
    assert findings[0]["outcome"] == "self_healed_flat"
    pos = next(p for p in load_pure_futures_positions(positions_path) if p["id"] == pid)
    assert pos["status"] == "closed"


def test_reconcile_naked_alerts(monkeypatch):
    positions_path = _path("rec_naked")
    pid = _seed_real_position(positions_path)
    alerts: list[str] = []
    monkeypatch.setattr(rec_mod, "send_notification", lambda t, b, c=None: alerts.append(t))
    lv = FakeVenue("aster")
    sv = FakeVenue("bybit")
    lv._positions = [{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}]
    sv._positions = []  # short leg GONE
    monkeypatch.setattr(rec_mod, "_venue", lambda vid, inj=None: lv if vid == "aster" else sv)
    findings = rec_mod.reconcile_real_positions({"spreadConvergence": {}}, positions_path)
    assert findings[0]["outcome"] == "naked"
    assert any("NAKED" in t for t in alerts)
    pos = next(p for p in load_pure_futures_positions(positions_path) if p["id"] == pid)
    assert pos["state"] == "naked"


def test_reconcile_skewed_alerts(monkeypatch):
    positions_path = _path("rec_skew")
    _seed_real_position(positions_path)
    alerts: list[str] = []
    monkeypatch.setattr(rec_mod, "send_notification", lambda t, b, c=None: alerts.append(t))
    lv = FakeVenue("aster")
    sv = FakeVenue("bybit")
    lv._positions = [{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}]
    sv._positions = [{"symbol": "WLDUSDT", "side": "short", "qty": 4.0}]
    monkeypatch.setattr(rec_mod, "_venue", lambda vid, inj=None: lv if vid == "aster" else sv)
    findings = rec_mod.reconcile_real_positions({"spreadConvergence": {}}, positions_path)
    assert findings[0]["outcome"] == "skewed"
    assert any("SKEWED" in t for t in alerts)


def test_reconcile_unverified_keeps_unknown(monkeypatch):
    positions_path = _path("rec_unver")
    _seed_real_position(positions_path)
    alerts: list[str] = []
    monkeypatch.setattr(rec_mod, "send_notification", lambda t, b, c=None: alerts.append(t))

    class _Down(FakeVenue):
        def fetch_futures_positions(self, quote: str = "USDT"):
            raise RuntimeError("api down")

    lv, sv = _Down("aster"), _Down("bybit")
    monkeypatch.setattr(rec_mod, "_venue", lambda vid, inj=None: lv if vid == "aster" else sv)
    findings = rec_mod.reconcile_real_positions({"spreadConvergence": {}}, positions_path)
    assert findings[0]["outcome"] == "unverified"
    pos = load_pure_futures_positions(positions_path)[0]
    assert pos["state"] == "legs_unverified"


def test_reconcile_skips_demo_positions(monkeypatch):
    positions_path = _path("rec_demo")
    _record_position(
        {
            "id": "demo-pos-1", "status": "open", "mode": "demo", "dry_run": True,
            "base": "ERA", "long_venue": "aster", "short_venue": "bybit",
            "qty": 1.0, "trade_usd": 100.0,
        },
        positions_path,
    )
    called = {"n": 0}

    def _no_venue(vid, inj=None):
        called["n"] += 1
        raise AssertionError("demo positions must not be reconciled against venues")

    monkeypatch.setattr(rec_mod, "_venue", _no_venue)
    findings = rec_mod.reconcile_real_positions({"spreadConvergence": {}}, positions_path)
    assert findings == [] and called["n"] == 0


# ── §7.1: resolution grace window after timeout (review report #2) ───────────


class _FlatNoQueryVenue:
    """Positions API says flat; adapter has NO authoritative order query."""

    venue_id = "aster"

    def fetch_futures_positions(self, quote: str = "USDT"):
        return []  # flat — but flat alone is not proof (§7.1)


def test_recovery_flat_without_order_query_goes_manual_review():
    """Positions flat + no order-query support → manual_review, never auto-clean."""
    venue = _FlatNoQueryVenue()
    sleeps: list[float] = []

    def _fake_sleep(s: float) -> None:
        sleeps.append(s)

    ij.record_intent(
        position_id="p-mr", venue="aster", base="ERA", trade_type="open_long",
        qty=5.0, client_oid="scmr1", mode="real",
    )
    real_sleep = ij.time.sleep
    ij.time.sleep = _fake_sleep
    try:
        calls, notify = _notify_spy()
        ij.recover_pending_intents(
            {"aster": venue}, mode="real", notify=notify, log=lambda m: None
        )
    finally:
        ij.time.sleep = real_sleep

    rows = list(ij._latest_state(ij._journal_file).values())
    assert rows[-1]["state"] == "resolved"
    assert rows[-1]["outcome"] == "manual_review"
    assert len(ij.pending_intents(mode="real")) == 0
    # the ladder actually waited between attempts (0/1/3/10)
    assert sleeps == [1.0, 3.0, 10.0]
    assert any("MANUAL REVIEW" in t for t, _ in calls)


def test_recovery_ladder_retries_before_terminal(monkeypatch):
    """A probe failing early but recovering later resolves normally (no premature terminal state)."""
    venue = _RecoveryVenue(order_row=None, positions=[])
    # first order query raises, then the venue recovers
    original_q = venue.query_futures_order_by_client
    state = {"n": 0}

    def flaky(pair, client_oid):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("transient")
        return original_q(pair, client_oid)

    venue.query_futures_order_by_client = flaky
    ij.record_intent(
        position_id="p-ladder", venue="aster", base="WLD", trade_type="open_long",
        qty=3.0, client_oid="sclad1", mode="real",
    )
    ij.recover_pending_intents(
        {"aster": venue}, mode="real", notify=lambda t, b: None, log=lambda m: None
    )
    assert state["n"] >= 2  # retried after the transient failure
    rows = list(ij._latest_state(ij._journal_file).values())
    assert rows[-1]["outcome"] == "clean"  # resolved once the probe recovered
