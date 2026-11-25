/**
 * Integration tests for the demo engine (lib/engine.ts) — tick / auto-close /
 * position monitoring against a REAL throwaway SQLite database, with the
 * quotes-ws HTTP face mocked (global fetch is stubbed; no network needed).
 *
 * Regression net for the 2026-11-25 fixes:
 *  - auto-close inside tick reuses the tick's books (fetch call count stays
 *    at ONE per tick) and updates the in-memory open-pairs counter instead
 *    of re-querying the DB per symbol (N+1);
 *  - a position whose venue pair no longer matches the settings keeps being
 *    monitored BY ITS OWN PAIR (exit spread proves which books were used)
 *    and is flagged in the snapshot.
 */

import { execSync } from "node:child_process";
import { mkdirSync, rmSync } from "node:fs";

import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

// db.ts constructs PrismaClient and engine.ts reads QUOTES_WS_HTTP at module
// load — both env vars must be set BEFORE the dynamic imports in beforeAll.
const TMP_DIR = vi.hoisted(() => {
  const dir = process.cwd() + "/.test-tmp/engine";
  process.env.DATABASE_URL = "file:" + dir + "/test.db";
  process.env.QUOTES_WS_HTTP = "http://ws-mock.invalid";
  return dir;
});

type MockBook = { bids: [number, number][]; asks: [number, number][] };

/** Books keyed by "venue|BASE", served by the mocked quotes-ws face. */
let currentBooks: Record<string, MockBook> = {};

const fetchMock = vi.fn(async (input: unknown) => {
  const u = new URL(String(input));
  const venues = (u.searchParams.get("venues") ?? "").split(",").filter(Boolean);
  const bases = (u.searchParams.get("bases") ?? "").split(",").filter(Boolean);
  const books: Record<string, (MockBook & { tsMs: number }) | null> = {};
  for (const v of venues) {
    for (const b of bases) {
      const key = `${v}|${b.toUpperCase()}`;
      books[key] = currentBooks[key] ? { ...currentBooks[key], tsMs: Date.now() } : null;
    }
  }
  return new Response(JSON.stringify({ ok: true, books }), { status: 200 });
});

let engine: typeof import("../engine");
let db: typeof import("../db")["db"];

beforeAll(async () => {
  mkdirSync(TMP_DIR, { recursive: true });
  execSync("bunx prisma db push --skip-generate", { stdio: "pipe" });
  vi.stubGlobal("fetch", fetchMock);
  engine = await import("../engine");
  db = (await import("../db")).db;
});

afterAll(() => {
  vi.unstubAllGlobals();
  rmSync(TMP_DIR, { recursive: true, force: true });
});

beforeEach(async () => {
  await db.position.deleteMany();
  await db.spreadSample.deleteMany();
  await db.botSettings.deleteMany();
  await engine.getSettings(); // создаёт строку настроек с дефолтами
  await db.botSettings.update({
    where: { id: "main" },
    data: {
      mode: "demo",
      symbols: JSON.stringify(["ERA"]),
      venueA: "aster",
      venueB: "hyperliquid",
      autoTrade: false,
      entryThresholdPct: 999, // авто-вход в tick выключен
      exitThresholdPct: -999, // авто-выход по сигналу выключен
      stopLossWidenPct: 0,
      maxHoldMinutes: 0,
      reentryCooldownSec: 0,
      maxOpenPairs: 5,
      tradeUsdPerPair: 1000,
      feeA: 0.04,
      feeB: 0.055,
      slippageBufferPct: 0.05,
      fundingBufferPct: 0,
      demoStartingBalanceUsdt: 10000,
    },
  });
  currentBooks = {};
});

// aster — дешёвая биржа (лонг-нога), вторая биржа — дорогая (шорт-нога).
// Входной спред по asks (bidsB − asksA)/asksA = 0.5%; выходной — по
// исполняемым сторонам (asksB − bidsA)/bidsA: «узкий» 0.700701%, «широкий» 1.501502%.
const A_BOOK: MockBook = { bids: [[99.9, 10]], asks: [[100, 10]] };
const B_NARROW: MockBook = { bids: [[100.5, 10]], asks: [[100.6, 10]] };
const B_WIDE: MockBook = { bids: [[101.3, 10]], asks: [[101.4, 10]] };

describe("tick(): авто-закрытие по stop-loss", () => {
  it("закрывает позицию, не перекачивая книги, и не теряет счётчик пар", async () => {
    // открываем при низком пороге входа (входной спред 0.5% > 0.1%)
    await db.botSettings.update({ where: { id: "main" }, data: { entryThresholdPct: 0.1 } });
    currentBooks = { "aster|ERA": A_BOOK, "hyperliquid|ERA": B_NARROW };
    const open = await engine.openPosition("ERA");
    expect(open.ok).toBe(true);

    // поднимаем порог (ре-вход в tick невозможен) и включаем авто-трейд
    await db.botSettings.update({
      where: { id: "main" },
      data: { entryThresholdPct: 999, autoTrade: true, stopLossWidenPct: 0.5 },
    });
    // спред разошёлся: exit-спред 1.3% ≥ вход 0.5% + stop 0.5% → stoploss
    currentBooks = { "aster|ERA": A_BOOK, "hyperliquid|ERA": B_WIDE };

    const callsBefore = fetchMock.mock.calls.length;
    const res = await engine.tick();

    const snap = res.snapshots.find((x) => x.symbol === "ERA");
    expect(snap).toBeDefined();
    expect(snap?.action).toContain("Аварийное закрытие");
    expect(res.account.tradesClosed).toBe(1);

    const pos = await db.position.findFirst({ where: { symbol: "ERA" } });
    expect(pos?.status).toBe("closed");
    expect(pos?.closeReason).toBe("stoploss");
    // exit-спред по ИСПОЛНЯЕМЫМ сторонам: шорт покупает в asks (101.4),
    // лонг продаёт в bids (99.9) → (101.4−99.9)/99.9 = 1.501502%
    expect(pos?.exitSpreadPct).toBeCloseTo(1.501502, 4);
    // ре-входа не было: порог 999, кулдаун не нужен
    expect(await db.position.count({ where: { status: "open" } })).toBe(0);

    // ГЛАВНОЕ: книги для закрытия взяты из тика — ровно ОДИН сетевой заход
    // на весь tick (скан пары). Раньше closePosition качал книги повторно.
    expect(fetchMock.mock.calls.length).toBe(callsBefore + 1);
  });
});

describe("tick(): позиция при изменённой паре бирж", () => {
  it("мониторится по СВОЕЙ паре, а не по паре настроек", async () => {
    await db.botSettings.update({ where: { id: "main" }, data: { entryThresholdPct: 0.1 } });
    currentBooks = { "aster|ERA": A_BOOK, "hyperliquid|ERA": B_NARROW };
    expect((await engine.openPosition("ERA")).ok).toBe(true);

    // пользователь сменил venueB при открытой позиции: скан-пара стала
    // (aster, okx) с широким спредом, пара позиции — (aster, hyperliquid)
    await db.botSettings.update({ where: { id: "main" }, data: { venueB: "okx" } });
    currentBooks = {
      "aster|ERA": A_BOOK,
      "hyperliquid|ERA": B_NARROW,
      "okx|ERA": B_WIDE,
    };

    const res = await engine.tick();

    const snap = res.snapshots.find((x) => x.symbol === "ERA");
    // позиция не выпала из мониторинга
    expect(snap?.position).toBeDefined();
    // exit-спред по ИСПОЛНЯЕМЫМ сторонам ПАРЫ ПОЗИЦИИ: (100.6−99.9)/99.9 =
    // 0.700701%. По книгам пары настроек (aster/okx) было бы 1.501502% —
    // это и есть регрессионная проверка
    expect(snap?.position?.exitSpreadPct).toBeCloseTo(0.700701, 4);
    // громкая пометка в snapshot
    expect(snap?.action).toContain("своей паре");
    // авто-трейд выключен — позиция осталась открыта
    expect(await db.position.count({ where: { status: "open" } })).toBe(1);
  });
});
