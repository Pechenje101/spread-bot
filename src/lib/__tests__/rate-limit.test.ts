/**
 * Ограничитель частоты запросов (src/lib/rate-limit.ts): token bucket на
 * маршрутах tick / credentials / positions.
 *
 * Проверка идёт на реальных обработчиках маршрутов с подменённым движком
 * (база данных не нужна) и с управляемым Date.now(): 21-й вызов /api/tick
 * за 10 с получает 429, по истечении окна счётчик восстанавливается.
 */

import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GET as credentialsGet } from "../../app/api/credentials/route";
import { POST as closePost } from "../../app/api/positions/close/route";
import { POST as openPost } from "../../app/api/positions/open/route";
import { POST as tickPost } from "../../app/api/tick/route";
import {
  RATE_LIMITS,
  clientKey,
  enforceRateLimit,
  resetRateLimits,
  takeToken,
  trackedBucketCount,
} from "../rate-limit";

const engine = vi.hoisted(() => ({
  tick: vi.fn(async () => ({ ok: true, serverTimeMs: 0, snapshots: [] })),
  openPosition: vi.fn(async () => ({ ok: true })),
  closePosition: vi.fn(async () => ({ ok: true })),
}));
vi.mock("@/lib/engine", () => engine);
// маршрут статуса ключей не должен в тесте порождать Python-процесс
vi.mock("fs", async (loadOriginal) => {
  const actual = await loadOriginal<typeof import("fs")>();
  return { ...actual, existsSync: () => false };
});

let nowMs: number;

beforeEach(() => {
  resetRateLimits();
  nowMs = 1_700_000_000_000;
  vi.spyOn(Date, "now").mockImplementation(() => nowMs);
  for (const fn of [engine.tick, engine.openPosition, engine.closePosition]) fn.mockClear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

const post = (path: string, ip: string, body: unknown = {}) =>
  new NextRequest(`http://localhost${path}`, {
    method: "POST",
    body: JSON.stringify(body),
    headers: { "content-type": "application/json", "x-forwarded-for": ip },
  });

const get = (path: string, ip: string) =>
  new NextRequest(`http://localhost${path}`, { headers: { "x-forwarded-for": ip } });

async function expectLimited(res: Response, label: string) {
  expect(res.status, label).toBe(429);
  const retryAfter = Number(res.headers.get("retry-after"));
  expect(Number.isInteger(retryAfter) && retryAfter >= 1, label).toBe(true);
  expect(res.headers.get("cache-control"), label).toBe("no-store");
  const body = (await res.json()) as { ok: boolean; reason: string };
  expect(body.ok, label).toBe(false);
  expect(body.reason, label).toContain(`через ${retryAfter} с`);
}

describe("clientKey — адрес клиента", () => {
  it("первый IP из x-forwarded-for, иначе local", () => {
    expect(clientKey(new Headers({ "x-forwarded-for": "203.0.113.7, 10.0.0.1" }))).toBe(
      "ip:203.0.113.7"
    );
    expect(clientKey(new Headers({ "x-forwarded-for": "  198.51.100.4  ,10.0.0.1" }))).toBe(
      "ip:198.51.100.4"
    );
    expect(clientKey(new Headers())).toBe("local");
    expect(clientKey(new Headers({ "x-forwarded-for": ",10.0.0.1" }))).toBe("local");
  });
});

describe("POST /api/tick — 20 запросов за 10 с", () => {
  it("21-й вызов за 10 с получает 429 с Retry-After и no-store", async () => {
    for (let i = 1; i <= 20; i++) {
      const res = await tickPost(post("/api/tick", "203.0.113.7"));
      expect(res.status, `вызов ${i}`).toBe(200);
    }
    expect(engine.tick).toHaveBeenCalledTimes(20);

    const blocked = await tickPost(post("/api/tick", "203.0.113.7"));
    await expectLimited(blocked, "21-й вызов");
    // до движка запрос не дошёл
    expect(engine.tick).toHaveBeenCalledTimes(20);
  });

  it("счётчик восстанавливается по времени: через 10 с тик снова доступен", async () => {
    for (let i = 0; i < 20; i++) await tickPost(post("/api/tick", "203.0.113.7"));
    expect((await tickPost(post("/api/tick", "203.0.113.7"))).status).toBe(429);

    nowMs += 10_000;
    expect((await tickPost(post("/api/tick", "203.0.113.7"))).status).toBe(200);
  });

  it("долив идёт постепенно: через 2 с доступно 4 запроса, 5-й снова ограничен", async () => {
    for (let i = 0; i < 20; i++) await tickPost(post("/api/tick", "203.0.113.7"));
    nowMs += 2_000; // 20 жетонов за 10 с → 4 жетона за 2 с
    for (let i = 1; i <= 4; i++) {
      expect((await tickPost(post("/api/tick", "203.0.113.7"))).status, `вызов ${i}`).toBe(200);
    }
    await expectLimited(await tickPost(post("/api/tick", "203.0.113.7")), "5-й вызов");
  });

  it("у каждого клиента своя корзина", async () => {
    for (let i = 0; i < 20; i++) await tickPost(post("/api/tick", "203.0.113.7"));
    expect((await tickPost(post("/api/tick", "203.0.113.7"))).status).toBe(429);
    expect((await tickPost(post("/api/tick", "198.51.100.4"))).status).toBe(200);
    const noHeader = new NextRequest("http://localhost/api/tick", { method: "POST", body: "{}" });
    expect((await tickPost(noHeader)).status).toBe(200);
  });
});

describe("positions — 10 операций за 60 с на открытых и закрытых вместе", () => {
  it("11-я операция (открытие или закрытие) получает 429", async () => {
    for (let i = 1; i <= 6; i++) {
      expect((await openPost(post("/api/positions/open", "203.0.113.7", { symbol: "ERA" }))).status).toBe(200);
    }
    for (let i = 1; i <= 4; i++) {
      expect((await closePost(post("/api/positions/close", "203.0.113.7", { id: "p1" }))).status).toBe(200);
    }
    expect(engine.openPosition).toHaveBeenCalledTimes(6);
    expect(engine.closePosition).toHaveBeenCalledTimes(4);

    await expectLimited(
      await openPost(post("/api/positions/open", "203.0.113.7", { symbol: "ERA" })),
      "7-е открытие"
    );
    await expectLimited(
      await closePost(post("/api/positions/close", "203.0.113.7", { id: "p1" })),
      "5-е закрытие"
    );
    expect(engine.openPosition).toHaveBeenCalledTimes(6);
    expect(engine.closePosition).toHaveBeenCalledTimes(4);
  });

  it("позиции не расходуют корзину тика", async () => {
    for (let i = 0; i < 10; i++) await openPost(post("/api/positions/open", "203.0.113.7", { symbol: "ERA" }));
    expect((await openPost(post("/api/positions/open", "203.0.113.7", { symbol: "ERA" }))).status).toBe(429);
    expect((await tickPost(post("/api/tick", "203.0.113.7"))).status).toBe(200);

    nowMs += 60_000;
    expect((await openPost(post("/api/positions/open", "203.0.113.7", { symbol: "ERA" }))).status).toBe(200);
  });
});

describe("GET /api/credentials — 5 запросов за 60 с", () => {
  it("6-й запрос получает 429", async () => {
    for (let i = 1; i <= 5; i++) {
      expect((await credentialsGet(get("/api/credentials", "203.0.113.7"))).status, `запрос ${i}`).toBe(200);
    }
    await expectLimited(
      await credentialsGet(get("/api/credentials", "203.0.113.7")),
      "6-й запрос"
    );
    nowMs += 60_000;
    expect((await credentialsGet(get("/api/credentials", "203.0.113.7"))).status).toBe(200);
  });
});

describe("fail closed — повреждённое состояние блокирует запрос", () => {
  // моки действуют только на корзины ограничителя (ключи с префиксом правила),
  // чтобы не задевать внутренние Map самого vitest и next/server
  function breakBucketMap(method: "get" | "set") {
    const real = Map.prototype[method];
    vi.spyOn(Map.prototype, method).mockImplementation(function (
      this: Map<unknown, unknown>,
      ...args: unknown[]
    ) {
      if (typeof args[0] === "string" && /^(tick|credentials|positions)\|/.test(args[0])) {
        throw new Error("bucket store unavailable");
      }
      return (real as (...a: unknown[]) => unknown).apply(this, args);
    });
  }

  it("ошибка чтения корзины → 429 даже для нового клиента", () => {
    breakBucketMap("get");
    const res = enforceRateLimit(get("/api/tick", "203.0.113.9"), RATE_LIMITS.tick, nowMs);
    expect(res?.status).toBe(429);
    expect(res?.headers.get("retry-after")).toBe("10");
  });

  it("ошибка записи корзины → 429", () => {
    breakBucketMap("set");
    const res = enforceRateLimit(get("/api/tick", "203.0.113.9"), RATE_LIMITS.tick, nowMs);
    expect(res?.status).toBe(429);
  });

  it("запись с нечисловым состоянием → отказ, затем новая корзина", () => {
    const key = `tick|${clientKey(new Headers({ "x-forwarded-for": "203.0.113.9" }))}`;
    const realGet = Map.prototype.get;
    let injected = false;
    vi.spyOn(Map.prototype, "get").mockImplementation(function (this: Map<unknown, unknown>, k) {
      if (k === key && !injected) {
        injected = true;
        return { tokens: NaN, updatedAt: nowMs };
      }
      return realGet.call(this, k);
    });
    expect(takeToken(key, RATE_LIMITS.tick, nowMs).ok).toBe(false);
    expect(takeToken(key, RATE_LIMITS.tick, nowMs).ok).toBe(true);
  });

  it("метка времени из будущего (часы ушли назад) → отказ", () => {
    const key = "tick|ip:203.0.113.10";
    expect(takeToken(key, RATE_LIMITS.tick, nowMs).ok).toBe(true);
    expect(takeToken(key, RATE_LIMITS.tick, nowMs - 5_000).ok).toBe(false);
  });
});

describe("память ограничена", () => {
  it("таблица корзин не растёт сверх предела при шторме с разными адресами", () => {
    const rule = RATE_LIMITS.tick;
    for (let i = 0; i < 10_050; i++) {
      expect(takeToken(`tick|ip:10.${Math.floor(i / 256)}.${i % 256}.1`, rule, nowMs).ok).toBe(true);
    }
    expect(trackedBucketCount()).toBeLessThanOrEqual(10_000);
    expect(trackedBucketCount()).toBeGreaterThan(9_000);
  });
});
