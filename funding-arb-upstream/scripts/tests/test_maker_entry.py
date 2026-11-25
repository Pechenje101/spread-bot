#!/usr/bin/env python3
"""§maker: post-only entry tests (maker-entry branch of the first leg).

Covers:
  - maker settings parsing (defaults, junk, floor on timeout)
  - full maker fill → the open flow proceeds with the ACTUAL maker qty
  - partial maker fill → remainder cancelled, position = maker fill
  - zero fill within the timeout → clean taker fallback (attempt=2 client_oid)
  - definitive post-only reject (GTX would-cross) → clean taker fallback
  - no book → taker fallback without any maker order
  - ambiguous cancel + unreadable status → UNKNOWN record, intent stays
    PENDING (fail-closed, positions-API resolve)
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

import execution.intent_journal as ij  # noqa: E402
import market.spread_signal as spread_signal  # noqa: E402
from execution.spread_convergence_executor import (  # noqa: E402
    _maker_open_long,
    maker_offset_bps,
    maker_settings,
    open_spread_pair,
)
from execution.pure_futures_executor import (  # noqa: E402
    load_pure_futures_positions,
)

sys.path.insert(0, str(ROOT / "tests"))
from test_spread_executor_safety import FakeVenue  # noqa: E402

TMP = Path(tempfile.gettempdir()) / "funding-arb-test-maker"


@pytest.fixture(autouse=True)
def _fast_sleep(monkeypatch):
    # fixtures do NOT transfer via module import — this file needs its own
    monkeypatch.setattr(time, "sleep", lambda s: None)


def _path(name: str) -> Path:
    TMP.mkdir(parents=True, exist_ok=True)
    p = TMP / f"{name}.json"
    if p.exists():
        p.unlink()
    return p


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


def _maker_cfg(**over: Any) -> dict[str, Any]:
    sc: dict[str, Any] = {
        "makerEntryVenues": ["aster"],
        "makerTimeoutSec": 1.0,
        "maxFillDeviationPct": 0.5,
    }
    sc.update(over)
    return {"spreadConvergence": sc}


@pytest.fixture(autouse=True)
def _maker_books(monkeypatch):
    """Per-venue books: aster (long) bids 99.5, bybit (short) bids 100.5.

    Prices must keep the hedge gross POSITIVE: Gate 2 re-projects the hedge
    from the short book against the actual long fill — a long fill at 99.5–100
    against short bids 100.5 projects +0.5…+1.0% and the open proceeds.
    """
    px = {"aster": (99.5, 100.1), "bybit": (100.5, 101.1)}

    def fake_books(vids, base, quote, limit=50):
        out = {}
        for v in vids:
            bid, ask = px.get(v, (100.0, 100.2))
            out[v] = {"book": {"bids": [[bid, 100.0]], "asks": [[ask, 100.0]]}}
        return out

    monkeypatch.setattr(spread_signal, "fetch_books", fake_books)
    yield


class MakerVenue(FakeVenue):
    """FakeVenue + the post-only order surface (place/query/cancel).

    The maker poll script is a list of {"status": str, "cum": float} steps;
    a step may carry stop=True to be returned on every subsequent poll.
    The fill the script ends with is reflected in the simulated positions
    (so the executor's post-open verification sees realistic data).
    """

    def __init__(self, *a, maker_place=None, maker_poll=None,
                 maker_cancel_ok=True, **kw):
        super().__init__(*a, **kw)
        self.maker_place_result = maker_place
        self.maker_poll = list(maker_poll or [])
        self.maker_cancel_ok = maker_cancel_ok
        self.maker_orders: list[dict] = []
        self.cancelled: list[str] = []
        self._last_cum = 0.0
        self._post_cancel = False

    def place_futures_order(self, pair, side, amount_base, quantity_precision=3,
                            ref_price=0.0, reduce_only=False, client_oid=None,
                            post_only=False, limit_price=0.0):
        if not post_only:
            raise AssertionError("market path must not run inside the maker branch")
        self.maker_orders.append({
            "pair": pair, "side": side, "qty": amount_base,
            "client_oid": client_oid, "limit_price": limit_price,
        })
        if self.maker_place_result is not None:
            ok, detail = self.maker_place_result
            return ok, dict(detail, client_oid=client_oid)
        # Reflect the fill the poll script will end with (exchange truth).
        final_cum = self.maker_poll[-1]["cum"] if self.maker_poll else 0.0
        if final_cum > 0:
            self._apply_fill(pair.replace("USDT", ""), "open_long", final_cum)
        return True, {
            "order_id": "mk-1", "exec_qty": 0.0, "exec_price": 0.0,
            "order_status": "submitted", "post_only": True,
            "limit_price": limit_price, "client_oid": client_oid,
        }

    def query_futures_order_by_client(self, pair, client_oid):
        if self._post_cancel:
            # a landed cancel is terminal: CANCELED with the accumulated fill
            return {
                "orderId": "mk-1",
                "orderStatus": "CANCELED",
                "cumExecQty": self._last_cum,
                "avgPrice": self.price,
            }
        if self.maker_poll:
            item = self.maker_poll.pop(0)
            if item.get("stop"):
                self.maker_poll.insert(0, item)
            self._last_cum = max(self._last_cum, float(item["cum"]))
            return {
                "orderId": "mk-1",
                "orderStatus": item["status"],
                "cumExecQty": item["cum"],
                "avgPrice": self.price,
            }
        return None

    def cancel_futures_order(self, pair, client_oid):
        self.cancelled.append(client_oid)
        if self.maker_cancel_ok:
            self._post_cancel = True
            return (True, "")
        return (False, "cancel api down")


# ── settings ──────────────────────────────────────────────────────────────────


def test_maker_settings_defaults():
    assert maker_settings({}) == ([], 20.0)
    assert maker_settings({"makerEntryVenues": "aster"}) == (["aster"], 20.0)
    assert maker_settings({"makerEntryVenues": ["ASTER", " ByBit "],
                           "makerTimeoutSec": 0}) == (["aster", "bybit"], 20.0)
    assert maker_settings({"makerEntryVenues": [123, None, "okx"]})[0] == ["okx"]


# ── §maker-offset: makerOffsetBps (join best bid → improve, never cross) ──────


def test_maker_offset_bps_clamp():
    assert maker_offset_bps({}) == 0.0
    assert maker_offset_bps({"makerOffsetBps": "abc"}) == 0.0
    assert maker_offset_bps({"makerOffsetBps": None}) == 0.0
    assert maker_offset_bps({"makerOffsetBps": -5}) == 0.0
    assert maker_offset_bps({"makerOffsetBps": 12.5}) == 12.5
    assert maker_offset_bps({"makerOffsetBps": 9999}) == 50.0  # sanity clamp


def test_maker_offset_improves_price():
    # 10 bps on bid 99.5 → 99.5995 → floored to the tick (prec 2) → 99.59
    lv = MakerVenue("aster", price=100.0, positions=[],
                    maker_poll=[{"status": "NEW", "cum": 0.0},
                                {"status": "Filled", "cum": 10.0}])
    sv = FakeVenue("bybit", price=100.5, positions=[])
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        config=_maker_cfg(makerOffsetBps=10),
        long_venue=lv, short_venue=sv, positions_path=_path("maker-off-1"),
    )
    assert res.ok and res.state == "filled", res.logs
    assert lv.maker_orders[0]["limit_price"] == 99.59
    assert any("offset +10" in l for l in res.logs)


def test_maker_offset_capped_below_ask(monkeypatch):
    # ask 99.51 sits inside the offset: the improved price must NOT reach it
    # (a crossing BUY would be rejected post-only) → stays at the join bid
    def tight_books(vids, base, quote, limit=50):
        return {
            "aster": {"book": {"bids": [[99.5, 100.0]], "asks": [[99.51, 100.0]]}},
            "bybit": {"book": {"bids": [[100.5, 100.0]], "asks": [[101.1, 100.0]]}},
        }

    monkeypatch.setattr(spread_signal, "fetch_books", tight_books)
    lv = MakerVenue("aster", price=100.0, positions=[],
                    maker_poll=[{"status": "NEW", "cum": 0.0},
                                {"status": "Filled", "cum": 10.0}])
    sv = FakeVenue("bybit", price=100.5, positions=[])
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        config=_maker_cfg(makerOffsetBps=50),
        long_venue=lv, short_venue=sv, positions_path=_path("maker-off-2"),
    )
    assert res.ok and res.state == "filled", res.logs
    assert lv.maker_orders[0]["limit_price"] == 99.5  # improvement refused
    assert not any("offset" in l for l in res.logs)


def test_maker_offset_junk_and_subtick_noop():
    # junk values clamp to 0 → plain join bid
    for off in ("abc", None, -5, 0):
        lv = MakerVenue("aster", price=100.0, positions=[],
                        maker_poll=[{"status": "NEW", "cum": 0.0},
                                    {"status": "Filled", "cum": 10.0}])
        sv = FakeVenue("bybit", price=100.5, positions=[])
        res = open_spread_pair(
            "WLD", "aster", "bybit", 1000.0, mode="real",
            signal=_sig(), entry_spread_pct=0.5,
            config=_maker_cfg(makerOffsetBps=off),
            long_venue=lv, short_venue=sv, positions_path=_path("maker-off-3"),
        )
        assert res.ok, res.logs
        assert lv.maker_orders[0]["limit_price"] == 99.5


# ── full fill flows through the whole open ────────────────────────────────────


def test_maker_full_fill_hedge_proceeds():
    path = _path("maker-full")
    lv = MakerVenue("aster", price=100.0, positions=[],
                    maker_poll=[{"status": "NEW", "cum": 0.0},
                                {"status": "Filled", "cum": 10.0}])
    sv = FakeVenue("bybit", price=100.5, positions=[])
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5, config=_maker_cfg(),
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert res.ok and res.state == "filled", res.logs
    # the long leg went through the post-only surface, the short via taker
    assert len(lv.maker_orders) == 1 and lv.maker_orders[0]["limit_price"] == 99.5
    assert [t["type"] for t in sv.trades] == ["open_short"]
    assert lv.cancelled == []  # full fill → nothing to cancel
    rows = load_pure_futures_positions(path)
    assert rows and rows[0]["status"] == "open"
    assert abs(rows[0]["long_qty"] - 10.0) < 1e-6
    assert abs(rows[0]["short_qty"] - 10.0) < 1e-6
    # audit: the executed list carries the maker marker
    maker_rows = [e for e in res.executed if e.get("post_only")]
    assert maker_rows and maker_rows[0]["status"] == "filled"


def test_maker_partial_cancels_remainder():
    path = _path("maker-partial")
    lv = MakerVenue("aster", price=100.0, positions=[],
                    maker_poll=[{"status": "NEW", "cum": 0.0},
                                {"status": "PARTIALLY_FILLED", "cum": 4.0}])
    sv = FakeVenue("bybit", price=100.5, positions=[])
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5, config=_maker_cfg(),
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    # remainder cancelled, position = the ACTUAL maker fill (6 → short 6 too)
    assert lv.cancelled and len(lv.cancelled) == 1
    rows = load_pure_futures_positions(path)
    assert rows and rows[0]["status"] == "open"
    assert abs(rows[0]["long_qty"] - 4.0) < 1e-6
    assert abs(rows[0]["short_qty"] - 4.0) < 1e-6
    maker_rows = [e for e in res.executed if e.get("post_only")]
    assert maker_rows[0]["status"] == "partial"
    assert res.ok, res.logs


def test_maker_zero_fill_falls_back_to_taker():
    path = _path("maker-zero")
    lv = MakerVenue("aster", price=100.0, positions=[],
                    maker_poll=[{"status": "NEW", "cum": 0.0, "stop": True}])
    sv = FakeVenue("bybit", price=100.5, positions=[])
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5, config=_maker_cfg(),
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert res.ok and res.state == "filled", res.logs
    assert lv.cancelled  # remainder (full qty) cancelled
    # taker fallback used a DIFFERENT client_oid than the maker attempt
    taker_rows = [t for t in lv.trades if t["type"] == "open_long"]
    assert taker_rows and taker_rows[0]["client_oid"] != lv.maker_orders[0]["client_oid"]
    rows = load_pure_futures_positions(path)
    assert rows and rows[0]["status"] == "open"


def test_maker_reject_falls_back_to_taker():
    path = _path("maker-reject")
    lv = MakerVenue("aster", price=100.0, positions=[],
                    maker_place=(False, {"error": "post-only would cross"}))
    sv = FakeVenue("bybit", price=100.5, positions=[])
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5, config=_maker_cfg(),
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert res.ok and res.state == "filled", res.logs
    assert lv.maker_orders and lv.cancelled == []
    taker_rows = [t for t in lv.trades if t["type"] == "open_long"]
    assert taker_rows
    rows = load_pure_futures_positions(path)
    assert rows and rows[0]["status"] == "open"


def test_maker_no_book_falls_back_without_maker_order(monkeypatch):
    path = _path("maker-nobook")

    def no_books(vids, base, quote, limit=50):
        return {}

    monkeypatch.setattr(spread_signal, "fetch_books", no_books)
    lv = MakerVenue("aster", price=100.0, positions=[])
    sv = FakeVenue("bybit", price=100.5, positions=[])
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5, config=_maker_cfg(),
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert res.ok and res.state == "filled", res.logs
    assert lv.maker_orders == []  # never placed
    rows = load_pure_futures_positions(path)
    assert rows and rows[0]["status"] == "open"


def test_maker_ambiguous_cancel_is_unknown_fail_closed():
    path = _path("maker-unknown")
    lv = MakerVenue("aster", price=100.0, positions=[],
                    maker_poll=[{"status": "NEW", "cum": 0.0, "stop": True}],
                    maker_cancel_ok=False)
    sv = FakeVenue("bybit", price=100.5, positions=[])
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5, config=_maker_cfg(),
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    # fail-closed: the maker leg reported UNKNOWN → verified flat on the
    # positions API → clean abort, no hedge leg fired, nothing recorded open.
    # A still-working order that later fills is caught by orphan detection.
    assert not res.ok and res.state == "aborted"
    assert [t["type"] for t in sv.trades] == []
    assert not load_pure_futures_positions(path)
    # the intent stays unresolved for startup recovery (submitted_unknown):
    # the journal appends per-state deltas — merge records by intent_id first
    lines = [json.loads(l) for l in ij._journal_file.read_text().splitlines()]
    by_id: dict[str, dict] = {}
    for rec in lines:
        by_id[rec["intent_id"]] = {**by_id.get(rec["intent_id"], {}), **rec}
    mk = [r for r in by_id.values()
          if r.get("venue") == "aster"
          and r.get("state") in ("pending", "submitted_unknown")]
    assert mk, lines


def test_maker_off_when_venue_not_listed():
    path = _path("maker-off")
    lv = MakerVenue("aster", price=100.0, positions=[])
    sv = FakeVenue("bybit", price=100.5, positions=[])
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5,
        config=_maker_cfg(makerEntryVenues=["bybit"]),  # maker on the OTHER leg
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert res.ok and res.state == "filled"
    assert lv.maker_orders == [] and lv.cancelled == []


def test_maker_entry_bybit_partial_canceled_is_terminal():
    """'PartiallyFilledCanceled' (bybit) is terminal: the poll stops, the
    partial fill IS the position, the hedge sizes to the actual qty."""
    path = _path("maker-pfc")
    lv = MakerVenue("aster", price=100.0, positions=[],
                    maker_poll=[{"status": "PartiallyFilledCanceled", "cum": 4.0,
                                 "stop": True}])
    sv = FakeVenue("bybit", price=100.5, positions=[])
    res = open_spread_pair(
        "WLD", "aster", "bybit", 1000.0, mode="real",
        signal=_sig(), entry_spread_pct=0.5, config=_maker_cfg(),
        long_venue=lv, short_venue=sv, positions_path=path,
    )
    assert res.ok and res.state == "filled", res.logs
    assert lv.cancelled == []  # terminal already — no cancel round-trips
    rows = load_pure_futures_positions(path)
    assert rows and abs(rows[0]["long_qty"] - 4.0) < 1e-6
    assert abs(rows[0]["short_qty"] - 4.0) < 1e-6


def test_maker_terminal_status_normalization():
    from execution.spread_convergence_executor import _maker_terminal
    # terminal across adapters (spellings vary)
    for st in ("Filled", "FILLED", "Cancelled", "CANCELED", "Rejected",
               "PartiallyFilledCanceled", "partially_canceled",
               "filled_partial", "EXPIRED_IN_MATCH", "Deactivated"):
        assert _maker_terminal(st), st
    # WORKING states must never match (bybit 'PartiallyFilled' = still filling)
    for st in ("", "NEW", "New", "PARTIALLY_FILLED", "PartiallyFilled",
               "UNTRIGGERED", "partially filled"):
        assert not _maker_terminal(st), st
    assert not _maker_terminal("") and not _maker_terminal(None)  # type: ignore[arg-type]
