/**
 * Golden-тест соответствия Python <-> TypeScript (P1-1).
 *
 * tests/fixtures/signal-cases.json — ответы БОЕВОЙ Python-реализации
 * (compute_entry_signal в funding-arb-upstream/scripts/market/spread_signal.py)
 * на 66 входных стаканов; файл генерирует tests/gen_signal_fixtures.py.
 * Порт src/lib/signal.ts должен давать те же числа с допуском 1e-6.
 *
 * Кейсы, где Python отклоняет сделку (пустые asks, нулевая цена), тоже часть
 * эталона: порт обязан отклонить их там же. Если формулу в signal.ts меняют
 * намеренно — Python-эталон и фикстры пересчитываются тем же коммитом.
 */

import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { computeEntrySignal, type EntrySignal } from "../signal";
import type { Book } from "../venues";

interface FixtureCase {
  id: string;
  category: string;
  comment: string;
  venueA: string;
  venueB: string;
  bookA: Book;
  bookB: Book;
  tradeUsd: number;
  feeA: number;
  feeB: number;
  slippageBufferPct: number;
  fundingBufferPct: number;
  expected: Record<string, unknown>;
}

const TOLERANCE = 1e-6;

/** snake_case ключей Python-эталона -> camelCase полей порта. */
const NUMERIC_FIELDS: [string, keyof EntrySignal][] = [
  ["net_edge_pct", "netEdgePct"],
  ["gross_entry_spread_pct", "grossEntrySpreadPct"],
  ["qty_base_target", "qtyBaseTarget"],
  ["qty_base_fillable", "qtyBaseFillable"],
  ["long_entry_price", "longEntryPrice"],
  ["short_entry_price", "shortEntryPrice"],
  ["long_worst_price", "longWorstPrice"],
  ["short_worst_price", "shortWorstPrice"],
  ["roundtrip_fee_pct", "roundtripFeePct"],
];

const fixturePath = path.join(process.cwd(), "tests", "fixtures", "signal-cases.json");
const fixtures = JSON.parse(readFileSync(fixturePath, "utf8")) as {
  _meta: { count: number; tolerance: number };
  cases: FixtureCase[];
};

function runCase(c: FixtureCase): EntrySignal {
  return computeEntrySignal(c.bookA, c.bookB, c.venueA, c.venueB, {
    tradeUsd: c.tradeUsd,
    feeA: c.feeA,
    feeB: c.feeB,
    slippageBufferPct: c.slippageBufferPct,
    fundingBufferPct: c.fundingBufferPct,
  });
}

describe("golden-фикстры сигнала (tests/fixtures/signal-cases.json)", () => {
  it("файл на месте, счётчик совпадает, обязательные классы кейсов покрыты", () => {
    expect(fixtures.cases).toHaveLength(fixtures._meta.count);
    expect(fixtures.cases.length).toBeGreaterThanOrEqual(40);
    expect(fixtures._meta.tolerance).toBe(TOLERANCE);

    const categories = new Set(fixtures.cases.map((c) => c.category));
    for (const required of ["direction", "insufficient_depth", "empty_book_side", "zero_ask", "huge_volume"]) {
      expect(categories.has(required), `нет категории ${required}`).toBe(true);
    }

    // оба направления входа
    const longVenues = new Set(
      fixtures.cases.filter((c) => c.expected.ok).map((c) => c.expected.long_venue)
    );
    expect(longVenues.has(fixtures.cases[0]!.venueA)).toBe(true);
    expect(longVenues.has(fixtures.cases[0]!.venueB)).toBe(true);
  });

  it("в каждом кейсе по 5 уровней на сторону (кроме кейсов с пустой стороной)", () => {
    for (const c of fixtures.cases) {
      for (const b of [c.bookA, c.bookB]) {
        for (const side of [b.bids, b.asks]) {
          const emptyAllowed = c.category === "empty_book_side" && side.length === 0;
          expect(side.length === 5 || emptyAllowed, `${c.id}`).toBe(true);
        }
      }
    }
  });
});

describe("computeEntrySignal совпадает с Python compute_entry_signal", () => {
  it("идентификаторы кейсов уникальны", () => {
    const ids = fixtures.cases.map((c) => c.id);
    expect(new Set(ids).size).toBe(ids.length);
  });

  for (const c of fixtures.cases) {
    it(`${c.id} — ${c.comment}`, () => {
      const sig = runCase(c);
      expect(sig.ok, "ok").toBe(c.expected.ok);

      if (!c.expected.ok) {
        // Python отклонил сделку — порт обязан отклонить её тоже
        expect(sig.reason, "reason").toBeTruthy();
        if (typeof c.expected.reason === "string") expect(sig.reason).toBe(c.expected.reason);
        return;
      }

      for (const [pyKey, tsKey] of NUMERIC_FIELDS) {
        const expected = c.expected[pyKey] as number;
        const actual = sig[tsKey] as number;
        expect(typeof c.expected[pyKey], `${pyKey} в эталоне`).toBe("number");
        const diff = Math.abs(actual - expected);
        expect(diff, `${pyKey}: port=${actual} python=${expected}`).toBeLessThanOrEqual(TOLERANCE);
      }
      expect(sig.longVenue).toBe(c.expected.long_venue === c.venueA ? "a" : "b");
      expect(sig.shortVenue).toBe(c.expected.short_venue === c.venueA ? "a" : "b");
      expect(sig.depthShortfall).toBe(c.expected.depth_shortfall);
    });
  }
});
