/**
 * TERMINAL_TOKEN обязателен в production: сервер не стартует без него
 * (src/instrumentation.ts), а если старт всё же произошёл — middleware
 * отвечает 503 на каждый запрос. В dev терминал остаётся открытым, но
 * предупреждение печатается один раз за процесс.
 */

import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MISSING_TOKEN_MESSAGE } from "../auth-token";
import { register } from "../../instrumentation";
import { middleware } from "../../middleware";

const INSTRUCTION = MISSING_TOKEN_MESSAGE;

describe("register() — проверка окружения при старте", () => {
  let exit: ReturnType<typeof vi.spyOn>;
  let error: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    vi.stubEnv("NEXT_RUNTIME", "nodejs");
    exit = vi.spyOn(process, "exit").mockImplementation((() => undefined) as never);
    error = vi.spyOn(console, "error").mockImplementation(() => {});
  });
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
  });

  it("production без TERMINAL_TOKEN → процесс завершается с инструкцией", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("TERMINAL_TOKEN", "");
    await register();
    expect(error).toHaveBeenCalledWith(INSTRUCTION);
    expect(exit).toHaveBeenCalledTimes(1);
    expect(exit).toHaveBeenCalledWith(1);
  });

  it("production с токеном из одних пробелов → то же самое", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("TERMINAL_TOKEN", "   ");
    await register();
    expect(exit).toHaveBeenCalledWith(1);
  });

  it("production с токеном → старт продолжается", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("TERMINAL_TOKEN", "some-production-token");
    await register();
    expect(exit).not.toHaveBeenCalled();
    expect(error).not.toHaveBeenCalled();
  });

  it("dev без токена → старт продолжается (открытый режим localhost)", async () => {
    vi.stubEnv("NODE_ENV", "development");
    vi.stubEnv("TERMINAL_TOKEN", "");
    await register();
    expect(exit).not.toHaveBeenCalled();
  });

  it("edge-рантайм не трогает переменные Node-процесса", async () => {
    vi.stubEnv("NEXT_RUNTIME", "edge");
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("TERMINAL_TOKEN", "");
    await register();
    expect(exit).not.toHaveBeenCalled();
  });
});

describe("middleware — запросы при отсутствии TERMINAL_TOKEN", () => {
  beforeEach(() => {
    vi.stubEnv("TERMINAL_TOKEN", "");
  });
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.restoreAllMocks();
  });

  it("dev: доступ открыт, предупреждение печатается один раз на процесс", async () => {
    vi.stubEnv("NODE_ENV", "development");
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const first = await middleware(new NextRequest("http://localhost/api/state"));
    const second = await middleware(new NextRequest("http://localhost/api/state"));
    expect(first.status).toBe(200);
    expect(second.status).toBe(200);
    expect(warn).toHaveBeenCalledTimes(1);
    expect(String(warn.mock.calls[0])).toContain("openssl rand -hex 32");
  });

  it("production без токена: API и страницы получают 503, доступ закрыт", async () => {
    vi.stubEnv("NODE_ENV", "production");
    // /api/auth в этот список не входит: матчер его в middleware не пропускает
    for (const path of ["/api/tick", "/api/settings", "/"]) {
      const res = await middleware(new NextRequest(`http://localhost${path}`));
      expect(res.status, path).toBe(503);
      expect(res.headers.get("cache-control"), path).toBe("no-store");
      const body = (await res.json()) as { ok: boolean; reason: string };
      expect(body.ok, path).toBe(false);
      expect(body.reason, path).toBe(INSTRUCTION);
    }
  });
});
