#!/usr/bin/env python3
"""Live smoke test for the WebSocket quote stream (public data, no keys).

Connects to every supported venue for one liquid + one thin symbol, keeps the
stream alive for ~15s and reports: connection status, message counts, sync
state, best bid/ask from WS vs REST (cross-check), and update latency.
Also prints the first raw message per venue (debug aid when a parser drifts
from the real feed).

Usage:  python3 scripts/tools/ws_quotes_smoke.py [--symbols ERA DOOD] [--seconds 15]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from market import ws_books  # noqa: E402
from market.futures_depth import fetch_futures_depth  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="+", default=["ERA", "DOOD"])
    ap.add_argument("--seconds", type=float, default=15.0)
    args = ap.parse_args()

    venues = sorted(ws_books.WS_VENUES)
    print(f"[smoke] venues={venues} symbols={args.symbols} window={args.seconds}s")
    stream = ws_books.start_stream(max_stale_sec=10.0)
    pairs = {(v, b) for v in venues for b in args.symbols}
    stream.ensure_started(pairs, "USDT")

    # capture the first raw message per venue for format debugging
    first_raw: dict[str, str] = {}
    orig_handle = {}
    for v, w in stream.workers.items():
        orig_handle[v] = w.handle_message

        def make_handler(vid: str, inner):
            def h(payload):
                if vid not in first_raw:
                    first_raw[vid] = payload[:220] if isinstance(payload, str) else repr(payload)[:220]
                return inner(payload)
            return h

        w.handle_message = make_handler(v, orig_handle[v])  # type: ignore[method-assign]

    time.sleep(args.seconds)

    print("\n================ WS vs REST cross-check ================")
    for v in venues:
        w = stream.workers.get(v)
        if w is None:
            print(f"{v:12s} NO WORKER")
            continue
        st = w.stats()
        print(f"{v:12s} status={st['status']:10s} connects={st['connects']} "
              f"err={st['last_error'][:40]!r}")
        raw = first_raw.get(v)
        if raw:
            print(f"             first-msg: {raw[:110]}")
        for b in args.symbols:
            info = st["bases"].get(b.upper(), {})
            got = stream.get_book(v, b)
            if got is None:
                print(f"  {b:5s} WS=unavailable (synced={info.get('synced')} "
                      f"msgs={info.get('msgs')} resyncs={info.get('resyncs')} "
                      f"age={info.get('age_ms')}ms)")
                continue
            book, age = got
            ws_bb, ws_ba = book["bids"][0][0], book["asks"][0][0]
            try:
                rest = fetch_futures_depth(v, b, "USDT", limit=10)
                r_bb, r_ba = rest["bids"][0][0], rest["asks"][0][0]
                drift = max(abs(ws_bb - r_bb) / r_bb * 100, abs(ws_ba - r_ba) / r_ba * 100)
                match = "OK" if drift < 0.05 else f"DRIFT {drift:.3f}%"
                print(f"  {b:5s} WS bb/ba={ws_bb}/{ws_ba}  REST bb/ba={r_bb}/{r_ba}  "
                      f"age={age*1000:.0f}ms  msgs={info['msgs']}  {match}")
            except Exception as e:
                print(f"  {b:5s} WS bb/ba={ws_bb}/{ws_ba}  REST failed: {e}")

    print("\n================ stats dump ================")
    print(json.dumps(stream.stats(), indent=2, ensure_ascii=False))
    ws_books.stop_all()


if __name__ == "__main__":
    main()
