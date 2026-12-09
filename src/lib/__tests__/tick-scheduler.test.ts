/**
 * Серверный тик-планировщик: авто-торговля и сбор истории без открытой вкладки.
 * Реальная одноразовая SQLite, стаканы из памяти (helpers/testdb.ts). Интервал
 * не запускается — логику проходов проверяем прямыми вызовами schedulerPass();
 * идемпотентность start/stop проверяем флагами (без настоящих таймеров).
 */

import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { levelBook, setupTestDb, type TestDb } from "./helpers/testdb";

const t: TestDb = setupTestDb("tick-scheduler");

let scheduler: typeof import("../tick-scheduler");

beforeAll(async () => {
  scheduler = await import("../tick-scheduler");
});

afterAll(() => scheduler.stopTickScheduler());

describe("условия прохода планировщика", () => {
  beforeEach(async () => {
    // engineState — модульный, живёт между тестами: приводим к «чистому листу»
    t.engine.engineState.lastTickStartedAtMs = 0;
    t.engine.engineState.lastTickFinishedAtMs = 0;
    t.engine.engineState.tickInFlight = false;
    await t.engine.updateSettings({ symbols: ["ERA"], autoTrade: true });
    t.books["aster|ERA"] = levelBook(100, 100.2);
    t.books["bybit|ERA"] = levelBook(101, 101.2);
  });

  it("авто-торговля включена, свежих тиков не было: проход делает тик", async () => {
    expect(await scheduler.schedulerPass()).toBe(true);
    expect(t.engine.engineState.lastTickStartedAtMs).toBeGreaterThan(0);
    expect(t.engine.engineState.tickInFlight).toBe(false);
    expect(t.engine.engineState.lastTickFinishedAtMs).toBeGreaterThanOrEqual(
      t.engine.engineState.lastTickStartedAtMs
    );
  });

  it("свежий тик (браузер или прошлый проход) — пропуск без дубля", async () => {
    expect(await scheduler.schedulerPass()).toBe(true);
    const startedAt = t.engine.engineState.lastTickStartedAtMs;
    const samples = await t.db.spreadSample.count({ where: { symbol: "ERA" } });
    expect(await scheduler.schedulerPass()).toBe(false);
    expect(t.engine.engineState.lastTickStartedAtMs).toBe(startedAt);
    expect(await t.db.spreadSample.count({ where: { symbol: "ERA" } })).toBe(samples);
  });

  it("тик в полёте (браузерный HTTP или прошлый проход) — пропуск", async () => {
    t.engine.engineState.tickInFlight = true;
    try {
      expect(await scheduler.schedulerPass()).toBe(false);
    } finally {
      t.engine.engineState.tickInFlight = false;
    }
  });

  it("авто-торговля выключена: тиков нет вовсе", async () => {
    await t.engine.updateSettings({ autoTrade: false });
    expect(await scheduler.schedulerPass()).toBe(false);
    expect(t.engine.engineState.lastTickStartedAtMs).toBe(0);
    expect(await t.db.spreadSample.count()).toBe(0);
  });

  it("пустые стаканы: проход завершается штатно, флаги консистентны", async () => {
    t.books = {};
    expect(await scheduler.schedulerPass()).toBe(true);
    expect(scheduler.schedulerStatus().consecutiveFailures).toBe(0);
    expect(t.engine.engineState.tickInFlight).toBe(false);
  });

  it("ошибка тика не валит планировщик: счётчик подряд, сброс на успехе", async () => {
    const spy = vi.spyOn(t.engine, "tick").mockRejectedValueOnce(new Error("boom"));
    try {
      expect(await scheduler.schedulerPass()).toBe(false);
      expect(scheduler.schedulerStatus().consecutiveFailures).toBe(1);
      expect(t.engine.engineState.tickInFlight).toBe(false);
    } finally {
      spy.mockRestore();
    }
    expect(await scheduler.schedulerPass()).toBe(true); // следующий проход — рабочий
    expect(scheduler.schedulerStatus().consecutiveFailures).toBe(0);
  });
});

describe("запуск/останов интервала", () => {
  it("startTickScheduler идемпотентен, stop снимает интервал", () => {
    scheduler.startTickScheduler();
    expect(scheduler.schedulerStatus().started).toBe(true);
    scheduler.startTickScheduler();
    expect(scheduler.schedulerStatus().started).toBe(true);
    scheduler.stopTickScheduler();
    expect(scheduler.schedulerStatus().started).toBe(false);
  });
});
