/**
 * Тик движка (tick): авто-вход по сигналу, лимит одновременных пар и кулдаун
 * ре-входа после аварийного закрытия. Реальная одноразовая SQLite, стаканы
 * отдаёт подменённый WS-хаб (см. helpers/testdb.ts).
 *
 * Границы проверяются на фактическом net_edge сигнала, а не на подобранных
 * вручную процентах: порог в тесте ставится ровно в net_edge и на шаг выше.
 */

import { beforeEach, describe, expect, it } from "vitest";

import { computeEntrySignal } from "../signal";
import { levelBook, pairQuotes, setupTestDb, type TestDb } from "./helpers/testdb";

const t: TestDb = setupTestDb("engine.tick");

const snapOf = (r: Awaited<ReturnType<TestDb["engine"]["tick"]>>, symbol: string) =>
  r.snapshots.find((s) => s.symbol === symbol)!;

const openCount = () => t.db.position.count({ where: { mode: "demo", status: "open" } });

/** net_edge сигнала по текущим стаканам пары при настройках по умолчанию. */
function currentNetEdge(symbol: string): number {
  const sig = computeEntrySignal(
    t.books[`aster|${symbol}`]!,
    t.books[`bybit|${symbol}`]!,
    "aster",
    "bybit",
    { tradeUsd: 1000, feeA: 0.04, feeB: 0.055, slippageBufferPct: 0.05, fundingBufferPct: 0 }
  );
  if (!sig.ok) throw new Error(sig.reason ?? "signal not ok");
  return sig.netEdgePct;
}

describe("авто-вход по сигналу", () => {
  it("net_edge ≥ порога: пара открывается, действие видно в снимке", async () => {
    await t.engine.updateSettings({ symbols: ["ERA"], autoTrade: true, entryThresholdPct: 0.6 });
    pairQuotes(t, "ERA", 100, 102); // спред ≈ 1.98% ⇒ net_edge ≈ 1.74%

    const r = await t.engine.tick();
    const snap = snapOf(r, "ERA");
    expect(r.mode).toBe("demo");
    expect(snap.ok).toBe(true);
    expect(snap.quoteSource).toBe("ws");
    expect(snap.sig?.netEdgePct).toBeGreaterThan(0.6);
    expect(snap.entry).toBe(true);
    expect(snap.action).toBe(
      `Открыто по сигналу: net_edge ${snap.sig?.netEdgePct?.toFixed(3)}% ≥ порога 0.6%`
    );
    expect(await openCount()).toBe(1);
    expect(r.account.openCount).toBe(1);
  });

  it("порог на 0.001 п.п. выше net_edge: входа нет", async () => {
    pairQuotes(t, "ERA", 100, 102);
    await t.engine.updateSettings({ autoTrade: true, entryThresholdPct: currentNetEdge("ERA") + 0.001 });
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.entry).toBe(false);
    expect(snap.action).toBeUndefined();
    expect(await openCount()).toBe(0);
  });

  it("порог ровно равен net_edge: условие «≥», вход разрешён", async () => {
    pairQuotes(t, "ERA", 100, 102);
    await t.engine.updateSettings({ autoTrade: true, entryThresholdPct: currentNetEdge("ERA") });
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.entry).toBe(true);
    expect(await openCount()).toBe(1);
  });

  it("авто-торговля выключена: сигнал есть, пара не открывается", async () => {
    await t.engine.updateSettings({ autoTrade: false, entryThresholdPct: 0.6 });
    pairQuotes(t, "ERA", 100, 102);
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.entry).toBe(true);
    expect(snap.action).toBeUndefined();
    expect(await openCount()).toBe(0);
  });

  it("нехватка глубины: вход отклоняется, каким бы большим ни был net_edge", async () => {
    await t.engine.updateSettings({ autoTrade: true, entryThresholdPct: 0.6 });
    t.books["aster|ERA"] = levelBook(99.99, 100.0, 1); // на всю книгу — 1 базовой монеты
    t.books["bybit|ERA"] = levelBook(101.99, 102.0, 1_000_000);
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.sig?.depthShortfall).toBe(true);
    expect(snap.entry).toBe(false);
    expect(await openCount()).toBe(0);
  });

  it("стакан недоступен: снимок помечен ошибкой, без сигнала и без позиции", async () => {
    await t.engine.updateSettings({ autoTrade: true, symbols: ["ERA"] });
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.ok).toBe(false);
    expect(snap.reason).toContain("aster");
    expect(snap.sig).toBeUndefined();
    expect(await openCount()).toBe(0);
  });

  it("по каждому просмотренному символу остаётся запись истории спреда", async () => {
    pairQuotes(t, "ERA", 100, 102);
    await t.engine.tick();
    const rows = await t.db.spreadSample.findMany({ where: { symbol: "ERA" } });
    expect(rows).toHaveLength(1);
    expect(rows[0]?.midA).toBe(100);
    expect(rows[0]?.midB).toBe(102);
  });
});

describe("лимит одновременных пар (maxOpenPairs)", () => {
  it("слоты заняты: сигнал по второй монете пропускается без действия", async () => {
    await t.engine.updateSettings({
      symbols: ["ERA", "DOOD"],
      autoTrade: true,
      maxOpenPairs: 1,
      entryThresholdPct: 0.6,
    });
    pairQuotes(t, "ERA", 100, 102);
    pairQuotes(t, "DOOD", 100, 102);

    const r = await t.engine.tick();
    expect(await openCount()).toBe(1);
    // первая монета списка заняла единственный слот, вторая осталась со сигналом
    expect(snapOf(r, "ERA").action).toContain("Открыто по сигналу");
    expect(snapOf(r, "DOOD").entry).toBe(true);
    expect(snapOf(r, "DOOD").action).toBeUndefined();
    expect(r.account.openCount).toBe(1);
  });

  it("слот, освобождённый закрытием в том же тике, сразу занимается следующей монетой", async () => {
    await t.engine.updateSettings({
      symbols: ["ERA", "DOOD"],
      autoTrade: true,
      maxOpenPairs: 1,
      entryThresholdPct: 0.6,
      exitThresholdPct: 0.2,
    });
    pairQuotes(t, "ERA", 100, 102);
    pairQuotes(t, "DOOD", 100, 102);
    await t.engine.tick(); // открывает ERA
    expect(await openCount()).toBe(1);

    pairQuotes(t, "ERA", 100, 100.1); // спред ERA сошлся до 0.1% ≤ порога выхода
    const r = await t.engine.tick();
    expect(snapOf(r, "ERA").action).toContain("Закрыто по сигналу");
    expect(snapOf(r, "DOOD").action).toContain("Открыто по сигналу");
    const open = await t.db.position.findMany({ where: { status: "open" } });
    expect(open.map((p) => p.symbol)).toEqual(["DOOD"]);
  });

  it("открытие сверх лимита вручную отклоняется с объяснением", async () => {
    await t.engine.updateSettings({ autoTrade: false, maxOpenPairs: 1 });
    pairQuotes(t, "ERA", 100, 102);
    pairQuotes(t, "DOOD", 100, 102);
    expect((await t.engine.openPosition("ERA")).ok).toBe(true);
    const res = await t.engine.openPosition("DOOD");
    expect(res.ok).toBe(false);
    expect(res.reason).toContain("Достигнут лимит одновременных пар (1/1 = 2");
  });

  it("на одну монету — не более одной пары", async () => {
    await t.engine.updateSettings({ autoTrade: false });
    pairQuotes(t, "ERA", 100, 102);
    expect((await t.engine.openPosition("ERA")).ok).toBe(true);
    const res = await t.engine.openPosition("ERAUSDT"); // суффикс отбрасывается
    expect(res.ok).toBe(false);
    expect(res.reason).toContain("Позиция по ERA уже открыта");
  });
});

describe("кулдаун ре-входа после аварийного закрытия", () => {
  const emergency = (closeReason: string, closedAgoSec: number) =>
    t.db.position.create({
      data: {
        mode: "demo",
        symbol: "ERA",
        venueLong: "aster",
        venueShort: "bybit",
        qtyBase: 10,
        tradeUsd: 1000,
        leverage: 1,
        entryLongPrice: 100,
        entryShortPrice: 102,
        entrySpreadPct: 2,
        entryNetEdgePct: 1.5,
        status: "closed",
        netPnlUsd: -3,
        closeReason,
        closedAt: new Date(Date.now() - closedAgoSec * 1000),
      },
    });

  beforeEach(async () => {
    await t.engine.updateSettings({ symbols: ["ERA"], autoTrade: true, entryThresholdPct: 0.6 });
    pairQuotes(t, "ERA", 100, 102);
  });

  it("после stoploss: сигнал есть, но ре-вход заблокирован на остаток кулдауна", async () => {
    await emergency("stoploss", 60); // окно по умолчанию 300 с
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.entry).toBe(true);
    expect(snap.action).toContain("ре-вход заблокирован кулдауном после аварийного закрытия");
    expect(snap.action).toContain("ещё 240 с");
    expect(await openCount()).toBe(0);
  });

  it("после maxhold: тот же кулдаун", async () => {
    await emergency("maxhold", 120);
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.action).toContain("кулдауном");
    expect(snap.action).toContain("ещё 180 с");
    expect(await openCount()).toBe(0);
  });

  it("после обычного схождения спреда кулдауна нет — вход сразу", async () => {
    await emergency("signal", 5);
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.action).toContain("Открыто по сигналу");
    expect(await openCount()).toBe(1);
  });

  it("ручное закрытие кулдаун тоже не создаёт", async () => {
    await emergency("manual", 5);
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.action).toContain("Открыто по сигналу");
    expect(await openCount()).toBe(1);
  });

  it("кулдаун истёк: аварийное закрытие было 400 с назад при окне 300 с", async () => {
    await emergency("stoploss", 400);
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.action).toContain("Открыто по сигналу");
    expect(await openCount()).toBe(1);
  });

  it("reentryCooldownSec = 0 выключает кулдаун", async () => {
    await t.engine.updateSettings({ reentryCooldownSec: 0 });
    await emergency("stoploss", 5);
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.action).toContain("Открыто по сигналу");
    expect(await openCount()).toBe(1);
  });

  it("кулдаун одной монеты не блокирует другую", async () => {
    await t.engine.updateSettings({ symbols: ["ERA", "DOOD"] });
    await emergency("stoploss", 5);
    pairQuotes(t, "DOOD", 100, 102);
    const r = await t.engine.tick();
    expect(snapOf(r, "ERA").action).toContain("кулдауном");
    expect(snapOf(r, "DOOD").action).toContain("Открыто по сигналу");
  });
});

describe("мусорные спреды: разные контракты под одним тикером", () => {
  it("цены различаются в 1000× (PEPE против 1000PEPE): сигнала нет, авто-входа нет, сэмпл не пишется", async () => {
    await t.engine.updateSettings({ symbols: ["ERA"], autoTrade: true, entryThresholdPct: 0.3 });
    pairQuotes(t, "ERA", 100, 0.1); // mid B в 1000 раз меньше mid A
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.ok).toBe(true); // стаканы получены — они «не на одной шкале»
    expect(snap.reason).toContain("Разные контракты");
    expect(snap.sig).toBeUndefined();
    expect(snap.entry).toBe(false);
    expect(await openCount()).toBe(0);
    expect(await t.db.spreadSample.count({ where: { symbol: "ERA" } })).toBe(0);
  });

  it("расхождение ровно на пороге (5×) ещё считается спредом, а не мусором", async () => {
    await t.engine.updateSettings({ symbols: ["ERA"], autoTrade: false });
    pairQuotes(t, "ERA", 100, 20); // ровно 5× — граница стража
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.reason).toBeUndefined();
    expect(snap.sig).toBeDefined();
  });

  it("открытая позиция при разъехавшихся контрактах: мониторинг остановлен с громкой пометкой, позиция не закрывается по мусорным ценам", async () => {
    await t.engine.updateSettings({ symbols: ["ERA"], autoTrade: true, entryThresholdPct: 0.6 });
    pairQuotes(t, "ERA", 100, 102);
    await t.engine.openPosition("ERA");
    expect(await openCount()).toBe(1);
    pairQuotes(t, "ERA", 100, 0.1); // «смена контракта» на одной из бирж
    const snap = snapOf(await t.engine.tick(), "ERA");
    expect(snap.reason).toContain("Разные контракты");
    expect(snap.action).toContain("Мониторинг открытой позиции остановлен");
    expect(await openCount()).toBe(1);
  });

  it("openPosition отвергает открытие по разъехавшимся контрактам", async () => {
    await t.engine.updateSettings({ symbols: ["ERA"], autoTrade: false });
    pairQuotes(t, "ERA", 100, 0.1);
    const res = await t.engine.openPosition("ERA");
    expect(res.ok).toBe(false);
    expect(res.reason).toContain("разные контракты");
    expect(await openCount()).toBe(0);
  });
});
