/**
 * Демо-счёт движка (computeAccount) — баланс, итоги закрытых сделок и маржа
 * открытых пар. Проверки на реальной одноразовой SQLite (см. helpers/testdb.ts).
 *
 * Инварианты (шапка src/lib/engine.ts):
 *   balance    = demoStartingBalanceUsdt + Σ netPnl закрытых демо-позиций
 *   margin     = Σ 2 × tradeUsd / leverage  — по данным КАЖДОЙ позиции
 *   freeMargin = balance − margin
 */

import { describe, expect, it } from "vitest";

import { createPosition, pairQuotes, setupTestDb, type TestDb } from "./helpers/testdb";

const t: TestDb = setupTestDb("engine.account");

const account = async (unrealized = 0) =>
  t.engine.computeAccount(await t.engine.getSettings(), unrealized);

describe("computeAccount — баланс и итоги закрытых сделок", () => {
  it("пустой счёт: баланс равен стартовому, winrate не определён", async () => {
    const acc = await account();
    expect(acc.startingBalanceUsdt).toBe(10000);
    expect(acc.balanceUsdt).toBe(10000);
    expect(acc.winratePct).toBeNull();
    expect(acc.returnPct).toBe(0);
    expect(acc).toMatchObject({
      tradesClosed: 0,
      openCount: 0,
      wins: 0,
      losses: 0,
      realizedNetPnlUsdt: 0,
      marginLockedUsdt: 0,
      freeMarginUsdt: 10000,
      equityUsdt: 10000,
    });
  });

  it("баланс = стартовый + Σ net PnL закрытых демо-позиций", async () => {
    await createPosition(t, { symbol: "ERA", netPnlUsd: 10, grossPnlUsd: 12, feesOpenUsd: 1, feesCloseUsd: 1 });
    await createPosition(t, { symbol: "DOOD", netPnlUsd: -4, grossPnlUsd: -3, feesOpenUsd: 0.5, feesCloseUsd: 0.5 });
    await createPosition(t, { symbol: "SOL", netPnlUsd: 1.5, grossPnlUsd: 2, feesOpenUsd: 0.25, feesCloseUsd: 0.25 });
    const acc = await account();
    expect(acc.balanceUsdt).toBe(10007.5); // 10000 + 10 − 4 + 1.5
    expect(acc.realizedNetPnlUsdt).toBe(7.5);
    expect(acc.realizedGrossPnlUsdt).toBe(11); // 12 − 3 + 2
    expect(acc.feesPaidUsdt).toBe(3.5); // 2 + 1 + 0.5
    expect(acc.tradesClosed).toBe(3);
  });

  it("winrate — доля сделок без убытка; сделка с нулевым результатом считается в прибыльных", async () => {
    await createPosition(t, { symbol: "ERA", netPnlUsd: 10 });
    await createPosition(t, { symbol: "DOOD", netPnlUsd: -4 });
    await createPosition(t, { symbol: "SOL", netPnlUsd: 0 });
    const acc = await account();
    expect(acc.wins).toBe(2);
    expect(acc.losses).toBe(1);
    expect(acc.winratePct).toBe(66.67);
  });

  it("открытые позиции не попадают в реализованный итог и winrate", async () => {
    await createPosition(t, { symbol: "ERA", netPnlUsd: 10 });
    await createPosition(t, { symbol: "DOOD", status: "open", netPnlUsd: 999 });
    const acc = await account();
    expect(acc.tradesClosed).toBe(1);
    expect(acc.openCount).toBe(1);
    expect(acc.balanceUsdt).toBe(10010);
    expect(acc.winratePct).toBe(100);
  });

  it("позиции режима real не влияют на демо-счёт", async () => {
    await createPosition(t, { symbol: "ERA", mode: "real", netPnlUsd: 500 });
    await createPosition(t, { symbol: "DOOD", mode: "real", status: "open" });
    const acc = await account();
    expect(acc.balanceUsdt).toBe(10000);
    expect(acc.tradesClosed).toBe(0);
    expect(acc.openCount).toBe(0);
  });

  it("возврат в % считается от стартового баланса, а не от текущего", async () => {
    await createPosition(t, { symbol: "ERA", netPnlUsd: -250 });
    const acc = await account();
    expect(acc.balanceUsdt).toBe(9750);
    expect(acc.returnPct).toBe(-2.5);
  });
});

describe("маржа открытых пар", () => {
  it("по объёму и плечу каждой позиции, а не по текущим настройкам", async () => {
    await t.engine.updateSettings({ tradeUsdPerPair: 1000, leverage: 2 });
    pairQuotes(t, "ERA", 100, 102);
    expect((await t.engine.openPosition("ERA")).ok).toBe(true);

    await t.engine.updateSettings({ tradeUsdPerPair: 500, leverage: 5 });
    pairQuotes(t, "DOOD", 100, 102);
    expect((await t.engine.openPosition("DOOD")).ok).toBe(true);

    // настройки сменились уже при открытых парах — залог пересчёту не подлежит
    await t.engine.updateSettings({ tradeUsdPerPair: 9000, leverage: 25 });
    const acc = await account();
    expect(acc.openCount).toBe(2);
    expect(acc.marginLockedUsdt).toBe(1200); // 2×1000/2 + 2×500/5
    expect(acc.freeMarginUsdt).toBe(8800);
  });

  it("залог больше баланса — свободная маржа отрицательна, открытие предупреждает", async () => {
    await t.engine.updateSettings({ demoStartingBalanceUsdt: 500, tradeUsdPerPair: 1000, leverage: 1 });
    pairQuotes(t, "ERA", 100, 102);
    const res = await t.engine.openPosition("ERA");
    expect(res.ok).toBe(true);
    expect(res.warning).toContain("Свободная маржа демо-счёта ушла в минус");
    const acc = await account();
    expect(acc.marginLockedUsdt).toBe(2000);
    expect(acc.freeMarginUsdt).toBe(-1500);
  });

  it("эквити = баланс − залог + нереализованный PnL; баланс при этом не меняется", async () => {
    await t.engine.updateSettings({ tradeUsdPerPair: 1000, leverage: 1 });
    pairQuotes(t, "ERA", 100, 102);
    await t.engine.openPosition("ERA");
    const acc = await account(12.5);
    expect(acc.unrealizedPnlUsdt).toBe(12.5);
    expect(acc.balanceUsdt).toBe(10000);
    expect(acc.equityUsdt).toBe(8012.5); // 10000 − 2000 + 12.5
  });

  it("плечо позиции делит залог: пара с плечом 10 занимает в 10 раз меньше", async () => {
    await t.engine.updateSettings({ tradeUsdPerPair: 1000, leverage: 10 });
    pairQuotes(t, "ERA", 100, 102);
    await t.engine.openPosition("ERA");
    expect((await account()).marginLockedUsdt).toBe(200);
  });
});
