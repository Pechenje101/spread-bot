/**
 * Идентификация контрактов и страж «мусорных» спредов (src/lib/contract.ts).
 *
 * Контекст: 1000PEPEUSDT и PEPEUSDT (а также kPEPE Hyperliquid) — разные
 * контракты одного актива с разной ценой за единицу инструмента. Движок
 * нормализует только количество, не цену, поэтому пара «1000PEPE против PEPE»
 * даёт спред в тысячи процентов. Свёртка множителей защищает watchlist,
 * ценовой страж — расчёт сигнала.
 */

import { describe, expect, it } from "vitest";

import { contractKey, GARBAGE_PRICE_RATIO, parseContract, priceScaleMismatch } from "../contract";

describe("parseContract — множители контракта", () => {
  it("обычный тикер: множитель 1, суффикс квоты отбрасывается", () => {
    expect(parseContract("ERA")).toEqual({ underlying: "ERA", multiplier: 1 });
    expect(parseContract("era")).toEqual({ underlying: "ERA", multiplier: 1 });
    expect(parseContract("BTCUSDT")).toEqual({ underlying: "BTC", multiplier: 1 });
    expect(parseContract("SOLUSDC")).toEqual({ underlying: "SOL", multiplier: 1 });
  });

  it("числовые префиксы сворачиваются к базовому активу и множителю", () => {
    expect(parseContract("1000PEPE")).toEqual({ underlying: "PEPE", multiplier: 1000 });
    expect(parseContract("10000SATS")).toEqual({ underlying: "SATS", multiplier: 10_000 });
    expect(parseContract("1000000MOG")).toEqual({ underlying: "MOG", multiplier: 1_000_000 });
  });

  it("K-префикс сознательно не сворачивается: неоднозначно с реальными тикерами на K", () => {
    // KAVA → AVA было бы ложной свёрткой (это разные монеты); килоконтракты
    // под другим именем (kPEPE против 1000PEPE) ловит ценовой страж
    expect(parseContract("KPEPE")).toEqual({ underlying: "KPEPE", multiplier: 1 });
    expect(parseContract("KAVA")).toEqual({ underlying: "KAVA", multiplier: 1 });
    expect(parseContract("KEY")).toEqual({ underlying: "KEY", multiplier: 1 });
  });

  it("число без активной части не считается множителем", () => {
    expect(parseContract("1000")).toEqual({ underlying: "1000", multiplier: 1 });
  });
});

describe("contractKey — свёртка для проверки watchlist", () => {
  it("ключ различает один актив под разными множителями", () => {
    expect(contractKey("PEPE")).toBe("PEPE×1");
    expect(contractKey("PEPEUSDT")).toBe("PEPE×1");
    expect(contractKey("1000PEPE")).toBe("PEPE×1000");
    expect(contractKey("10000PEPE")).toBe("PEPE×10000");
  });
});

describe("priceScaleMismatch — страж разных контрактов", () => {
  it("легитимные расхождения проходят: доли и единицы процентов", () => {
    expect(priceScaleMismatch(100, 101)).toBe(false);
    expect(priceScaleMismatch(100, 108)).toBe(false);
  });

  it("различие в разы больше порога — разные контракты", () => {
    expect(priceScaleMismatch(100, 501)).toBe(true);
    expect(priceScaleMismatch(0.0000121, 0.0121)).toBe(true); // PEPE против 1000PEPE
  });

  it("граница строгая: расхождение ровно в порог — ещё не «мусор»", () => {
    expect(GARBAGE_PRICE_RATIO).toBe(5);
    expect(priceScaleMismatch(100, 500)).toBe(false);
    expect(priceScaleMismatch(100, 500.01)).toBe(true);
  });

  it("битые цены не дают ложного срабатывания", () => {
    expect(priceScaleMismatch(0, 100)).toBe(false);
    expect(priceScaleMismatch(NaN, 100)).toBe(false);
    expect(priceScaleMismatch(-1, 100)).toBe(false);
  });
});
