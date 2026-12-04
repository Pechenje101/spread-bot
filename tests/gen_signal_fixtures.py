#!/usr/bin/env python3
"""Golden-фикстры теста соответствия Python <-> TypeScript (P1-1).

Эталон считает единственная «боевая» реализация сигнала входа —
``compute_entry_signal`` из ``funding-arb-upstream/scripts/market/spread_signal.py``.
Её ответы сохраняются в ``tests/fixtures/signal-cases.json``, а тест
``src/lib/__tests__/signal.parity.test.ts`` сверяет с ними порт
``src/lib/signal.ts`` с допуском 1e-6.

    python3 tests/gen_signal_fixtures.py          # пересчитать и записать файл
    python3 tests/gen_signal_fixtures.py --check  # сверить файл с эталоном
                                                   # (код выхода 1 при расхождении)

Файл детерминирован: hand-кейсы заданы списком, случайные книги генерируются
с фиксированным зерном. Скрипт только читает код сигнала и ничего не пишет,
кроме указанного JSON-файла (и только без ``--check``).
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from typing import Any

BOT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = BOT_ROOT / "funding-arb-upstream" / "scripts"
FIXTURE_PATH = BOT_ROOT / "tests" / "fixtures" / "signal-cases.json"

# та же процедура импорта, что в scripts/tests/conftest.py
sys.path.insert(0, str(SCRIPTS_DIR))
from market.spread_signal import compute_entry_signal  # noqa: E402

VENUE_A = "aster"
VENUE_B = "bybit"
SYMBOL = "ERA"

#: поля ответа Python, которые попадают в эталон (ok-кейсы)
REFERENCE_KEYS = (
    "ok",
    "long_venue",
    "short_venue",
    "qty_base_target",
    "qty_base_fillable",
    "depth_shortfall",
    "long_entry_price",
    "short_entry_price",
    "long_worst_price",
    "short_worst_price",
    "gross_entry_spread_pct",
    "roundtrip_fee_pct",
    "net_edge_pct",
)

Book = dict[str, list[list[float]]]


def book(bids: list[list[float]], asks: list[list[float]]) -> Book:
    return {"bids": bids, "asks": asks}


def ladder(top: float, step: float, qty: float, levels: int = 5) -> list[list[float]]:
    """levels уровней от top с шагом step и одинаковым объёмом qty."""
    return [[round(top + i * step, 8), qty] for i in range(levels)]


def hand_cases() -> list[dict[str, Any]]:
    """Кейсы, подобранные вручную: каждое ветвление сигнала и граничные значения."""
    flat_a = book(ladder(99.9, -0.1, 50), ladder(100.0, 0.1, 50))
    flat_b = book(ladder(100.5, -0.1, 50), ladder(100.6, 0.1, 50))
    opts: dict[str, Any] = {
        "tradeUsd": 1000.0,
        "feeA": 0.04,
        "feeB": 0.055,
        "slippageBufferPct": 0.05,
        "fundingBufferPct": 0.0,
    }
    cases: list[dict[str, Any]] = []

    def add(cid: str, category: str, comment: str, book_a: Book, book_b: Book, **over: Any) -> None:
        cases.append(
            {
                "id": cid,
                "category": category,
                "comment": comment,
                "symbol": SYMBOL,
                "venueA": VENUE_A,
                "venueB": VENUE_B,
                "bookA": book_a,
                "bookB": book_b,
                **opts,
                **over,
            }
        )

    add("a_long_flat", "direction", "ask A ниже ask B: лонг на A, шорт на B", flat_a, flat_b)
    add("b_long_flat", "direction", "зеркально: ask B ниже ask A, лонг на B", flat_b, flat_a)
    add(
        "equal_top_asks_long_is_a",
        "direction",
        "топ-asks равны: лонг всегда первая биржа (<=)",
        book(ladder(99.9, -0.1, 50), ladder(100.0, 0.1, 50)),
        book(ladder(99.8, -0.1, 50), ladder(100.0, 0.1, 50)),
    )
    add(
        "vwap_three_ask_levels",
        "vwap",
        "лонг-нога выедает 3 уровня asks",
        book(ladder(99.9, -0.1, 50), [[100.0, 2], [100.5, 3], [101.0, 500], [101.5, 50], [102.0, 50]]),
        flat_b,
    )
    add(
        "vwap_three_bid_levels",
        "vwap",
        "шорт-нога выедает 3 уровня bids",
        flat_a,
        book([[100.5, 2], [100.0, 3], [99.5, 500], [99.0, 50], [98.5, 50]], ladder(100.6, 0.1, 50)),
    )
    add(
        "depth_short_short_side",
        "insufficient_depth",
        "bids дорогой биржи вмещают меньше целевого объёма",
        flat_a,
        book([[100.5, 1], [100.0, 1], [99.5, 1], [99.0, 1], [98.5, 1]], ladder(100.6, 0.1, 50)),
    )
    add(
        "depth_short_long_side",
        "insufficient_depth",
        "asks дешёвой биржи вмещают меньше целевого объёма",
        book(ladder(99.9, -0.1, 50), [[100.0, 1], [100.5, 1], [101.0, 1], [101.5, 1], [102.0, 1]]),
        flat_b,
    )
    add(
        "depth_short_both_sides",
        "insufficient_depth",
        "обе ноги с дефицитом глубины: берётся минимум",
        book(ladder(99.9, -0.1, 50), [[100.0, 1], [100.5, 1], [101.0, 1], [101.5, 1], [102.0, 1]]),
        book([[100.5, 3], [100.0, 3], [99.5, 3], [99.0, 3], [98.5, 3]], ladder(100.6, 0.1, 50)),
    )
    # хвост из уровней с нулевым объёмом останавливает проход: заполнение
    # определяется только первой строкой (target = 1000 / 100 = 10 base)
    add(
        "depth_just_above_999_tolerance",
        "insufficient_depth",
        "заполнено 99.95% цели — выше допуска 0.999, дефицита нет",
        flat_a,
        book([[100.5, 9.995], [100.0, 0], [99.5, 0], [99.0, 0], [98.5, 0]], ladder(100.6, 0.1, 50)),
    )
    add(
        "depth_just_below_999_tolerance",
        "insufficient_depth",
        "заполнено 99.0% цели — ниже допуска 0.999, дефицит глубины",
        flat_a,
        book([[100.5, 9.9], [100.0, 0], [99.5, 0], [99.0, 0], [98.5, 0]], ladder(100.6, 0.1, 50)),
    )
    add("empty_asks_a", "empty_book_side", "asks первой биржи пусты (нет цены для входа)", book(ladder(99.9, -0.1, 50), []), flat_b)
    add("empty_asks_b", "empty_book_side", "asks второй биржи пусты", flat_a, book(ladder(100.5, -0.1, 50), []))
    add("empty_bids_short_side", "empty_book_side", "bids дорогой биржи пусты — шорт-нога не исполняется", flat_a, book([], ladder(100.6, 0.1, 50)))
    add(
        "empty_bids_long_side_unused",
        "empty_book_side",
        "bids дешёвой биржи пусты, но для входа они не нужны (лонг берёт asks)",
        book([], ladder(100.0, 0.1, 50)),
        flat_b,
    )
    add("empty_both_sides_b", "empty_book_side", "вторая биржа без стакана целиком", flat_a, book([], []))
    add("zero_ask_a", "zero_ask", "топ-ask первой биржи равен 0", book(ladder(99.9, -0.1, 50), [[0.0, 50], [100.5, 50], [101.0, 50], [101.5, 50], [102.0, 50]]), flat_b)
    add("zero_ask_b", "zero_ask", "топ-ask второй биржи равен 0", flat_a, book(ladder(100.5, -0.1, 50), [[0.0, 50], [101.0, 50], [101.5, 50], [102.0, 50], [102.5, 50]]))
    add("huge_volume_large_notional", "huge_volume", "сделка $10 млн в глубокий стакан", book(ladder(99.9, -0.1, 1e9), ladder(100.0, 0.1, 1e9)), book(ladder(100.5, -0.1, 1e9), ladder(100.6, 0.1, 1e9)), tradeUsd=10_000_000.0)
    add(
        "huge_volume_tiny_price",
        "huge_volume",
        "дешёвый актив (цена ~1e-5): объём в базе ~1e8",
        book(ladder(0.00001233, -0.00000001, 1e8), ladder(0.00001234, 0.00000001, 1e8)),
        book(ladder(0.00001241, -0.00000001, 1e8), ladder(0.00001242, 0.00000001, 1e8)),
    )
    add(
        "huge_volume_partial_top_level",
        "huge_volume",
        "большой объём: два уровня целиком, третий — частично",
        book(ladder(99.9, -0.1, 7000), [[100.0, 7000], [100.1, 7000], [100.2, 7000], [100.3, 7000], [100.4, 7000]]),
        flat_b,
        tradeUsd=1_500_000.0,
    )
    add(
        "negative_spread",
        "sign",
        "перекрёстный стакан: шорт-нога (bid 99.0) дешевле лонга (ask 100.0), спред и edge отрицательные",
        book(ladder(99.9, -0.1, 50), ladder(100.0, 0.1, 50)),
        book(ladder(99.0, -0.1, 50), ladder(100.2, 0.1, 50)),
    )
    add("no_fees_no_buffers", "fees", "нулевые комиссии и буферы: net = gross", flat_a, flat_b, feeA=0.0, feeB=0.0, slippageBufferPct=0.0)
    add("large_fees_buffers", "fees", "комиссии и буферы больше спреда: edge сильно отрицательный", flat_a, flat_b, feeA=0.1, feeB=0.12, slippageBufferPct=0.3, fundingBufferPct=0.25)
    add("funding_buffer_only", "fees", "фьючерсный буфер 0.2% при нулевом слиппедже", flat_a, flat_b, slippageBufferPct=0.0, fundingBufferPct=0.2)
    add(
        "zero_qty_level_stops_walk",
        "vwap",
        "уровень с нулевым объёмом останавливает проход по стакану",
        book(ladder(99.9, -0.1, 50), [[100.0, 2], [100.5, 0], [101.0, 500], [101.5, 50], [102.0, 50]]),
        flat_b,
    )
    add(
        "reversed_venue_arguments",
        "direction",
        "те же книги, аргументы бирж переставлены местами",
        flat_b,
        flat_a,
        venueA=VENUE_B,
        venueB=VENUE_A,
        feeA=0.055,
        feeB=0.04,
    )
    return cases


def random_book(rng: random.Random, mid: float) -> Book:
    """Случайный стакан: 5 уровней на сторону, объёмы 0.1 … 10 000 (иногда тонкие)."""
    tick = 0.0001
    best_bid = round(mid - tick * rng.randint(1, 30), 6)
    best_ask = round(best_bid + tick * rng.randint(1, 30), 6)
    thin = rng.random() < 0.25

    def qty(i: int) -> float:
        if thin and i < rng.randint(1, 5):
            return round(10 ** rng.uniform(-3, 0), 6)
        return round(10 ** rng.uniform(-1, 4), 6)

    bids, asks = [], []
    price = best_bid
    for i in range(5):
        bids.append([price, qty(i)])
        price = round(price - tick * rng.randint(1, 40), 6)
    price = best_ask
    for i in range(5):
        asks.append([price, qty(i)])
        price = round(price + tick * rng.randint(1, 40), 6)
    return book(bids, asks)


def random_cases(count: int = 40) -> list[dict[str, Any]]:
    rng = random.Random(20261204)
    cases: list[dict[str, Any]] = []
    for i in range(count):
        mid_a = 10 ** rng.uniform(-5, 3)
        mid_b = mid_a * (1 + rng.uniform(-0.004, 0.004))
        cases.append(
            {
                "id": f"random-{i:02d}",
                "category": "random",
                "comment": f"детерминированный случайный кейс #{i} (зерно 20261204)",
                "symbol": SYMBOL,
                "venueA": VENUE_A,
                "venueB": VENUE_B,
                "bookA": random_book(rng, mid_a),
                "bookB": random_book(rng, mid_b),
                "tradeUsd": round(10 ** rng.uniform(1, 6.7), 2),
                "feeA": round(rng.uniform(0, 0.1), 4),
                "feeB": round(rng.uniform(0, 0.1), 4),
                "slippageBufferPct": round(rng.choice([0.0, rng.uniform(0, 0.3)]), 4),
                "fundingBufferPct": round(rng.choice([0.0, rng.uniform(0, 0.3)]), 4),
            }
        )
    return cases


def reference(case: dict[str, Any]) -> dict[str, Any]:
    """Ответ Python-реализации для кейса — ровно то, что считает боевой бот."""
    books = {
        case["venueA"]: {"book": case["bookA"]},
        case["venueB"]: {"book": case["bookB"]},
    }
    try:
        result = compute_entry_signal(
            case["symbol"],
            books,
            trade_usd=case["tradeUsd"],
            taker_fee_pct={case["venueA"]: case["feeA"], case["venueB"]: case["feeB"]},
            slippage_buffer_pct=case["slippageBufferPct"],
            funding_buffer_pct=case["fundingBufferPct"],
        )
    except (IndexError, KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        # пустые asks: Python падает на индексе, TypeScript возвращает ok=false —
        # обе реализации сделку отклоняют
        return {"ok": False, "python_raises": type(exc).__name__}
    if not result.get("ok"):
        return {"ok": False, "reason": result.get("reason")}
    return {key: result[key] for key in REFERENCE_KEYS}


def build() -> dict[str, Any]:
    cases = hand_cases() + random_cases()
    for case in cases:
        case["expected"] = reference(case)
    return {
        "_meta": {
            "generator": "tests/gen_signal_fixtures.py",
            "reference": "funding-arb-upstream/scripts/market/spread_signal.py::compute_entry_signal",
            "consumer": "src/lib/__tests__/signal.parity.test.ts",
            "tolerance": 1e-6,
            "count": len(cases),
        },
        "cases": cases,
    }


def serialize(payload: dict[str, Any]) -> str:
    return json.dumps(payload, indent=1, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    payload = build()
    text = serialize(payload)
    if "--check" in argv:
        if not FIXTURE_PATH.exists():
            print(f"FIXTURE MISSING: {FIXTURE_PATH}")
            return 1
        current = FIXTURE_PATH.read_text(encoding="utf-8")
        if current != text:
            print(f"FIXTURE STALE: {FIXTURE_PATH} отличается от эталона — перезапустите без --check")
            return 1
        print(f"FIXTURE OK: {payload['_meta']['count']} кейсов совпадают с Python-эталоном")
        return 0
    FIXTURE_PATH.parent.mkdir(parents=True, exist_ok=True)
    FIXTURE_PATH.write_text(text, encoding="utf-8")
    ok = sum(1 for c in payload["cases"] if c["expected"]["ok"])
    print(f"FIXTURE WRITTEN: {FIXTURE_PATH} — {len(payload['cases'])} кейсов, ok={ok}, rejected={len(payload['cases']) - ok}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
