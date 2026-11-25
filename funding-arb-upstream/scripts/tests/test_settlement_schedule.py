#!/usr/bin/env python3
"""Hermetic tests for market/settlement_schedule.py (no network)."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from market import settlement_schedule as ss  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_cache():
    ss.clear_cache()
    yield
    ss.clear_cache()


def test_bybit_parses_next_funding_time(monkeypatch):
    monkeypatch.setattr(
        ss, "_fetch_next_ts", lambda v, b, q: 1_793_232_000_000
    )
    ts = ss.next_settlement_ts("bybit", "DOOD")
    assert ts == 1_793_232_000_000


def test_symbol_formats():
    assert ss._symbol("bybit", "dood", "usdt") == "DOODUSDT"
    assert ss._symbol("aster", "ERA", "USDT") == "ERAUSDT"
    assert ss._symbol("okx", "SOL", "USDT") == "SOL-USDT-SWAP"


def test_cache_hit_within_ttl(monkeypatch):
    calls = {"n": 0}

    def fake(v, b, q):
        calls["n"] += 1
        return int(time.time() * 1000) + 3_600_000

    monkeypatch.setattr(ss, "_fetch_next_ts", fake)
    t1 = ss.next_settlement_ts("bybit", "DOOD")
    t2 = ss.next_settlement_ts("bybit", "DOOD")
    assert calls["n"] == 1  # second call served from cache
    assert t1 == t2


def test_past_timestamp_refetches(monkeypatch):
    # A cached ts in the past means the settlement already happened — the
    # value must NOT be served from cache; every call refetches.
    calls = {"n": 0}

    def fake(v, b, q):
        calls["n"] += 1
        return int(time.time() * 1000) - 5_000  # always in the past

    monkeypatch.setattr(ss, "_fetch_next_ts", fake)
    ss.next_settlement_ts("bybit", "DOOD")
    ss.next_settlement_ts("bybit", "DOOD")
    assert calls["n"] == 2


def test_failure_returns_none_and_not_cached(monkeypatch):
    calls = {"n": 0}

    def fake(v, b, q):
        calls["n"] += 1
        return None

    monkeypatch.setattr(ss, "_fetch_next_ts", fake)
    assert ss.next_settlement_ts("bybit", "DOOD") is None
    assert ss.next_settlement_ts("bybit", "DOOD") is None
    assert calls["n"] == 2  # failures are never cached


def test_unsupported_venue_returns_none(monkeypatch):
    monkeypatch.setattr(
        ss, "_fetch_next_ts",
        lambda v, b, q: None,  # _fetch_next_ts itself returns None for unknown
    )
    assert ss.next_settlement_ts("lighter", "DOOD") is None


def test_thread_safety_smoke(monkeypatch):
    monkeypatch.setattr(
        ss, "_fetch_next_ts", lambda v, b, q: int(time.time() * 1000) + 60_000
    )
    errs: list[Exception] = []

    def worker():
        try:
            for _ in range(50):
                ss.next_settlement_ts("bybit", "DOOD")
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errs
