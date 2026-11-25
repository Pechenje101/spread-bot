#!/usr/bin/env python3
"""Extra hermetic coverage for market/settlement_schedule.py, market/parallel_fetch.py
and market/futures_depth.py (no network — every HTTP helper is monkeypatched).

Complements the existing tests without duplicating them:
  - settlement_schedule: the per-venue REST payload parsing inside
    ``_fetch_next_ts`` (bybit/aster/binance/okx/bitget) and the ``_symbol``
    branches the older tests skip — canned JSON via a fake ``http_get_json``;
  - parallel_fetch: empty input, error swallowing/re-raise, the
    ``as_completed`` timeout path and ``fetch_assets_market_parallel``;
  - futures_depth: binance/bybit/bitget/okx payload parsing, the OKX ctVal
    cache, malformed level rows, the hyperliquid + dYdX fetchers (fake
    ``urlopen``), the depth mid<=0 guard and fail-closed ``check_pair_depth``.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from market import futures_depth as fd  # noqa: E402
from market import parallel_fetch as pf  # noqa: E402
from market import settlement_schedule as ss  # noqa: E402


class _FakeHTTP:
    """Drop-in for venues.http_util.http_get_json: returns the canned payload
    (or raises it, if an exception) regardless of the URL; records every call."""

    def __init__(self, payload):
        self.payload = payload
        self.urls: list[str] = []
        self.calls = 0

    def __call__(self, url, **kwargs):
        self.calls += 1
        self.urls.append(url)
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


@pytest.fixture(autouse=True)
def _clean_module_caches():
    ss.clear_cache()
    fd._OKX_CTVAL_CACHE = None
    yield
    ss.clear_cache()
    fd._OKX_CTVAL_CACHE = None


# ---------------------------------------------------------------------------
# market/settlement_schedule.py — venue payload parsing (_fetch_next_ts)
# ---------------------------------------------------------------------------


def test_symbol_bitget_and_default_branches():
    assert ss._symbol("bitget", "dood", "usdt") == "DOODUSDT"
    assert ss._symbol("hyperliquid", "sol", "usdt") == "SOLUSDT"  # default branch


def test_fetch_next_ts_bybit_parses_list_rows(monkeypatch):
    http = _FakeHTTP({"result": {"list": [{"nextFundingTime": "1793232000000"}]}})
    monkeypatch.setattr(ss, "http_get_json", http)
    assert ss._fetch_next_ts("bybit", "DOOD", "USDT") == 1_793_232_000_000
    assert http.urls == [
        "https://api.bybit.com/v5/market/tickers?category=linear&symbol=DOODUSDT"
    ]


def test_fetch_next_ts_bybit_missing_or_zero_rows(monkeypatch):
    for payload in (
        {"result": {"list": []}},
        {"result": {"list": [{"nextFundingTime": 0}]}},
        {"result": {"list": [{}]}},
        {"result": None},
    ):
        monkeypatch.setattr(ss, "http_get_json", _FakeHTTP(payload))
        assert ss._fetch_next_ts("bybit", "DOOD", "USDT") is None


def test_fetch_next_ts_binance_and_aster(monkeypatch):
    http = _FakeHTTP({"nextFundingTime": 123})
    monkeypatch.setattr(ss, "http_get_json", http)
    assert ss._fetch_next_ts("binance", "DOOD", "USDT") == 123
    assert "fapi.binance.com" in http.urls[0]

    # Defensive: a no-symbol request variant returns a list payload.
    http = _FakeHTTP([{"nextFundingTime": "456"}])
    monkeypatch.setattr(ss, "http_get_json", http)
    assert ss._fetch_next_ts("aster", "ERA", "USDT") == 456
    assert "fapi.asterdex.com" in http.urls[0]

    monkeypatch.setattr(ss, "http_get_json", _FakeHTTP([]))
    assert ss._fetch_next_ts("aster", "ERA", "USDT") is None


def test_fetch_next_ts_okx(monkeypatch):
    http = _FakeHTTP({"data": [{"nextFundingTime": "999"}]})
    monkeypatch.setattr(ss, "http_get_json", http)
    assert ss._fetch_next_ts("okx", "SOL", "USDT") == 999
    assert http.urls == [
        "https://www.okx.com/api/v5/public/funding-rate?instId=SOL-USDT-SWAP"
    ]

    monkeypatch.setattr(ss, "http_get_json", _FakeHTTP({"data": []}))
    assert ss._fetch_next_ts("okx", "SOL", "USDT") is None


def test_fetch_next_ts_bitget_scans_rows_for_symbol(monkeypatch):
    http = _FakeHTTP(
        {"data": [
            {"symbol": "otherusdt", "nextFundingTime": 1},
            {"symbol": "DOODUSDT", "nextFundingTime": 777},
        ]}
    )
    monkeypatch.setattr(ss, "http_get_json", http)
    assert ss._fetch_next_ts("bitget", "dood", "USDT") == 777  # case-insensitive match
    assert http.urls == [
        "https://api.bitget.com/api/v2/mix/market/tickers?instType=USDT-FUTURES"
    ]

    monkeypatch.setattr(
        ss, "http_get_json",
        _FakeHTTP({"data": [{"symbol": "XUSDT", "nextFundingTime": 1}]}),
    )
    assert ss._fetch_next_ts("bitget", "DOOD", "USDT") is None  # symbol not listed

    monkeypatch.setattr(
        ss, "http_get_json",
        _FakeHTTP({"data": [{"symbol": "DOODUSDT", "nextFundingTime": 0}]}),
    )
    assert ss._fetch_next_ts("bitget", "DOOD", "USDT") is None  # ts 0 = unknown


def test_fetch_next_ts_http_failure_returns_none(monkeypatch):
    monkeypatch.setattr(ss, "http_get_json", _FakeHTTP(RuntimeError("boom")))
    assert ss._fetch_next_ts("bybit", "DOOD", "USDT") is None


def test_fetch_next_ts_unknown_venue_has_no_source(monkeypatch):
    monkeypatch.setattr(
        ss, "http_get_json",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("unknown venue must not hit http")
        ),
    )
    assert ss._fetch_next_ts("hyperliquid", "SOL", "USDT") is None


def test_next_settlement_ts_end_to_end_http_and_cache(monkeypatch):
    """Full path (http → parse → cache): the second call is served from cache."""
    http = _FakeHTTP(
        {"result": {"list": [{"nextFundingTime": int(time.time() * 1000) + 60_000}]}}
    )
    monkeypatch.setattr(ss, "http_get_json", http)
    t1 = ss.next_settlement_ts("bybit", "DOOD")
    t2 = ss.next_settlement_ts("bybit", "DOOD")
    assert http.calls == 1  # second call cached
    assert t1 is not None and t1 == t2


# ---------------------------------------------------------------------------
# market/parallel_fetch.py
# ---------------------------------------------------------------------------


def _boom(key):
    raise ValueError(f"nope:{key}")


def _error_recorder():
    seen: list[tuple[object, Exception]] = []

    def on_error(key, exc):
        seen.append((key, exc))

    return seen, on_error


def test_run_io_parallel_empty_keys():
    assert pf.run_io_parallel([], lambda k: (k, k)) == {}


def test_run_io_parallel_single_key_success():
    assert pf.run_io_parallel(["a"], lambda k: (k, k.upper())) == {"a": "A"}


def test_run_io_parallel_single_key_error_paths():
    seen, on_error = _error_recorder()
    # Swallowed + logged via on_error.
    assert pf.run_io_parallel(["a"], _boom, swallow_errors=True, on_error=on_error) == {}
    assert [k for k, _ in seen] == ["a"]
    assert isinstance(seen[0][1], ValueError)
    # Not swallowed → re-raised.
    with pytest.raises(ValueError):
        pf.run_io_parallel(["a"], _boom)


def test_run_io_parallel_multi_key_success():
    out = pf.run_io_parallel(["a", "b", "c"], lambda k: (k, k * 2), timeout=5.0)
    assert out == {"a": "aa", "b": "bb", "c": "cc"}


def test_run_io_parallel_multi_key_error_paths():
    def fn(key):
        if key == "bad":
            raise ValueError("nope")
        return key, key

    seen, on_error = _error_recorder()
    out = pf.run_io_parallel(["good", "bad"], fn, swallow_errors=True, on_error=on_error)
    assert out == {"good": "good"}
    assert [k for k, _ in seen] == ["bad"]
    with pytest.raises(ValueError):
        pf.run_io_parallel(["good", "bad"], fn)


def test_run_io_parallel_timeout_aborts_batch():
    """A task outliving the timeout aborts the whole batch: as_completed raises
    TimeoutError regardless of swallow_errors (the post-loop cancel branch is
    then unreachable by design)."""
    def fn(key):
        if key == "slow":
            time.sleep(0.3)
        return key, key

    seen, on_error = _error_recorder()
    with pytest.raises(TimeoutError):
        pf.run_io_parallel(
            ["fast", "slow"], fn, timeout=0.05, swallow_errors=True, on_error=on_error
        )
    assert seen == []  # the timeout is not routed through on_error


class _FakeVenue:
    def __init__(self, fail_on=()):
        self.fail_on = set(fail_on)
        self.calls: list[str] = []

    def fetch_asset_market(self, sym, quote, cfg):
        self.calls.append(sym)
        if sym in self.fail_on:
            raise ValueError(f"nope:{sym}")
        return {"sym": sym, "quote": quote, "cfg": cfg}


def test_fetch_assets_market_parallel_empty():
    assert pf.fetch_assets_market_parallel(_FakeVenue(), [], "USDT", None) == {}


def test_fetch_assets_market_parallel_on_error_isolates_failures():
    venue = _FakeVenue(fail_on=("BAD",))
    seen, on_error = _error_recorder()
    out = pf.fetch_assets_market_parallel(
        venue, ["OK1", "BAD", "OK2"], "USDT", {"k": 1}, on_error=on_error
    )
    assert out == {
        "OK1": {"sym": "OK1", "quote": "USDT", "cfg": {"k": 1}},
        "OK2": {"sym": "OK2", "quote": "USDT", "cfg": {"k": 1}},
    }
    assert [k for k, _ in seen] == ["BAD"]
    assert sorted(venue.calls) == ["BAD", "OK1", "OK2"]


def test_fetch_assets_market_parallel_without_on_error():
    venue = _FakeVenue()
    out = pf.fetch_assets_market_parallel(venue, ["A", "B"], "USDT", None)
    assert out == {
        "A": {"sym": "A", "quote": "USDT", "cfg": None},
        "B": {"sym": "B", "quote": "USDT", "cfg": None},
    }


# ---------------------------------------------------------------------------
# market/futures_depth.py — level parsing, OKX ctVal cache, venue payloads
# ---------------------------------------------------------------------------


def test_parse_levels_filters_bad_rows():
    raw = [
        ["100", "2"],     # ok
        [None, "1"],      # TypeError → skip
        ["abc", "1"],     # ValueError → skip
        ["100"],          # IndexError → skip
        ["100", "junk"],  # ValueError → skip
        ["-5", "1"],      # non-positive price → skip
        [0, 5],           # zero price → skip
        [100, 0],         # zero qty → skip
    ]
    assert fd._parse_levels(raw) == [(100.0, 2.0)]
    assert fd._parse_levels(None) == []
    assert fd._parse_levels([["50", "3"]], qty_mult=0.5) == [(50.0, 1.5)]


def test_okx_ctval_map_fetch_parse_and_cache(monkeypatch):
    http = _FakeHTTP({"data": [
        {"instId": "BTC-USDT-SWAP", "ctVal": "0.01"},
        {"instId": "ETH-USDT-SWAP", "ctVal": 0.1},
        {"instId": "", "ctVal": "5"},              # empty instId → skipped
        {"instId": "X-USDT-SWAP", "ctVal": "0"},   # ctVal <= 0 → skipped
        {"instId": "Y-USDT-SWAP"},                 # missing ctVal → skipped
    ]})
    monkeypatch.setattr(fd, "http_get_json", http)
    m1 = fd._okx_ctval_map()
    assert m1 == {"BTC-USDT-SWAP": 0.01, "ETH-USDT-SWAP": pytest.approx(0.1)}
    m2 = fd._okx_ctval_map()  # within the 1h TTL → served from cache
    assert len(http.urls) == 1 and m1 is m2


def test_okx_ctval_map_refetches_after_ttl(monkeypatch):
    stale = (time.time() - fd._OKX_CTVAL_TTL_S - 10, {"OLD-SWAP": 9.0})
    monkeypatch.setattr(fd, "_OKX_CTVAL_CACHE", stale)
    http = _FakeHTTP({"data": [{"instId": "NEW-USDT-SWAP", "ctVal": 2.0}]})
    monkeypatch.setattr(fd, "http_get_json", http)
    assert fd._okx_ctval_map() == {"NEW-USDT-SWAP": 2.0}
    assert len(http.urls) == 1  # stale entry expired → refetched


def test_okx_ctval_map_non_dict_payload(monkeypatch):
    monkeypatch.setattr(fd, "http_get_json", _FakeHTTP(["unexpected"]))
    assert fd._okx_ctval_map() == {}


def test_fetch_depth_binance(monkeypatch):
    http = _FakeHTTP({"bids": [["100", "1"]], "asks": [["101", "2"]]})
    monkeypatch.setattr(fd, "http_get_json", http)
    book = fd.fetch_futures_depth("binance", "DOOD", "USDT", limit=50)
    assert book == {"bids": [(100.0, 1.0)], "asks": [(101.0, 2.0)]}
    assert http.urls == ["https://fapi.binance.com/fapi/v1/depth?symbol=DOODUSDT&limit=50"]


def test_fetch_depth_bybit(monkeypatch):
    http = _FakeHTTP(
        {"result": {"b": [["100", "1"]], "a": [["101", "2"]], "ts": "1700000000000"}}
    )
    monkeypatch.setattr(fd, "http_get_json", http)
    book = fd.fetch_futures_depth("bybit", "DOOD", limit=500)  # limit clamped to 200
    assert book["bids"] == [(100.0, 1.0)]
    assert book["asks"] == [(101.0, 2.0)]
    assert book["ts"] == 1_700_000_000_000.0  # exchange publish time surfaced
    assert http.urls == [
        "https://api.bybit.com/v5/market/orderbook?category=linear&symbol=DOODUSDT&limit=200"
    ]


def test_fetch_depth_bybit_non_dict_payload(monkeypatch):
    monkeypatch.setattr(fd, "http_get_json", _FakeHTTP(["junk"]))
    assert fd.fetch_futures_depth("bybit", "DOOD") == {"bids": [], "asks": [], "ts": 0.0}


def test_fetch_depth_bitget(monkeypatch):
    http = _FakeHTTP({"data": {"bids": [["100", "1"]], "asks": [["101", "2"]]}})
    monkeypatch.setattr(fd, "http_get_json", http)
    book = fd.fetch_futures_depth("bitget", "DOOD", limit=100)  # clamped to 50
    assert book == {"bids": [(100.0, 1.0)], "asks": [(101.0, 2.0)]}
    assert http.urls == [
        "https://api.bitget.com/api/v2/mix/market/merge-depth"
        "?productType=USDT-FUTURES&symbol=DOODUSDT&limit=50"
    ]


def test_fetch_depth_bitget_non_dict_payload(monkeypatch):
    monkeypatch.setattr(fd, "http_get_json", _FakeHTTP(["junk"]))
    assert fd.fetch_futures_depth("bitget", "DOOD") == {"bids": [], "asks": []}


def test_fetch_depth_okx_multiplies_by_ctval(monkeypatch):
    monkeypatch.setattr(fd, "_okx_ctval_map", lambda: {"DOOD-USDT-SWAP": 0.5})
    http = _FakeHTTP({"data": [{"bids": [["100", "10"]], "asks": [["101", "20"]]}]})
    monkeypatch.setattr(fd, "http_get_json", http)
    book = fd.fetch_futures_depth("okx", "DOOD", limit=500)  # sz clamped to 400
    assert book == {"bids": [(100.0, 5.0)], "asks": [(101.0, 10.0)]}
    assert http.urls == [
        "https://www.okx.com/api/v5/market/books?instId=DOOD-USDT-SWAP&sz=400"
    ]


def test_fetch_depth_okx_missing_ctval_raises(monkeypatch):
    monkeypatch.setattr(fd, "_okx_ctval_map", lambda: {})
    monkeypatch.setattr(
        fd, "http_get_json", _FakeHTTP({"data": [{"bids": [], "asks": []}]})
    )
    with pytest.raises(RuntimeError, match="ctVal unavailable"):
        fd.fetch_futures_depth("okx", "DOOD")


def test_fetch_depth_unsupported_venue():
    with pytest.raises(ValueError, match="Unsupported venue"):
        fd.fetch_futures_depth("nosuchvenue", "BTC")


def test_fetch_depth_aster_surfaces_event_time(monkeypatch):
    """Aster fapi is Binance-compatible; ts comes from the event time E (else T)."""
    http = _FakeHTTP({"bids": [["100", "1"]], "asks": [["101", "2"]], "E": 1700000000000})
    monkeypatch.setattr(fd, "http_get_json", http)
    book = fd.fetch_futures_depth("aster", "ERA", "USDT", limit=50)
    assert book == {
        "bids": [(100.0, 1.0)],
        "asks": [(101.0, 2.0)],
        "ts": 1_700_000_000_000.0,
    }
    assert http.urls == ["https://fapi.asterdex.com/fapi/v1/depth?symbol=ERAUSDT&limit=50"]


def test_depth_usd_within_stops_at_window_edge():
    """Levels beyond the deviation window are excluded (cutoff, not full book)."""
    book = {
        "bids": [(99.9, 10.0), (99.0, 10.0)],   # 99.0 < 99.7 floor → excluded
        "asks": [(100.1, 10.0), (100.5, 10.0)],  # 100.5 > 100.3 cap → excluded
    }
    assert fd.depth_usd_within(book, "asks", 0.3) == pytest.approx(1001.0)
    assert fd.depth_usd_within(book, "bids", 0.3) == pytest.approx(999.0)


class _FakeUrlopenResp:
    """Minimal urlopen() response: context manager returning canned JSON."""

    def __init__(self, payload):
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetch_hyperliquid_depth(monkeypatch):
    payload = {"levels": [
        # bids: one good row + malformed (ValueError) + non-positive px
        [{"px": "100", "sz": "3"}, {"px": "oops", "sz": "1"}, {"px": "-2", "sz": "1"}],
        # asks: good + missing px key (KeyError) + zero qty
        [{"px": "101", "sz": "2"}, {"sz": "2"}, {"px": "101", "sz": "0"}],
    ]}
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode())
        return _FakeUrlopenResp(payload)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    book = fd.fetch_futures_depth("hyperliquid", "dood")  # via public dispatcher
    assert captured["url"] == "https://api.hyperliquid.xyz/info"
    assert captured["body"] == {"type": "l2Book", "coin": "DOOD"}
    assert book["bids"] == [(100.0, 3.0)]
    assert book["asks"] == [(101.0, 2.0)]


def test_fetch_hyperliquid_depth_missing_levels(monkeypatch):
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=None: _FakeUrlopenResp({})
    )
    assert fd._fetch_hyperliquid_depth("BTC") == {"bids": [], "asks": []}


def test_fetch_dydx_depth(monkeypatch):
    payload = {
        "bids": [{"price": "100", "size": "4"}, {"price": "bad", "size": "1"}],
        "asks": [{"price": "101", "size": "5"}, {"size": "5"}],
    }
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["ua"] = req.get_header("User-agent")
        return _FakeUrlopenResp(payload)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    book = fd.fetch_futures_depth("dydx", "dood")  # via public dispatcher
    assert captured["url"] == (
        "https://indexer.dydx.trade/v4/orderbooks/perpetualMarket/DOOD-USD"
    )
    assert captured["ua"] == "Mozilla/5.0"
    assert book == {"bids": [(100.0, 4.0)], "asks": [(101.0, 5.0)]}


def test_fetch_dydx_depth_empty_payload(monkeypatch):
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=None: _FakeUrlopenResp({})
    )
    assert fd._fetch_dydx_depth("BTC") == {"bids": [], "asks": []}


# ---------------------------------------------------------------------------
# market/futures_depth.py — depth math guards and fail-closed pre-check
# ---------------------------------------------------------------------------


def test_depth_usd_within_guards():
    # Empty side → 0.
    assert fd.depth_usd_within({"bids": [(100.0, 1.0)], "asks": []}, "asks", 0.3) == 0.0
    # Non-positive mid → 0.
    assert fd.depth_usd_within(
        {"bids": [(0.0, 1.0)], "asks": [(0.0, 1.0)]}, "asks", 0.3
    ) == 0.0


def test_check_pair_depth_fail_closed_blocks_on_fetch_error():
    def fetcher_err(venue, base, quote):
        raise RuntimeError("down")

    ok, detail = fd.check_pair_depth(
        "binance", "okx", "BTC", 500, depth_fetcher=fetcher_err, fail_open=False
    )
    assert not ok
    assert "blocking open" in detail


def test_check_pair_depth_pass_detail():
    # mid=100, ±0.3% window: ask 100.1 and bid 99.9 both inside; ~$100k available.
    book = {"bids": [(99.9, 1000.0)], "asks": [(100.1, 1000.0)]}
    ok, detail = fd.check_pair_depth(
        "binance", "okx", "BTC", 500, depth_fetcher=lambda v, b, q: book
    )
    assert ok
    assert "long@binance" in detail and "short@okx" in detail


def test_check_pair_depth_fail_open_skips_failed_leg():
    def fetcher(venue, base, quote):
        if venue == "okx":
            raise RuntimeError("down")
        return {"bids": [(99.9, 1000.0)], "asks": [(100.1, 1000.0)]}

    ok, detail = fd.check_pair_depth(
        "binance", "okx", "BTC", 500, depth_fetcher=fetcher, fail_open=True
    )
    assert ok
    assert "short@okx: depth_fetch_failed" in detail


def test_check_pair_depth_thin_leg_blocks():
    thin = {"bids": [(99.9, 0.001)], "asks": [(100.1, 0.001)]}

    ok, detail = fd.check_pair_depth(
        "binance", "okx", "BTC", 500, depth_fetcher=lambda v, b, q: thin
    )
    assert not ok
    assert "long@binance" in detail  # long leg evaluated first and fails
    assert "only $0 within" in detail
