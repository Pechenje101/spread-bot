/**
 * Unit tests for the spread-convergence signal math (lib/signal.ts) —
 * the first automated tests of the web terminal. signal.ts is a pure
 * 1:1 port of scripts/market/spread_signal.py, so these cases double as
 * a parity net: entry/exit direction, VWAP fills, fee/buffer arithmetic
 * and the depth-shortfall rule.
 */

import { describe, expect, it } from "vitest";
import {
  computeEntrySignal,
  computeExitSignal,
  decideEntry,
  round6,
  vwapFill,
  EMPTY_FILL,
} from "../signal";
import type { Book } from "../venues";

const book = (bids: [number, number][], asks: [number, number][]): Book => ({ bids, asks });

const A = book([[99.9, 10]], [[100, 10]]); // «дешёвая» биржа: ask 100
const B = book([[100.5, 10]], [[100.6, 10]]); // «дорогая» биржа: bid 100.5

const OPTS = { tradeUsd: 1000, feeA: 0.04, feeB: 0.055, slippageBufferPct: 0.05, fundingBufferPct: 0 };

// gross = (100.5 − 100)/100 × 100 = 0.5%
// roundtrip = 2 × (0.04 + 0.055) = 0.19%; slippage 0.05% → net = 0.26%
describe("computeEntrySignal", () => {
  it("longs the cheaper venue, shorts the expensive one (VWAP entries)", () => {
    const sig = computeEntrySignal(A, B, "aster", "bybit", OPTS);
    expect(sig.ok).toBe(true);
    expect(sig.longVenue).toBe("a");
    expect(sig.shortVenue).toBe("b");
    expect(sig.longEntryPrice).toBe(100);
    expect(sig.shortEntryPrice).toBe(100.5);
    expect(sig.grossEntrySpreadPct).toBe(0.5);
    expect(sig.roundtripFeePct).toBe(0.19);
    expect(sig.netEdgePct).toBe(0.26);
    expect(sig.qtyBaseTarget).toBeCloseTo(10, 9); // 1000 / min(ask) = 1000/100
    expect(sig.depthShortfall).toBe(false);
  });

  it("flips direction when venue B is cheaper", () => {
    const sig = computeEntrySignal(B, A, "aster", "bybit", OPTS);
    expect(sig.ok).toBe(true);
    expect(sig.longVenue).toBe("b");
    expect(sig.shortVenue).toBe("a");
    expect(sig.grossEntrySpreadPct).toBeCloseTo(0.5, 6);
  });

  it("subtracts the funding buffer from the net edge", () => {
    const sig = computeEntrySignal(A, B, "aster", "bybit", { ...OPTS, fundingBufferPct: 0.2 });
    expect(sig.netEdgePct).toBeCloseTo(0.06, 6);
  });

  it("marks depth shortfall when a book cannot fill the target qty", () => {
    const thinB = book([[100.5, 2]], [[100.6, 10]]); // bids вмещают только 2
    const sig = computeEntrySignal(A, thinB, "aster", "bybit", OPTS);
    expect(sig.ok).toBe(true);
    expect(sig.qtyBaseTarget).toBeCloseTo(10, 9);
    expect(sig.qtyBaseFillable).toBeCloseTo(2, 9);
    expect(sig.depthShortfall).toBe(true);
  });

  it("fails on empty/zero asks, never invents prices", () => {
    const noAsks = book([[99.9, 10]], []);
    expect(computeEntrySignal(noAsks, B, "a", "b", OPTS).ok).toBe(false);
    // пустые BIDS важны на ШОРТ-ноге (продаём в биды дорогой биржи)
    const noBidsShort = book([], [[100.6, 10]]);
    const sig = computeEntrySignal(A, noBidsShort, "a", "b", OPTS);
    expect(sig.ok).toBe(false);
    expect(sig.reason).toBeTruthy();
  });
});

describe("decideEntry (entry hysteresis gate)", () => {
  const sig = computeEntrySignal(A, B, "aster", "bybit", OPTS); // netEdge 0.26

  it("enters when net edge ≥ threshold", () => {
    expect(decideEntry(sig, 0.26)).toBe(true);
    expect(decideEntry(sig, 0.2)).toBe(true);
  });

  it("blocks below threshold and on depth shortfall", () => {
    expect(decideEntry(sig, 0.3)).toBe(false);
    const thin = computeEntrySignal(A, book([[100.5, 2]], [[100.6, 10]]), "aster", "bybit", OPTS);
    expect(decideEntry(thin, 0.2)).toBe(false); // netEdge хватает, глубины нет
  });
});

describe("computeExitSignal", () => {
  it("exits long on bids, short on asks; capture = entry − exit spread", () => {
    // long закрывается продажей в биды (99.5), short — покупкой в аски (100.2)
    const longBook = book([[99.5, 10]], [[99.6, 10]]);
    const shortBook = book([[100.1, 10]], [[100.2, 10]]);
    const exit = computeExitSignal({ qtyBase: 10, entrySpreadPct: 0.5 }, longBook, shortBook);
    expect(exit.ok).toBe(true);
    expect(exit.longExitPrice).toBe(99.5);
    expect(exit.shortExitPrice).toBe(100.2);
    // (100.2 − 99.5)/99.5 × 100 = 0.703518%
    expect(exit.exitSpreadPct).toBeCloseTo(0.703518, 5);
    expect(exit.capturePct).toBeCloseTo(-0.203518, 5);
  });

  it("fails closed on an empty exit side", () => {
    const exit = computeExitSignal({ qtyBase: 10, entrySpreadPct: 0.5 }, book([], [[99.6, 10]]), B);
    expect(exit.ok).toBe(false);
    expect(exit.reason).toBeTruthy();
  });

  it("reports the fillable exit qty (min of the two legs)", () => {
    const longBook = book([[99.5, 4]], [[99.6, 10]]);
    const shortBook = book([[100.1, 10]], [[100.2, 9]]);
    const exit = computeExitSignal({ qtyBase: 10, entrySpreadPct: 0.5 }, longBook, shortBook);
    expect(exit.ok).toBe(true);
    expect(exit.qtyBaseFillable).toBeCloseTo(4, 9);
  });
});

describe("vwapFill", () => {
  it("top-of-book snapshot when qty is omitted", () => {
    const f = vwapFill([[100, 5], [99, 5]]);
    expect(f).toEqual({ avgPrice: 100, filledQty: 5, worstPrice: 100, notional: 500 });
  });

  it("VWAP across levels with the exact expected numbers", () => {
    const levels: [number, number][] = [[100, 1], [101, 1], [102, 2]];
    const f = vwapFill(levels, 2.5);
    // cost = 100 + 101 + 102×0.5 = 252 → avg 100.8, worst 102
    expect(f.filledQty).toBeCloseTo(2.5, 9);
    expect(f.avgPrice).toBeCloseTo(100.8, 9);
    expect(f.worstPrice).toBe(102);
    expect(f.notional).toBeCloseTo(252, 9);
  });

  it("partial fill when the book is thinner than the qty", () => {
    const f = vwapFill([[100, 1], [101, 1], [102, 2]], 10);
    expect(f.filledQty).toBeCloseTo(4, 9);
    expect(f.avgPrice).toBeCloseTo(101.25, 9); // (100+101+204)/4
  });

  it("empty levels → EMPTY_FILL; qty=0 → режим «котировка топа книги»", () => {
    expect(vwapFill([])).toEqual(EMPTY_FILL);
    // qty <= 0 документирован как «без объёма»: снапшот лучшего уровня
    expect(vwapFill([[100, 5]], 0)).toEqual({ avgPrice: 100, filledQty: 5, worstPrice: 100, notional: 500 });
  });
});

describe("round6", () => {
  it("rounds to 6 decimal places", () => {
    expect(round6(1.2345678)).toBe(1.234568);
    expect(round6(0)).toBe(0);
    expect(round6(-1.0000004)).toBe(-1);
  });
});
