"""Shared test fixtures.

Offline guarantee: the execution-path tests use FakeVenue objects, but the
executor's price-protection gate (always-on hedge re-projection) calls
`market.spread_signal.fetch_books`, whose REST path would hit the live
exchange from a unit test. Blocking the network dependency (fetch_futures_depth)
keeps every test offline: `fetch_books` degrades to per-venue book=None, and
the gate proceeds on the pre-trade signal with a "short book unavailable" log —
exactly the behavior tests were written against.

Tests that exercise the signal layer itself (tests/test_ws_books.py) monkeypatch
this same dependency (or ws_books.stream) inside the test body, which overrides
this autouse fixture — they keep full control.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Make the suite runnable from ANY cwd (CI runs `python -m pytest
# scripts/tests/` from the repo root; a developer runs it from scripts/).
# Without this, `import market.spread_signal` below only resolves when
# scripts/ happens to be sys.path[0] (python -m from scripts/) — the exact
# import error that turned CI red.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # → scripts/

import pytest

import market.spread_signal as spread_signal


@pytest.fixture(autouse=True)
def _offline_rest_depth(monkeypatch):
    def no_network(*a, **k):
        raise RuntimeError("network disabled in unit tests (tests/conftest.py)")

    monkeypatch.setattr(spread_signal, "fetch_futures_depth", no_network)
    yield


@pytest.fixture(autouse=True)
def _isolated_runtime_state(tmp_path, monkeypatch):
    """Redirect every shared runtime-state file to tmp for EACH test.

    Phase D/E added real-file writers on the execution path (the §8.3 API
    error breaker, the kill switch, the SQLite mirror). Without this fixture
    a suite run accumulates errors in scripts/data/spread-convergence/
    risk_state.json and the API-error breaker then blocks entries in later
    tests (and pollutes the operator's real counters).
    """
    import core.kill_switch as ks
    import core.persistence as pers
    import core.risk_engine as re_
    import execution.intent_journal as ij
    import market.spread_signal as sig

    monkeypatch.setattr(ks, "KILL_SWITCH_PATH", tmp_path / "killswitch.json")
    monkeypatch.setattr(ks, "HISTORY_PATH", tmp_path / "killswitch.history.jsonl")
    monkeypatch.setattr(re_, "BREAKER_STATE_PATH", tmp_path / "risk_state.json")
    monkeypatch.setattr(pers, "_db_file", tmp_path / "state.db")
    monkeypatch.setattr(ij, "_journal_file", tmp_path / "intents.jsonl")
    monkeypatch.setattr(sig, "BOOK_FRESHNESS_PATH", tmp_path / "book_freshness.json")
    re_.reset_unpersisted_api_errors()  # in-memory twin of the breaker state file
    yield
