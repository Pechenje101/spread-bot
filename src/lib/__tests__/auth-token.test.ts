/**
 * Шлюз доступа: кука сессии никогда не содержит TERMINAL_TOKEN.
 *
 * Проверяются обе стороны шлюза на реальных объектах NextRequest/NextResponse:
 *  - POST /api/auth (Node runtime) выдаёт куку `<nonce>.<sid>`;
 *  - middleware (Edge runtime, только Web Crypto) пропускает валидную куку
 *    и отвечает 401 на любую подделку.
 */

import { createHash, createHmac } from "node:crypto";
import { NextRequest } from "next/server";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import { DELETE, POST } from "../../app/api/auth/route";
import { middleware } from "../../middleware";
import {
  SESSION_COOKIE,
  SESSION_MAX_AGE_SEC,
  createSession,
  parseSession,
  readTerminalToken,
  verifySession,
} from "../auth-token";

const TOKEN = "unit-test-token-7f3a9c1e-5b2d-4f60";
const prevToken = process.env.TERMINAL_TOKEN;

beforeAll(() => {
  process.env.TERMINAL_TOKEN = TOKEN;
});

afterAll(() => {
  if (prevToken === undefined) delete process.env.TERMINAL_TOKEN;
  else process.env.TERMINAL_TOKEN = prevToken;
});

const login = (token: unknown) =>
  POST(
    new NextRequest("http://localhost/api/auth", {
      method: "POST",
      body: JSON.stringify({ token }),
      headers: { "content-type": "application/json" },
    })
  );

/** Значение куки из Set-Cookie ответа — то, что браузер отправит назад. */
const cookieOf = (res: Response): string => {
  const raw = res.headers.get("set-cookie") ?? "";
  const m = new RegExp(`${SESSION_COOKIE}=([^;]*)`).exec(raw);
  if (!m?.[1]) throw new Error(`no ${SESSION_COOKIE} in Set-Cookie: ${raw}`);
  return m[1];
};

const apiRequest = (cookie: string) =>
  new NextRequest("http://localhost/api/state", { headers: { cookie: `${SESSION_COOKIE}=${cookie}` } });

const pageRequest = (cookie: string) =>
  new NextRequest("http://localhost/", { headers: { cookie: `${SESSION_COOKIE}=${cookie}` } });

const valid = await createSession(TOKEN);

describe("POST /api/auth — выдача сессии", () => {
  it("возвращает 200 и куку, в которой нет токена", async () => {
    const res = await login(TOKEN);
    expect(res.status).toBe(200);
    const setCookie = res.headers.get("set-cookie") ?? "";
    expect(setCookie).toContain(`${SESSION_COOKIE}=`);
    expect(setCookie).not.toContain(TOKEN);
    expect(setCookie).toMatch(/HttpOnly/i);
    expect(setCookie).toContain(`Max-Age=${SESSION_MAX_AGE_SEC}`);
    expect(cookieOf(res)).not.toBe(TOKEN);
  });

  it("sid = HMAC-SHA256(токен, nonce) — формула задания, hex", async () => {
    const cookie = cookieOf(await login(TOKEN));
    const parsed = parseSession(cookie);
    expect(parsed).not.toBeNull();
    const [nonce, sid] = cookie.split(".");
    expect(nonce).toMatch(/^[0-9a-f]{64}$/);
    expect(sid).toBe(createHmac("sha256", TOKEN).update(nonce!).digest("hex"));
  });

  it("nonce случайный: две выдачи дают разные куки", async () => {
    const a = cookieOf(await login(TOKEN));
    const b = cookieOf(await login(TOKEN));
    expect(a).not.toBe(b);
  });

  it("неверный ключ → 401 и без Set-Cookie", async () => {
    for (const bad of ["", "wrong", `${TOKEN}x`, TOKEN.toUpperCase(), TOKEN.slice(0, -1)]) {
      const res = await login(bad);
      expect(res.status).toBe(401);
      expect(res.headers.get("set-cookie")).toBeNull();
    }
  });

  it("без TERMINAL_TOKEN сервер не выдаёт сессию (400)", async () => {
    delete process.env.TERMINAL_TOKEN;
    try {
      expect((await login("anything")).status).toBe(400);
      expect(readTerminalToken()).toBe("");
    } finally {
      process.env.TERMINAL_TOKEN = TOKEN;
    }
  });

  it("DELETE очищает куку (Max-Age=0)", async () => {
    const res = await DELETE();
    expect(res.headers.get("set-cookie")).toMatch(new RegExp(`${SESSION_COOKIE}=;.*Max-Age=0`));
  });
});

describe("middleware — проверка куки", () => {
  it("валидная кука → пропуск (API 200, страница не редиректит)", async () => {
    const api = await middleware(apiRequest(valid.cookieValue));
    expect(api.status).toBe(200);
    expect(api.headers.get("x-middleware-next")).toBe("1");

    const page = await middleware(pageRequest(valid.cookieValue));
    expect(page.status).toBe(200);
    expect(page.headers.get("location")).toBeNull();
  });

  it("кука из ответа POST /api/auth проходит middleware", async () => {
    const res = await middleware(apiRequest(cookieOf(await login(TOKEN))));
    expect(res.status).toBe(200);
  });

  it("подделанные куки → 401 для API и редирект на /auth для страницы", async () => {
    const [nonce, sid] = valid.cookieValue.split(".");
    const other = await createSession("another-token-value");
    const forged: Record<string, string> = {
      "сам мастер-токен (старый формат куки)": TOKEN,
      "случайная hex-строка": createHash("sha256").update("x").digest("hex"),
      "sid из нулей": `${nonce}.${"0".repeat(64)}`,
      "sid = SHA-256(nonce) без ключа": `${nonce}.${createHash("sha256").update(nonce!).digest("hex")}`,
      "sid от другого nonce": `${other.nonce}.${sid}`,
      "nonce от другой сессии, sid от этой": `${nonce}.${other.sid}`,
      "переставленные части": `${sid}.${nonce}`,
      "sid, подписанный другим ключом": other.cookieValue,
      "обрезанная кука": valid.cookieValue.slice(0, -1),
      "пустая кука": "",
      "мусор": "1.2.3; ../../etc",
    };
    for (const [label, cookie] of Object.entries(forged)) {
      const api = await middleware(apiRequest(cookie));
      expect(api.status, label).toBe(401);
      expect(api.headers.get("cache-control"), label).toBe("no-store");

      const page = await middleware(pageRequest(cookie));
      expect(page.status, label).toBe(307);
      expect(page.headers.get("location"), label).toMatch(/\/auth$/);
    }
    expect(await verifySession(undefined, TOKEN)).toBe(false);
  });

  it("кука, выданная под другой токен, не проходит после смены токена", async () => {
    process.env.TERMINAL_TOKEN = "rotated-token-value";
    try {
      const res = await middleware(apiRequest(valid.cookieValue));
      expect(res.status).toBe(401);
    } finally {
      process.env.TERMINAL_TOKEN = TOKEN;
    }
  });

  it("пустой токен не признаёт ни одну куку", async () => {
    expect(await verifySession(valid.cookieValue, "")).toBe(false);
  });

  it("ошибка криптографии → отказ, а не пропуск", async () => {
    const spy = vi.spyOn(crypto.subtle, "verify").mockRejectedValue(new Error("boom"));
    try {
      expect(await verifySession(valid.cookieValue, TOKEN)).toBe(false);
    } finally {
      spy.mockRestore();
    }
    expect(await verifySession(valid.cookieValue, TOKEN)).toBe(true);
  });
});
