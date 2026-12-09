/**
 * Закрытие пар движком: условия выхода внутри тика (схождение спреда,
 * стоп-лосс, лимит удержания) и механика closePosition — расчёт PnL, комиссии,
 * отказы. Реальная одноразовая SQLite, стаканы из памяти (helpers/testdb.ts).
 *
 * Вход везде одинаков: лонг на A по ask 100.00, шорт на B по bid 101.00 —
 * спред входа ровно 1.00%, объём $1000 ⇒ 10 базовых монет. Выход: лонг
 * продаётся по bid A, шорт закупается по ask B — спред выхода = (askB − bidA)/bidA.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";

import { levelBook, setupTestDb, type TestDb } from "./helpers/testdb";

const t: TestDb = setupTestDb("engine.close");

const snapOf = (r: Awaited<ReturnType<TestDb["engine"]["tick"]>>, symbol: string) =>
  r.snapshots.find((s) => s.symbol === symbol)!;

/** Открыть пару ERA при спреде входа 1.00% и вернуть её id. */
async function openAtEntrySpread1(): Promise<string> {
  t.books["aster|ERA"] = levelBook(99.99, 100.0);
  t.books["bybit|ERA"] = levelBook(101.0, 101.01);
  const res = await t.engine.openPosition("ERA");
  if (!res.ok || !res.positionId) throw new Error(res.reason ?? "open failed");
  const pos = await t.db.position.findUnique({ where: { id: res.positionId } });
  expect(pos?.entrySpreadPct).toBe(1);
  expect(pos?.qtyBase).toBe(10);
  return res.positionId;
}

/** Стаканы выхода: bid лонг-биржи = longBid, ask шорт-биржи = shortAsk. */
function exitQuotes(longBid: number, shortAsk: number): void {
  t.books["aster|ERA"] = levelBook(longBid, longBid + 0.5);
  t.books["bybit|ERA"] = levelBook(shortAsk - 0.5, shortAsk);
}

const position = (id: string) => t.db.position.findUnique({ where: { id } });

// авто-вход выключен порогом: после закрытия пары те же стаканы не должны
// тут же открыть новую сделку в противоположную сторону
beforeEach(async () => {
  await t.engine.updateSettings({ autoTrade: true, entryThresholdPct: 999 });
});

describe("выход по сигналу", () => {
  it("спред выхода ≤ порога: тик закрывает пару с причиной signal", async () => {
    await t.engine.updateSettings({ autoTrade: true, exitThresholdPct: 0.2 });
    const id = await openAtEntrySpread1();
    exitQuotes(100.0, 100.1); // спред выхода 0.10%

    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.position?.exitSpreadPct).toBe(0.1);
    expect(snap.position?.exit).toBe(true);
    expect(snap.action).toContain("Закрыто по сигналу");
    expect(snap.action).toContain("0.100%");

    const pos = await position(id);
    expect(pos?.status).toBe("closed");
    expect(pos?.closeReason).toBe("signal");
    expect(pos?.exitLongPrice).toBe(100);
    expect(pos?.exitShortPrice).toBe(100.1);
  });

  it("порог выхода ровно равен спреду выхода: условие «≤», закрытие разрешено", async () => {
    await t.engine.updateSettings({ autoTrade: true, exitThresholdPct: 0.3 });
    const id = await openAtEntrySpread1();
    exitQuotes(100.0, 100.3); // спред выхода 0.30%
    expect(snapOf(await t.engine.tick(), "ERA").position?.exit).toBe(true);
    expect((await position(id))?.closeReason).toBe("signal");
  });

  it("спред выхода выше порога: пара остаётся открытой", async () => {
    await t.engine.updateSettings({ autoTrade: true, exitThresholdPct: 0.2 });
    const id = await openAtEntrySpread1();
    exitQuotes(100.0, 100.3); // 0.30% > 0.20%
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.position?.exit).toBe(false);
    expect(snap.action).toBeUndefined();
    expect((await position(id))?.status).toBe("open");
  });
  it("авто-закрытие выключено вместе с авто-торговлей: условие выхода видно, пара не закрывается", async () => {
    await t.engine.updateSettings({ autoTrade: false, exitThresholdPct: 0.2 });
    const id = await openAtEntrySpread1();
    exitQuotes(100.0, 100.1); // спред выхода 0.10% ≤ порога
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.position?.exit).toBe(true);
    expect(snap.action).toBeUndefined();
    expect((await position(id))?.status).toBe("open");
  });
});

describe("стоп-лосс", () => {
  it("спред выхода ≥ вход + stopLossWidenPct: аварийное закрытие с причиной stoploss", async () => {
    await t.engine.updateSettings({ autoTrade: true, stopLossWidenPct: 1.5 });
    const id = await openAtEntrySpread1(); // вход 1.00% ⇒ граница 2.50%
    exitQuotes(100.0, 102.5); // ровно на границе

    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.position?.exitSpreadPct).toBe(2.5);
    expect(snap.action).toContain("Аварийное закрытие");
    expect(snap.action).toContain("1.5%");
    const pos = await position(id);
    expect(pos?.status).toBe("closed");
    expect(pos?.closeReason).toBe("stoploss");
    expect(pos?.netPnlUsd).toBeLessThan(0);
  });

  it("ниже границы стоп-лосса широкий спред пару не закрывает", async () => {
    await t.engine.updateSettings({ autoTrade: true, stopLossWidenPct: 1.5 });
    const id = await openAtEntrySpread1();
    exitQuotes(100.0, 102.49); // 2.49% < 2.50%
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.position?.exit).toBe(false);
    expect((await position(id))?.status).toBe("open");
  });

  it("stopLossWidenPct = 0: стоп-лосс выключен, спред любой ширины не закрывает", async () => {
    await t.engine.updateSettings({ autoTrade: true, stopLossWidenPct: 0 });
    const id = await openAtEntrySpread1();
    exitQuotes(100.0, 110.0); // спред выхода 10%
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.position?.exitSpreadPct).toBe(10);
    expect(snap.position?.unrealizedPnlUsd).toBeLessThan(0);
    expect(snap.position?.exit).toBe(false);
    expect((await position(id))?.status).toBe("open");
  });

  it("стоп-лосс считается по спреду ВЫХОДА позиции, а не по сигналу новой сделки", async () => {
    await t.engine.updateSettings({ autoTrade: true, stopLossWidenPct: 1.5, entryThresholdPct: 0.6 });
    await openAtEntrySpread1();
    // входного сигнала нет: лонг на A по 100.5 против шорта на B по 100.3 даёт
    // отрицательный спред. А закрыть позицию (продать лонг по 100.0, откупить
    // шорт по 103.0) стоит 3% — срабатывает именно стоп-лосс позиции
    t.books["aster|ERA"] = levelBook(100.0, 100.5);
    t.books["bybit|ERA"] = levelBook(100.3, 103.0);
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.sig?.netEdgePct).toBeLessThan(0);
    expect(snap.entry).toBe(false);
    expect(snap.position?.exitSpreadPct).toBe(3);
    expect(snap.action).toContain("Аварийное закрытие");
  });
});

describe("лимит удержания (maxHoldMinutes)", () => {
  const age = (id: string, minutes: number) =>
    t.db.position.update({ where: { id }, data: { openedAt: new Date(Date.now() - minutes * 60_000) } });

  it("позиция старше лимита закрывается с причиной maxhold", async () => {
    await t.engine.updateSettings({ autoTrade: true, maxHoldMinutes: 60 });
    const id = await openAtEntrySpread1();
    await age(id, 61);
    exitQuotes(100.0, 101.0); // спред не сошлся — закрывает только время

    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.position?.holdMinutes).toBe(61);
    expect(snap.action).toContain("Закрыто по лимиту удержания 60 мин");
    const pos = await position(id);
    expect(pos?.status).toBe("closed");
    expect(pos?.closeReason).toBe("maxhold");
  });

  it("до истечения лимита пара не закрывается по времени", async () => {
    await t.engine.updateSettings({ autoTrade: true, maxHoldMinutes: 60 });
    const id = await openAtEntrySpread1();
    await age(id, 59);
    exitQuotes(100.0, 101.0);
    expect(snapOf(await t.engine.tick(), "ERA").position?.exit).toBe(false);
    expect((await position(id))?.status).toBe("open");
  });

  it("граница лимита: возраст ровно maxHoldMinutes — условие «≥», пара закрывается", async () => {
    await t.engine.updateSettings({ autoTrade: true, maxHoldMinutes: 60 });
    const id = await openAtEntrySpread1();
    // часы подменены: возраст позиции в момент тика равен ровно 60 минутам
    const now = Date.now();
    vi.spyOn(Date, "now").mockReturnValue(now);
    try {
      await age(id, 60);
      exitQuotes(100.0, 101.0);
      const snap = snapOf(await t.engine.tick(), "ERA");
      expect(snap.position?.holdMinutes).toBe(60);
      expect(snap.position?.exit).toBe(true);
      expect((await position(id))?.closeReason).toBe("maxhold");
    } finally {
      vi.restoreAllMocks();
    }
  });

  it("maxHoldMinutes = 0: лимит выключен", async () => {
    await t.engine.updateSettings({ autoTrade: true, maxHoldMinutes: 0 });
    const id = await openAtEntrySpread1();
    await age(id, 10_000);
    exitQuotes(100.0, 101.0);
    expect(snapOf(await t.engine.tick(), "ERA").position?.exit).toBe(false);
    expect((await position(id))?.status).toBe("open");
  });
});

describe("closePosition — механика закрытия", () => {
  it("PnL: gross по ценам входа/выхода, net = gross − комиссии входа и выхода", async () => {
    await t.engine.updateSettings({ feeA: 0.04, feeB: 0.055 });
    const id = await openAtEntrySpread1();
    exitQuotes(100.0, 100.1);

    const res = await t.engine.closePosition(id, "manual");
    expect(res.ok).toBe(true);
    expect(res.warning).toBeUndefined();

    // объём 10 монет: лонг куплен и продан по 100, шорт продан по 101 и откуплен по 100.1
    const gross = 10 * (100 - 100) + 10 * (101 - 100.1); // = 9
    const feesOpen = (10 * 100 * 0.04 + 10 * 101 * 0.055) / 100; // = 0.9555
    const feesClose = (10 * 100 * 0.04 + 10 * 100.1 * 0.055) / 100; // = 0.95055
    const pos = await position(id);
    expect(pos?.grossPnlUsd).toBeCloseTo(gross, 6);
    expect(pos?.feesOpenUsd).toBeCloseTo(feesOpen, 6);
    expect(pos?.feesCloseUsd).toBeCloseTo(feesClose, 6);
    expect(pos?.netPnlUsd).toBeCloseTo(gross - feesOpen - feesClose, 6);
    expect(pos?.netPnlUsd).toBeCloseTo(7.09395, 6);
    expect(pos?.closeReason).toBe("manual");
    expect(pos?.closedAt).toBeInstanceOf(Date);
  });

  it("счёт после закрытия: баланс = стартовый + net PnL сделки", async () => {
    const id = await openAtEntrySpread1();
    exitQuotes(100.0, 100.1);
    await t.engine.closePosition(id, "manual");
    const pos = await position(id);
    const acc = await t.engine.computeAccount(await t.engine.getSettings(), 0);
    expect(acc.balanceUsdt).toBeCloseTo(10000 + (pos?.netPnlUsd ?? NaN), 6);
    expect(acc.marginLockedUsdt).toBe(0);
    expect(acc.freeMarginUsdt).toBe(acc.balanceUsdt);
  });

  it("нога не вмещает объём: закрытие проходит, но с предупреждением о нереалистичности", async () => {
    const id = await openAtEntrySpread1();
    t.books["aster|ERA"] = levelBook(100.0, 100.5, 4); // на bid — только 4 монеты из 10
    t.books["bybit|ERA"] = levelBook(99.5, 100.1);
    const res = await t.engine.closePosition(id, "manual");
    expect(res.ok).toBe(true);
    expect(res.warning).toContain("Глубины стакана не хватает на полный объём");
    expect(res.warning).toContain("4.0000 из 10.0000");
  });

  it("повторное закрытие и закрытие несуществующей позиции отклоняются", async () => {
    const id = await openAtEntrySpread1();
    exitQuotes(100.0, 100.1);
    expect((await t.engine.closePosition(id, "manual")).ok).toBe(true);
    const again = await t.engine.closePosition(id, "manual");
    expect(again.ok).toBe(false);
    expect(again.reason).toContain("уже закрыта");
    const missing = await t.engine.closePosition("clmissing0000000000000000", "manual");
    expect(missing.ok).toBe(false);
    expect(missing.reason).toContain("не найдена");
  });

  it("без стаканов закрытие не проходит — цена выхода неизвестна", async () => {
    const id = await openAtEntrySpread1();
    t.books = {};
    const res = await t.engine.closePosition(id, "manual");
    expect(res.ok).toBe(false);
    expect(res.reason).toContain("Стакан недоступен");
    expect((await position(id))?.status).toBe("open");
  });
});

describe("режим real: терминал не исполняет", () => {
  it("открытие и закрытие вручную отклоняются с отсылкой к CLI-боту", async () => {
    await t.engine.updateSettings({ mode: "real" });
    const open = await t.engine.openPosition("ERA");
    expect(open.ok).toBe(false);
    expect(open.reason).toContain("В режиме real исполнение выполняет локальный CLI-бот");
    const close = await t.engine.closePosition("clmissing0000000000000000", "manual");
    expect(close.ok).toBe(false);
    expect(close.reason).toContain("В режиме real закрытие выполняет локальный CLI-бот");
    expect(await t.db.position.count()).toBe(0);
  });
});

describe("комиссии фиксируются на позиции", () => {
  it("смена комиссий в настройках после открытия не меняет PnL закрытия", async () => {
    await t.engine.updateSettings({ feeA: 0.04, feeB: 0.055 });
    const id = await openAtEntrySpread1();
    const pos0 = await position(id);
    expect(pos0?.feeLongPct).toBe(0.04); // лонг-нога на venueA (aster)
    expect(pos0?.feeShortPct).toBe(0.055);

    // пользователь поднял комиссии ПОСЛЕ открытия — закрытие обязано считать
    // по ставкам момента открытия, иначе PnL плавает вместе с настройками
    await t.engine.updateSettings({ feeA: 0.5, feeB: 0.5 });
    exitQuotes(100.0, 100.1);
    const res = await t.engine.closePosition(id, "manual");
    expect(res.ok).toBe(true);

    const pos = await position(id);
    const feesClose = (10 * 100 * 0.04 + 10 * 100.1 * 0.055) / 100; // 0.95055
    expect(pos?.feesCloseUsd).toBeCloseTo(feesClose, 6);
    const gross = 10 * (100 - 100) + 10 * (101 - 100.1); // 9
    expect(pos?.netPnlUsd).toBeCloseTo(gross - (pos?.feesOpenUsd ?? 0) - feesClose, 6);
    expect(pos?.netPnlUsd).toBeCloseTo(7.09395, 6);
  });

  it("позиция старого формата (без зафиксированных ставок) — запасной вариант из текущих настроек", async () => {
    await t.engine.updateSettings({ feeA: 0.1, feeB: 0.2 });
    const row = await t.db.position.create({
      data: {
        mode: "demo",
        symbol: "ERA",
        venueLong: "aster",
        venueShort: "bybit",
        qtyBase: 10,
        tradeUsd: 1000,
        leverage: 1,
        entryLongPrice: 100,
        entryShortPrice: 101,
        entrySpreadPct: 1,
        entryNetEdgePct: 0.5,
        feesOpenUsd: 0.9555,
        status: "open",
      },
    });
    exitQuotes(100.0, 100.1);
    const res = await t.engine.closePosition(row.id, "manual");
    expect(res.ok).toBe(true);
    // feeLongPct/feeShortPct = null → текущие настройки 0.1% и 0.2%
    const feesClose = (10 * 100 * 0.1 + 10 * 100.1 * 0.2) / 100; // 3.002
    expect((await position(row.id))?.feesCloseUsd).toBeCloseTo(feesClose, 6);
  });
});
