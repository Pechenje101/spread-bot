#!/usr/bin/env python3
"""§maker-exit: post-only close for spread-convergence legs.

Cases:
  - full maker fill on both legs → close VERIFIED flat, no taker orders;
  - partial maker fill → remainder closed TAKER immediately (merged record);
  - zero fill / cancel → full taker fallback (attempt=2 client_oid);
  - cancel keeps failing → fail-closed UNKNOWN, no taker on top, position
    stays open for the watcher;
  - maker_exit_settings + _maker_limit_price unit behavior (never cross).
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import execution.spread_convergence_executor as sce  # noqa: E402
import execution.intent_journal as ij  # noqa: E402
from execution.spread_convergence_executor import (  # noqa: E402
    _maker_limit_price,
    close_spread_pair,
    maker_exit_settings,
)
from execution.pure_futures_executor import load_pure_futures_positions  # noqa: E402
from test_spread_executor_safety import FakeVenue  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="maker-exit-test-"))


@pytest.fixture(autouse=True)
def _fast_sleep(monkeypatch):
    # poll/deadline sleeps (1s poll, 0.5s cancel retries) — patch out
    monkeypatch.setattr(time, "sleep", lambda s: None)


@pytest.fixture(autouse=True)
def _books(monkeypatch):
    """aster: bid 99.5 / ask 100.1 (long leg, SELL close joins the ask);
    bybit: bid 100.5 / ask 101.1 (short leg, BUY close joins the bid)."""
    px = {"aster": (99.5, 100.1), "bybit": (100.5, 101.1)}

    def fake_books(vids, base, quote, limit=50):
        out = {}
        for v in vids:
            bid, ask = px.get(v, (100.0, 100.2))
            out[v] = {"book": {"bids": [[bid, 100.0]], "asks": [[ask, 100.0]]}}
        return out

    import market.spread_signal as spread_signal

    monkeypatch.setattr(spread_signal, "fetch_books", fake_books)
    yield


@pytest.fixture(autouse=True)
def alerts(monkeypatch):
    seen: list[str] = []
    monkeypatch.setattr(
        sce, "send_notification", lambda t, b, c=None: seen.append(t)
    )
    yield seen


def _path(name: str) -> Path:
    p = TMP / f"{name}.json"
    if p.exists():
        p.unlink()
    return p


def _record_position(pos: dict[str, Any], path: Path) -> None:
    rows = []
    if path.exists():
        rows = json.loads(path.read_text())
    rows.append(pos)
    path.write_text(json.dumps(rows))


def _seed(path: Path, pid: str = "sc-WLD-aster-bybit-1-aaaaaa") -> str:
    _record_position({
        "id": pid, "status": "open", "strategy": "spread_convergence",
        "mode": "real", "dry_run": False, "base": "WLD", "quote": "USDT",
        "long_venue": "aster", "short_venue": "bybit",
        "qty": 10.0, "long_qty": 10.0, "short_qty": 10.0,
        "long_price": 100.0, "short_price": 100.5,
        "trade_usd": 1000.0, "entry_spread_pct": 0.5,
        "opened_at": int(time.time() * 1000), "state": "hedged",
    }, path)
    return pid


def _cfg(**over: Any) -> dict[str, Any]:
    sc = {"makerExitVenues": ["aster", "bybit"], "makerExitTimeoutSec": 1.0}
    sc.update(over)
    return {"spreadConvergence": sc}


class MakerExitVenue(FakeVenue):
    """FakeVenue + the post-only close surface (place/query/cancel).

    Poll script steps: {"status", "cum", stop?} — the last step repeats;
    after a landed cancel the query returns CANCELED with the accumulated
    fill. `taker_fills` records the taker path for assertions.
    """

    def __init__(self, *a, maker_poll=None, maker_cancel_ok=True, **kw):
        super().__init__(*a, **kw)
        self.maker_poll = list(maker_poll or [])
        self.maker_cancel_ok = maker_cancel_ok
        self.maker_orders: list[dict] = []
        self.cancelled: list[str] = []
        self.taker_fills: list[dict] = []
        self._last_cum = 0.0
        self._post_cancel = False

    def place_futures_order(self, pair, side, amount_base, quantity_precision=3,
                            ref_price=0.0, reduce_only=False, client_oid=None,
                            post_only=False, limit_price=0.0):
        assert post_only and reduce_only, "maker-exit must be post-only reduce-only"
        self.maker_orders.append({
            "pair": pair, "side": side, "qty": amount_base,
            "client_oid": client_oid, "limit_price": limit_price,
        })
        final_cum = self.maker_poll[-1]["cum"] if self.maker_poll else 0.0
        if final_cum > 0:
            self._apply_fill(pair.replace("USDT", ""),
                             "close_short" if side == "BUY" else "close_long",
                             final_cum)
        return True, {
            "order_id": "mkx-1", "exec_qty": 0.0, "exec_price": 0.0,
            "order_status": "submitted", "post_only": True,
            "reduce_only": True, "limit_price": limit_price,
            "client_oid": client_oid,
        }

    def query_futures_order_by_client(self, pair, client_oid):
        if self._post_cancel:
            return {
                "orderId": "mkx-1", "orderStatus": "CANCELED",
                "cumExecQty": self._last_cum, "avgPrice": self.price,
            }
        if self.maker_poll:
            item = self.maker_poll.pop(0)
            if item.get("stop"):
                self.maker_poll.insert(0, item)
            self._last_cum = max(self._last_cum, float(item["cum"]))
            return {
                "orderId": "mkx-1", "orderStatus": item["status"],
                "cumExecQty": item["cum"], "avgPrice": self.price,
            }
        return None

    def cancel_futures_order(self, pair, client_oid):
        self.cancelled.append(client_oid)
        if self.maker_cancel_ok:
            self._post_cancel = True
            return (True, "")
        return (False, "cancel api down")

    def execute_trades(self, trades, market, dry_run=False):
        for t in trades:
            self.taker_fills.append(dict(t))
        return super().execute_trades(trades, market, dry_run=dry_run)


# ── settings + price improvement units ────────────────────────────────────────


def test_maker_exit_settings_defaults():
    assert maker_exit_settings({}) == ([], 15.0)
    assert maker_exit_settings({"makerExitVenues": "Aster"}) == (["aster"], 15.0)
    assert maker_exit_settings({"makerExitVenues": [123, "bybit"],
                                "makerExitTimeoutSec": 0}) == (["bybit"], 15.0)
    assert maker_exit_settings({"makerExitTimeoutSec": 7})[1] == 7.0


def test_maker_limit_price_never_crosses():
    book = {"bids": [[99.5, 1]], "asks": [[100.1, 1]]}
    # SELL improves DOWN from the ask (10 bps: 100.1 → 99.9999 → tick 99.99),
    # stays strictly above the bid
    assert _maker_limit_price(book, is_sell=True, off_bps=10, quote_precision=2) == 99.99
    # huge offset → would cross the bid → refuse (caller joins the ask)
    assert _maker_limit_price(book, is_sell=True, off_bps=900, quote_precision=2) is None
    # BUY improves UP from the bid (10 bps: 99.5 + 0.0995 = 99.5995 → tick 99.6)
    assert _maker_limit_price(book, is_sell=False, off_bps=10, quote_precision=2) == 99.6
    assert _maker_limit_price(book, is_sell=False, off_bps=900, quote_precision=2) is None
    # one-sided book → no safe improvement
    assert _maker_limit_price({"bids": [[99.5, 1]]}, is_sell=True, off_bps=10,
                              quote_precision=2) is None


# ── end-to-end close flows ────────────────────────────────────────────────────


def test_close_full_maker_fill_both_legs():
    path = _path("mkx-full")
    pid = _seed(path)
    lv = MakerExitVenue("aster", price=100.0,
                        positions=[{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}],
                        maker_poll=[{"status": "NEW", "cum": 0.0},
                                    {"status": "Filled", "cum": 10.0}])
    sv = MakerExitVenue("bybit", price=100.5,
                        positions=[{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}],
                        maker_poll=[{"status": "NEW", "cum": 0.0},
                                    {"status": "Filled", "cum": 10.0}])
    res = close_spread_pair(
        pid, mode="real", config=_cfg(), positions_path=path,
        long_venue=lv, short_venue=sv,
    )
    assert res.ok and res.state == "filled", res.logs
    # both legs went through the post-only surface, never the taker path
    assert len(lv.maker_orders) == 1 and len(sv.maker_orders) == 1
    assert lv.taker_fills == [] and sv.taker_fills == []
    # SELL close joins/improves the ask side; BUY close the bid side
    assert lv.maker_orders[0]["side"] == "SELL"
    assert sv.maker_orders[0]["side"] == "BUY"
    mk = [e for e in res.executed if e.get("post_only")]
    assert len(mk) == 2 and all(e.get("reduce_only") for e in mk)
    pos = next(p for p in load_pure_futures_positions(path) if p["id"] == pid)
    assert pos["status"] == "closed"
    ci = pos.get("close_info") or {}
    assert ci.get("verified") and abs(ci.get("closed_long_qty", 0) - 10.0) < 1e-9
    assert any("MAKER-EXIT" in l for l in res.logs)


def test_close_partial_maker_taker_remainder():
    path = _path("mkx-partial")
    pid = _seed(path)
    # short leg maker fills 4/10 → remainder 6 goes taker immediately
    sv = MakerExitVenue("bybit", price=100.5,
                        positions=[{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}],
                        maker_poll=[{"status": "NEW", "cum": 4.0, "stop": True}])
    lv = MakerExitVenue("aster", price=100.0,
                        positions=[{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}],
                        maker_poll=[{"status": "NEW", "cum": 0.0},
                                    {"status": "Filled", "cum": 10.0}])
    res = close_spread_pair(
        pid, mode="real", config=_cfg(), positions_path=path,
        long_venue=lv, short_venue=sv,
    )
    assert res.ok and res.state == "filled", res.logs
    assert len(sv.taker_fills) == 1
    assert abs(sv.taker_fills[0]["amount_base"] - 6.0) < 1e-9
    # one cancel (deadline), maker row + taker row in the audit trail
    assert len(sv.cancelled) == 1
    shorts = [e for e in res.executed if str(e.get("venue", "")).endswith("bybit")
              or e.get("type") == "close_short"]
    assert any(e.get("post_only") for e in shorts)  # maker 4
    assert any(not e.get("post_only") for e in shorts)  # taker 6
    pos = next(p for p in load_pure_futures_positions(path) if p["id"] == pid)
    assert pos["status"] == "closed"


def test_close_zero_fill_falls_back_to_taker():
    path = _path("mkx-zero")
    pid = _seed(path)
    lv = MakerExitVenue("aster", price=100.0,
                        positions=[{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}],
                        maker_poll=[{"status": "NEW", "cum": 0.0, "stop": True}])
    sv = MakerExitVenue("bybit", price=100.5,
                        positions=[{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}],
                        maker_poll=[{"status": "NEW", "cum": 0.0, "stop": True}])
    res = close_spread_pair(
        pid, mode="real", config=_cfg(), positions_path=path,
        long_venue=lv, short_venue=sv,
    )
    assert res.ok and res.state == "filled", res.logs
    # both legs: maker canceled at deadline → full taker close
    assert len(lv.taker_fills) == 1 and len(sv.taker_fills) == 1
    assert abs(lv.taker_fills[0]["amount_base"] - 10.0) < 1e-9
    assert any("no fill" in l for l in res.logs)
    pos = next(p for p in load_pure_futures_positions(path) if p["id"] == pid)
    assert pos["status"] == "closed"


def test_close_stuck_maker_is_fail_closed_unknown(alerts):
    path = _path("mkx-stuck")
    pid = _seed(path)
    sv = MakerExitVenue("bybit", price=100.5,
                        positions=[{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}],
                        maker_poll=[{"status": "NEW", "cum": 0.0, "stop": True}],
                        maker_cancel_ok=False)
    lv = MakerExitVenue("aster", price=100.0,
                        positions=[{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}],
                        maker_poll=[{"status": "NEW", "cum": 0.0},
                                    {"status": "Filled", "cum": 10.0}])
    res = close_spread_pair(
        pid, mode="real", config=_cfg(), positions_path=path,
        long_venue=lv, short_venue=sv,
    )
    # long leg closed via maker; short leg stuck → NO taker on top of a
    # possibly-resting order; the pre-existing close-rollback path fires to
    # restore the hedge, and the ledger stays open for the watcher
    assert not res.ok
    assert len(sv.cancelled) >= 1
    assert sv.taker_fills == []  # never double-close
    assert "Spread Pair Close Rollback" in alerts
    pend = ij.pending_intents(mode="real")
    assert pend and pend[0]["state"] == "submitted_unknown"
    pos = next(p for p in load_pure_futures_positions(path) if p["id"] == pid)
    assert pos["status"] == "open"  # ledger stays open — verification decides


def test_close_bybit_partial_canceled_is_partial_not_unknown():
    """bybit reports a canceled maker order with a partial fill as
    'PartiallyFilledCanceled' (venues/bybit.py _FUT_TERMINAL_DEAD). It is a
    TERMINAL state: the poll must stop on it, the partial fill counts, and
    the remainder goes taker — not the fail-closed UNKNOWN path."""
    path = _path("mkx-pfc")
    pid = _seed(path)
    sv = MakerExitVenue("bybit", price=100.5,
                        positions=[{"symbol": "WLDUSDT", "side": "short", "qty": 10.0}],
                        maker_poll=[{"status": "PartiallyFilledCanceled", "cum": 4.0,
                                     "stop": True}])
    lv = MakerExitVenue("aster", price=100.0,
                        positions=[{"symbol": "WLDUSDT", "side": "long", "qty": 10.0}],
                        maker_poll=[{"status": "NEW", "cum": 0.0},
                                    {"status": "Filled", "cum": 10.0}])
    res = close_spread_pair(
        pid, mode="real", config=_cfg(), positions_path=path,
        long_venue=lv, short_venue=sv,
    )
    assert res.ok and res.state == "filled", res.logs
    assert sv.cancelled == []  # already terminal — no cancel round-trips
    assert len(sv.taker_fills) == 1 and abs(sv.taker_fills[0]["amount_base"] - 6.0) < 1e-9
    pos = next(p for p in load_pure_futures_positions(path) if p["id"] == pid)
    assert pos["status"] == "closed"
