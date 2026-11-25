#!/usr/bin/env python3
"""Hermetic tests for pure futures cross-venue executor."""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from execution.pure_futures_executor import (  # noqa: E402
    close_pure_futures_leg,
    close_pure_futures_pair,
    load_pure_futures_positions,
    open_pure_futures_pair,
    rebalance_pure_futures_pair,
)

TMP = Path(tempfile.gettempdir()) / "funding-arb-test-pure-futures"


@pytest.fixture(autouse=True)
def _legacy_mechanics_guard_off(monkeypatch):
    """Unit tests of the legacy executor MECHANICS against FakeVenue doubles.

    Every test here drives the real-order code paths (fills, rollbacks,
    rebalance trims) with fake venues — nothing can reach an exchange
    (tests/conftest.py blocks the network). The demo-only real-mode guard
    (review report #2 P0.1) is bypassed at this fixture level ONLY; the guard
    itself is verified by test_phase_a_safety.py::test_legacy_executor_*.
    """
    import execution.pure_futures_executor as pf

    monkeypatch.setattr(pf, "assert_not_real_mode", lambda mode, **k: None)


class FakeFuturesVenue:
    def __init__(
        self,
        venue_id: str,
        price: float = 100.0,
        fail_types: set[str] | None = None,
        balances: dict[str, float] | None = None,
    ):
        self.venue_id = venue_id
        self.price = price
        self.fail_types = fail_types or set()
        self.trades: list[dict] = []
        self.initialized: list[str] = []
        self.transfers: list[tuple] = []
        self.balances = (
            balances
            if balances is not None
            else {
                "spot": 100000.0,
                "futures": 100000.0,
            }
        )

    def fetch_futures_symbol_rules(self, pair: str, cache_sec: int = 3600):
        return {
            "symbol": pair,
            "quantity_precision": 4,
            "quote_precision": 2,
            "min_trade_usdt": 5.0,
            "min_trade_base": 0.0,
        }

    def fetch_symbol_rules(self, pair: str, cache_sec: int = 3600):
        return self.fetch_futures_symbol_rules(pair, cache_sec)

    def get_ticker(self, pair: str):
        return self.price

    def initialize_futures_symbol(self, pair: str):
        self.initialized.append(pair)

    def fetch_usdt_account_balances(self):
        return dict(self.balances)

    def transfer_asset(
        self, asset: str, amount: float, from_account: str, to_account: str
    ):
        self.transfers.append((asset, amount, from_account, to_account))
        if self.balances.get(from_account, 0.0) < amount:
            return False
        self.balances[from_account] -= amount
        self.balances[to_account] = self.balances.get(to_account, 0.0) + amount
        return True

    def execute_trades(self, trades, market, dry_run=True):
        out = []
        for t in trades:
            self.trades.append(dict(t, dry_run=dry_run))
            typ = t["type"]
            if typ in self.fail_types and not dry_run:
                out.append(
                    {
                        "symbol": t["symbol"],
                        "type": typ,
                        "status": "failed",
                        "error": f"fail {typ}",
                    }
                )
            else:
                out.append(
                    {
                        "symbol": t["symbol"],
                        "type": typ,
                        "status": "simulated" if dry_run else "filled",
                        "exec_qty": t["amount_base"],
                        "exec_price": self.price,
                    }
                )
        return out


def _path(name: str) -> Path:
    TMP.mkdir(parents=True, exist_ok=True)
    p = TMP / f"{name}.json"
    if p.exists():
        p.unlink()
    return p


def test_dry_run_open_and_close_records_position():
    path = _path("dry")
    lv, sv = FakeFuturesVenue("okx"), FakeFuturesVenue("bybit")
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=True,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res.ok and res.state == "simulated"
    rows = load_pure_futures_positions(path)
    assert len(rows) == 1 and rows[0]["status"] == "open"
    assert rows[0]["direction"] == "forward"
    assert [t["type"] for t in lv.trades + sv.trades] == ["open_long", "open_short"]

    res2 = close_pure_futures_pair(
        res.position_id,
        dry_run=True,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res2.ok and res2.state == "simulated"
    rows = load_pure_futures_positions(path)
    assert rows[0]["status"] == "closed"


def test_live_open_both_legs_filled():
    path = _path("live")
    lv, sv = FakeFuturesVenue("okx"), FakeFuturesVenue("bybit")
    res = open_pure_futures_pair(
        "ETH",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res.ok and res.state == "filled"
    assert [t["type"] for t in lv.trades] == ["open_long"]
    assert [t["type"] for t in sv.trades] == ["open_short"]
    rows = load_pure_futures_positions(path)
    assert rows[0]["dry_run"] is False
    assert rows[0]["qty"] > 0


def test_close_single_leg_only_touches_that_venue():
    """Single-leg gone scenario: only place close order on surviving leg (ordering on the vanished leg would open a new reverse position)."""
    path = _path("single_leg")
    lv, sv = FakeFuturesVenue("okx"), FakeFuturesVenue("bybit")
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res.ok
    lv.trades.clear()
    sv.trades.clear()

    # long leg force-liquidated → only close short leg
    res2 = close_pure_futures_leg(
        res.position_id,
        "short",
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
        close_reason="emergency: long_leg_gone@okx",
    )
    assert res2.ok and res2.state == "filled"
    assert lv.trades == []  # vanished leg must never receive orders
    assert [t["type"] for t in sv.trades] == ["close_short"]
    rows = load_pure_futures_positions(path)
    assert rows[0]["status"] == "closed"
    assert rows[0]["close_info"]["single_leg"] == "short"


def test_close_single_leg_failure_keeps_position_open():
    path = _path("single_leg_fail")
    lv = FakeFuturesVenue("okx")
    sv = FakeFuturesVenue("bybit", fail_types={"close_short"})
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    res2 = close_pure_futures_leg(
        res.position_id,
        "short",
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert not res2.ok and res2.state == "naked"
    rows = load_pure_futures_positions(path)
    assert rows[0]["status"] == "open"  # left for manual/next-cycle handling


def test_short_leg_fail_rolls_back_long():
    path = _path("rollback_open")
    lv = FakeFuturesVenue("okx")
    sv = FakeFuturesVenue("bybit", fail_types={"open_short"})
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert not res.ok and res.state == "rolled_back"
    assert [t["type"] for t in lv.trades] == ["open_long", "close_long"]
    assert load_pure_futures_positions(path) == []


def test_short_leg_fail_and_rollback_fail_is_naked():
    path = _path("naked_open")
    lv = FakeFuturesVenue("okx", fail_types={"close_long"})
    sv = FakeFuturesVenue("bybit", fail_types={"open_short"})
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert not res.ok and res.state == "naked"


def test_close_long_fail_reopens_short():
    path = _path("rollback_close")
    lv = FakeFuturesVenue("okx")
    sv = FakeFuturesVenue("bybit")
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res.ok
    lv.fail_types.add("close_long")
    res2 = close_pure_futures_pair(
        res.position_id,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert not res2.ok and res2.state == "rolled_back"
    assert [t["type"] for t in sv.trades] == ["open_short", "close_short", "open_short"]
    assert load_pure_futures_positions(path)[0]["status"] == "open"


def test_mark_spread_gate_aborts():
    path = _path("spread_gate")
    lv = FakeFuturesVenue("okx", price=100.0)
    sv = FakeFuturesVenue("bybit", price=103.0)
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=True,
        max_mark_spread_pct=1.0,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert not res.ok and res.state == "aborted"
    assert "mark spread" in res.logs[0]


def _open_live(path: Path) -> tuple:
    lv, sv = FakeFuturesVenue("okx"), FakeFuturesVenue("bybit")
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res.ok
    return lv, sv, res.position_id


def test_rebalance_balanced_is_noop():
    path = _path("rebal_noop")
    lv, sv, pid = _open_live(path)
    res = rebalance_pure_futures_pair(
        pid,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
        long_qty=5.0,
        short_qty=5.0,
    )
    assert res.ok and res.state == "balanced"
    # No extra trades beyond the two opens
    assert [t["type"] for t in lv.trades] == ["open_long"]
    assert [t["type"] for t in sv.trades] == ["open_short"]


def test_rebalance_trims_long_leg():
    path = _path("rebal_trim_long")
    lv, sv, pid = _open_live(path)
    res = rebalance_pure_futures_pair(
        pid,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
        long_qty=5.0,
        short_qty=4.0,
    )
    assert res.ok and res.state == "filled"
    trims = [t for t in lv.trades if t["type"] == "close_long"]
    assert len(trims) == 1
    assert abs(trims[0]["amount_base"] - 1.0) < 1e-9
    pos = load_pure_futures_positions(path)[0]
    assert pos["qty"] == 4.0
    assert pos["long_qty"] == 4.0 and pos["short_qty"] == 4.0
    assert pos["last_rebalance"]["venue"] == "okx"


def test_rebalance_trims_short_leg():
    path = _path("rebal_trim_short")
    lv, sv, pid = _open_live(path)
    res = rebalance_pure_futures_pair(
        pid,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
        long_qty=3.0,
        short_qty=3.5,
    )
    assert res.ok and res.state == "filled"
    trims = [t for t in sv.trades if t["type"] == "close_short"]
    assert len(trims) == 1
    assert abs(trims[0]["amount_base"] - 0.5) < 1e-9
    assert load_pure_futures_positions(path)[0]["qty"] == 3.0


def test_rebalance_trim_failure_aborts():
    path = _path("rebal_fail")
    lv, sv, pid = _open_live(path)
    lv.fail_types.add("close_long")
    res = rebalance_pure_futures_pair(
        pid,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
        long_qty=5.0,
        short_qty=4.0,
    )
    assert not res.ok and res.state == "aborted"
    # Position record untouched on failure
    pos = load_pure_futures_positions(path)[0]
    assert "last_rebalance" not in pos


def test_rebalance_leg_gone_aborts():
    path = _path("rebal_gone")
    lv, sv, pid = _open_live(path)
    res = rebalance_pure_futures_pair(
        pid,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
        long_qty=5.0,
        short_qty=0.0,
    )
    assert not res.ok and res.state == "aborted"


def test_open_aborts_when_margin_insufficient():
    """Both venues have insufficient balance → abort without placing any orders."""
    path = _path("margin_insufficient")
    lv = FakeFuturesVenue("okx", balances={"spot": 0.0, "futures": 100.0})
    sv = FakeFuturesVenue("bybit", balances={"spot": 0.0, "futures": 100.0})
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,  # needs ≥ 525 (1.05x)
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert not res.ok and res.state == "aborted"
    assert lv.trades == [] and sv.trades == []
    assert any("insufficient margin" in log for log in res.logs)


def test_open_transfers_shortfall_from_spot():
    """futures insufficient but spot can cover → transfer shortfall then open normally."""
    path = _path("margin_transfer")
    lv = FakeFuturesVenue("okx", balances={"spot": 1000.0, "futures": 100.0})
    sv = FakeFuturesVenue("bybit", balances={"spot": 1000.0, "futures": 600.0})
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res.ok and res.state == "filled"
    # okx transfers shortfall 525 - 100 = 425; bybit 600 ≥ 525 no transfer needed
    assert len(lv.transfers) == 1
    assert abs(lv.transfers[0][1] - 425.0) < 1e-9
    assert sv.transfers == []


def test_open_margin_includes_capital_buffer():
    """capital_buffer_pct is included in margin requirement."""
    path = _path("margin_buffer")
    # Balance just meets 1.05x but not 1.05x + 10% buffer
    lv = FakeFuturesVenue("okx", balances={"spot": 0.0, "futures": 530.0})
    sv = FakeFuturesVenue("bybit", balances={"spot": 0.0, "futures": 530.0})
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,  # 1.05x = 525 ≤ 530, but + 10% buffer = 575 > 530
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
        capital_buffer_pct=10.0,
    )
    assert not res.ok and res.state == "aborted"
    # Without buffer it can open
    res2 = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res2.ok


def test_open_margin_check_skipped_when_api_fails():
    """Balance API fails → skip check and allow through (don't block trading)."""
    path = _path("margin_api_fail")
    lv = FakeFuturesVenue("okx")
    sv = FakeFuturesVenue("bybit")

    def _boom():
        raise RuntimeError("api down")

    lv.fetch_usdt_account_balances = _boom
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res.ok and res.state == "filled"
    assert any("skipping check" in log for log in res.logs)


def test_close_spread_normal_no_warning():
    """Spread is normal at close (not significantly widened) → no WARN log, normal close."""
    path = _path("close_spread_ok")
    lv = FakeFuturesVenue("okx", price=100.0)
    sv = FakeFuturesVenue("bybit", price=101.0)  # opening spread ~1%
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res.ok

    # Spread has not widened at close (still ~1%)
    res2 = close_pure_futures_pair(
        res.position_id,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
        warn_spread_widen_pct=0.5,
    )
    assert res2.ok and res2.state == "filled"
    assert not any("WARN spread widened" in log for log in res2.logs)
    # Verify close_info contains spread data
    pos = load_pure_futures_positions(path)[0]
    assert pos["status"] == "closed"
    assert "open_mark_spread" in pos["close_info"]
    assert "close_mark_spread" in pos["close_info"]


def test_close_spread_widened_warns():
    """Spread widens beyond threshold → still closes normally, but logs contain WARN."""
    path = _path("close_spread_warn")
    lv = FakeFuturesVenue("okx", price=100.0)
    sv = FakeFuturesVenue("bybit", price=100.5)  # opening spread ~0.5%
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res.ok

    # Simulate spread widening during hold: bybit price jumps
    sv.price = 103.0  # close spread ~3%

    res2 = close_pure_futures_pair(
        res.position_id,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
        warn_spread_widen_pct=0.5,
    )
    assert res2.ok and res2.state == "filled"
    assert any("WARN spread widened" in log for log in res2.logs)
    pos = load_pure_futures_positions(path)[0]
    assert pos["close_info"]["open_mark_spread"] > 0
    assert (
        pos["close_info"]["close_mark_spread"] > pos["close_info"]["open_mark_spread"]
    )


def test_close_no_mark_spread_field_graceful():
    """position record has no mark_spread_pct → no error, graceful degradation."""
    path = _path("close_no_spread")
    lv = FakeFuturesVenue("okx", price=100.0)
    sv = FakeFuturesVenue("bybit", price=100.5)
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    assert res.ok

    # Manually remove mark_spread_pct to simulate legacy data
    import json

    rows = json.loads(path.read_text())
    del rows[0]["mark_spread_pct"]
    path.write_text(json.dumps(rows))

    # Spread widens further, but should not error
    sv.price = 105.0
    res2 = close_pure_futures_pair(
        res.position_id,
        dry_run=False,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
        warn_spread_widen_pct=0.5,
    )
    assert res2.ok and res2.state == "filled"
    assert not any("WARN spread widened" in log for log in res2.logs)


def test_rebalance_dry_run_no_record_change():
    path = _path("rebal_dry")
    lv, sv = FakeFuturesVenue("okx"), FakeFuturesVenue("bybit")
    res = open_pure_futures_pair(
        "BTC",
        "okx",
        "bybit",
        500,
        dry_run=True,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
    )
    res2 = rebalance_pure_futures_pair(
        res.position_id,
        dry_run=True,
        long_venue=lv,
        short_venue=sv,
        positions_path=path,
        long_qty=5.0,
        short_qty=4.0,
    )
    assert res2.ok and res2.state == "simulated"
    pos = load_pure_futures_positions(path)[0]
    assert "last_rebalance" not in pos


# ── Regression tests: venue position matching + verified single-leg close ──


class _PositionsVenue(FakeFuturesVenue):
    """FakeFuturesVenue with a scriptable live positions snapshot.

    A successful non-dry-run close_* order empties the matching positions
    (like a real exchange): verify-after sees a flat account.
    """

    def __init__(self, *a, positions=None, **k):
        super().__init__(*a, **k)
        self.positions = positions or []

    def fetch_futures_positions(self, quote="USDT"):
        return [dict(p) for p in self.positions]

    def execute_trades(self, trades, market, dry_run=True):
        out = super().execute_trades(trades, market, dry_run)
        if not dry_run:
            from execution.pure_futures_executor import _sym_is_base

            for t in trades:
                if str(t.get("type", "")).startswith("close_"):
                    base = str(t.get("symbol", ""))
                    self.positions = [
                        p for p in self.positions
                        if not _sym_is_base(str(p.get("symbol", "")), base)
                    ]
        return out


def test_leg_qty_matcher_no_prefix_collision():
    """A SOLVUSDT position must never be counted for base SOL (review C1)."""
    v = _PositionsVenue(
        "okx",
        positions=[
            {"symbol": "SOLVUSDT", "side": "long", "qty": 50.0},
            {"symbol": "SOLUSDT", "side": "long", "qty": 10.0},
        ],
    )
    from execution.pure_futures_executor import _leg_qty_from_venue

    assert _leg_qty_from_venue(v, "SOL", "long") == 10.0
    assert _leg_qty_from_venue(v, "SOLV", "long") == 50.0
    assert _leg_qty_from_venue(v, "BTC", "long") is None


def _open_real(path: Path):
    lv, sv = FakeFuturesVenue("okx"), FakeFuturesVenue("bybit")
    res = open_pure_futures_pair(
        "BTC", "okx", "bybit", 500, dry_run=False,
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert res.ok and res.state == "filled"
    return res, lv, sv


def test_close_single_leg_uses_venue_qty_and_verifies_flat():
    """Review C2: the venue holds MORE than the ledger → close the venue qty,
    verify flat afterwards, only then mark closed (no orphan residue)."""
    path = _path("single_leg_verify")
    res, lv, sv = _open_real(path)
    pv = _PositionsVenue("bybit", positions=[{"symbol": "BTCUSDT", "side": "short", "qty": 15.0}])
    res2 = close_pure_futures_leg(
        res.position_id, "short",
        long_venue=lv, short_venue=pv, positions_path=path,
    )
    assert res2.ok and res2.state == "filled"
    # venue qty (15) used, not the ledger qty (5 at 500 USD / ~100 price)
    short_close = [t for t in pv.trades if t["type"] == "close_short"]
    assert short_close and short_close[0]["amount_base"] == 15.0
    pos = load_pure_futures_positions(path)[0]
    assert pos["status"] == "closed"
    assert pos["close_info"]["verified"] == "verified_flat"


def test_close_single_leg_venue_already_flat_no_order():
    """Review C2: venue verified flat → mark closed WITHOUT sending an order
    (a reduce-only close on a flat account would only error)."""
    path = _path("single_leg_flat")
    res, lv, sv = _open_real(path)
    pv = _PositionsVenue("bybit", positions=[])
    res2 = close_pure_futures_leg(
        res.position_id, "short",
        long_venue=lv, short_venue=pv, positions_path=path,
    )
    assert res2.ok and res2.state == "filled"
    assert pv.trades == []  # no order sent
    assert load_pure_futures_positions(path)[0]["status"] == "closed"
    assert load_pure_futures_positions(path)[0]["close_info"]["verified"] == "already_flat"


def test_close_single_leg_residual_keeps_position_open():
    """Review C2: order filled but the venue still holds the position
    (verification says NOT flat) → ledger stays open + naked alert."""
    path = _path("single_leg_residual")
    res, lv, sv = _open_real(path)
    pv = _PositionsVenue("bybit", positions=[{"symbol": "BTCUSDT", "side": "short", "qty": 15.0}])

    def fill_but_position_stays(trades, market, dry_run=True):
        # Order fills but the venue position snapshot does not change
        # (simulates ledger-vs-venue drift): verify-after must catch it.
        pv.trades.extend(dict(t, dry_run=dry_run) for t in trades)
        return [
            {
                "symbol": t["symbol"],
                "type": t["type"],
                "status": "filled",
                "exec_qty": t["amount_base"],
                "exec_price": pv.price,
            }
            for t in trades
        ]

    pv.execute_trades = fill_but_position_stays
    res2 = close_pure_futures_leg(
        res.position_id, "short",
        long_venue=lv, short_venue=pv, positions_path=path,
    )
    assert not res2.ok and res2.state == "naked"
    assert load_pure_futures_positions(path)[0]["status"] == "open"
