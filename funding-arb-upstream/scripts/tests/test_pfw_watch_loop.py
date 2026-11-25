#!/usr/bin/env python3
"""Hermetic tests for pure_futures_watcher.watch_cycle and main (no network).

Covers the daemon behavior end to end with FakeVenues and scripted executors:
  - no-position / rate-fetch-failure short circuits
  - spread-collapse exit (dry-run note, live close, close-failure alert)
  - PnL stop loss (fires above maxLossVsFundingMult, stays below it,
    skipped when mark prices are unavailable)
  - single-leg / both-legs incident handling (emergency close vs manual review)
  - margin-distance alerts and rebalance alerts (alert-only, auto trim,
    balanced note, failure error)
  - mark-price cache/TTL/okx symbol handling and bulk prefetch
  - main() arg parsing, dry-run resolution and the daemon loop exit paths
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import execution.pure_futures_watcher as pfw  # noqa: E402


class FakeVenue:
    """Offline venue: scriptable positions and one scripted mark price."""

    def __init__(
        self,
        venue_id: str,
        *,
        price: float = 100.0,
        positions: list[dict] | None = None,
        positions_error: bool = False,
    ):
        self.venue_id = venue_id
        self.price = price
        self._positions = list(positions or [])
        self.positions_error = positions_error
        self.ticker_calls: list[str] = []

    def fetch_futures_positions(self, quote: str = "USDT"):
        if self.positions_error:
            raise RuntimeError("positions api down")
        return list(self._positions)

    def get_ticker(self, pair: str):
        self.ticker_calls.append(pair)
        return self.price


@pytest.fixture(autouse=True)
def _clean_module_caches():
    """Keep venue/mark-price caches isolated between tests."""
    pfw._venue_cache.clear()
    pfw._mark_price_cache.clear()
    yield
    pfw._venue_cache.clear()
    pfw._mark_price_cache.clear()


def _pos(**overrides) -> dict:
    """Open live pure-futures position on okx(long)/bybit(short)."""
    pos = {
        "id": "pf-BTC-test-1",
        "status": "open",
        "base": "BTC",
        "long_venue": "okx",
        "short_venue": "bybit",
        "qty": 1.0,
        "direction": "forward",
        "long_price": 100.0,
        "short_price": 101.0,
        "trade_usd": 1000.0,
        "opened_at": int((time.time() - 8 * 3600) * 1000),  # held 8h
        "dry_run": False,
    }
    pos.update(overrides)
    return pos


def _rates(long_pct: float, short_pct: float) -> dict:
    return {
        "BTC": {"okx": {"rate_pct": long_pct}, "bybit": {"rate_pct": short_pct}},
    }


def _res(ok: bool = True, state: str = "filled", logs: list | None = None):
    return SimpleNamespace(
        ok=ok, state=state, logs=list(logs or []),
        to_dict=lambda: {"ok": ok, "state": state},
    )


def _venues(lv: FakeVenue | None = None, sv: FakeVenue | None = None) -> dict:
    lv = lv or FakeVenue("okx", price=100.0,
                         positions=[{"symbol": "BTCUSDT", "side": "long", "qty": 1.0}])
    sv = sv or FakeVenue("bybit", price=101.0,
                         positions=[{"symbol": "BTCUSDT", "side": "short", "qty": 1.0}])
    return {"okx": lv, "bybit": sv}


def _setup(
    monkeypatch,
    *,
    positions: list[dict],
    rates: dict,
    venues: dict | None = None,
    cfg: dict | None = None,
):
    """Wire the watcher to fakes; returns the recording fakes."""
    venues = venues if venues is not None else _venues()
    notified: list[tuple] = []
    calls = {"close_pair": [], "close_leg": [], "rebalance": []}

    monkeypatch.setattr(pfw, "load_pure_futures_positions", lambda *a, **k: positions)
    monkeypatch.setattr(pfw, "fetch_all_fee_rate_rows_by_base", lambda *a, **k: rates)
    monkeypatch.setattr(pfw, "_get_venue_cached", lambda vid: venues[vid])
    monkeypatch.setattr(
        pfw, "send_notification",
        lambda title, body, cfg=None: notified.append((title, body)),
    )
    monkeypatch.setattr(
        pfw, "close_pure_futures_pair",
        lambda pos_id, **kw: (
            calls["close_pair"].append((pos_id, kw)) or _res()
        ),
    )
    monkeypatch.setattr(
        pfw, "close_pure_futures_leg",
        lambda pos_id, leg, **kw: (
            calls["close_leg"].append((pos_id, leg, kw)) or _res()
        ),
    )
    monkeypatch.setattr(
        pfw, "rebalance_pure_futures_pair",
        lambda pos_id, **kw: (
            calls["rebalance"].append((pos_id, kw)) or _res()
        ),
    )
    cfg = cfg or {"pureFuturesArbitrage": {}}
    return SimpleNamespace(
        venues=venues, notified=notified, calls=calls, cfg=cfg
    )


def _cfg(**pfa_overrides) -> dict:
    pfa = {"exitThresholdPct": 0.01, "rebalanceSkewPct": 1.0}
    pfa.update(pfa_overrides)
    return {"pureFuturesArbitrage": pfa}


# ── watch_cycle: short circuits ───────────────────────────────────────────────


def test_watch_cycle_no_positions_returns_empty(tmp_path, monkeypatch, capsys):
    _setup(monkeypatch, positions=[], rates=_rates(0.03, 0.15))
    res = pfw.watch_cycle(_cfg(), dry_run=True, verbose=True,
                          log_path=tmp_path / "watcher.jsonl")
    assert res["checked"] == 0 and res["actions"] == [] and res["alerts"] == []
    assert "no open positions" in capsys.readouterr().err
    assert not (tmp_path / "watcher.jsonl").exists()  # early return: nothing logged


def test_watch_cycle_rate_fetch_failure_short_circuits(tmp_path, monkeypatch):
    """Rates fetch blowing up must abort the cycle before any position check."""
    monkeypatch.setattr(pfw, "load_pure_futures_positions",
                        lambda *a, **k: [_pos()])
    monkeypatch.setattr(pfw, "_prefetch_all_mark_prices", lambda *a, **k: None)
    fetch_calls: list = []

    def boom(*a, **k):
        fetch_calls.append(a)
        raise RuntimeError("api down")

    monkeypatch.setattr(pfw, "fetch_all_fee_rate_rows_by_base", boom)
    res = pfw.watch_cycle(_cfg(), log_path=tmp_path / "watcher.jsonl")
    assert fetch_calls, "rates fetch must still be attempted"
    assert res["checked"] == 0 and res["actions"] == []
    # early return happens before the cycle summary is finalized: nothing logged
    assert not (tmp_path / "watcher.jsonl").exists()


# ── watch_cycle: spread-collapse exit ─────────────────────────────────────────


def test_watch_cycle_dry_run_exit_records_note(tmp_path, monkeypatch, capsys):
    """Dry-run position with collapsed spread → close action, no order sent."""
    state = _setup(monkeypatch, positions=[_pos(dry_run=True)],
                   rates=_rates(0.05, -0.01), cfg=_cfg())
    log = tmp_path / "watcher.jsonl"
    res = pfw.watch_cycle(state.cfg, verbose=True, log_path=log)
    assert res["checked"] == 1
    assert len(res["actions"]) == 1
    act = res["actions"][0]
    assert act["action"] == "close" and act["position_id"] == "pf-BTC-test-1"
    assert "spread_collapse" in act["reason"]
    assert act["note"] == "dry_run position, skipping live close"
    assert state.calls["close_pair"] == []  # dry-run never trades
    # cycle is appended to the jsonl ledger
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    assert rows[-1]["actions"][0]["position_id"] == "pf-BTC-test-1"
    assert "EXIT pf-BTC-test-1 BTC" in capsys.readouterr().err


def test_watch_cycle_live_exit_closes_pair(tmp_path, monkeypatch):
    """Live position with collapsed spread → close_pure_futures_pair invoked."""
    state = _setup(monkeypatch, positions=[_pos()],
                   rates=_rates(0.05, -0.01), cfg=_cfg())
    res = pfw.watch_cycle(state.cfg, dry_run=False,
                          log_path=tmp_path / "watcher.jsonl")
    act = res["actions"][0]
    assert act["action"] == "close"
    assert act["result"] == {"ok": True, "state": "filled"}
    assert state.calls["close_pair"] == [("pf-BTC-test-1", {"dry_run": False, "config": state.cfg})]
    assert "error" not in act and state.notified == []


def test_watch_cycle_close_failure_notifies(tmp_path, monkeypatch):
    """Live close that fails → error field + Telegram alert."""
    state = _setup(monkeypatch, positions=[_pos()],
                   rates=_rates(0.05, -0.01), cfg=_cfg())
    monkeypatch.setattr(pfw, "close_pure_futures_pair",
                        lambda pos_id, **kw: _res(ok=False, state="aborted"))
    res = pfw.watch_cycle(state.cfg, dry_run=False,
                          log_path=tmp_path / "watcher.jsonl")
    act = res["actions"][0]
    assert act["error"] == "close failed: state=aborted"
    assert state.notified and state.notified[0][0] == "Watcher Close Failed"


# ── watch_cycle: PnL stop loss ────────────────────────────────────────────────


def test_watch_cycle_pnl_stop_loss_closes(tmp_path, monkeypatch):
    """Spread widened far beyond expected funding income → force close."""
    # entry 100/101 (open spread 1), now 100/104 (close spread 4), qty 10,
    # trade_usd 1000 → -3% price pnl; funding estimate: spread 0.5% x 1
    # settlement (held 8h) = 0.5%; 3 > 0.5 x 2 → stop loss
    sv = FakeVenue("bybit", price=104.0,
                   positions=[{"symbol": "BTCUSDT", "side": "short", "qty": 10.0}])
    state = _setup(
        monkeypatch, positions=[_pos(qty=10.0)],
        rates=_rates(0.0, 0.5), venues=_venues(sv=sv),
        cfg=_cfg(maxLossVsFundingMult=2.0),
    )
    res = pfw.watch_cycle(state.cfg, dry_run=False,
                          log_path=tmp_path / "watcher.jsonl")
    act = res["actions"][0]
    assert act["action"] == "close"
    assert "pnl_stop_loss" in act["reason"]
    assert act["pnl_info"]["spread_pnl"] == pytest.approx(-30.0)
    assert state.calls["close_pair"] and state.calls["close_pair"][0][0] == "pf-BTC-test-1"
    assert state.notified and state.notified[0][0] == "PNL STOP LOSS"


def test_watch_cycle_pnl_within_funding_budget_holds(tmp_path, monkeypatch):
    """Loss still below the funding-income multiple → position kept."""
    lv = FakeVenue("okx", price=100.0,
                   positions=[{"symbol": "BTCUSDT", "side": "long", "qty": 10.0}])
    sv = FakeVenue("bybit", price=104.0,
                   positions=[{"symbol": "BTCUSDT", "side": "short", "qty": 10.0}])
    state = _setup(monkeypatch, positions=[_pos(qty=10.0)],
                   rates=_rates(0.0, 0.5), venues=_venues(lv=lv, sv=sv),
                   cfg=_cfg(maxLossVsFundingMult=100.0, rebalanceSkewPct=50.0))
    res = pfw.watch_cycle(state.cfg, dry_run=False,
                          log_path=tmp_path / "watcher.jsonl")
    assert res["actions"] == [] and res["alerts"] == []
    assert state.calls["close_pair"] == []


def test_watch_cycle_pnl_skipped_without_mark_prices(tmp_path, monkeypatch):
    """One venue's mark price unavailable → PnL check skipped, no crash."""
    lv = FakeVenue("okx", price=0.0,  # mark price fetch returns nothing
                   positions=[{"symbol": "BTCUSDT", "side": "long", "qty": 1.0}])
    state = _setup(monkeypatch, positions=[_pos()], rates=_rates(0.0, 3.0),
                   venues=_venues(lv=lv), cfg=_cfg(maxLossVsFundingMult=2.0))
    res = pfw.watch_cycle(state.cfg, dry_run=False,
                          log_path=tmp_path / "watcher.jsonl")
    assert res["actions"] == []
    assert state.calls["close_pair"] == []


def test_watch_cycle_dry_run_position_falls_through_checks(tmp_path, monkeypatch):
    """Dry-run position without exit signal → no PnL/leg checks, no orders."""
    state = _setup(monkeypatch, positions=[_pos(dry_run=True)],
                   rates=_rates(0.03, 0.15))
    res = pfw.watch_cycle(state.cfg, dry_run=True,
                          log_path=tmp_path / "watcher.jsonl")
    assert res["checked"] == 1 and res["actions"] == []
    assert state.calls["close_pair"] == [] and state.calls["rebalance"] == []


# ── watch_cycle: leg incidents ────────────────────────────────────────────────


def test_watch_cycle_single_leg_gone_closes_surviving_leg(tmp_path, monkeypatch):
    """Short leg vanished → close the surviving long leg only, notify."""
    lv = FakeVenue("okx", price=100.0,
                   positions=[{"symbol": "BTCUSDT", "side": "long", "qty": 1.0}])
    sv = FakeVenue("bybit", price=101.0, positions=[])  # short leg gone
    state = _setup(monkeypatch, positions=[_pos()], rates=_rates(0.03, 0.15),
                   venues=_venues(lv=lv, sv=sv))
    res = pfw.watch_cycle(state.cfg, dry_run=False,
                          log_path=tmp_path / "watcher.jsonl")
    act = res["actions"][0]
    assert act["action"] == "emergency_close"
    assert act["reason"] == "short_leg_gone@bybit"
    assert state.calls["close_leg"] == [
        ("pf-BTC-test-1", "long", {"config": state.cfg,
                                   "close_reason": "emergency: short_leg_gone@bybit"}),
    ]
    assert state.notified and state.notified[0][0] == "NAKED LEG DETECTED"


def test_watch_cycle_both_legs_gone_is_manual_review(tmp_path, monkeypatch):
    """Both legs vanished → no orders at all (closing a gone leg = new position)."""
    lv = FakeVenue("okx", price=100.0, positions=[])
    sv = FakeVenue("bybit", price=101.0, positions=[])
    state = _setup(monkeypatch, positions=[_pos()], rates=_rates(0.03, 0.15),
                   venues=_venues(lv=lv, sv=sv))
    res = pfw.watch_cycle(state.cfg, dry_run=False,
                          log_path=tmp_path / "watcher.jsonl")
    act = res["actions"][0]
    assert act["action"] == "manual_review"
    assert act["note"] == "both legs gone; no orders placed"
    assert state.calls["close_leg"] == [] and state.calls["close_pair"] == []
    assert state.notified and state.notified[0][0] == "BOTH LEGS GONE"


def test_watch_cycle_positions_fetch_failed_skips_leg_actions(tmp_path, monkeypatch):
    """A venue snapshot that fails to fetch must never read as 'leg gone'."""
    sv = FakeVenue("bybit", price=101.0, positions_error=True)
    state = _setup(monkeypatch, positions=[_pos()], rates=_rates(0.03, 0.15),
                   venues=_venues(sv=sv))
    res = pfw.watch_cycle(state.cfg, dry_run=False,
                          log_path=tmp_path / "watcher.jsonl")
    assert {"alert": "positions_fetch_failed", "venue": "bybit"} in res["alerts"]
    assert res["actions"] == []  # no wrongful emergency close
    assert state.calls["close_leg"] == []


def test_watch_cycle_margin_distance_alert(tmp_path, monkeypatch, capsys):
    """Long leg within liquidation distance → alert + notification, position kept."""
    lv = FakeVenue("okx", price=100.0,
                   positions=[{"symbol": "BTCUSDT", "side": "long", "qty": 1.0,
                               "liq_price": 90.0}])
    state = _setup(monkeypatch, positions=[_pos()], rates=_rates(0.03, 0.15),
                   venues=_venues(lv=lv))
    res = pfw.watch_cycle(state.cfg, dry_run=False, verbose=True,
                          log_path=tmp_path / "watcher.jsonl")
    margin = [a for a in res["alerts"] if a.get("alert") == "margin_distance_low"]
    assert len(margin) == 1
    assert margin[0]["leg"] == "long" and margin[0]["venue"] == "okx"
    assert margin[0]["distance_pct"] == 10.0
    assert state.notified and state.notified[0][0] == "MARGIN DISTANCE LOW"
    assert res["actions"] == []
    # mark prices flow through the venue adapter with venue-specific symbols
    assert lv.ticker_calls == ["BTC-USDT-SWAP"]  # okx swap naming


# ── watch_cycle: rebalance ────────────────────────────────────────────────────


def test_watch_cycle_rebalance_alert_only_when_auto_disabled(tmp_path, monkeypatch):
    """Skewed notionals with autoRebalance=false → alert only, no orders."""
    sv = FakeVenue("bybit", price=104.0,
                   positions=[{"symbol": "BTCUSDT", "side": "short", "qty": 1.0}])
    state = _setup(monkeypatch, positions=[_pos()], rates=_rates(0.03, 0.15),
                   venues=_venues(sv=sv), cfg=_cfg(autoRebalance=False))
    res = pfw.watch_cycle(state.cfg, dry_run=False,
                          log_path=tmp_path / "watcher.jsonl")
    rb = [a for a in res["alerts"] if a.get("alert") == "rebalance_needed"]
    assert len(rb) == 1
    assert "skew=" in rb[0]["reason"]
    assert rb[0]["long_notional"] == 100.0 and rb[0]["short_notional"] == 104.0
    assert res["actions"] == []
    assert state.calls["rebalance"] == []


def test_watch_cycle_auto_rebalance_trims_and_notes_balanced(tmp_path, monkeypatch):
    """Partial liquidation shrinks the short leg → auto trim, balanced note."""
    sv = FakeVenue("bybit", price=100.0,
                   positions=[{"symbol": "BTCUSDT", "side": "short", "qty": 0.96}])
    state = _setup(monkeypatch, positions=[_pos()], rates=_rates(0.03, 0.15),
                   venues=_venues(sv=sv), cfg=_cfg(autoRebalance=True))
    def balanced_rebalance(pos_id, **kw):
        state.calls["rebalance"].append((pos_id, kw))
        return _res(ok=True, state="balanced")

    monkeypatch.setattr(pfw, "rebalance_pure_futures_pair", balanced_rebalance)
    res = pfw.watch_cycle(state.cfg, dry_run=False,
                          log_path=tmp_path / "watcher.jsonl")
    act = res["actions"][0]
    assert act["action"] == "rebalance"
    assert "qty" in act["reason"]  # quantity mismatch surfaced in the reason
    assert state.calls["rebalance"] == [("pf-BTC-test-1", {"dry_run": False, "config": state.cfg})]
    assert act["note"] == "qty equal; skew is mark-price drift only"


def test_watch_cycle_auto_rebalance_failure_sets_error(tmp_path, monkeypatch):
    """Executor rejects the rebalance → error recorded on the action."""
    sv = FakeVenue("bybit", price=100.0,
                   positions=[{"symbol": "BTCUSDT", "side": "short", "qty": 0.96}])
    state = _setup(monkeypatch, positions=[_pos()], rates=_rates(0.03, 0.15),
                   venues=_venues(sv=sv), cfg=_cfg(autoRebalance=True))
    monkeypatch.setattr(pfw, "rebalance_pure_futures_pair",
                        lambda pos_id, **kw: _res(ok=False, state="aborted"))
    res = pfw.watch_cycle(state.cfg, dry_run=False, verbose=True,
                          log_path=tmp_path / "watcher.jsonl")
    act = res["actions"][0]
    assert act["error"] == "rebalance failed: state=aborted"
    assert "note" not in act


def test_watch_cycle_auto_rebalance_success_reports_last_log(tmp_path, monkeypatch, capsys):
    sv = FakeVenue("bybit", price=100.0,
                   positions=[{"symbol": "BTCUSDT", "side": "short", "qty": 0.96}])
    state = _setup(monkeypatch, positions=[_pos()], rates=_rates(0.03, 0.15),
                   venues=_venues(sv=sv), cfg=_cfg(autoRebalance=True))
    monkeypatch.setattr(pfw, "rebalance_pure_futures_pair",
                        lambda pos_id, **kw: _res(ok=True, state="filled", logs=["trimmed 0.04"]))
    pfw.watch_cycle(state.cfg, dry_run=False, verbose=True,
                    log_path=tmp_path / "watcher.jsonl")
    assert "REBALANCED pf-BTC-test-1 BTC: trimmed 0.04" in capsys.readouterr().err


# ── mark price helpers ────────────────────────────────────────────────────────


def test_get_mark_price_caches_within_ttl():
    """Second call inside the TTL must not re-query the venue."""
    v = FakeVenue("okx", price=123.0)
    monkey = pytest.MonkeyPatch()
    monkey.setattr(pfw, "_get_venue_cached", lambda vid: v)
    try:
        p1 = pfw._get_mark_price("okx", "BTC")
        p2 = pfw._get_mark_price("okx", "BTC")
        assert p1 == p2 == 123.0
        assert v.ticker_calls == ["BTC-USDT-SWAP"]  # fetched exactly once
    finally:
        monkey.undo()


def test_get_mark_price_error_yields_zero():
    class BrokenVenue:
        venue_id = "bybit"

        def get_ticker(self, pair):
            raise RuntimeError("ws down")

    monkey = pytest.MonkeyPatch()
    monkey.setattr(pfw, "_get_venue_cached", lambda vid: BrokenVenue())
    try:
        assert pfw._get_mark_price("bybit", "BTC") == 0.0
    finally:
        monkey.undo()


class PrefetchVenue(FakeVenue):
    """Venue that supports the bulk-ticker endpoint."""

    def __init__(self, venue_id, tickers: dict[str, float], **kw):
        super().__init__(venue_id, **kw)
        self._tickers = dict(tickers)

    def get_all_futures_tickers(self, cache_sec: int = 5):
        return dict(self._tickers)


def test_prefetch_all_mark_prices_populates_cache():
    v = PrefetchVenue("okx", {"BTCUSDT": 100.0, "ETH-USDT-SWAP": 5.0,
                              "SOLUSDC": 9.9})  # non-USDT quote ignored
    monkey = pytest.MonkeyPatch()
    monkey.setattr(pfw, "_get_venue_cached", lambda vid: v)
    try:
        pfw._prefetch_all_mark_prices({"okx"})
        assert pfw._mark_price_cache[("okx", "BTC", "USDT")][1] == 100.0
        assert pfw._mark_price_cache[("okx", "ETH", "USDT")][1] == 5.0
        assert ("okx", "SOL", "USDT") not in pfw._mark_price_cache
        assert v.ticker_calls == []  # served from the bulk call, no per-symbol fetch
    finally:
        monkey.undo()


def test_prefetch_all_mark_prices_edge_cases():
    # empty request → no-op; venue without the bulk endpoint → skipped
    pfw._prefetch_all_mark_prices(set())
    assert pfw._mark_price_cache == {}
    monkey = pytest.MonkeyPatch()
    monkey.setattr(pfw, "_get_venue_cached", lambda vid: FakeVenue("bybit"))
    try:
        pfw._prefetch_all_mark_prices({"bybit"})
        assert pfw._mark_price_cache == {}
    finally:
        monkey.undo()


def test_prefetch_all_mark_prices_venue_ticker_failure_is_swallowed():
    class ExplodingBulkVenue:
        venue_id = "okx"

        def get_all_futures_tickers(self, cache_sec: int = 5):
            raise RuntimeError("bulk api down")

    monkey = pytest.MonkeyPatch()
    monkey.setattr(pfw, "_get_venue_cached", lambda vid: ExplodingBulkVenue())
    try:
        pfw._prefetch_all_mark_prices({"okx"})  # must not raise
        assert pfw._mark_price_cache == {}
    finally:
        monkey.undo()


def test_prefetch_all_mark_prices_venue_construction_failure_is_skipped():
    """A venue adapter that fails to build is dropped from the prefetch set."""
    monkey = pytest.MonkeyPatch()

    def broken_cache(vid):
        raise RuntimeError("adapter init failed")

    monkey.setattr(pfw, "_get_venue_cached", broken_cache)
    try:
        pfw._prefetch_all_mark_prices({"okx"})  # must not raise
        assert pfw._mark_price_cache == {}
    finally:
        monkey.undo()


def test_check_margin_distance_mark_zero_breaks_early(monkeypatch):
    """No mark price for the leg venue → skip the leg, no division by zero."""
    monkeypatch.setattr(pfw, "_get_mark_price", lambda v, b, q="USDT": 0.0)
    pos = _pos()
    snaps = {
        "okx": [{"symbol": "BTCUSDT", "side": "long", "qty": 1.0, "liq_price": 90.0}],
        "bybit": [{"symbol": "BTCUSDT", "side": "short", "qty": 1.0, "liq_price": 150.0}],
    }
    assert pfw.check_margin_distance(pos, snaps, alert_distance_pct=20.0) == []


def test_check_margin_distance_ignores_foreign_rows(monkeypatch):
    """Rows for another coin/side are skipped while scanning for the leg."""
    monkeypatch.setattr(pfw, "_get_mark_price", lambda v, b, q="USDT": 100.0)
    pos = _pos()
    snaps = {
        "okx": [
            {"symbol": "ETHUSDT", "side": "long", "qty": 5.0, "liq_price": 10.0},
            {"symbol": "BTCUSDT", "side": "long", "qty": 1.0, "liq_price": 90.0},
        ],
        "bybit": [
            {"symbol": "BTCUSDT", "side": "long", "qty": 1.0, "liq_price": 1.0},
        ],
    }
    alerts = pfw.check_margin_distance(pos, snaps, alert_distance_pct=20.0)
    assert len(alerts) == 1 and alerts[0]["leg"] == "long"  # bybit long row not a short leg


# ── main(): arg parsing, dry-run resolution, daemon loop ──────────────────────


def _write_cfg(tmp_path: Path, cfg: dict) -> Path:
    p = tmp_path / "config.pure_futures.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _argv(*extra: str) -> None:
    sys.argv = ["pure_futures_watcher.py", "--config", "unused", *extra]


def test_main_once_json_prints_result(tmp_path, monkeypatch, capsys):
    cfg_file = _write_cfg(tmp_path, {"dry_run": True, "pureFuturesArbitrage": {}})
    sys.argv = ["pfw", "--config", str(cfg_file), "--once", "--json", "--dry-run"]
    seen: dict = {}
    monkeypatch.setattr(pfw, "watch_cycle",
                        lambda cfg, **kw: seen.update(cfg=cfg, kw=kw) or
                        {"checked": 0, "actions": [], "alerts": []})
    rc = pfw.main()
    assert rc == 0
    assert seen["kw"]["dry_run"] is True  # explicit --dry-run flag wins
    out = json.loads(capsys.readouterr().out)
    assert out["checked"] == 0


def test_main_env_dry_run_flag(tmp_path, monkeypatch):
    cfg_file = _write_cfg(tmp_path, {"pureFuturesArbitrage": {}})
    sys.argv = ["pfw", "--config", str(cfg_file), "--once"]
    monkeypatch.setenv("FARB_DRY_RUN", "1")
    monkeypatch.delenv("FARB_LIVE", raising=False)
    seen: dict = {}
    monkeypatch.setattr(pfw, "watch_cycle",
                        lambda cfg, **kw: seen.update(kw=kw) or {"checked": 0})
    assert pfw.main() == 0
    assert seen["kw"]["dry_run"] is True


def test_main_cfg_default_dry_run(tmp_path, monkeypatch):
    cfg_file = _write_cfg(tmp_path, {"dry_run": True, "pureFuturesArbitrage": {}})
    sys.argv = ["pfw", "--config", str(cfg_file), "--once"]
    for var in ("FARB_LIVE", "FARB_DRY_RUN", "DCA_LIVE", "DCA_DRY_RUN"):
        monkeypatch.delenv(var, raising=False)
    seen: dict = {}
    monkeypatch.setattr(pfw, "watch_cycle",
                        lambda cfg, **kw: seen.update(kw=kw) or {"checked": 0})
    assert pfw.main() == 0
    assert seen["kw"]["dry_run"] is True


def test_main_live_env_hard_blocked(tmp_path, monkeypatch):
    """Legacy watcher path refuses real mode (fail-closed safety gate)."""
    cfg_file = _write_cfg(tmp_path, {"dry_run": False, "pureFuturesArbitrage": {}})
    sys.argv = ["pfw", "--config", str(cfg_file), "--once"]
    monkeypatch.setenv("FARB_LIVE", "1")
    with pytest.raises(SystemExit):
        pfw.main()


def test_main_loop_survives_cycle_error_then_stops(tmp_path, monkeypatch, capsys):
    """A cycle exception must not kill the daemon; Ctrl+C stops it cleanly."""
    cfg_file = _write_cfg(tmp_path, {"dry_run": True, "pureFuturesArbitrage": {}})
    sys.argv = ["pfw", "--config", str(cfg_file), "--dry-run", "--verbose"]
    calls = {"n": 0}

    def flaky_cycle(cfg, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("boom")
        raise KeyboardInterrupt

    monkeypatch.setattr(pfw, "watch_cycle", flaky_cycle)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    assert pfw.main() == 0
    err = capsys.readouterr().err
    assert "Watcher error: boom" in err
    assert "Watcher stopped." in err
    assert calls["n"] == 2


def test_main_loop_reports_verbose_summary_and_sleeps(tmp_path, monkeypatch, capsys):
    """Verbose daemon prints per-cycle stats and sleeps the remaining interval."""
    cfg_file = _write_cfg(tmp_path, {"dry_run": True, "pureFuturesArbitrage": {}})
    sys.argv = ["pfw", "--config", str(cfg_file), "--dry-run", "--verbose",
                "--interval", "30"]
    state = {"n": 0}

    def cycle(cfg, **kw):
        state["n"] += 1
        if state["n"] == 2:
            raise KeyboardInterrupt
        return {"checked": 1, "actions": ["a"], "alerts": ["b"]}

    monkeypatch.setattr(pfw, "watch_cycle", cycle)
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s))
    assert pfw.main() == 0
    err = capsys.readouterr().err
    assert "checked=1 actions=1 alerts=1" in err
    assert slept and slept[0] <= 30.0  # full interval minus cycle elapsed


def test_main_loop_json_output_per_cycle(tmp_path, monkeypatch, capsys):
    """--json daemon mode prints one compact JSON line per cycle."""
    cfg_file = _write_cfg(tmp_path, {"dry_run": True, "pureFuturesArbitrage": {}})
    sys.argv = ["pfw", "--config", str(cfg_file), "--dry-run", "--json"]
    state = {"n": 0}

    def cycle(cfg, **kw):
        state["n"] += 1
        if state["n"] == 2:
            raise KeyboardInterrupt
        return {"checked": 1, "actions": [], "alerts": []}

    monkeypatch.setattr(pfw, "watch_cycle", cycle)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    assert pfw.main() == 0
    out_line = json.loads(capsys.readouterr().out.strip().splitlines()[0])
    assert out_line["checked"] == 1
