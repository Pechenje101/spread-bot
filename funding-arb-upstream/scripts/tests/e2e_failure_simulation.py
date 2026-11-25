#!/usr/bin/env python3
"""E2E execution-failure simulation (report v3 §15.2 / Phase F item 4).

Replays the report's failure scenarios against the REAL executor with
scriptable FakeVenues (offline, no exchange traffic) and asserts the ledger
ends in the documented safe state for each failure:

    partial first leg      → rebalance trim → hedged (or skewed, manual alert)
    timeout after accept.  → UNKNOWN, no further orders, recovery owns it
    reject of second leg   → verified rollback of the first leg
    rollback failure       → NAKED + manual alert
    exchange outage (close)→ close refused, position stays open (fail-closed)
    close unverified       → position kept open, never assumed flat

Run: PYTHONPATH=scripts python3 scripts/tests/e2e_failure_simulation.py
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Offline guarantee: the executor's Gate-2 hedge re-projection calls
# market.spread_signal.fetch_books — with network available it would pull a
# REAL book and its verdict would depend on live market state, making this
# script non-deterministic. Raise instead → the executor logs "re-check
# skipped" and proceeds on the pre-trade signal (the documented degradation).
import market.spread_signal as spread_signal_mod  # noqa: E402


def _no_network(*a, **k):
    raise RuntimeError("network disabled in failure simulation (e2e script)")


spread_signal_mod.fetch_books = _no_network

from execution.pure_futures_executor import (  # noqa: E402
    _record_position,
    load_pure_futures_positions,
)
from execution.spread_convergence_executor import (  # noqa: E402
    close_spread_pair,
    open_spread_pair,
)

TMP = Path(tempfile.gettempdir()) / "funding-arb-e2e-failure-sim"


def _path(name: str) -> Path:
    TMP.mkdir(parents=True, exist_ok=True)
    p = TMP / f"{name}.json"
    if p.exists():
        p.unlink()
    return p


def _sig() -> dict[str, Any]:
    return {
        "direction": "forward", "qty_base_target": 10.0, "qty_base_fillable": 10.0,
        "long_entry_price": 100.0, "short_entry_price": 100.5,
        "long_worst_price": 100.2, "short_worst_price": 100.3,
        "gross_entry_spread_pct": 0.5, "net_edge_pct": 0.3,
    }


class ScriptVenue:
    """Venue replaying a fixed per-order script + position simulation."""

    def __init__(self, venue_id: str, price: float = 100.0):
        self.venue_id = venue_id
        self.price = price
        self._positions: list[dict] = []
        self.script: list[dict] = []
        self.trades: list[dict] = []
        self.positions_error = False

    def set_positions(self, positions: list[dict]) -> None:
        self._positions = list(positions)

    def _apply(self, base: str, typ: str, qty: float) -> None:
        if qty <= 0:
            return
        side = "long" if typ in ("open_long", "close_long") else "short"
        delta = qty if typ.startswith("open") else -qty
        for p in self._positions:
            if str(p.get("symbol", "")).upper().startswith(base.upper()) \
                    and str(p.get("side", "")).lower() == side:
                new = float(p.get("qty", 0) or 0) + delta
                if new <= 1e-9:
                    self._positions.remove(p)
                else:
                    p["qty"] = new
                return
        if delta > 0:
            self._positions.append({"symbol": f"{base.upper()}USDT", "side": side, "qty": delta})

    def fetch_futures_positions(self, quote: str = "USDT"):
        if self.positions_error:
            raise RuntimeError("positions api down")
        return list(self._positions)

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
            res = dict(self.script.pop(0)) if self.script else \
                {"status": "filled", "exec_qty": t["amount_base"], "exec_price": self.price}
            res.setdefault("symbol", t["symbol"])
            res.setdefault("type", t["type"])
            if not dry_run and res.get("status") in ("filled", "partial"):
                self._apply(t["symbol"], t["type"], float(res.get("exec_qty") or 0))
            out.append(res)
        return out


def _open_with(lv: ScriptVenue, sv: ScriptVenue, ledger: Path, cfg: dict | None = None):
    return open_spread_pair(
        "DOOD", "aster", "bybit", 1000.0,
        mode="real", dry_run=False, quote="USDT", signal=_sig(),
        entry_spread_pct=0.5, config=cfg or {"spreadConvergence": {}},
        positions_path=ledger, long_venue=lv, short_venue=sv,
        qty_tolerance_pct=0.1,
    )


def _state(ledger: Path) -> str:
    rows = load_pure_futures_positions(ledger)
    return str(rows[0].get("state", "hedged")) if rows else "no-position"


def main() -> int:
    pytest_monkeypatch_time()
    # keep the standalone run off the real runtime state (same isolation the
    # pytest conftest provides)
    import execution.intent_journal as ij

    ij._journal_file = TMP / "intents.jsonl"
    if ij._journal_file.exists():
        ij._journal_file.unlink()  # stale pending intents from a previous run
    # the §8.3 breaker counter is shared runtime state — isolate it too
    import core.risk_engine as re_

    re_.BREAKER_STATE_PATH = TMP / "risk_state.json"

    results: list[tuple[str, str, bool]] = []

    # ── 1. Partial first leg → rebalance trims to the smaller side ────────
    ledger = _path("s1")
    lv, sv = ScriptVenue("aster"), ScriptVenue("bybit")
    lv.script = [{"status": "filled", "exec_qty": 10.0, "exec_price": 100.0}]
    sv.script = [{"status": "partial", "exec_qty": 8.0, "exec_price": 100.5}]
    sv.script.append({"status": "filled", "exec_qty": 2.0, "exec_price": 100.5})  # trim
    res = _open_with(lv, sv, ledger)
    # the trim REDUCES the oversized leg (never enlarges): both legs end at 8.0
    ok = res.ok and _state(ledger) == "hedged" \
        and abs(float(lv._positions[0]["qty"]) - 8.0) < 1e-6 \
        and abs(float(sv._positions[0]["qty"]) - 8.0) < 1e-6
    results.append(("partial first leg → trim rebalance → hedged", res.state, ok))

    # ── 2. Timeout after acceptance on the FIRST leg ──────────────────────
    # Sequential path: order reply UNKNOWN → positions probe verified flat →
    # clean abort, SECOND leg never sent, intent stays PENDING for recovery.
    ledger = _path("s2")
    lv, sv = ScriptVenue("aster"), ScriptVenue("bybit")
    lv.script = [{"status": "unknown", "error": "timeout after acceptance"}]
    lv.set_positions([])  # flat
    res = _open_with(lv, sv, ledger)
    from execution.intent_journal import pending_intents

    pending = pending_intents(mode="real", path=ij._journal_file)
    ok = res.state == "aborted" and len(sv.trades) == 0 and len(pending) == 1
    results.append(("timeout after acceptance → abort, hedge never sent, "
                    "intent PENDING", res.state, ok))

    # ── 3. Second leg rejected → verified rollback of the first ───────────
    ledger = _path("s3")
    lv, sv = ScriptVenue("aster"), ScriptVenue("bybit")
    lv.script = [{"status": "filled", "exec_qty": 10.0, "exec_price": 100.0}]
    sv.script = [{"status": "failed", "error": "reject"}]
    lv.script.append({"status": "filled", "exec_qty": 10.0, "exec_price": 100.0})  # rollback
    res = _open_with(lv, sv, ledger)
    ok = res.state == "rolled_back" and not load_pure_futures_positions(ledger) \
        and not lv._positions
    results.append(("second leg reject → verified rollback", res.state, ok))

    # ── 4. Rollback fails → NAKED + alert ─────────────────────────────────
    ledger = _path("s4")
    lv, sv = ScriptVenue("aster"), ScriptVenue("bybit")
    lv.script = [{"status": "filled", "exec_qty": 10.0, "exec_price": 100.0}]
    sv.script = [{"status": "failed", "error": "reject"}]
    lv.script.append({"status": "failed", "error": "rollback reject"})  # rollback fails
    res = _open_with(lv, sv, ledger)
    ok = res.state == "naked" and len(lv._positions) == 1
    results.append(("rollback failure → NAKED (manual action)", res.state, ok))

    # ── 5. Exchange outage during close → refused, position stays open ────
    ledger = _path("s5")
    lv, sv = ScriptVenue("aster"), ScriptVenue("bybit")
    res = _open_with(lv, sv, ledger)
    assert res.ok and res.state == "filled", "precondition: clean open for close test"
    lv.positions_error = True  # outage: positions API down
    res_close = close_spread_pair(
        load_pure_futures_positions(ledger)[0]["id"], mode="real", dry_run=False,
        config={"spreadConvergence": {}}, positions_path=ledger,
        long_venue=lv, short_venue=sv,
    )
    rows = load_pure_futures_positions(ledger)
    ok = not res_close.ok and rows and rows[0].get("status") == "open"
    results.append(("exchange outage during close → fail-closed, still open",
                    res_close.state, ok))

    # ── 6. Partial close fills, verification unavailable → keep open ──────
    ledger = _path("s6")
    lv, sv = ScriptVenue("aster"), ScriptVenue("bybit")
    res = _open_with(lv, sv, ledger)
    sv.script = [{"status": "unknown", "error": "close reply lost"}]
    sv.positions_error = True
    res_close = close_spread_pair(
        load_pure_futures_positions(ledger)[0]["id"], mode="real", dry_run=False,
        config={"spreadConvergence": {}}, positions_path=ledger,
        long_venue=lv, short_venue=sv,
    )
    rows = load_pure_futures_positions(ledger)
    ok = not res_close.ok and rows and rows[0].get("status") == "open"
    results.append(("unverified close → position kept open (never assumed flat)",
                    res_close.state, ok))

    print("═══ execution-failure simulation (report §15.2) ═══")
    failed = 0
    for name, state, ok in results:
        mark = "✓" if ok else "✗"
        failed += 0 if ok else 1
        print(f"  [{mark}] {name}: final state={state}")
    if failed:
        print(f"FAILED: {failed} scenario(s)")
        return 1
    print("all failure scenarios end in the documented safe state")
    return 0


def pytest_monkeypatch_time() -> None:
    """Kill sleeps for speed without touching production code."""
    orig = time.sleep
    time.sleep = lambda s: None if s <= 0.5 else orig(s)  # keep ladder sleeps meaningful


if __name__ == "__main__":
    sys.exit(main())
