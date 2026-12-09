/**
 * Ограничения ввода настроек: обработчики /api/settings (GET, PUT) и
 * updateSettings на реальной одноразовой SQLite (helpers/testdb.ts).
 *
 * Настройки приходят из браузера, поэтому каждое поле приводится к
 * допустимому диапазону: неверное значение не отключает защиту и не
 * сохраняется как есть.
 */

import { NextRequest } from "next/server";
import { beforeAll, beforeEach, describe, expect, it } from "vitest";

import { setupTestDb, type TestDb } from "./helpers/testdb";

const t: TestDb = setupTestDb("api.settings");

let routes: typeof import("../../app/api/settings/route");

beforeAll(async () => {
  routes = await import("../../app/api/settings/route");
});

type Settings = Record<string, unknown>;

const put = async (body: unknown): Promise<{ status: number; settings: Settings }> => {
  const res = await routes.PUT(
    new NextRequest("http://localhost/api/settings", {
      method: "PUT",
      body: JSON.stringify(body),
      headers: { "content-type": "application/json" },
    })
  );
  const json = (await res.json()) as { ok: boolean; settings: Settings };
  expect(json.ok, `status ${res.status}`).toBe(res.ok);
  return { status: res.status, settings: json.settings };
};

const stored = async (): Promise<Settings> =>
  t.engine.serializeSettings(await t.engine.getSettings()) as unknown as Settings;

describe("плечо и лимит пар", () => {
  it("leverage ограничен диапазоном 1…25", async () => {
    expect((await put({ leverage: 0 })).settings.leverage).toBe(1);
    expect((await put({ leverage: -5 })).settings.leverage).toBe(1);
    expect((await put({ leverage: 100 })).settings.leverage).toBe(25);
    expect((await put({ leverage: 12.5 })).settings.leverage).toBe(12.5);
  });

  it("maxOpenPairs ограничен 1…8 и округляется до целого", async () => {
    expect((await put({ maxOpenPairs: 0 })).settings.maxOpenPairs).toBe(1);
    expect((await put({ maxOpenPairs: 99 })).settings.maxOpenPairs).toBe(8);
    expect((await put({ maxOpenPairs: 2.6 })).settings.maxOpenPairs).toBe(3);
    expect((await put({ maxOpenPairs: 1.2 })).settings.maxOpenPairs).toBe(1);
  });
});

describe("список монет", () => {
  it("не больше 8 монет: лишние отбрасываются", async () => {
    const many = ["A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K"].map((x) => `${x}USDT`);
    expect((await put({ symbols: many })).settings.symbols).toEqual(["A", "B", "C", "D", "E", "F", "G", "H"]);
  });

  it("только [A-Z0-9]{1,12}: недопустимые имена отбрасываются, регистр и суффикс нормализуются", async () => {
    const symbols = (await put({ symbols: ["sol", "DOODusdt", "x-y", "ab cd", "TOOLONGNAME12345", "ok123"] })).settings.symbols;
    expect(symbols).toEqual(["SOL", "DOOD", "OK123"]);
  });

  it("дубликаты схлопываются", async () => {
    expect((await put({ symbols: ["sol", "SOLUSDT", "Sol"] })).settings.symbols).toEqual(["SOL"]);
  });

  it("если после очистки не осталось ни одной монеты — список равен [\"ERA\"]", async () => {
    expect((await put({ symbols: [] })).settings.symbols).toEqual(["ERA"]);
    expect((await put({ symbols: ["!!!", "---"] })).settings.symbols).toEqual(["ERA"]);
  });

  it("повреждённый JSON в базе не ломает чтение: запасной список [\"ERA\"]", async () => {
    await t.db.botSettings.update({ where: { id: "main" }, data: { symbols: "{not json" } });
    expect((await stored()).symbols).toEqual(["ERA"]);
  });
});

describe("остальные поля", () => {
  it("биржа должна быть из списка поддерживаемых: неизвестная не сохраняется", async () => {
    await put({ venueA: "binance" });
    expect((await put({ venueA: "mts-spb" })).settings.venueA).toBe("binance");
    expect((await put({ venueA: "okx" })).settings.venueA).toBe("okx");
  });

  it("значение не того типа игнорируется — прежнее сохраняется", async () => {
    await put({ leverage: 10, maxOpenPairs: 4, autoTrade: true });
    const s = (await put({ leverage: "high", maxOpenPairs: "many", autoTrade: "yes" })).settings;
    expect(s.leverage).toBe(10);
    expect(s.maxOpenPairs).toBe(4);
    expect(s.autoTrade).toBe(true);
  });

  it("неизвестный режим не сохраняется; терминал остаётся в demo", async () => {
    expect((await put({ mode: "live" })).settings.mode).toBe("demo");
  });

  it("комиссии и буферы ограничены: 0…1% и 0…5%", async () => {
    const s = (await put({ feeA: -1, feeB: 2, slippageBufferPct: 50, fundingBufferPct: -3 })).settings;
    expect(s.feeA).toBe(0);
    expect(s.feeB).toBe(1);
    expect(s.slippageBufferPct).toBe(5);
    expect(s.fundingBufferPct).toBe(0);
  });

  it("объём пары: 10…10 000 000; стартовый баланс: 10…100 000 000", async () => {
    const low = (await put({ tradeUsdPerPair: 1, demoStartingBalanceUsdt: 1 })).settings;
    expect(low.tradeUsdPerPair).toBe(10);
    expect(low.demoStartingBalanceUsdt).toBe(10);
    const high = (await put({ tradeUsdPerPair: 1e12, demoStartingBalanceUsdt: 1e12 })).settings;
    expect(high.tradeUsdPerPair).toBe(10_000_000);
    expect(high.demoStartingBalanceUsdt).toBe(100_000_000);
  });

  it("лимит удержания и кулдаун округляются до целых секунд и минут", async () => {
    const s = (await put({ maxHoldMinutes: 7.6, reentryCooldownSec: 59.4 })).settings;
    expect(s.maxHoldMinutes).toBe(8);
    expect(s.reentryCooldownSec).toBe(59);
  });
});

describe("маршруты", () => {
  it("PUT возвращает 200 и сохранённые настройки; GET отдаёт то же самое", async () => {
    const saved = await put({ leverage: 5, symbols: ["era"] });
    expect(saved.status).toBe(200);
    expect(saved.settings.leverage).toBe(5);

    const res = await routes.GET();
    expect(res.status).toBe(200);
    const json = (await res.json()) as { settings: Settings };
    expect(json.settings).toEqual(await stored());
    expect(json.settings).toEqual(saved.settings);
  });

  it("сериализованные настройки содержат все поля интерфейса", async () => {
    const keys = Object.keys(await stored()).sort();
    expect(keys).toEqual(
      [
        "autoTrade", "demoStartingBalanceUsdt", "entryThresholdPct", "exitThresholdPct", "feeA", "feeB",
        "fundingBufferPct", "leverage", "makerEntry", "makerTimeoutSec", "maxHoldMinutes", "maxOpenPairs",
        "mode", "reentryCooldownSec", "slippageBufferPct", "stopLossWidenPct", "symbols", "tradeUsdPerPair",
        "venueA", "venueB",
      ].sort()
    );
  });
});

describe("перекрёстная валидация настроек (ошибка вместо тихого сохранения)", () => {
  const rawPut = async (body: unknown) =>
    routes.PUT(
      new NextRequest("http://localhost/api/settings", {
        method: "PUT",
        body: JSON.stringify(body),
        headers: { "content-type": "application/json" },
      })
    );

  beforeEach(async () => {
    const r = await put({ venueA: "aster", venueB: "bybit", entryThresholdPct: 0.6, exitThresholdPct: 0.2 });
    expect(r.status).toBe(200);
  });

  it("venueA == venueB (итоговое состояние) отклоняется с объяснением", async () => {
    const res = await rawPut({ venueA: "bybit" }); // venueB уже bybit
    expect(res.status).toBe(400);
    expect((await res.json() as { error: string }).error).toContain("совпадают");
    expect((await stored()).venueA).toBe("aster"); // частичного сохранения нет
  });

  it("обе биржи одинаковые в одном patch — тоже отклонение", async () => {
    const res = await rawPut({ venueA: "okx", venueB: "okx" });
    expect(res.status).toBe(400);
  });

  it("exit ≥ entry: patch выхода выше входа отклоняется", async () => {
    const res = await rawPut({ exitThresholdPct: 0.6 });
    expect(res.status).toBe(400);
    expect(((await res.json()) as { error: string }).error).toContain("меньше порога входа");
    expect((await stored()).exitThresholdPct).toBe(0.2);
  });

  it("exit ≥ entry: patch входа ниже выхода отклоняется", async () => {
    const res = await rawPut({ entryThresholdPct: 0.1 }); // exit 0.2 ≥ entry 0.1
    expect(res.status).toBe(400);
  });

  it("exit == entry отклоняется: позиция закрывалась бы сразу после открытия", async () => {
    const res = await rawPut({ entryThresholdPct: 0.6, exitThresholdPct: 0.6 });
    expect(res.status).toBe(400);
  });

  it("валидная пара проходит: exit строго меньше entry", async () => {
    const r = await put({ entryThresholdPct: 0.6, exitThresholdPct: 0.59 });
    expect(r.status).toBe(200);
    expect(r.settings.exitThresholdPct).toBe(0.59);
  });

  it("watchlist: один актив под разными множителями (PEPE и 1000PEPE) отклоняется", async () => {
    await put({ symbols: ["ERA"] });
    const res = await rawPut({ symbols: ["PEPE", "1000PEPE"] });
    expect(res.status).toBe(400);
    expect(((await res.json()) as { error: string }).error).toContain("разными множителями");
    expect((await stored()).symbols).toEqual(["ERA"]);
  });

  it("watchlist: разные активы и одинаковые множители проходят (KAVA и AVA — разные монеты)", async () => {
    const r = await put({ symbols: ["KAVA", "AVA", "SOL"] });
    expect(r.status).toBe(200);
    expect(r.settings.symbols).toEqual(["KAVA", "AVA", "SOL"]);
  });
});
