/**
 * Экспорт конфига для локального CLI-бота (buildCliConfig) и настройки
 * maker-входа (P1-2) — на реальной одноразовой SQLite-базе.
 *
 * Терминал не исполняет ордера в real-режиме: он отдаёт конфиг, который
 * запускает CLI-бот (funding-arb-upstream/scripts/execution/
 * run_spread_convergence.py). Поэтому ключи экспорта обязаны совпадать с
 * ключами шаблона templates/config.spread_convergence.json — опечатка в имени
 * ключа не ломает запуск, а молча оставляет бот на дефолте.
 */

import { execSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { mkdirSync, rmSync } from "node:fs";
import path from "node:path";

import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

// db.ts читает DATABASE_URL при создании клиента — переменная должна быть
// задана до динамического импорта движка (как в engine.integration.test.ts)
const TMP_DIR = vi.hoisted(() => {
  const dir = process.cwd() + "/.test-tmp/export-config";
  process.env.DATABASE_URL = "file:" + dir + "/test.db";
  process.env.QUOTES_WS_HTTP = "http://ws-mock.invalid";
  return dir;
});

let engine: typeof import("../engine");
let db: typeof import("../db")["db"];

type SpreadConvergence = Record<string, unknown>;

async function exportedSpread(): Promise<SpreadConvergence> {
  const cfg = (await engine.buildCliConfig()) as { spreadConvergence: SpreadConvergence };
  return cfg.spreadConvergence;
}

beforeAll(async () => {
  mkdirSync(TMP_DIR, { recursive: true });
  execSync("bunx prisma db push --skip-generate", { stdio: "pipe" });
  engine = await import("../engine");
  db = (await import("../db")).db;
});

afterAll(() => {
  rmSync(TMP_DIR, { recursive: true, force: true });
});

beforeEach(async () => {
  await db.botSettings.deleteMany();
  await engine.getSettings(); // строка настроек с дефолтами
});

describe("maker-вход в экспорте конфига", () => {
  it("по умолчанию включён: обе биржи пары и таймаут 20 с", async () => {
    const sc = await exportedSpread();
    const s = await engine.getSettings();
    expect(sc.makerEntryVenues).toEqual([s.venueA, s.venueB]);
    expect(sc.makerTimeoutSec).toBe(20);
  });

  it("makerEntry: false → пустой список, т.е. везде taker", async () => {
    await engine.updateSettings({ makerEntry: false });
    expect((await exportedSpread()).makerEntryVenues).toEqual([]);
  });

  it("список следует за парой бирж в настройках", async () => {
    await engine.updateSettings({ makerEntry: true, venueA: "bybit", venueB: "aster" });
    expect((await exportedSpread()).makerEntryVenues).toEqual(["bybit", "aster"]);
  });

  it("makerTimeoutSec доходит до конфига и ограничен диапазоном 1…300 с", async () => {
    await engine.updateSettings({ makerTimeoutSec: 45 });
    expect((await exportedSpread()).makerTimeoutSec).toBe(45);

    await engine.updateSettings({ makerTimeoutSec: 0 });
    expect((await exportedSpread()).makerTimeoutSec).toBe(1);
    await engine.updateSettings({ makerTimeoutSec: 99_999 });
    expect((await exportedSpread()).makerTimeoutSec).toBe(300);
    await engine.updateSettings({ makerTimeoutSec: 12.6 });
    expect((await exportedSpread()).makerTimeoutSec).toBe(13);
  });

  it("значение, не являющееся числом, не меняет таймаут", async () => {
    const before = (await exportedSpread()).makerTimeoutSec;
    await engine.updateSettings({ makerTimeoutSec: Number.NaN });
    expect((await exportedSpread()).makerTimeoutSec).toBe(before);
  });

  it("serializeSettings отдаёт makerEntry и makerTimeoutSec клиенту", async () => {
    await engine.updateSettings({ makerEntry: false, makerTimeoutSec: 90 });
    const json = engine.serializeSettings(await engine.getSettings()) as Record<string, unknown>;
    expect(json.makerEntry).toBe(false);
    expect(json.makerTimeoutSec).toBe(90);
  });
});

describe("ключи экспорта совпадают с шаблоном CLI-бота", () => {
  it("каждый ключ spreadConvergence есть в шаблоне (кроме информационного leverage)", async () => {
    const templatePath = path.join(
      process.cwd(),
      "funding-arb-upstream",
      "templates",
      "config.spread_convergence.json"
    );
    const template = JSON.parse(readFileSync(templatePath, "utf8")) as {
      spreadConvergence: Record<string, unknown>;
    };
    const templateKeys = new Set(
      Object.keys(template.spreadConvergence).filter((k) => !k.startsWith("_"))
    );
    const sc = await exportedSpread();
    // leverage бот игнорирует: маржу на бирже задаёт аккаунт (см. buildCliConfig)
    expect(Object.keys(sc).filter((k) => !templateKeys.has(k))).toEqual(["leverage"]);
    expect(template.spreadConvergence.makerEntryVenues).toEqual([]);
    expect(template.spreadConvergence.makerTimeoutSec).toBe(20);
  });

  it("экспорт — это JSON без undefined и с режимом demo по умолчанию", async () => {
    const cfg = (await engine.buildCliConfig()) as Record<string, unknown>;
    expect(cfg.mode).toBe("demo");
    expect(cfg.dry_run).toBe(true);
    const text = JSON.stringify(cfg);
    expect(text).not.toContain("undefined");
    expect(JSON.parse(text)).toEqual(cfg);
  });
});
