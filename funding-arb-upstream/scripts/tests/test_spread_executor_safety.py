#!/usr/bin/env python3
"""Safety tests for the spread-convergence executor and venue adapters.

Covers the review's P0 live-execution invariants:
  - reduceOnly on close orders (bybit / aster / bitget)
  - exec_qty / order_status come from the venue, never from the request
  - partial fills are surfaced as "partial", never "filled"
  - close marks the ledger closed ONLY when both venues verify flat
  - partial close keeps the position open with actual remaining legs
  - rollback success requires an independent position check
  - close is refused (fail-closed) when position verification is unavailable
  - already-flat positions self-heal without doomed reduce-only orders
  - price protection rolls back a first leg that filled far worse than the book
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

import venues.aster as aster_mod  # noqa: E402
import venues.bybit as bybit_mod  # noqa: E402
import venues.bitget as bitget_mod  # noqa: E402
from execution.pure_futures_executor import (  # noqa: E402
    _record_position,
    load_pure_futures_positions,
)
from execution.spread_convergence_executor import (  # noqa: E402
    _sym_is_base,
    _verify_leg_qty,
    close_spread_pair,
    open_spread_pair,
)

TMP = Path(tempfile.gettempdir()) / "funding-arb-test-sc-safety"


def _path(name: str) -> Path:
    TMP.mkdir(parents=True, exist_ok=True)
    p = TMP / f"{name}.json"
    if p.exists():
        p.unlink()
    return p


@pytest.fixture(autouse=True)
def _fast_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda s: None)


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


class FakeVenue:
    """Scriptable two-leg venue: order results + live position simulation.

    Successful non-dry-run fills mutate the simulated position state (like the
    real exchange), so post-order position verification sees realistic data.
    """

    def __init__(
        self,
        venue_id: str,
        price: float = 100.0,
        *,
        positions: list[dict] | None = None,
        positions_error: bool = False,
        fail_types: set[str] | None = None,
        order_script: list[dict] | None = None,
    ):
        self.venue_id = venue_id
        self.price = price
        self._positions = list(positions or [])
        self.positions_error = positions_error
        self.fail_types = fail_types or set()
        self.order_script = list(order_script or [])
        self.trades: list[dict] = []
        self.initialized: list[str] = []

    # position verification surface -----------------------------------------
    def fetch_futures_positions(self, quote: str = "USDT"):
        if self.positions_error:
            raise RuntimeError("positions api down")
        return list(self._positions)

    def set_positions(self, positions: list[dict]) -> None:
        self._positions = list(positions)

    def _apply_fill(self, base: str, typ: str, qty: float) -> None:
        """Reflect a successful fill in the simulated position state."""
        if qty <= 0:
            return
        side = "long" if typ in ("open_long", "close_long") else "short"
        delta = qty if typ.startswith("open") else -qty
        for p in self._positions:
            sym_ok = str(p.get("symbol", "")).upper().startswith(base.upper())
            if sym_ok and str(p.get("side", "")).lower() == side:
                new_qty = float(p.get("qty", 0) or 0) + delta
                if new_qty <= 1e-9:
                    self._positions.remove(p)
                else:
                    p["qty"] = new_qty
                return
        if delta > 0:
            self._positions.append(
                {"symbol": f"{base.upper()}USDT", "side": side, "qty": delta}
            )

    # market/rules surface ---------------------------------------------------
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

    def get_futures_ticker(self, pair: str):
        return self.price

    def get_ticker(self, pair: str):
        return self.price

    def initialize_futures_symbol(self, pair: str):
        self.initialized.append(pair)

    def fetch_usdt_account_balances(self):
        return {"spot": 1_000_000.0, "futures": 1_000_000.0}

    # order surface ------------------------------------------------------------
    def execute_trades(self, trades, market, dry_run=True):
        out = []
        for t in trades:
            self.trades.append(dict(t, dry_run=dry_run))
            if self.order_script:
                res = dict(self.order_script.pop(0))
                res.setdefault("symbol", t["symbol"])
                res.setdefault("type", t["type"])
                if not dry_run and res.get("status") in ("filled", "partial"):
                    self._apply_fill(t["symbol"], t["type"], float(res.get("exec_qty") or 0))
                out.append(res)
                continue
            if t["type"] in self.fail_types and not dry_run:
                out.append(
                    {"symbol": t["symbol"], "type": t["type"], "status": "failed",
                     "error": f"fail {t['type']}"}
                )
            else:
                out.append(
                    {"symbol": t["symbol"], "type": t["type"], "status": "filled",
                     "exec_qty": t["amount_base"], "exec_price": self.price}
                )
                if not dry_run:
                    self._apply_fill(t["symbol"], t["type"], float(t["amount_base"]))
        return out


# ── symbol matching ───────────────────────────────────────────────────────────


def test_sym_is_base_formats():
    assert _sym_is_base("WLDUSDT", "WLD")
    assert _sym_is_base("WLD-USDT-SWAP", "WLD")
    assert _sym_is_base("WLD", "WLD")
    assert _sym_is_base("WLD-PERP", "WLD")
    assert not _sym_is_base("WLDXUSDT", "WLD")  # prefix collision
    assert not _sym_is_base("USDTWLD", "WLD")


def test_verify_leg_qty_flat_position_and_unknown():
    v = FakeVenue("bybit", positions=[])
    assert _verify_leg_qty(v, "WLD", "long") == 0.0  # verified flat
    v2 = FakeVenue("bybit", positions=[{"symbol": "WLDUSDT", "side": "long", "qty": 3.5}])
    assert _verify_leg_qty(v2, "WLD", "long") == 3.5
    v3 = FakeVenue("bybit", positions_error=True)
    assert _verify_leg_qty(v3, "WLD", "long") is None  # unknown


# ── bybit adapter: reduceOnly + real fill data ────────────────────────────────


class _BybitApiSpy:
    def __init__(self, *, order_status="Filled", cum_exec_qty=None):
        self.calls: list[tuple[str, str, dict]] = []
        self.order_status = order_status
        self.cum_exec_qty = cum_exec_qty

    def __call__(self, method: str, path: str, body=None, params=None, signed=False, timeout=None):
        self.calls.append((method, path, body or params or {}))
        if path == "/v5/order/create":
            return {"result": {"orderId": "oid-1"}}
        if path == "/v5/order/realtime":
            return {
                "result": {
                    "list": [
                        {
                            "orderId": "oid-1",
                            "orderStatus": self.order_status,
                            "cumExecQty": self.cum_exec_qty,
                            "avgPrice": "100.1",
                            "cumExecValue": "1001",
                            "cumExecFee": "0.55",
                        }
                    ]
                }
            }
        return {}


def test_bybit_close_order_sends_reduce_only(monkeypatch):
    spy = _BybitApiSpy(order_status="Filled", cum_exec_qty="10")
    monkeypatch.setattr(bybit_mod, "_api_call", spy)
    v = bybit_mod.BybitSpotVenue()
    ok, detail = v.place_futures_order("WLDUSDT", "close_long", 10.0, 3, ref_price=100.0)
    assert ok and detail["status"] == "filled"
    create_body = next(b for m, p, b in spy.calls if p == "/v5/order/create")
    assert create_body["reduceOnly"] is True
    assert create_body["side"] == "Sell"
    assert create_body["positionIdx"] == 0
    # open order must NOT carry reduceOnly
    spy2 = _BybitApiSpy(order_status="Filled", cum_exec_qty="10")
    monkeypatch.setattr(bybit_mod, "_api_call", spy2)
    ok2, _ = bybit_mod.BybitSpotVenue().place_futures_order("WLDUSDT", "open_long", 10.0, 3)
    assert ok2
    body2 = next(b for m, p, b in spy2.calls if p == "/v5/order/create")
    assert "reduceOnly" not in body2


def test_bybit_reports_real_fill_not_requested(monkeypatch):
    spy = _BybitApiSpy(order_status="Filled", cum_exec_qty="7.5")
    monkeypatch.setattr(bybit_mod, "_api_call", spy)
    v = bybit_mod.BybitSpotVenue()
    ok, detail = v.place_futures_order("WLDUSDT", "open_long", 10.0, 3, ref_price=100.0)
    assert ok
    assert detail["exec_qty"] == 7.5  # ACTUAL, not the requested 10
    assert detail["order_status"] == "Filled"
    assert detail["exec_price"] == 100.1
    assert detail["fee"] == 0.55


def test_bybit_partial_fill_is_partial(monkeypatch):
    spy = _BybitApiSpy(order_status="PartiallyFilledCanceled", cum_exec_qty="4")
    monkeypatch.setattr(bybit_mod, "_api_call", spy)
    v = bybit_mod.BybitSpotVenue()
    ok, detail = v.place_futures_order("WLDUSDT", "open_long", 10.0, 3, ref_price=100.0)
    assert ok  # there IS a fill
    assert detail["status"] == "partial"
    assert detail["exec_qty"] == 4.0


def test_bybit_rejected_is_failure(monkeypatch):
    spy = _BybitApiSpy(order_status="Rejected", cum_exec_qty="0")
    monkeypatch.setattr(bybit_mod, "_api_call", spy)
    v = bybit_mod.BybitSpotVenue()
    ok, detail = v.place_futures_order("WLDUSDT", "open_long", 10.0, 3, ref_price=100.0)
    assert not ok
    assert "error" in detail


def test_bybit_non_terminal_is_unknown(monkeypatch):
    spy = _BybitApiSpy(order_status="New", cum_exec_qty="0")
    monkeypatch.setattr(bybit_mod, "_api_call", spy)
    v = bybit_mod.BybitSpotVenue()
    ok, detail = v.place_futures_order("WLDUSDT", "open_long", 10.0, 3, ref_price=100.0)
    assert not ok
    assert detail["order_status"] == "unknown"  # never "filled"


def test_bybit_submit_error_still_resolves_order(monkeypatch):
    """API timeout after acceptance → the order must be found via orderLinkId."""
    calls: list[tuple[str, str]] = []

    def flaky(method, path, body=None, params=None, signed=False, timeout=None):
        calls.append((method, path))
        if path == "/v5/order/create":
            raise RuntimeError("timeout")
        if path == "/v5/order/realtime":
            return {
                "result": {"list": [{
                    "orderId": "oid-9", "orderStatus": "Filled",
                    "cumExecQty": "10", "avgPrice": "100",
                    "cumExecValue": "1000", "cumExecFee": "0.5",
                }]}
            }
        return {}

    monkeypatch.setattr(bybit_mod, "_api_call", flaky)
    v = bybit_mod.BybitSpotVenue()
    ok, detail = v.place_futures_order("WLDUSDT", "open_long", 10.0, 3, ref_price=100.0)
    assert ok and detail["exec_qty"] == 10.0
    assert ("GET", "/v5/order/realtime") in calls


# ── aster / bitget adapters ───────────────────────────────────────────────────


def test_aster_close_sends_reduce_only_and_confirms_fill(monkeypatch):
    calls: list[tuple[str, str, dict]] = []

    def fake(method, path, params=None, signed=False, timeout=None):
        calls.append((method, path, params or {}))
        if path == "/fapi/v1/order" and method == "GET":
            return {"status": "FILLED", "executedQty": "10", "avgPrice": "100"}
        return {"orderId": 1, "status": "NEW", "executedQty": "0"}

    monkeypatch.setattr(aster_mod, "_api_call", fake)
    v = aster_mod.AsterVenue() if hasattr(aster_mod, "AsterVenue") else None
    if v is None:  # class name discovery fallback
        cls = next(
            getattr(aster_mod, n) for n in dir(aster_mod)
            if isinstance(getattr(aster_mod, n), type)
            and hasattr(getattr(aster_mod, n), "place_futures_order")
        )
        v = cls()
    ok, detail = v.place_futures_order(
        "WLDUSDT", "SELL", 10.0, 3, ref_price=100.0, reduce_only=True
    )
    assert ok and detail["status"] == "filled" and detail["exec_qty"] == 10.0
    post = [prm for m, pth, prm in calls if m == "POST" and pth == "/fapi/v1/order"]
    assert post and post[0].get("reduceOnly") == "true"


def test_bitget_close_order_body_uses_buy_sell_and_reduce_only(monkeypatch):
    captured: dict[str, dict] = {}

    def fake(method, path, body=None, params=None, signed=False, timeout=None):
        if path == "/api/v2/mix/order/place-order":
            captured["body"] = body or {}
            return {"code": "00000", "data": {"orderId": "o1"}}
        if path == "/api/v2/mix/order/detail":
            return {"data": {"status": "filled", "fillPrice": "100",
                             "fillQuantity": "10"}}
        return {}

    monkeypatch.setattr(bitget_mod, "_api_call", fake)
    cls = next(
        getattr(bitget_mod, n) for n in dir(bitget_mod)
        if isinstance(getattr(bitget_mod, n), type)
        and hasattr(getattr(bitget_mod, n), "place_futures_order")
    )
    v = cls()
    ok, detail = v.place_futures_order("WLDUSDT", "close_short", 10.0, 3, ref_price=100.0)
    assert ok and detail["status"] == "filled" and detail["exec_qty"] == 10.0
    b = captured["body"]
    assert b["side"] == "buy"  # close_short = buy
    assert b["reduceOnly"] is True
    # open_short: sell, no reduceOnly
    ok2, _ = v.place_futures_order("WLDUSDT", "open_short", 10.0, 3, ref_price=100.0)
    assert ok2
    assert captured["body"]["side"] == "sell"
    assert "reduceOnly" not in captured["body"]


# ── executor: verified close / partial / rollback / protection ────────────────


def _record_open(path: Path, qty: float = 10.0) -> str:
    pos_id = "sc-WLD-test-1"
    _record_position(
        {
            "id": pos_id,
            "status": "open",
            "strategy": "spread_convergence",
            "mode": "real",
            "dry_run": False,
            "base": "WLD",
            "direction": "forward",
            "quote": "USDT",
            "long_venue": "aster",
            "short_venue": "bybit",
            "qty": qty,
            "long_qty": qty,
            "short_qty": qty,
            "long_price": 100.0,
            "short_price": 100.5,
            "trade_usd": 1000.0,
            "entry_spread_pct": 0.5,
            "opened_at": int(time.time() * 1000),
        },
        path,
    )
    return pos_id


def test_close_verified_flat_marks_closed():
    path = _path("close-ok")
    pos_id = _record_open(path)
    lv = FakeVenue("aster", price=100.0, positions=[{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}])
    sv = FakeVenue("bybit", price=100.5, positions=[{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}])
    res = close_spread_pair(
        pos_id, mode="real", long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert res.ok and res.state == "filled"
    rows = load_pure_futures_positions(path)
    assert rows[0]["status"] == "closed"
    assert rows[0]["close_info"]["verified"] is True
    assert lv._positions == [] and sv._positions == []  # actually flat on "exchange"
    types = [(v.venue_id, t["type"]) for v in (lv, sv) for t in v.trades]
    assert ("bybit", "close_short") in types and ("aster", "close_long") in types


def test_close_refused_when_verification_unavailable():
    path = _path("close-unverified")
    pos_id = _record_open(path)
    lv = FakeVenue("aster", positions_error=True)
    sv = FakeVenue("bybit", positions=[])
    res = close_spread_pair(
        pos_id, mode="real", long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert not res.ok and res.state == "unknown"
    assert lv.trades == [] and sv.trades == []  # fail-closed: no orders at all
    rows = load_pure_futures_positions(path)
    assert rows[0]["status"] == "open"
    assert rows[0]["state"] == "close_unverified"


def test_close_partial_keeps_position_open_with_actual_legs():
    """Close orders fill only half on both venues → 5/5 remain → partial."""
    path = _path("close-partial")
    pos_id = _record_open(path)
    lv = FakeVenue("aster", price=100.0, positions=[{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}])
    sv = FakeVenue("bybit", price=100.5, positions=[{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}])
    # close orders execute but only half the size fills (partial)
    lv.order_script = [{"status": "partial", "exec_qty": 5.0, "exec_price": 100.0}]
    sv.order_script = [{"status": "partial", "exec_qty": 5.0, "exec_price": 100.5}]
    res = close_spread_pair(
        pos_id, mode="real", long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert not res.ok and res.state == "partial"
    rows = load_pure_futures_positions(path)
    assert rows[0]["status"] == "open"
    assert rows[0]["long_qty"] == 5.0 and rows[0]["short_qty"] == 5.0


def test_close_short_stuck_leaves_net_short_rehedged_with_long():
    """Long closes fully, short close fails → net short → re-open LONG verified."""
    path = _path("close-rehedge")
    pos_id = _record_open(path)
    lv = FakeVenue("aster", price=100.0, positions=[{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}])
    sv = FakeVenue("bybit", price=100.5, positions=[{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}])
    sv.order_script = [
        {"status": "failed", "error": "rejected"}  # close_short fails
    ]
    res = close_spread_pair(
        pos_id, mode="real", long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert not res.ok and res.state == "rolled_back"
    rows = load_pure_futures_positions(path)
    assert rows[0]["status"] == "open"
    assert rows[0]["state"] == "hedged"
    assert rows[0]["long_qty"] == 10.0 and rows[0]["short_qty"] == 10.0
    # re-hedge must be an open_long (net short position needs a long leg)
    rehedge = [t for t in lv.trades if t["type"] == "open_long"]
    assert rehedge and rehedge[0]["amount_base"] == 10.0


def test_already_flat_self_heals_without_orders():
    path = _path("close-flat")
    pos_id = _record_open(path)
    lv = FakeVenue("aster", positions=[])
    sv = FakeVenue("bybit", positions=[])
    res = close_spread_pair(
        pos_id, mode="real", long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert res.ok and res.state == "filled"
    assert lv.trades == [] and sv.trades == []
    assert load_pure_futures_positions(path)[0]["status"] == "closed"


def test_open_short_fails_rollback_verified_flat():
    path = _path("open-rollback")
    lv = FakeVenue("aster", price=100.0, positions=[])
    sv = FakeVenue("bybit", price=100.5, positions=[], fail_types={"open_short"})
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert not res.ok and res.state == "rolled_back"
    assert not load_pure_futures_positions(path)  # nothing recorded
    assert [t["type"] for t in lv.trades] == ["open_long", "close_long"]


class StickyCloseVenue(FakeVenue):
    """Simulates a delayed exchange state: close_long 'fills' per the order
    reply, but the position API keeps reporting the position."""

    def _apply_fill(self, base: str, typ: str, qty: float) -> None:
        if typ == "close_long":
            return  # the position persists despite the order result
        super()._apply_fill(base, typ, qty)


def test_open_rollback_order_filled_but_position_remains_is_naked():
    path = _path("open-naked")
    lv = StickyCloseVenue("aster", price=100.0, positions=[])
    sv = FakeVenue("bybit", price=100.5, positions=[], fail_types={"open_short"})
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert not res.ok and res.state == "naked"
    assert not load_pure_futures_positions(path)
    # rollback was sent AND the leftover was detected via the positions API
    assert [t["type"] for t in lv.trades] == ["open_long", "close_long"]
    assert lv._positions and lv._positions[0]["qty"] == 10.0


def test_open_price_protection_rolls_back_terrible_fill():
    path = _path("open-price-prot")
    lv = FakeVenue("aster", price=100.0, positions=[])
    sv = FakeVenue("bybit", price=100.5, positions=[])
    # long fills at 105 — 4.8% above the worst book level 100.2 (max dev 0.5%)
    lv.order_script = [{"status": "filled", "exec_qty": 10.0, "exec_price": 105.0}]
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert not res.ok and res.state == "rolled_back"
    assert [t["type"] for t in lv.trades] == ["open_long", "close_long"]
    assert sv.trades == []  # second leg never opened


def test_open_long_reports_failure_but_venue_holds_position():
    """Order result says failed, positions API says filled → resolve as partial."""
    path = _path("open-late-fill")
    lv = FakeVenue(
        "aster", price=100.0,
        positions=[{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}],
    )
    lv.order_script = [{"status": "failed", "error": "timeout"}]
    sv = FakeVenue("bybit", price=100.5, positions=[])
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert res.ok and res.state == "filled"
    rows = load_pure_futures_positions(path)
    assert rows[0]["status"] == "open"
    assert rows[0]["long_qty"] == 10.0
    # the second leg MUST have been sent (position resolved as filled)
    assert [t["type"] for t in sv.trades] == ["open_short"]


def test_open_short_fails_and_verification_unavailable_is_unknown():
    path = _path("open-unknown")
    lv = FakeVenue("aster", price=100.0, positions=[])
    sv = FakeVenue("bybit", price=100.5, positions_error=True, fail_types={"open_short"})
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert not res.ok and res.state == "unknown"
    assert not load_pure_futures_positions(path)  # no ledger record for UNKNOWN
    assert [t["type"] for t in lv.trades] == ["open_long"]  # NO blind rollback


def test_open_partial_short_rebalances_and_records():
    path = _path("open-partial")
    lv = FakeVenue("aster", price=100.0, positions=[])
    sv = FakeVenue("bybit", price=100.5, positions=[])
    sv.order_script = [{"status": "partial", "exec_qty": 4.0, "exec_price": 100.5}]
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert res.ok and res.state == "filled"
    rows = load_pure_futures_positions(path)
    # rebalance trimmed the oversized long leg to the actual short fill
    assert rows[0]["short_qty"] == 4.0
    assert rows[0]["long_qty"] == 4.0
    assert rows[0]["partial_legs"] is True
    assert rows[0]["state"] == "hedged"
    trim = [t for t in lv.trades if t["type"] == "close_long"]
    assert trim and trim[0]["amount_base"] == 6.0


def test_hedge_reprojection_runs_even_when_first_leg_is_clean(monkeypatch):
    """Gate 2 must run ALWAYS, not only when the first leg slipped (review C3).

    The expensive venue's bids can collapse during the ~1s between signal and
    hedge; with a clean first fill the old code hedged blind. Now a re-projected
    gross spread ≤ 0 rolls the first leg back and the hedge order is never sent.
    """
    path = _path("open-gate2-clean-first-leg")
    lv = FakeVenue("aster", price=100.0, positions=[])
    sv = FakeVenue("bybit", price=100.5, positions=[])
    import market.spread_signal as spread_signal

    def collapsed_books(venues, base, quote="USDT", limit=50):
        # Short venue bids collapsed far below the long fill price (100.0)
        # → projected hedge gross ≈ -99.5% → must abort the hedge.
        return {
            v: {
                "book": {"bids": [[0.5, 100.0]], "asks": [[0.51, 100.0]]},
                "fetched_at_ms": 0, "source": "ws", "exchange_ts": 0,
            }
            for v in venues
        }

    monkeypatch.setattr(spread_signal, "fetch_books", collapsed_books)
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert not res.ok and res.state == "rolled_back"
    assert sv.trades == []  # hedge order never sent
    # the open long leg was rolled back
    assert any(t["type"] == "close_long" for t in lv.trades)
    assert not load_pure_futures_positions(path)  # nothing recorded for a rollback
