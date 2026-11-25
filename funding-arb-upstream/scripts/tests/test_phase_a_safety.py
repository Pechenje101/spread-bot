#!/usr/bin/env python3
"""Phase A safety tests (deep-review §10 Phase A).

Covers the fixes taken into work from the project review:
  1. Live-ready venue allowlist (P0.1/Phase A-1, A-2):
     real-mode opens are blocked for venues without the proven safety
     contract; demo stays available.
  2. CrossVenueResult.ok after _reconcile() (P1.1): naked/skewed/unverified
     reconcile outcomes must return ok=False, never an unconditional success.
  3. Bitget reduceOnly through the REAL execute_trades() path (P1.5).
  4. dYdX reduce-only close (P0.2) + acceptance ≠ fill (P0.1).
  5. OKX reduceOnly close + real fill classification (P0.3):
     zero-fill / nonterminal / unknown states are never "filled".
  6. Binance fill confirmation via order polling (P1.4).
  7. Position API semantics (P1.6): adapter errors RAISE (unknown),
     they are never swallowed into [] (= verified flat).
  8. Legacy pure-futures real-mode block (P0.4 / Phase A-7).
  9. Scanner routes import cleanly on modern FastAPI (no Query(enum=...)).
 10. Cash-and-carry legacy contour: REAL mode restricted to the same
     live-ready venue allowlist (Phase A-2 completeness); demo unaffected.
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

import pytest  # noqa: E402  (double import guard for path juggling)

import venues.bitget as bitget_mod  # noqa: E402
import venues.binance as binance_mod  # noqa: E402
import venues.dydx as dydx_mod  # noqa: E402
import venues.edgex as edgex_mod  # noqa: E402
import venues.hyperliquid as hl_mod  # noqa: E402
import venues.lighter as lighter_mod  # noqa: E402
import venues.okx as okx_mod  # noqa: E402
from core.trading_mode import (  # noqa: E402
    LIVE_READY_VENUES,
    LIVE_VENUE_OVERRIDE_ENV,
    assert_live_ready_venues,
    assert_not_real_mode,
    assert_real_mode_ready,
    live_venue_override_enabled,
    non_live_ready_venues,
)
from execution.pure_futures_executor import (  # noqa: E402
    _record_position,
    load_pure_futures_positions,
)
from execution.spread_convergence_executor import (  # noqa: E402
    open_spread_pair,
)
import execution.spread_convergence_executor as sc_exec  # noqa: E402

TMP = Path(tempfile.gettempdir()) / "funding-arb-test-phase-a"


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
    """Real-mode executor tests write intents — keep them out of the live journal."""
    import execution.intent_journal as ij

    monkeypatch.setattr(ij, "_journal_file", _path("intents-a"))
    yield


# ── 1. Live-ready venue allowlist ─────────────────────────────────────────────


def test_allowlist_membership():
    assert {"aster", "bybit", "bitget"} <= LIVE_READY_VENUES
    assert "okx" not in LIVE_READY_VENUES
    assert "binance" not in LIVE_READY_VENUES
    assert "dydx" not in LIVE_READY_VENUES
    assert "hyperliquid" not in LIVE_READY_VENUES
    assert "lighter" not in LIVE_READY_VENUES
    assert "edgex" not in LIVE_READY_VENUES


def test_assert_live_ready_venues_blocks_and_allows():
    assert non_live_ready_venues(["aster", "bybit"]) == []
    assert non_live_ready_venues(["okx", "dydx"]) == ["okx", "dydx"]
    # safe pair passes
    assert_live_ready_venues(["aster", "bybit"])
    # unsafe venue → SystemExit with a clear message
    with pytest.raises(SystemExit) as ei:
        assert_live_ready_venues(["okx", "bybit"], context="test")
    assert "okx" in str(ei.value)
    # case/whitespace tolerant
    assert non_live_ready_venues([" OKX "]) == ["okx"]


def test_allowlist_operator_override(monkeypatch):
    monkeypatch.setenv(LIVE_VENUE_OVERRIDE_ENV, "1")
    # explicit override lets an operator proceed at their own risk
    assert_live_ready_venues(["dydx"], context="test")
    monkeypatch.delenv(LIVE_VENUE_OVERRIDE_ENV, raising=False)
    with pytest.raises(SystemExit):
        assert_live_ready_venues(["dydx"], context="test")


def test_real_mode_config_blocked_for_unsafe_venues(monkeypatch):
    monkeypatch.setenv("BYBIT_API_KEY", "k")
    monkeypatch.setenv("BYBIT_SECRET_KEY", "s")
    monkeypatch.setenv("OKX_API_KEY", "k")
    monkeypatch.setenv("OKX_SECRET_KEY", "s")
    monkeypatch.setenv("OKX_PASSPHRASE", "p")
    cfg = {"mode": "real", "spreadConvergence": {"venues": ["okx", "bybit"]}}
    with pytest.raises(SystemExit) as ei:
        assert_real_mode_ready(cfg)
    assert "okx" in str(ei.value)
    # aster+bybit config passes the venue gate (interactive confirm may still
    # pause in a tty — tests are not a tty)
    cfg2 = {"mode": "real", "spreadConvergence": {"venues": ["aster", "bybit"]}}
    monkeypatch.setenv("ASTER_API_KEY", "k")
    monkeypatch.setenv("ASTER_API_SECRET", "s")
    assert_real_mode_ready(cfg2)


def test_executor_open_refuses_unsafe_venue_in_real_mode(monkeypatch):
    """Defense in depth: the executor itself refuses real opens on unsafe venues."""
    monkeypatch.setenv(LIVE_VENUE_OVERRIDE_ENV, "")
    with pytest.raises(SystemExit):
        open_spread_pair(
            "WLD",
            "okx",
            "bybit",
            trade_usd=100.0,
            dry_run=False,
            mode="real",
            positions_path=_path("gate_positions"),
            config={},
        )


# ── executor test doubles (same shape as test_spread_executor_safety) ────────


class FakeVenue:
    def __init__(
        self,
        venue_id: str,
        price: float = 100.0,
        *,
        positions: list[dict] | None = None,
        order_script: list[dict] | None = None,
    ):
        self.venue_id = venue_id
        self.price = price
        self._positions = list(positions or [])
        self.order_script = list(order_script or [])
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
            self._positions.append(
                {"symbol": f"{base.upper()}USDT", "side": side, "qty": delta}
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
            if self.order_script:
                res = dict(self.order_script.pop(0))
                res.setdefault("symbol", t["symbol"])
                res.setdefault("type", t["type"])
                if not dry_run and res.get("status") in ("filled", "partial"):
                    self._apply_fill(t["symbol"], t["type"], float(res.get("exec_qty") or 0))
                out.append(res)
                continue
            out.append(
                {
                    "symbol": t["symbol"],
                    "type": t["type"],
                    "status": "filled",
                    "exec_qty": t["amount_base"],
                    "exec_price": self.price,
                }
            )
            if not dry_run:
                self._apply_fill(t["symbol"], t["type"], float(t["amount_base"]))
        return out


class _RB:
    """No-op rebalance result: the trim order 'fails', legs keep their sizes."""

    executed: list = []
    logs: list = ["rebalance failed (test)"]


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


# ── 2. _reconcile outcome propagates to CrossVenueResult.ok (P1.1) ───────────


def test_open_returns_ok_false_when_reconcile_skewed(monkeypatch):
    """Long fills 10, short fills 6, rebalance fails → skewed + ok=False."""
    lv = FakeVenue("aster", positions=[])
    sv = FakeVenue("bybit", positions=[], order_script=[
        {"status": "partial", "exec_qty": 6.0, "exec_price": 100.5},
    ])
    # no-op rebalance: the trim order "fails", legs stay 10/6
    class _RB:
        executed: list = []
        logs: list = ["rebalance failed (test)"]

    monkeypatch.setattr(sc_exec, "rebalance_pure_futures_pair", lambda *a, **k: _RB())
    positions_path = _path("recon_skew")
    res = open_spread_pair(
        "WLD", "aster", "bybit", trade_usd=1000.0,
        dry_run=False, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        positions_path=positions_path, config={},
        long_venue=lv, short_venue=sv,
    )
    assert res.ok is False
    assert res.state == "skewed"
    # ledger reflects the emergency state too
    pos = next(p for p in load_pure_futures_positions(positions_path) if p["id"] == res.position_id)
    assert pos["state"] == "skewed"


def test_open_returns_ok_false_when_reconcile_naked(monkeypatch):
    """Legs fill 10/6, the trim order does nothing, and the SHORT venue reports
    zero position at verification time → naked + ok=False (P1.1)."""
    lv = FakeVenue("aster", positions=[])
    sv = FakeVenue("bybit", positions=[], order_script=[
        {"status": "partial", "exec_qty": 6.0, "exec_price": 100.5},
    ])
    monkeypatch.setattr(sc_exec, "rebalance_pure_futures_pair", lambda *a, **k: _RB())
    positions_path = _path("recon_naked")

    holder = {"armed": False}

    def _short_positions(quote: str = "USDT"):
        # once reconciliation starts, the short venue reports flat despite the
        # 6.0 partial fill its own order reply claimed
        return [] if holder["armed"] else sv._positions

    sv.fetch_futures_positions = _short_positions

    orig_exec = sv.execute_trades

    def _exec(trades, market, dry_run):
        out = orig_exec(trades, market, dry_run)
        holder["armed"] = True
        return out

    sv.execute_trades = _exec

    res = open_spread_pair(
        "WLD", "aster", "bybit", trade_usd=1000.0,
        dry_run=False, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        positions_path=positions_path, config={},
        long_venue=lv, short_venue=sv,
    )
    assert res.ok is False
    assert res.state == "naked"
    pos = next(p for p in load_pure_futures_positions(positions_path) if p["id"] == res.position_id)
    assert pos["state"] == "naked"


def test_open_returns_ok_true_when_reconcile_hedged():
    """Both legs fill equally → hedged + ok=True (the only ok=True case)."""
    lv = FakeVenue("aster", positions=[])
    sv = FakeVenue("bybit", positions=[])
    positions_path = _path("recon_hedged")
    res = open_spread_pair(
        "WLD", "aster", "bybit", trade_usd=1000.0,
        dry_run=False, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        positions_path=positions_path, config={},
        long_venue=lv, short_venue=sv,
    )
    assert res.ok is True
    assert res.state == "filled"


# ── 3. Bitget reduceOnly via the real execute_trades() path (P1.5) ────────────


class _BitgetApiSpy:
    def __init__(self, *, detail_status="filled", fill_qty="10"):
        self.calls: list[tuple[str, str, dict]] = []
        self.detail_status = detail_status
        self.fill_qty = fill_qty

    def __call__(self, method: str, path: str, body=None, params=None, signed=False, timeout=None):
        self.calls.append((method, path, body or params or {}))
        if path == "/api/v2/mix/order/place-order":
            return {"code": "00000", "data": {"orderId": "oid-1"}}
        if path == "/api/v2/mix/order/detail":
            return {
                "code": "00000",
                "data": {
                    "status": self.detail_status,
                    "fillPrice": "100.1",
                    "fillQuantity": self.fill_qty,
                },
            }
        return {"code": "00000", "data": {}}


def _bitget_market() -> dict[str, dict[str, Any]]:
    return {
        "WLDUSDT": {
            "pair": "WLDUSDT",
            "price": 100.0,
            "quantity_precision": 3,
            "quote_precision": 2,
        }
    }


def test_bitget_execute_trades_close_sends_reduce_only(monkeypatch):
    """P1.5: the PUBLIC execute path (not just the helper) must send reduceOnly."""
    spy = _BitgetApiSpy(detail_status="filled", fill_qty="10")
    monkeypatch.setattr(bitget_mod, "_api_call", spy)
    v = bitget_mod.BitgetSpotVenue()
    close_trade = {
        "symbol": "WLDUSDT",
        "type": "close_long",
        "amount_base": 10.0,
        "amount_usdt": 1000.0,
    }
    res = v.execute_trades([close_trade], _bitget_market(), dry_run=False)
    assert res[0]["status"] == "filled"
    place_body = next(b for m, p, b in spy.calls if p == "/api/v2/mix/order/place-order")
    assert place_body["reduceOnly"] is True  # ← the actual API body
    assert place_body["side"] == "sell"


def test_bitget_execute_trades_open_has_no_reduce_only(monkeypatch):
    spy = _BitgetApiSpy(detail_status="filled", fill_qty="10")
    monkeypatch.setattr(bitget_mod, "_api_call", spy)
    v = bitget_mod.BitgetSpotVenue()
    open_trade = {
        "symbol": "WLDUSDT",
        "type": "open_long",
        "amount_base": 10.0,
        "amount_usdt": 1000.0,
    }
    res = v.execute_trades([open_trade], _bitget_market(), dry_run=False)
    assert res[0]["status"] == "filled"
    place_body = next(b for m, p, b in spy.calls if p == "/api/v2/mix/order/place-order")
    assert "reduceOnly" not in place_body


def test_bitget_execute_trades_partial_never_filled(monkeypatch):
    spy = _BitgetApiSpy(detail_status="filled_partial", fill_qty="4")
    monkeypatch.setattr(bitget_mod, "_api_call", spy)
    v = bitget_mod.BitgetSpotVenue()
    trade = {"symbol": "WLDUSDT", "type": "open_short", "amount_base": 10.0}
    res = v.execute_trades([trade], _bitget_market(), dry_run=False)
    assert res[0]["status"] == "partial"
    assert float(res[0]["exec_qty"]) == 4.0


# ── 4. dYdX: reduce-only close + acceptance ≠ fill (P0.2 / P0.1) ─────────────


def _DydxFakeWallet():
    from types import SimpleNamespace

    return SimpleNamespace(address="0xabc")


class _DydxFakeVenue(dydx_mod.DydxVenue):
    def __init__(self):  # skip SDK init
        self.venue_id = "dydx"
        self._indexer = None
        self._subaccount = 0

    def _ensure_wallet(self):
        return _DydxFakeWallet(), object()

    def _indexer_lazy(self):
        from types import SimpleNamespace

        return SimpleNamespace(
            account=SimpleNamespace(
                get_subaccount_perpetual_positions=lambda *a, **k: None
            )
        )

    def _meta_map(self):
        return {
            "WLD": {
                "ticker": "WLD-USD",
                "step_size": "0.1",
                "tick_size": "0.01",
            }
        }


def _dydx_post(*, status: str) -> dict[str, Any]:
    return {"order_id": "oid-x", "tx_hash": "0xf00d", "latency_ms": 5}


def test_dydx_close_passes_reduce_only_true(monkeypatch):
    captured: dict[str, Any] = {}

    def _fake_submit(**kwargs):
        captured.update(kwargs)
        return {"order_id": "oid-1", "tx_hash": "0xdead", "latency_ms": 5}

    monkeypatch.setattr(dydx_mod, "_live_enabled", lambda: True)
    monkeypatch.setattr(dydx_mod, "_submit_market_order", lambda **kw: _fake_submit(**kw))
    v = _DydxFakeVenue()
    close_trade = {"symbol": "WLDUSDT", "type": "close_long", "amount_base": 5.0}
    res = v.execute_trades([close_trade], {"WLDUSDT": {"pair": "WLDUSDT", "price": 100.0}}, dry_run=False)
    assert captured.get("reduce_only") is True  # P0.2
    # P0.1: acceptance is recorded as UNKNOWN, never as a fill
    assert res[0]["status"] == "unknown"
    assert res[0].get("exec_qty") is None
    assert res[0].get("requested_qty") == 5.0


def test_dydx_open_keeps_reduce_only_false(monkeypatch):
    captured: dict[str, Any] = {}

    def _fake_submit(**kwargs):
        captured.update(kwargs)
        return {"order_id": "oid-2", "tx_hash": "0xbeef", "latency_ms": 5}

    monkeypatch.setattr(dydx_mod, "_live_enabled", lambda: True)
    monkeypatch.setattr(dydx_mod, "_submit_market_order", lambda **kw: _fake_submit(**kw))
    v = _DydxFakeVenue()
    open_trade = {"symbol": "WLDUSDT", "type": "open_long", "amount_base": 5.0}
    v.execute_trades([open_trade], {"WLDUSDT": {"pair": "WLDUSDT", "price": 100.0}}, dry_run=False)
    assert captured.get("reduce_only") is False


# ── 5. OKX: reduceOnly close + honest fill states (P0.3) ─────────────────────


class _OkxApiSpy:
    def __init__(self, *, order_state="filled", fill_sz="10"):
        self.calls: list[tuple[str, str, dict]] = []
        self.order_state = order_state
        self.fill_sz = fill_sz

    def __call__(self, method: str, path: str, body=None, params=None, signed=False, timeout=None):
        self.calls.append((method, path, body or params or {}))
        if method == "POST" and path == "/api/v5/trade/order":
            return {"data": [{"ordId": "oid-1", "sCode": "0", "sMsg": ""}]}
        if method == "GET" and path == "/api/v5/trade/order":
            return {
                "data": [
                    {"state": self.order_state, "avgPx": "100.2", "accFillSz": self.fill_sz}
                ]
            }
        return {"data": []}


def _okx_market() -> dict[str, dict[str, Any]]:
    return {
        "WLDUSDT": {
            "pair": "WLD-USDT-SWAP",
            "price": 100.0,
            "quantity_precision": 3,
            "quote_precision": 2,
        }
    }


def test_okx_close_sends_reduce_only_and_classifies_fill(monkeypatch):
    spy = _OkxApiSpy(order_state="filled", fill_sz="10")
    monkeypatch.setattr(okx_mod, "_api_call", spy)
    v = okx_mod.OkxSpotVenue()
    trade = {"symbol": "WLDUSDT", "type": "close_long", "amount_base": 10.0}
    res = v.execute_trades([trade], _okx_market(), dry_run=False)
    body = next(b for m, p, b in spy.calls if m == "POST" and p == "/api/v5/trade/order")
    assert body["reduceOnly"] == "true"  # P0.3: close is reduce-only
    assert res[0]["status"] == "filled"
    assert float(res[0]["exec_qty"]) == 10.0


def test_okx_zero_fill_is_never_filled(monkeypatch):
    spy = _OkxApiSpy(order_state="filled", fill_sz="0")
    monkeypatch.setattr(okx_mod, "_api_call", spy)
    v = okx_mod.OkxSpotVenue()
    trade = {"symbol": "WLDUSDT", "type": "open_long", "amount_base": 10.0}
    res = v.execute_trades([trade], _okx_market(), dry_run=False)
    # "filled" state with zero fill → failure, never a phantom fill
    assert res[0]["status"] != "filled"
    assert res[0]["status"] == "failed"


def test_okx_nonterminal_state_is_unknown(monkeypatch):
    spy = _OkxApiSpy(order_state="live", fill_sz="0")
    monkeypatch.setattr(okx_mod, "_api_call", spy)
    v = okx_mod.OkxSpotVenue()
    trade = {"symbol": "WLDUSDT", "type": "open_long", "amount_base": 10.0}
    res = v.execute_trades([trade], _okx_market(), dry_run=False)
    # still live after polling → UNKNOWN (executor resolves via positions API)
    assert res[0]["status"] == "unknown"


def test_okx_partial_fill_surfaces_partial(monkeypatch):
    spy = _OkxApiSpy(order_state="filled", fill_sz="6")
    monkeypatch.setattr(okx_mod, "_api_call", spy)
    v = okx_mod.OkxSpotVenue()
    trade = {"symbol": "WLDUSDT", "type": "open_short", "amount_base": 10.0}
    res = v.execute_trades([trade], _okx_market(), dry_run=False)
    assert res[0]["status"] == "partial"
    assert float(res[0]["exec_qty"]) == 6.0


# ── 6. Binance fill confirmation via polling (P1.4) ──────────────────────────


class _BinanceApiSpy:
    def __init__(self, *, submit_status="NEW", submit_exec="0", poll_status="FILLED", poll_exec="10"):
        self.calls: list[tuple[str, str, dict]] = []
        self.submit_status = submit_status
        self.submit_exec = submit_exec
        self.poll_status = poll_status
        self.poll_exec = poll_exec

    def __call__(self, method: str, path: str, params=None, body=None, signed=False, timeout=None):
        self.calls.append((method, path, params or body or {}))
        if method == "POST" and path == "/fapi/v1/order":
            return {
                "orderId": "99",
                "status": self.submit_status,
                "executedQty": self.submit_exec,
                "avgPrice": "0",
            }
        if method == "GET" and path == "/fapi/v1/order":
            return {
                "orderId": "99",
                "status": self.poll_status,
                "executedQty": self.poll_exec,
                "avgPrice": "100.15",
            }
        return {}


def test_binance_poll_confirms_fill(monkeypatch):
    spy = _BinanceApiSpy(submit_status="NEW", submit_exec="0", poll_status="FILLED", poll_exec="10")
    monkeypatch.setattr(binance_mod, "_api_call", spy)
    v = binance_mod.BinanceSpotVenue()
    trade = {"symbol": "WLDUSDT", "type": "open_long", "amount_base": 10.0}
    res = v.execute_trades([trade], {"WLDUSDT": {"pair": "WLDUSDT", "price": 100.0}}, dry_run=False)
    assert res[0]["status"] == "filled"
    assert float(res[0]["exec_qty"]) == 10.0  # from the poll, not the request


def test_binance_accepted_but_never_terminal_is_unknown(monkeypatch):
    """Timeout/latency after acceptance → UNKNOWN, never 'filled' (P1.4)."""
    spy = _BinanceApiSpy(submit_status="NEW", submit_exec="0", poll_status="NEW", poll_exec="0")
    monkeypatch.setattr(binance_mod, "_api_call", spy)
    v = binance_mod.BinanceSpotVenue()
    trade = {"symbol": "WLDUSDT", "type": "open_long", "amount_base": 10.0}
    res = v.execute_trades([trade], {"WLDUSDT": {"pair": "WLDUSDT", "price": 100.0}}, dry_run=False)
    assert res[0]["status"] == "unknown"
    assert res[0].get("exec_qty") in (None, 0.0, 0)


def test_binance_partial_fill_surfaces_partial(monkeypatch):
    spy = _BinanceApiSpy(submit_status="PARTIALLY_FILLED", submit_exec="4", poll_status="FILLED", poll_exec="6")
    monkeypatch.setattr(binance_mod, "_api_call", spy)
    v = binance_mod.BinanceSpotVenue()
    trade = {"symbol": "WLDUSDT", "type": "open_short", "amount_base": 10.0}
    res = v.execute_trades([trade], {"WLDUSDT": {"pair": "WLDUSDT", "price": 100.0}}, dry_run=False)
    assert res[0]["status"] == "partial"
    assert float(res[0]["exec_qty"]) == 6.0


def test_binance_close_sends_reduce_only(monkeypatch):
    spy = _BinanceApiSpy(poll_status="FILLED", poll_exec="10")
    monkeypatch.setattr(binance_mod, "_api_call", spy)
    v = binance_mod.BinanceSpotVenue()
    trade = {"symbol": "WLDUSDT", "type": "close_long", "amount_base": 10.0}
    v.execute_trades([trade], {"WLDUSDT": {"pair": "WLDUSDT", "price": 100.0}}, dry_run=False)
    post_body = next(b for m, p, b in spy.calls if m == "POST")
    assert post_body["reduceOnly"] == "true"


# ── 7. Position API semantics: error ≠ [] (P1.6) ─────────────────────────────


def test_hyperliquid_positions_raise_on_api_error(monkeypatch):
    def _boom():
        raise RuntimeError("hl api down")

    monkeypatch.setattr(hl_mod, "_make_info_client", _boom)
    v = hl_mod.HyperliquidVenue()
    with pytest.raises(RuntimeError):
        v.fetch_futures_positions()  # NOT []


def test_lighter_positions_raise_on_api_error(monkeypatch):
    def _boom(coro):
        coro.close()
        raise RuntimeError("lighter api down")

    monkeypatch.setattr(lighter_mod, "_run_async", _boom)
    v = lighter_mod.LighterVenue()
    with pytest.raises(RuntimeError):
        v.fetch_futures_positions()


def test_dydx_positions_raise_on_api_error(monkeypatch):
    v = _DydxFakeVenue()
    monkeypatch.setattr(dydx_mod, "_has_live_creds", lambda: True)
    monkeypatch.setattr(dydx_mod, "_live_enabled", lambda: True)

    def _boom(coro):
        if hasattr(coro, "close"):
            coro.close()
        raise RuntimeError("dydx api down")

    monkeypatch.setattr(dydx_mod, "_run", _boom)
    with pytest.raises(RuntimeError):
        v.fetch_futures_positions()


def test_edgex_positions_raise_on_api_error(monkeypatch):
    v = edgex_mod.EdgexVenue()

    def _boom(coro):
        coro.close()
        raise RuntimeError("edgex api down")

    monkeypatch.setattr(edgex_mod, "_run_async", _boom)
    with pytest.raises(RuntimeError):
        v.fetch_futures_positions()


def test_executor_sees_unknown_not_flat_on_positions_error():
    """_verify_leg_qty must map adapter exceptions to None (= UNKNOWN)."""
    from execution.spread_convergence_executor import _verify_leg_qty

    class _Broken:
        venue_id = "okx"

        def fetch_futures_positions(self, quote: str = "USDT"):
            raise RuntimeError("positions api down")

    assert _verify_leg_qty(_Broken(), "WLD", "long") is None


# ── 8. Legacy pure-futures real-mode block (P0.4 / Phase A-7) ────────────────


def test_legacy_real_mode_blocked():
    with pytest.raises(SystemExit) as ei:
        assert_not_real_mode("real")
    assert "legacy" in str(ei.value).lower() or "spread-convergence" in str(ei.value)
    # demo passes
    assert_not_real_mode("demo")


def test_legacy_runner_blocks_live(monkeypatch):
    """run_pure_futures_spread.run_once refuses real mode before any order."""
    import execution.run_pure_futures_spread as runner

    monkeypatch.setenv("FARB_LIVE", "1")  # legacy live switch
    cfg = {"dry_run": False}
    with pytest.raises(SystemExit):
        runner.run_once(cfg)


def test_legacy_runner_demo_still_works(monkeypatch):
    """Demo/paper mode remains available on the legacy path."""
    import execution.run_pure_futures_spread as runner

    monkeypatch.delenv("FARB_LIVE", raising=False)
    monkeypatch.setenv("FARB_DRY_RUN", "1")

    class _FakeScan:
        def __call__(self, *a, **k):
            return {"forward": [], "reverse": []}

    monkeypatch.setattr(runner, "scan_pure_futures_spreads", _FakeScan())
    monkeypatch.setattr(runner, "apply_strategy_to_pure_futures_cfg", lambda c: c)
    out = runner.run_once({"dry_run": True})
    assert out["dry_run"] is True


# ── 9. Scanner routes import on modern FastAPI ───────────────────────────────


def test_scanner_routes_import_cleanly():
    """FastAPI ≥0.100 removed Query(enum=...): route import must not raise."""
    from server.routes.scanner import router

    paths = {r.path for r in router.routes}
    assert "/scanner/status" in paths
    assert "/scanner/opportunities" in paths
    assert "/scanner/trigger" in paths


# ── 10. Cash-and-carry legacy contour: allowlist gate on REAL mode ───────────


def _cc_run_cycle(monkeypatch, *, dry_run: bool, venue_type: str):
    """Drive run_cash_and_carry.run_cycle up to the Phase A gate.

    get_venue / funding provider are stubbed (no construction side effects);
    load_state is stubbed to return {"killed": True} so a cycle that PASSES
    the gate exits immediately with status="skipped" — proving the gate let
    it through — without any network access.
    """
    import execution.run_cash_and_carry as cc

    monkeypatch.setattr(
        cc, "get_venue", lambda cfg: type("V", (), {"venue_id": venue_type})()
    )
    monkeypatch.setattr(cc, "get_funding_provider", lambda vt: object())
    monkeypatch.setattr(cc, "load_state", lambda p: {"killed": True})
    cfg: dict[str, Any] = {
        "dry_run": dry_run,
        "cash": "USDT",
        "venue": {"type": venue_type, "quote": "USDT", "market": "spot"},
    }
    return cc.run_cycle(cfg, {"state": TMP / f"cc-state-{venue_type}-{dry_run}.json"})


def test_cash_and_carry_blocks_unsafe_venue_live(monkeypatch):
    """REAL mode on a non-live-ready venue must abort before any order."""
    with pytest.raises(SystemExit) as ei:
        _cc_run_cycle(monkeypatch, dry_run=False, venue_type="binance")
    msg = str(ei.value)
    assert "cash-and-carry REAL mode" in msg
    assert "binance" in msg


def test_cash_and_carry_blocks_okx_and_hl_live(monkeypatch):
    for vt in ("okx", "hyperliquid"):
        with pytest.raises(SystemExit):
            _cc_run_cycle(monkeypatch, dry_run=False, venue_type=vt)


def test_cash_and_carry_real_mode_allows_live_ready_venue(monkeypatch):
    """A live-ready venue passes the gate and reaches the cycle body."""
    out = _cc_run_cycle(monkeypatch, dry_run=False, venue_type="bybit")
    assert out["status"] == "skipped"  # killed-state sentinel past the gate


def test_cash_and_carry_demo_mode_not_gated(monkeypatch):
    """Demo/paper stays available for every venue (safe default unchanged)."""
    out = _cc_run_cycle(monkeypatch, dry_run=True, venue_type="binance")
    assert out["status"] == "skipped"


def test_cash_and_carry_operator_override(monkeypatch):
    """FARB_ALLOW_UNSAFE_VENUES_LIVE=1 is the explicit operator escape hatch."""
    monkeypatch.setenv("FARB_ALLOW_UNSAFE_VENUES_LIVE", "1")
    try:
        out = _cc_run_cycle(monkeypatch, dry_run=False, venue_type="binance")
        assert out["status"] == "skipped"
    finally:
        monkeypatch.delenv("FARB_ALLOW_UNSAFE_VENUES_LIVE", raising=False)


# ── 11. Review report #2 (2026-10-29): P0.1, P0.2, §5.2, §6.1, §6.4 ──────────
#
# P0.1 — the legacy pure-futures executor itself refuses REAL mode (guards
#        inside open/close_pure_futures_pair), so no launcher/CLI can bypass;
# P0.2 — the unsafe-venue override is forbidden in production (FARB_ENV) and
#        raises a critical alert whenever active;
# §5.2 — positions fetch returning None is UNKNOWN, never an empty flat;
# §6.1 — reconciliation runs under the per-symbol lifecycle lock;
# §6.4 — single-symbol config strings are not iterated per character.


def test_legacy_executor_open_blocks_real_direct(monkeypatch):
    """Direct open_pure_futures_pair(dry_run=False) aborts before ANY venue call."""
    import execution.pure_futures_executor as pf

    def _no_venue(*a, **k):  # sentinel: must never be reached
        raise AssertionError("venue constructed past the real-mode guard")

    monkeypatch.setattr(pf, "_venue", _no_venue)
    with pytest.raises(SystemExit) as ei:
        pf.open_pure_futures_pair("BTC", "bybit", "aster", 100.0, dry_run=False)
    assert "legacy" in str(ei.value).lower()


def test_legacy_executor_close_blocks_real_direct(monkeypatch):
    """Direct close_pure_futures_pair on a real-flagged position aborts."""
    import execution.pure_futures_executor as pf

    def _no_venue(*a, **k):
        raise AssertionError("venue constructed past the real-mode guard")

    monkeypatch.setattr(pf, "_venue", _no_venue)
    pid = "pf-REALBLOCK-1"
    pf_path = _path("phase-a-pf")
    _record_position(
        {
            "id": pid, "status": "open", "base": "BTC", "qty": 0.01,
            "long_venue": "bybit", "short_venue": "aster",
            "dry_run": False, "mode": "real",
        },
        path=pf_path,
    )
    # explicit dry_run=False
    with pytest.raises(SystemExit):
        pf.close_pure_futures_pair(pid, dry_run=False, positions_path=pf_path)
    # dry_run=None → inferred REAL from the position record → also blocked
    with pytest.raises(SystemExit):
        pf.close_pure_futures_pair(pid, positions_path=pf_path)


def test_legacy_executor_close_demo_still_works(monkeypatch):
    """Demo close passes the executor guard (fails later only on market fetch)."""
    import execution.pure_futures_executor as pf

    pid = "pf-DEMOCLOSE-1"
    pf_path = _path("phase-a-pf")
    _record_position(
        {
            "id": pid, "status": "open", "base": "BTC", "qty": 0.01,
            "long_venue": "bybit", "short_venue": "aster",
            "dry_run": True, "mode": "demo",
        },
        path=pf_path,
    )

    def _no_market(*a, **k):
        raise RuntimeError("PAST_GUARD")  # sentinel past the demo-only guard

    monkeypatch.setattr(pf, "_leg_market", _no_market)
    with pytest.raises(RuntimeError, match="PAST_GUARD"):
        pf.close_pure_futures_pair(pid, dry_run=True, positions_path=pf_path)


def test_legacy_cli_live_refused(monkeypatch, capsys):
    """pure_futures_trade.py --live exits non-zero without calling the executor."""
    import cli.pure_futures_trade as cli

    def _boom(*a, **k):
        raise AssertionError("executor must not be called for --live")

    monkeypatch.setattr(cli, "open_pure_futures_pair", _boom)
    monkeypatch.setattr(cli, "close_pure_futures_pair", _boom)

    monkeypatch.setattr(
        sys, "argv",
        ["pure_futures_trade.py", "open", "BTC", "--long-venue", "bybit",
         "--short-venue", "aster", "--trade-usd", "100", "--live"],
    )
    assert cli.main() == cli.LIVE_DISABLED_EXIT_CODE != 0

    monkeypatch.setattr(
        sys, "argv",
        ["pure_futures_trade.py", "close", "pf-x", "--live"],
    )
    assert cli.main() == cli.LIVE_DISABLED_EXIT_CODE != 0
    assert "disabled" in capsys.readouterr().err.lower()


def test_override_forbidden_in_production(monkeypatch):
    """P0.2: the unsafe-venue override must not exist in production deploys."""
    monkeypatch.setenv("FARB_ALLOW_UNSAFE_VENUES_LIVE", "1")
    monkeypatch.setenv("FARB_ENV", "production")
    with pytest.raises(SystemExit) as ei:
        live_venue_override_enabled()
    assert "production" in str(ei.value).lower()
    with pytest.raises(SystemExit):
        assert_live_ready_venues(["dydx"], context="test")


def test_override_alerts_critical_in_dev(monkeypatch, capsys):
    """P0.2: activating the override logs a CRITICAL alert to stderr."""
    monkeypatch.setenv("FARB_ALLOW_UNSAFE_VENUES_LIVE", "1")
    monkeypatch.delenv("FARB_ENV", raising=False)
    import core.trading_mode as tm

    tm._override_alerted = False  # reset once-flag for this process
    try:
        assert live_venue_override_enabled() is True
    finally:
        tm._override_alerted = False
    assert "CRITICAL" in capsys.readouterr().err


def test_normalize_symbols():
    """§6.4: single-symbol strings are never iterated per character."""
    from execution.reconcile import normalize_symbols

    assert normalize_symbols("ERAUSDT") == ["ERAUSDT"]
    assert normalize_symbols(["ERAUSDT"]) == ["ERAUSDT"]
    assert normalize_symbols("erausdt") == ["ERAUSDT"]
    assert normalize_symbols([" doodusdt ", "ERAUSDT"]) == ["DOODUSDT", "ERAUSDT"]
    assert normalize_symbols("") == []
    assert normalize_symbols([]) == []
    assert normalize_symbols(None) == []
    assert normalize_symbols(42) == []


def test_detect_orphans_single_symbol_string_config(monkeypatch):
    """§6.4: symbol:'ERAUSDT' string must back the ERA position (no per-char poison)."""
    import execution.reconcile as rc

    class _V:
        venue_id = "aster"

        def fetch_futures_positions(self, quote: str = "USDT"):
            return [{"symbol": "ERAUSDT", "qty": 2.0, "side": "long"}]

    monkeypatch.setattr(rc, "get_venue", lambda cfg: _V())
    path = _path("phase-a-orphans")
    _record_position(
        {
            "id": "pf-ORPH-1", "status": "open", "base": "ERA", "qty": 2.0,
            "long_venue": "aster", "short_venue": "bybit",
            "dry_run": False, "mode": "real",
        },
        path=path,
    )
    cfg = {"spreadConvergence": {"symbol": "erausdt", "venues": ["aster", "bybit"]}}
    assert rc.detect_orphans(cfg, path, quote="USDT") == []


def test_reconcile_busy_skips_ledger_update(monkeypatch):
    """§6.1: reconciliation never overwrites the ledger mid-lifecycle."""
    from core.strategy_lock import execution_lock
    import execution.reconcile as rc

    path = _path("phase-a-reconcile")
    pid = "pf-BUSY-1"
    _record_position(
        {
            "id": pid, "status": "open", "base": "WLD", "qty": 5.0,
            "long_venue": "aster", "short_venue": "bybit",
            "dry_run": False, "mode": "real",
        },
        path=path,
    )

    def _no_venue(*a, **k):
        raise AssertionError("venue must not be probed while the lock is busy")

    monkeypatch.setattr(rc, "_venue", _no_venue)
    with execution_lock("WLD", mode="real", timeout=0.1):
        findings = rc.reconcile_real_positions({}, path)
    f = [x for x in findings if x["position_id"] == pid]
    assert f and f[0]["outcome"] == "reconciliation_busy" and f[0]["skipped"] is True
    # ledger untouched: position is still open, no state written
    rows = load_pure_futures_positions(path)
    assert rows[0]["status"] == "open" and "state" not in rows[0]


def test_positions_none_is_unknown_not_flat():
    """§5.2: a positions fetch returning None is UNKNOWN in every helper."""
    class _NoneVenue:
        venue_id = "aster"

        def fetch_futures_positions(self, quote: str = "USDT"):
            return None  # malformed success — NOT an empty list

    v = _NoneVenue()
    import execution.intent_journal as ij
    import execution.pure_futures_executor as pf
    import execution.spread_convergence_executor as sc_exec

    assert sc_exec._verify_leg_qty(v, "WLD", "long") is None
    assert ij._venue_position_qty(v, "WLD", "long", "USDT") is None
    assert pf._verify_leg_qty(v, "WLD", "long") is None
    assert pf._leg_qty_from_venue(v, "WLD", "long") is None
