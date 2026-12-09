/**
 * Server engine — settings, demo account (mirror of core/demo_account.py
 * semantics), tick loop, open/close spread positions.
 *
 * Demo accounting: single source of truth = positions table.
 *   balance   = demoStartingBalanceUsdt + Σ netPnl(closed demo positions)
 *   margin    = 2 × tradeUsdPerPair per open position (1x margin-lock, both legs)
 *   freeMargin = balance − Σ margin(open)
 * Nothing blocks overspending (testing any amounts is the point of demo),
 * but freeMargin < 0 is reported as a warning, same as the CLI bot.
 */

import { db } from "@/lib/db";
import type { BotSettings, Position } from "@prisma/client";
import { fetchBooks, VENUES, type VenueId, type Book, type Level } from "./venues";
import {
  computeEntrySignal,
  computeExitSignal,
  decideEntry,
  round6,
  type EntrySignal,
  type ExitSignal,
} from "./signal";
import { parseContract, priceScaleMismatch } from "./contract";

export const VENUE_IDS = Object.keys(VENUES) as VenueId[];

// ── Settings ───────────────────────────────────────────────────────────────

export async function getSettings(): Promise<BotSettings> {
  let s = await db.botSettings.findUnique({ where: { id: "main" } });
  if (!s) {
    s = await db.botSettings.create({ data: { id: "main" } });
  }
  return s;
}

export function parseSymbols(s: BotSettings): string[] {
  try {
    const arr = JSON.parse(s.symbols);
    if (Array.isArray(arr)) {
      const clean = arr
        .map((x) => String(x).toUpperCase().replace(/USDT$|USDC$|PERP$/, "").trim())
        .filter(Boolean)
        .slice(0, 8);
      return [...new Set(clean)];
    }
  } catch {
    /* fallthrough */
  }
  return ["ERA"];
}

/** Normalized client-facing settings shape (symbols as array, no db fields). */
export function serializeSettings(s: BotSettings) {
  const r6 = (x: number) => Math.round(x * 1e6) / 1e6;
  return {
    mode: s.mode,
    symbols: parseSymbols(s),
    venueA: s.venueA,
    venueB: s.venueB,
    feeA: r6(s.feeA),
    feeB: r6(s.feeB),
    entryThresholdPct: r6(s.entryThresholdPct),
    exitThresholdPct: r6(s.exitThresholdPct),
    tradeUsdPerPair: r6(s.tradeUsdPerPair),
    leverage: r6(s.leverage),
    maxOpenPairs: s.maxOpenPairs,
    slippageBufferPct: r6(s.slippageBufferPct),
    fundingBufferPct: r6(s.fundingBufferPct),
    stopLossWidenPct: r6(s.stopLossWidenPct),
    maxHoldMinutes: s.maxHoldMinutes,
    reentryCooldownSec: s.reentryCooldownSec,
    makerEntry: s.makerEntry,
    makerTimeoutSec: s.makerTimeoutSec,
    autoTrade: s.autoTrade,
    demoStartingBalanceUsdt: r6(s.demoStartingBalanceUsdt),
  };
}

export interface UpdateSettingsInput {
  mode?: string;
  symbols?: string[];
  venueA?: string;
  venueB?: string;
  feeA?: number;
  feeB?: number;
  entryThresholdPct?: number;
  exitThresholdPct?: number;
  tradeUsdPerPair?: number;
  leverage?: number;
  maxOpenPairs?: number;
  slippageBufferPct?: number;
  fundingBufferPct?: number;
  stopLossWidenPct?: number;
  maxHoldMinutes?: number;
  reentryCooldownSec?: number;
  makerEntry?: boolean;
  makerTimeoutSec?: number;
  autoTrade?: boolean;
  demoStartingBalanceUsdt?: number;
}

export async function updateSettings(patch: UpdateSettingsInput): Promise<BotSettings> {
  const s = await getSettings();
  const data: Record<string, unknown> = {};
  if (patch.mode && ["demo", "real"].includes(patch.mode)) data.mode = patch.mode;
  if (Array.isArray(patch.symbols)) {
    const clean = patch.symbols
      .map((x) => String(x).toUpperCase().replace(/USDT$|USDC$|PERP$/, "").trim())
      .filter((x) => /^[A-Z0-9]{1,12}$/.test(x))
      .slice(0, 8);
    const list = [...new Set(clean.length ? clean : ["ERA"])];
    // один базовый актив под разными множителями контракта (PEPE и 1000PEPE)
    // в одном списке — гарантированный «мусорный» спред: цены различаются на
    // порядки, сигнальная математика про множители не знает (см. contract.ts).
    // K-префикс (kPEPE) сознательно не сворачивается — неоднозначно с реальными
    // тикерами на K (KAVA, KEY); килоконтракты под другим именем ловит ценовой
    // страж в tick/openPosition
    const byUnderlying = new Map<string, { sym: string; mult: number }>();
    for (const sym of list) {
      const { underlying, multiplier } = parseContract(sym);
      const prev = byUnderlying.get(underlying);
      if (prev && prev.mult !== multiplier)
        throw new Error(
          `Монеты ${prev.sym} и ${sym} — один базовый актив под разными множителями контракта (${prev.mult}× и ${multiplier}×): совместное наблюдение даст ложный спред. Оставьте одну из них`
        );
      byUnderlying.set(underlying, { sym, mult: multiplier });
    }
    data.symbols = JSON.stringify(list);
  }
  if (patch.venueA && VENUE_IDS.includes(patch.venueA as VenueId)) data.venueA = patch.venueA;
  if (patch.venueB && VENUE_IDS.includes(patch.venueB as VenueId)) data.venueB = patch.venueB;
  const clampPos = (x: number, max: number) => Math.min(Math.max(x, 0), max);
  if (typeof patch.feeA === "number") data.feeA = clampPos(patch.feeA, 1);
  if (typeof patch.feeB === "number") data.feeB = clampPos(patch.feeB, 1);
  if (typeof patch.entryThresholdPct === "number")
    data.entryThresholdPct = clampPos(patch.entryThresholdPct, 20);
  if (typeof patch.exitThresholdPct === "number")
    data.exitThresholdPct = clampPos(patch.exitThresholdPct, 20);
  if (typeof patch.tradeUsdPerPair === "number")
    data.tradeUsdPerPair = Math.min(Math.max(patch.tradeUsdPerPair, 10), 10_000_000);
  if (typeof patch.leverage === "number")
    data.leverage = Math.min(Math.max(patch.leverage, 1), 25);
  if (typeof patch.maxOpenPairs === "number")
    data.maxOpenPairs = Math.round(Math.min(Math.max(patch.maxOpenPairs, 1), 8));
  if (typeof patch.slippageBufferPct === "number")
    data.slippageBufferPct = clampPos(patch.slippageBufferPct, 5);
  if (typeof patch.fundingBufferPct === "number")
    data.fundingBufferPct = clampPos(patch.fundingBufferPct, 5);
  if (typeof patch.stopLossWidenPct === "number")
    data.stopLossWidenPct = clampPos(patch.stopLossWidenPct, 20);
  if (typeof patch.maxHoldMinutes === "number")
    data.maxHoldMinutes = Math.round(clampPos(patch.maxHoldMinutes, 60 * 24 * 30));
  if (typeof patch.reentryCooldownSec === "number")
    data.reentryCooldownSec = Math.round(clampPos(patch.reentryCooldownSec, 60 * 60 * 24 * 7));
  if (typeof patch.makerEntry === "boolean") data.makerEntry = patch.makerEntry;
  // окно maker-ордера: короче 1 с бессмысленно, дольше 5 минут надолго держит
  // позицию без хеджа (исполнитель бота режет снизу на 1 с — maker_settings)
  if (typeof patch.makerTimeoutSec === "number" && Number.isFinite(patch.makerTimeoutSec))
    data.makerTimeoutSec = Math.round(Math.min(Math.max(patch.makerTimeoutSec, 1), 300));
  if (typeof patch.autoTrade === "boolean") data.autoTrade = patch.autoTrade;
  if (typeof patch.demoStartingBalanceUsdt === "number")
    data.demoStartingBalanceUsdt = Math.min(Math.max(patch.demoStartingBalanceUsdt, 10), 100_000_000);

  // ── перекрёстная валидация по ИТОГОВОМУ состоянию (patch поверх текущих настроек) ──
  const mergedVenueA = (data.venueA as string | undefined) ?? s.venueA;
  const mergedVenueB = (data.venueB as string | undefined) ?? s.venueB;
  if (mergedVenueA === mergedVenueB)
    throw new Error(
      "Биржи A и B совпадают: спред ищется между двумя РАЗНЫМИ биржами — выберите разные"
    );
  const mergedEntry = (data.entryThresholdPct as number | undefined) ?? s.entryThresholdPct;
  const mergedExit = (data.exitThresholdPct as number | undefined) ?? s.exitThresholdPct;
  if (mergedExit >= mergedEntry)
    throw new Error(
      `Порог выхода ${mergedExit}% должен быть меньше порога входа ${mergedEntry}%: выход срабатывает при сужении спреда, и при выходе ≥ входа позиция закрывалась бы сразу после открытия. Гистерезис: вход при чистой выгоде ≥ ${mergedEntry}%, выход — при схождении спреда до значения меньше порога`
    );
  return db.botSettings.update({ where: { id: "main" }, data });
}

/** Маржа пары при плече L: обе ноги по tradeUsd, залог = 2×объём/L. */
function pairMargin(tradeUsd: number, leverage: number): number {
  const l = leverage > 0 ? leverage : 1;
  return (2 * tradeUsd) / l;
}

// ── Demo account (derived from positions) ──────────────────────────────────

export interface DemoAccount {
  startingBalanceUsdt: number;
  balanceUsdt: number; // realized: starting + Σ net PnL
  marginLockedUsdt: number;
  freeMarginUsdt: number;
  equityUsdt: number; // balance − margin + unrealized
  unrealizedPnlUsdt: number;
  realizedGrossPnlUsdt: number;
  feesPaidUsdt: number;
  realizedNetPnlUsdt: number;
  tradesClosed: number;
  openCount: number;
  wins: number;
  losses: number;
  winratePct: number | null;
  returnPct: number | null;
}

export async function computeAccount(
  s: BotSettings,
  unrealizedPnl: number
): Promise<DemoAccount> {
  const closed = await db.position.findMany({
    where: { mode: "demo", status: "closed" },
    select: { netPnlUsd: true, grossPnlUsd: true, feesOpenUsd: true, feesCloseUsd: true },
  });
  const open = await db.position.findMany({
    where: { mode: "demo", status: "open" },
    select: { tradeUsd: true, leverage: true },
  });
  let net = 0;
  let gross = 0;
  let fees = 0;
  let wins = 0;
  let losses = 0;
  for (const p of closed) {
    const n = p.netPnlUsd ?? 0;
    net += n;
    gross += p.grossPnlUsd ?? 0;
    fees += (p.feesOpenUsd ?? 0) + (p.feesCloseUsd ?? 0);
    if (n >= 0) wins += 1;
    else losses += 1;
  }
  const balance = round6(s.demoStartingBalanceUsdt + net);
  // маржа считается по ОБЪЁМУ И ПЛЕЧУ КАЖДОЙ позиции, а не по текущим настройкам:
  // пользователь мог сменить tradeUsdPerPair/leverage при открытых позициях
  const marginLocked = open.reduce((sum, p) => sum + pairMargin(p.tradeUsd ?? 0, p.leverage ?? 1), 0);
  const freeMargin = round6(balance - marginLocked);
  return {
    startingBalanceUsdt: s.demoStartingBalanceUsdt,
    balanceUsdt: balance,
    marginLockedUsdt: round6(marginLocked),
    freeMarginUsdt: freeMargin,
    equityUsdt: round6(balance - marginLocked + unrealizedPnl),
    unrealizedPnlUsdt: round6(unrealizedPnl),
    realizedGrossPnlUsdt: round6(gross),
    feesPaidUsdt: round6(fees),
    realizedNetPnlUsdt: round6(net),
    tradesClosed: closed.length,
    openCount: open.length,
    wins,
    losses,
    winratePct: closed.length ? Math.round((wins / closed.length) * 10000) / 100 : null,
    returnPct: s.demoStartingBalanceUsdt > 0
      ? Math.round(((balance - s.demoStartingBalanceUsdt) / s.demoStartingBalanceUsdt) * 10000) / 100
      : null,
  };
}

// ── Books: WS fast path + REST fallback ──────────────────────────────────

/** quotes-ws mini-service (HTTP face); books not older than 5 s are served. */
const QUOTES_WS_HTTP = process.env.QUOTES_WS_HTTP ?? "http://127.0.0.1:3031";
let quotesWsDownUntil = 0;

interface LiveBooksResponse {
  ok: boolean;
  books: Record<string, { bids: Level[]; asks: Level[]; tsMs: number } | null>;
}

async function fetchLiveBooks(
  venues: [VenueId, VenueId],
  base: string
): Promise<{ a?: Book; b?: Book }> {
  if (Date.now() < quotesWsDownUntil) return {};
  try {
    const res = await fetch(
      `${QUOTES_WS_HTTP}/books?venues=${venues[0]},${venues[1]}&bases=${base}&ensure=1`,
      { signal: AbortSignal.timeout(800), cache: "no-store" }
    );
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const j = (await res.json()) as LiveBooksResponse;
    const out: { a?: Book; b?: Book } = {};
    // A book with an empty side is NOT a book: tick() dereferences
    // bids[0]/asks[0] before any signal validation, so an empty array from
    // the ws hub would crash the whole tick (REST path throws "empty book"
    // instead — keep the same contract here).
    const usable = (b: { bids: Level[]; asks: Level[] } | null | undefined) =>
      b && Array.isArray(b.bids) && Array.isArray(b.asks) && b.bids.length > 0 && b.asks.length > 0
        ? b
        : undefined;
    const av = usable(j.books?.[`${venues[0]}|${base.toUpperCase()}`]);
    const bv = usable(j.books?.[`${venues[1]}|${base.toUpperCase()}`]);
    if (av) out.a = { bids: av.bids, asks: av.asks };
    if (bv) out.b = { bids: bv.bids, asks: bv.asks };
    return out;
  } catch {
    quotesWsDownUntil = Date.now() + 5_000; // don't hammer a dead service
    return {};
  }
}

export interface BooksResult {
  a?: Book;
  b?: Book;
  errors: { a?: string; b?: string };
  srcA: "ws" | "rest";
  srcB: "ws" | "rest";
}

/** WS books from the mini-service when fresh, REST snapshot otherwise. */
export async function fetchBooksAuto(
  venues: [VenueId, VenueId],
  base: string
): Promise<BooksResult> {
  const live = await fetchLiveBooks(venues, base);
  if (live.a && live.b) return { a: live.a, b: live.b, errors: {}, srcA: "ws", srcB: "ws" };
  const rest = await fetchBooks(venues, base);
  return {
    a: live.a ?? rest.a,
    b: live.b ?? rest.b,
    errors: {
      a: live.a ? undefined : rest.errors.a,
      b: live.b ? undefined : rest.errors.b,
    },
    srcA: live.a ? "ws" : "rest",
    srcB: live.b ? "ws" : "rest",
  };
}

// ── Fees / PnL helpers ─────────────────────────────────────────────────────

function feeOf(s: BotSettings, venue: "a" | "b"): number {
  return (venue === "a" ? s.feeA : s.feeB) / 100;
}

function openFeesUsd(
  s: BotSettings,
  longVenue: "a" | "b",
  qty: number,
  longPrice: number,
  shortPrice: number
): number {
  const feeLong = feeOf(s, longVenue);
  const feeShort = feeOf(s, longVenue === "a" ? "b" : "a");
  return round6(qty * longPrice * feeLong + qty * shortPrice * feeShort);
}

/**
 * Комиссии закрытия по ставкам, ЗАФИКСИРОВАННЫМ на позиции при открытии
 * (feeLongPct/feeShortPct). Раньше ставки брались из текущих настроек, а
 * нога определялась сравнением с ТЕКУЩИМ venueA — смена бирж или комиссий
 * при открытой позиции искажала PnL закрытия. Для позиций без зафиксированных
 * ставок (открыты до этого поля) — запасной вариант из текущих настроек.
 */
function closeFeesForPosition(
  pos: Pick<Position, "qtyBase" | "venueLong" | "venueShort" | "feeLongPct" | "feeShortPct">,
  s: BotSettings,
  longExitPrice: number,
  shortExitPrice: number
): number {
  const feeLong = pos.feeLongPct ?? (pos.venueLong === s.venueA ? s.feeA : s.feeB);
  const feeShort = pos.feeShortPct ?? (pos.venueShort === s.venueA ? s.feeA : s.feeB);
  return round6(
    pos.qtyBase * longExitPrice * (feeLong / 100) + pos.qtyBase * shortExitPrice * (feeShort / 100)
  );
}

// ── Mutation lock (avoid double-open / double-close races) ─────────────────

let mutex: Promise<unknown> = Promise.resolve();
function withLock<T>(fn: () => Promise<T>): Promise<T> {
  const next = mutex.then(fn, fn);
  mutex = next.catch(() => undefined);
  return next;
}

// ── Open / close ───────────────────────────────────────────────────────────

export interface ActionResult {
  ok: boolean;
  reason?: string;
  positionId?: string;
  warning?: string;
}

export async function openPosition(
  symbol: string,
  opts: { force?: boolean } = {}
): Promise<ActionResult> {
  return withLock(async () => {
    const s = await getSettings();
    if (s.mode !== "demo")
      return { ok: false, reason: "В режиме real исполнение выполняет локальный CLI-бот. Здесь доступны сигналы и экспорт конфига." };
    const base = symbol.toUpperCase().replace(/USDT$|USDC$|PERP$/, "");
    const existing = await db.position.findFirst({
      where: { mode: "demo", status: "open", symbol: base },
    });
    if (existing) return { ok: false, reason: `Позиция по ${base} уже открыта` };

    // глобальный лимит одновременных спред-пар (1 пара = лонг + шорт = 2 биржевые
    // позиции); на каждую монету не более одной пары — паритет с CLI-ботом
    const openPairs = await db.position.count({ where: { mode: "demo", status: "open" } });
    if (openPairs >= s.maxOpenPairs)
      return {
        ok: false,
        reason: `Достигнут лимит одновременных пар (${openPairs}/${s.maxOpenPairs} = ${openPairs * 2} биржевых позиций) — закройте часть или поднимите лимит в настройках`,
      };

    const venues: [VenueId, VenueId] = [s.venueA as VenueId, s.venueB as VenueId];
    const { a, b, errors } = await fetchBooksAuto(venues, base);
    if (!a || !b)
      return {
        ok: false,
        reason: `Стакан недоступен: ${[
          errors.a ? `${s.venueA}: ${errors.a}` : "",
          errors.b ? `${s.venueB}: ${errors.b}` : "",
        ].filter(Boolean).join("; ")}`,
      };
    // «мусорный» спред: одинаковый тикер может означать разные контракты
    // (1000PEPE против PEPE, kPEPE против 1000PEPE, per-coin против
    // per-contract) — цены различаются на порядки (см. contract.ts)
    const midA = (a.bids[0][0] + a.asks[0][0]) / 2;
    const midB = (b.bids[0][0] + b.asks[0][0]) / 2;
    if (priceScaleMismatch(midA, midB))
      return {
        ok: false,
        reason: `Отклонено: разные контракты под одним тикером — mid ${s.venueA} ≈ ${midA}, mid ${s.venueB} ≈ ${midB} (различие ${round6(Math.max(midA, midB) / Math.min(midA, midB))}×). Проверьте тикер (1000X / kX) и тип инструмента на обеих биржах`,
      };
    const sig = computeEntrySignal(a, b, s.venueA, s.venueB, {
      tradeUsd: s.tradeUsdPerPair,
      feeA: s.feeA,
      feeB: s.feeB,
      slippageBufferPct: s.slippageBufferPct,
      fundingBufferPct: s.fundingBufferPct,
    });
    if (!sig.ok) return { ok: false, reason: sig.reason ?? "сигнал не рассчитан" };
    if (!opts.force && sig.depthShortfall)
      return { ok: false, reason: "Глубины стакана не хватает на полный объём (fillable < target)" };

    const fees = openFeesUsd(s, sig.longVenue, sig.qtyBaseTarget, sig.longEntryPrice, sig.shortEntryPrice);
    // ставки комиссий фиксируются на позиции: закрытие считает по ним,
    // а не по текущим настройкам (см. closeFeesForPosition)
    const feeLongPct = sig.longVenue === "a" ? s.feeA : s.feeB;
    const feeShortPct = sig.longVenue === "a" ? s.feeB : s.feeA;
    const forcedShortfall = Boolean(opts.force) && sig.depthShortfall;
    const pos = await db.position.create({
      data: {
        mode: "demo",
        symbol: base,
        venueLong: sig.longVenue === "a" ? s.venueA : s.venueB,
        venueShort: sig.longVenue === "a" ? s.venueB : s.venueA,
        qtyBase: sig.qtyBaseTarget,
        tradeUsd: s.tradeUsdPerPair,
        leverage: s.leverage,
        entryLongPrice: sig.longEntryPrice,
        entryShortPrice: sig.shortEntryPrice,
        entrySpreadPct: sig.grossEntrySpreadPct,
        entryNetEdgePct: sig.netEdgePct,
        feesOpenUsd: fees,
        feeLongPct,
        feeShortPct,
        status: "open",
      },
    });
    const acc = await computeAccount(s, 0);
    return {
      ok: true,
      positionId: pos.id,
      warning: [
        forcedShortfall
          ? `ПРИНУДИТЕЛЬНОЕ открытие при нехватке глубины стакана (fillable < target): в live такой объём исполнился бы частично и хуже расчётного — результат нереалистичен`
          : "",
        acc.freeMarginUsdt < 0
          ? "Свободная маржа демо-счёта ушла в минус — нереалистичная настройка объёма"
          : "",
      ].filter(Boolean).join(" · ") || undefined,
    };
  });
}

export async function closePosition(
  positionId: string,
  reason: "signal" | "manual" | "stoploss" | "maxhold",
  opts: { books?: { a?: Book; b?: Book } } = {}
): Promise<ActionResult> {
  return withLock(async () => {
    const s = await getSettings();
    if (s.mode !== "demo")
      return { ok: false, reason: "В режиме real закрытие выполняет локальный CLI-бот" };
    const pos = await db.position.findUnique({ where: { id: positionId } });
    if (!pos || pos.status !== "open") return { ok: false, reason: "Позиция не найдена или уже закрыта" };

    // Закрываем по ПАРЕ ПОЗИЦИИ, а не по текущим настройкам: пользователь мог
    // сменить venueA/venueB при открытой позиции — чужие стаканы дадут ложный exit.
    const posVenues: [VenueId, VenueId] = [pos.venueLong, pos.venueShort] as [VenueId, VenueId];
    // Вызывающий (tick) может передать уже загруженные книги той же пары —
    // иначе авто-закрытие качало бы книги повторно на каждый close
    const pre = opts.books;
    const { a, b, errors } =
      pre?.a && pre?.b
        ? { a: pre.a, b: pre.b, errors: {} as { a?: string; b?: string } }
        : await fetchBooksAuto(posVenues, pos.symbol);
    if (!a || !b)
      return {
        ok: false,
        reason: `Стакан недоступен: ${[
          errors.a ? `${pos.venueLong}: ${errors.a}` : "",
          errors.b ? `${pos.venueShort}: ${errors.b}` : "",
        ].filter(Boolean).join("; ")}`,
      };

    const bookLong = a;
    const bookShort = b;
    const exit: ExitSignal = computeExitSignal(
      { qtyBase: pos.qtyBase, entrySpreadPct: pos.entrySpreadPct },
      bookLong,
      bookShort
    );
    if (!exit.ok) return { ok: false, reason: exit.reason ?? "выход не рассчитан" };

    // комиссии по ставкам, зафиксированным на позиции при открытии:
    // смена бирж/комиссий в настройках не должна искажать PnL закрытия
    const feesClose = closeFeesForPosition(pos, s, exit.longExitPrice, exit.shortExitPrice);
    const gross = round6(
      pos.qtyBase * (exit.longExitPrice - pos.entryLongPrice) +
        pos.qtyBase * (pos.entryShortPrice - exit.shortExitPrice)
    );
    const net = round6(gross - pos.feesOpenUsd - feesClose);
    // если стакан не вмещает объём ноги, exit-цены оптимистичны для остатка —
    // честно предупредим (демо-упрощение, в live исполнитель делает ребаланс)
    const exitShortfall = exit.qtyBaseFillable < pos.qtyBase * 0.999;

    await db.position.update({
      where: { id: pos.id },
      data: {
        status: "closed",
        exitLongPrice: exit.longExitPrice,
        exitShortPrice: exit.shortExitPrice,
        exitSpreadPct: exit.exitSpreadPct,
        feesCloseUsd: feesClose,
        grossPnlUsd: gross,
        netPnlUsd: net,
        closeReason: reason,
        closedAt: new Date(),
      },
    });
    return {
      ok: true,
      positionId: pos.id,
      warning: exitShortfall
        ? `Глубины стакана не хватает на полный объём (fillable ${exit.qtyBaseFillable.toFixed(4)} из ${pos.qtyBase.toFixed(4)}) — фактический выход был бы хуже расчётного`
        : undefined,
    };
  });
}

// ── Tick ───────────────────────────────────────────────────────────────────

export interface SymbolSnapshot {
  symbol: string;
  ok: boolean;
  reason?: string;
  venueA: string;
  venueB: string;
  bookA?: { bid: number; ask: number };
  bookB?: { bid: number; ask: number };
  quoteSource?: "ws" | "rest"; // обе ноги из WS-стаканов (quotes-ws) или REST
  sig?: Pick<
    EntrySignal,
    | "longVenue"
    | "shortVenue"
    | "grossEntrySpreadPct"
    | "netEdgePct"
    | "roundtripFeePct"
    | "depthShortfall"
    | "qtyBaseTarget"
    | "longEntryPrice"
    | "shortEntryPrice"
    | "longWorstPrice"
    | "shortWorstPrice"
  >;
  entry: boolean; // entry decision right now
  position?: {
    id: string;
    openedAt: string;
    holdMinutes: number;
    entrySpreadPct: number;
    entryNetEdgePct: number;
    unrealizedPnlUsd: number;
    unrealizedPct: number;
    exitSpreadPct: number;
    exit: boolean; // exit decision right now
    longExitPrice: number;
    shortExitPrice: number;
  };
  action?: string; // what the engine did on this tick
}

export interface TickResult {
  serverTimeMs: number;
  mode: string;
  snapshots: SymbolSnapshot[];
  account: DemoAccount;
  settings: {
    mode: string;
    symbols: string[];
    venueA: string;
    venueB: string;
    feeA: number;
    feeB: number;
    entryThresholdPct: number;
    exitThresholdPct: number;
    tradeUsdPerPair: number;
    slippageBufferPct: number;
    fundingBufferPct: number;
    stopLossWidenPct: number;
    maxHoldMinutes: number;
    reentryCooldownSec: number;
    autoTrade: boolean;
    demoStartingBalanceUsdt: number;
  };
}

const SAMPLE_KEEP = 400;

/**
 * Состояние тика на уровне процесса. Планировщик (src/lib/tick-scheduler.ts)
 * по нему понимает, что свежий тик только что сделал браузерный цикл вкладки
 * или предыдущий проход планировщика — и не дублирует его; флаг tickInFlight
 * отсекает параллельные тики (браузерный HTTP + серверный проход).
 */
export const engineState = {
  lastTickStartedAtMs: 0,
  lastTickFinishedAtMs: 0,
  tickInFlight: false,
};

export async function tick(activeSymbol?: string): Promise<TickResult> {
  engineState.tickInFlight = true;
  engineState.lastTickStartedAtMs = Date.now();
  try {
    return await tickInner(activeSymbol);
  } finally {
    engineState.tickInFlight = false;
    engineState.lastTickFinishedAtMs = Date.now();
  }
}

async function tickInner(activeSymbol?: string): Promise<TickResult> {
  const s = await getSettings();
  const symbols = parseSymbols(s);
  const venues: [VenueId, VenueId] = [s.venueA as VenueId, s.venueB as VenueId];

  const openPositions = await db.position.findMany({
    where: { mode: "demo", status: "open" },
  });
  // Счётчик открытых пар на весь тик: обновляется локально при закрытии/
  // открытии внутри этого же тика — вместо запроса COUNT на каждый символ
  // (N+1). Межпроцессную гонку двух одновременных тиков это не защищает,
  // но и последовательный count+create её не защищал — паритет сохранён.
  let openPairsNow = openPositions.length;

  // сканируем watchlist ПЛЮС монеты открытых позиций: позиция вне ватчлиста
  // (монету убрали из списка) всё равно должна мониториться и закрываться
  const scanSymbols = [...new Set([...symbols, ...openPositions.map((p) => p.symbol)])];

  const snapshots: SymbolSnapshot[] = [];
  let unrealizedSum = 0;
  const actions: string[] = [];

  for (const base of scanSymbols) {
    const snap: SymbolSnapshot = {
      symbol: base,
      ok: false,
      venueA: s.venueA,
      venueB: s.venueB,
      entry: false,
    };
    const { a, b, errors, srcA, srcB } = await fetchBooksAuto(venues, base);
    if (!a || !b) {
      snap.reason = [
        errors.a ? `${s.venueA}: ${errors.a}` : "",
        errors.b ? `${s.venueB}: ${errors.b}` : "",
      ]
        .filter(Boolean)
        .join("; ");
      snapshots.push(snap);
      continue;
    }
    snap.ok = true;
    snap.quoteSource = srcA === "ws" && srcB === "ws" ? "ws" : "rest";
    snap.bookA = { bid: a.bids[0][0], ask: a.asks[0][0] };
    snap.bookB = { bid: b.bids[0][0], ask: b.asks[0][0] };

    // позиция этой монеты объявлена заранее: ценовой страж ниже должен знать,
    // останавливает ли он мониторинг открытой позиции
    const pos = openPositions.find((p) => p.symbol === base);

    // «мусорный» спред: одинаковый тикер может означать разные контракты
    // (1000PEPE против PEPE, kPEPE против 1000PEPE, per-coin против
    // per-contract) — цены различаются на порядки (см. contract.ts).
    // Сигнал не считается, сэмпл истории не пишется, авто-торговля блокирована
    const midA = (a.bids[0][0] + a.asks[0][0]) / 2;
    const midB = (b.bids[0][0] + b.asks[0][0]) / 2;
    if (priceScaleMismatch(midA, midB)) {
      const ratio = round6(Math.max(midA, midB) / Math.min(midA, midB));
      snap.reason = `Разные контракты под одним тикером: mid ${s.venueA} ≈ ${midA}, mid ${s.venueB} ≈ ${midB} (различие ${ratio}×). Спред не рассчитывается, авто-торговля по монете заблокирована — проверьте тикер (1000X / kX) и тип инструмента на обеих биржах`;
      if (pos) {
        snap.action =
          "Мониторинг открытой позиции остановлен: стаканы указывают на разные контракты — аварийные выходы по таким ценам дали бы бессмысленный PnL";
      }
      snapshots.push(snap);
      continue;
    }

    const sig = computeEntrySignal(a, b, s.venueA, s.venueB, {
      tradeUsd: s.tradeUsdPerPair,
      feeA: s.feeA,
      feeB: s.feeB,
      slippageBufferPct: s.slippageBufferPct,
      fundingBufferPct: s.fundingBufferPct,
    });
    if (sig.ok) {
      snap.sig = {
        longVenue: sig.longVenue,
        shortVenue: sig.shortVenue,
        grossEntrySpreadPct: sig.grossEntrySpreadPct,
        netEdgePct: sig.netEdgePct,
        roundtripFeePct: sig.roundtripFeePct,
        depthShortfall: sig.depthShortfall,
        qtyBaseTarget: sig.qtyBaseTarget,
        longEntryPrice: sig.longEntryPrice,
        shortEntryPrice: sig.shortEntryPrice,
        longWorstPrice: sig.longWorstPrice,
        shortWorstPrice: sig.shortWorstPrice,
      };
      snap.entry = decideEntry(sig, s.entryThresholdPct);
    }

    // Позиция исполнялась на СВОЕЙ паре бирж. Если пользователь сменил
    // venueA/venueB в настройках, текущие стаканы a/b — ЧУЖИЕ: exit по ним
    // считать нельзя. Раньше такая позиция просто выпадала из мониторинга
    // (stop-loss/maxhold/auto-close молча не работали) — теперь контролируем
    // по ПАРЕ ПОЗИЦИИ, как closePosition, с громкой пометкой в snapshot.
    const pairMatched = Boolean(
      pos &&
        ((pos.venueLong === s.venueA && pos.venueShort === s.venueB) ||
          (pos.venueLong === s.venueB && pos.venueShort === s.venueA))
    );
    let bookLong: Book | undefined;
    let bookShort: Book | undefined;
    let pairNote = "";
    if (pos) {
      if (pairMatched) {
        bookLong = pos.venueLong === s.venueA ? a : b;
        bookShort = pos.venueLong === s.venueA ? b : a;
      } else {
        const posRes = await fetchBooksAuto(
          [pos.venueLong as VenueId, pos.venueShort as VenueId],
          base
        );
        bookLong = posRes.a;
        bookShort = posRes.b;
        pairNote = bookLong && bookShort
          ? `Пара бирж в настройках изменена (${s.venueA}/${s.venueB}) — позиция контролируется по своей паре (${pos.venueLong}/${pos.venueShort})`
          : `Пара бирж в настройках изменена (${s.venueA}/${s.venueB}); стаканы пары позиции (${pos.venueLong}/${pos.venueShort}) недоступны — мониторинг остановлен`;
      }
    }
    if (pos && bookLong && bookShort) {
      const exit = computeExitSignal(
        { qtyBase: pos.qtyBase, entrySpreadPct: pos.entrySpreadPct },
        bookLong,
        bookShort
      );
      if (exit.ok) {
        // комиссии по ставкам, зафиксированным на позиции при открытии:
    // смена бирж/комиссий в настройках не должна искажать PnL закрытия
    const feesClose = closeFeesForPosition(pos, s, exit.longExitPrice, exit.shortExitPrice);
        const unrl = round6(
          pos.qtyBase * (exit.longExitPrice - pos.entryLongPrice) +
            pos.qtyBase * (pos.entryShortPrice - exit.shortExitPrice) -
            pos.feesOpenUsd -
            feesClose
        );
        unrealizedSum += unrl;
        const holdMinutes = (Date.now() - pos.openedAt.getTime()) / 60000;
        // Stop-loss считается по ИСПОЛНЯЕМОМУ EXIT-спреду открытой позиции
        // (сколько стоит закрыться сейчас), а не по текущему входному сигналу:
        // sig.grossEntrySpreadPct — спред ОТКРЫТИЯ новой сделки, у позиции своя сторона книги.
        const stopHit =
          s.stopLossWidenPct > 0 &&
          exit.exitSpreadPct >= pos.entrySpreadPct + s.stopLossWidenPct;
        const holdHit = s.maxHoldMinutes > 0 && holdMinutes >= s.maxHoldMinutes;
        const exitNow = exit.exitSpreadPct <= s.exitThresholdPct;
        // PnL% считаем от ЗАЛОГА позиции (объём×2 / плечо позиции, не текущее)
        const posMargin = Math.max(1e-9, pairMargin(pos.tradeUsd, pos.leverage));
        snap.position = {
          id: pos.id,
          openedAt: pos.openedAt.toISOString(),
          holdMinutes: Math.round(holdMinutes * 10) / 10,
          entrySpreadPct: pos.entrySpreadPct,
          entryNetEdgePct: pos.entryNetEdgePct,
          unrealizedPnlUsd: unrl,
          unrealizedPct: round6((unrl / posMargin) * 100),
          exitSpreadPct: exit.exitSpreadPct,
          exit: exitNow || stopHit || holdHit,
          longExitPrice: exit.longExitPrice,
          shortExitPrice: exit.shortExitPrice,
        };
        if (pairNote) snap.action = pairNote;
        // auto-close in demo mode; книги своей пары уже загружены — передаём,
        // чтобы closePosition не ходил в сеть повторно
        if (s.mode === "demo" && s.autoTrade && (exitNow || stopHit || holdHit)) {
          const why = stopHit ? "stoploss" : holdHit ? "maxhold" : "signal";
          const res = await closePosition(pos.id, why, { books: { a: bookLong, b: bookShort } });
          if (res.ok) {
            // помечаем в памяти: авто-вход ниже и счётчик пар видят свежее
            // состояние без повторного запроса к БД
            pos.status = "closed";
            openPairsNow--;
            snap.action =
              why === "signal"
                ? `Закрыто по сигналу: спред сошёлся до ${exit.exitSpreadPct.toFixed(3)}%`
                : why === "stoploss"
                  ? `Аварийное закрытие: спред разошёлся шире входного на ${s.stopLossWidenPct}%`
                  : `Закрыто по лимиту удержания ${s.maxHoldMinutes} мин`;
            actions.push(`${base}: ${snap.action}`);
          }
        }
      } else if (pairNote) {
        snap.action = pairNote;
      }
    } else if (pos && pairNote) {
      snap.action = pairNote;
    }

    // auto-open in demo mode (с кулдауном ре-входа после аварийного закрытия:
    // паритет с reentryCooldownSec в CLI-раннере — stateless, из ledger)
    // stillOpen — из снимка начала тика (авто-закрытие выше пометило
    // pos.status, а открытые в этом тике позиции есть в массиве): без запроса
    const stillOpen = pos?.status === "open";
    if (s.mode === "demo" && s.autoTrade && !stillOpen && snap.entry) {
      // глобальный кап пар: если заняты все слоты — молча пропускаем
      // (steady-state, а не событие: сообщение спамило бы каждый тик)
      if (openPairsNow >= s.maxOpenPairs) {
        // no-op: слотов нет
      } else {
      let cooldownLeftSec = 0;
      if (s.reentryCooldownSec > 0) {
        const lastEmergency = await db.position.findFirst({
          where: {
            mode: "demo",
            status: "closed",
            symbol: base,
            closeReason: { in: ["stoploss", "maxhold"] },
          },
          orderBy: { closedAt: "desc" },
          select: { closedAt: true },
        });
        if (lastEmergency?.closedAt) {
          const elapsed = (Date.now() - lastEmergency.closedAt.getTime()) / 1000;
          cooldownLeftSec = Math.max(0, Math.round(s.reentryCooldownSec - elapsed));
        }
      }
      if (cooldownLeftSec > 0) {
        snap.action = `Сигнал есть, но ре-вход заблокирован кулдауном после аварийного закрытия — ещё ${cooldownLeftSec} с`;
      } else {
        const res = await openPosition(base);
        if (res.ok) {
          openPairsNow++;
          snap.action = `Открыто по сигналу: net_edge ${sig.netEdgePct.toFixed(3)}% ≥ порога ${s.entryThresholdPct}%`;
          actions.push(`${base}: ${snap.action}`);
        } else if (res.reason) {
          snap.action = `Сигнал есть, но открытие отклонено: ${res.reason}`;
        }
      }
      }
    }

    // persist sample for EVERY scanned symbol (screener keeps history per coin)
    if (sig.ok) {
      await db.spreadSample.create({
        data: {
          symbol: base,
          venueA: s.venueA,
          venueB: s.venueB,
          entrySpreadPct: sig.grossEntrySpreadPct,
          netEdgePct: sig.netEdgePct,
          // mid-цены монеты для реал-тайм графика цены (посчитаны выше, до стража)
          midA: round6(midA),
          midB: round6(midB),
          positionOpen: Boolean(pos),
        },
      });
      // prune: keep newest SAMPLE_KEEP rows for this symbol
      const old = await db.spreadSample.findMany({
        where: { symbol: base },
        orderBy: { createdAt: "desc" },
        skip: SAMPLE_KEEP,
        take: 200,
        select: { id: true },
      });
      if (old.length) {
        await db.spreadSample.deleteMany({ where: { id: { in: old.map((r) => r.id) } } });
      }
    }

    snapshots.push(snap);
  }

  const account = await computeAccount(s, unrealizedSum);
  return {
    serverTimeMs: Date.now(),
    mode: s.mode,
    snapshots,
    account,
    settings: serializeSettings(s),
  };
}

// ── Export config for the local CLI bot ────────────────────────────────────

export async function buildCliConfig(): Promise<Record<string, unknown>> {
  const s = await getSettings();
  const symbols = parseSymbols(s);
  return {
    strategy: "spread_convergence",
    strategyId: "spread-convergence",
    mode: s.mode === "real" ? "real" : "demo",
    demoStartingBalanceUsdt: s.demoStartingBalanceUsdt,
    dry_run: s.mode !== "real",
    cash: "USDT",
    spreadConvergence: {
      symbols,
      symbol: symbols[0] ?? "",
      venues: [s.venueA, s.venueB],
      entryThresholdPct: s.entryThresholdPct,
      exitThresholdPct: s.exitThresholdPct,
      tradeUsdPerPair: s.tradeUsdPerPair,
      // плечо носит информационный характер: маржу/плечо на бирже задаёт аккаунт;
      // CLI-бот игнорирует незнакомые ключи конфига
      leverage: s.leverage,
      maxConcurrentPairs: Math.max(1, s.maxOpenPairs),
      takerFeePct: { [s.venueA]: s.feeA, [s.venueB]: s.feeB },
      slippageBufferPct: s.slippageBufferPct,
      fundingBufferPct: s.fundingBufferPct,
      autoDirection: true,
      fixedLongVenue: "",
      maxQuoteAgeSec: 3.0,
      bookLimit: 50,
      pollIntervalSec: 10,
      parallelLegs: false,
      qtyTolerancePct: 0.1,
      rebalanceSkewPct: 1.0,
      autoRebalance: true,
      watcherCheckLegs: true,
      stopLossWidenPct: s.stopLossWidenPct,
      maxHoldMinutes: s.maxHoldMinutes,
      reentryCooldownSec: s.reentryCooldownSec,
      // §maker шаблона: на этих биржах первая нога открывается post-only
      // лимитником; пустой список = везде taker. Ключи — из
      // templates/config.spread_convergence.json (проверяет export-config.test.ts)
      makerEntryVenues: s.makerEntry ? [s.venueA, s.venueB] : [],
      makerTimeoutSec: s.makerTimeoutSec,
    },
  };
}

export type { Book };
