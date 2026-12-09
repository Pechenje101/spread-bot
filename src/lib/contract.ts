/**
 * Идентификация контракта по тикеру и защита от «мусорных» спредов.
 *
 * Один и тот же буквальный тикер на двух биржах может означать РАЗНЫЕ
 * контракты: 1000PEPEUSDT (Aster/Bybit) против PEPEUSDT (Bitget/OKX),
 * kPEPE (килопрефикс Hyperliquid) против 1000PEPE, per-coin котировка
 * против per-contract. Цены таких «одинаковых» монет различаются на порядки
 * (×1000), а движок нормализует только КОЛИЧЕСТВО (ctVal у OKX), не цену —
 * спред выходит в тысячи процентов, и авто-торговля открывает бессмысленную
 * пару с гарантированным стоп-лоссом.
 *
 * Два уровня защиты:
 *  1. parseContract/contractKey — свёртка числовых множителей (1000X,
 *     10000X, 1000000X) к паре (базовый актив, множитель). Используется
 *     при сохранении watchlist: один актив под разными множителями
 *     (PEPE и 1000PEPE) в списке запрещён. K-префикс (kPEPE) сознательно
 *     НЕ сворачивается: неоднозначно с реальными тикерами на K (KAVA, KEY,
 *     KNC), а килоконтракт под другим именем ловит ценовой страж.
 *  2. priceScaleMismatch — финальный страж перед расчётом сигнала: если
 *     средние цены двух стаканов различаются более чем в GARBAGE_PRICE_RATIO
 *     раз, спред не считается вовсе (tick/openPosition). Легитимное
 *     расхождение одного перпетуала между биржами — доли процента, на
 *     неликвиде — единицы процентов; различие в 5+ раз означает разные
 *     контракты или разные типы инструментов.
 */

export interface ContractIdentity {
  underlying: string; // базовый актив без множителя и квоты
  multiplier: number; // сколько единиц актива в контракте
}

/** Числовые префиксы-множители: длинные проверяются раньше коротких. */
const MULTIPLIER_PREFIXES: ReadonlyArray<readonly [string, number]> = [
  ["1000000", 1_000_000],
  ["10000", 10_000],
  ["1000", 1_000],
];

export function parseContract(base: string): ContractIdentity {
  const b = base.toUpperCase().replace(/USDT$|USDC$|PERP$/, "").trim();
  for (const [prefix, mult] of MULTIPLIER_PREFIXES) {
    if (b.startsWith(prefix) && b.length > prefix.length && /^[A-Z]/.test(b.slice(prefix.length))) {
      return { underlying: b.slice(prefix.length), multiplier: mult };
    }
  }
  return { underlying: b, multiplier: 1 };
}

export function contractKey(base: string): string {
  const { underlying, multiplier } = parseContract(base);
  return `${underlying}×${multiplier}`;
}

/** Порог «разные контракты»: расхождение средних цен больше этого отношения. */
export const GARBAGE_PRICE_RATIO = 5;

export function priceScaleMismatch(priceA: number, priceB: number): boolean {
  if (!(priceA > 0) || !(priceB > 0)) return false;
  return Math.max(priceA, priceB) / Math.min(priceA, priceB) > GARBAGE_PRICE_RATIO;
}
