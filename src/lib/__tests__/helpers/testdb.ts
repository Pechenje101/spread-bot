/**
 * Одноразовая SQLite + подменённый WS-хаб котировок для тестов движка.
 *
 * Схема та же, что в engine.integration.test.ts: база живёт в .test-tmp/<name>
 * (каталог игнорируется git), `prisma db push` накатывает схему до первого
 * обращения, глобальный fetch отдаёт стаканы из памяти — сеть не нужна.
 *
 * Порядок важен: db.ts читает DATABASE_URL при создании клиента, поэтому файл
 * теста вызывает setupTestDb() на верхнем уровне, а движок, базу и обработчики
 * маршрутов импортирует динамически (в beforeAll).
 */

import { execSync } from "node:child_process";
import { mkdirSync, rmSync } from "node:fs";

import type { Prisma } from "@prisma/client";
import { afterAll, beforeAll, beforeEach, vi } from "vitest";

export type MockBook = { bids: [number, number][]; asks: [number, number][] };

export interface TestDb {
  /** Стаканы по ключу "venue|BASE" (например "aster|ERA"). */
  books: Record<string, MockBook>;
  fetchMock: ReturnType<typeof vi.fn>;
  engine: typeof import("../../engine");
  db: typeof import("../../db")["db"];
}

/** Стакан из одного уровня на сторону — цены входа/выхода равны топу книги. */
export function levelBook(bestBid: number, bestAsk: number, qty = 1_000_000): MockBook {
  return { bids: [[bestBid, qty]], asks: [[bestAsk, qty]] };
}

/**
 * Стаканы пары «базовая цена на A / базовая цена на B»: вокруг каждой цены
 * спред best bid / best ask равен 2 × half. A дешевле B ⇒ лонг на A, шорт на B.
 */
export function pairQuotes(
  t: TestDb,
  base: string,
  aMid: number,
  bMid: number,
  half = 0.01,
  venues: [string, string] = ["aster", "bybit"]
): void {
  t.books[`${venues[0]}|${base}`] = levelBook(aMid - half, aMid + half);
  t.books[`${venues[1]}|${base}`] = levelBook(bMid - half, bMid + half);
}

export function setupTestDb(name: string): TestDb {
  const dir = `${process.cwd()}/.test-tmp/${name}`;
  process.env.DATABASE_URL = `file:${dir}/test.db`;
  process.env.QUOTES_WS_HTTP = "http://ws-mock.invalid";

  const t = { books: {} } as TestDb;

  // HTTP-лицо quotes-ws (/books?venues=&bases=); остальные адреса — REST-запасной
  // путь бирж — получают отказ, чтобы тест не выходил в сеть
  const fetchMock = vi.fn(async (input: unknown) => {
    const u = new URL(String(input));
    if (u.pathname !== "/books") return new Response("offline in tests", { status: 503 });
    const venues = (u.searchParams.get("venues") ?? "").split(",").filter(Boolean);
    const bases = (u.searchParams.get("bases") ?? "").split(",").filter(Boolean);
    const books: Record<string, (MockBook & { tsMs: number }) | null> = {};
    for (const v of venues) {
      for (const b of bases) {
        const key = `${v}|${b.toUpperCase()}`;
        books[key] = t.books[key] ? { ...t.books[key], tsMs: Date.now() } : null;
      }
    }
    return new Response(JSON.stringify({ ok: true, books }), { status: 200 });
  });
  t.fetchMock = fetchMock;

  beforeAll(async () => {
    mkdirSync(dir, { recursive: true });
    execSync("bunx prisma db push --skip-generate", { stdio: "pipe" });
    vi.stubGlobal("fetch", fetchMock);
    t.engine = await import("../../engine");
    t.db = (await import("../../db")).db;
  });

  afterAll(() => {
    vi.unstubAllGlobals();
    rmSync(dir, { recursive: true, force: true });
  });

  beforeEach(async () => {
    t.books = {};
    fetchMock.mockClear();
    await t.db.position.deleteMany();
    await t.db.spreadSample.deleteMany();
    await t.db.botSettings.deleteMany();
    await t.engine.getSettings(); // строка настроек с дефолтами
  });

  return t;
}

/** Закрытая позиция-заготовка (для тестов счёта и кулдауна ре-входа). */
export async function createPosition(
  t: TestDb,
  data: Partial<Prisma.PositionCreateInput> & { symbol: string }
): Promise<{ id: string }> {
  return t.db.position.create({
    data: {
      mode: "demo",
      venueLong: "aster",
      venueShort: "bybit",
      qtyBase: 10,
      tradeUsd: 1000,
      leverage: 1,
      entryLongPrice: 100,
      entryShortPrice: 101,
      entrySpreadPct: 1,
      entryNetEdgePct: 0.5,
      status: "closed",
      ...data,
    },
  });
}
