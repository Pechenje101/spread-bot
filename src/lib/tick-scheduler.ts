/**
 * Серверный тик-планировщик.
 *
 * Проблема: тики запускал браузерный цикл вкладки (POST /api/tick), а браузер
 * ставит таймеры фоновой вкладки на паузу (document.hidden + throttling) —
 * авто-торговля и сбор истории спреда останавливались, как только вкладка
 * уходила в фон или закрывалась.
 *
 * Решение: сервер сам делает тик каждые TICK_SCHEDULER_INTERVAL_MS, пока
 * включена авто-торговля. Дублей нет:
 *  - тик прямо сейчас исполняется (engineState.tickInFlight) — пропуск;
 *  - свежий тик был меньше TICK_SCHEDULER_RECENT_MS назад — пропуск: свежие
 *    данные уже дал браузерный цикл вкладки или предыдущий проход.
 * При открытой вкладке поведение прежнее (браузер тикает чаще планировщика,
 * страж RECENT_MS отдаёт ему приоритет); при скрытой/закрытой вкладке
 * планировщик подхватывает работу сам.
 *
 * В режиме real планировщик тоже полезен: тик не исполняет ордеров
 * (исполнение — у локального CLI-бота), но пишет сигналы и историю спреда.
 */

import { engineState, getSettings, tick } from "./engine";

export const TICK_SCHEDULER_INTERVAL_MS = 5000;
export const TICK_SCHEDULER_RECENT_MS = 4500;

let started = false;
let timer: ReturnType<typeof setInterval> | null = null;
let passInFlight = false;
let consecutiveFailures = 0;

export function startTickScheduler(): void {
  if (started) return;
  started = true;
  timer = setInterval(() => {
    void schedulerPass();
  }, TICK_SCHEDULER_INTERVAL_MS);
  console.info(
    "[tick-scheduler] тики идут на сервере каждые 5 с: авто-торговля и история спреда не зависят от открытой вкладки"
  );
}

/** Останов (тесты/горячая перезагрузка). */
export function stopTickScheduler(): void {
  if (timer) clearInterval(timer);
  timer = null;
  started = false;
}

export function schedulerStatus(): { started: boolean; consecutiveFailures: number } {
  return { started, consecutiveFailures };
}

/**
 * Один проход планировщика. true — тик исполнен этим проходом;
 * false — пропуск (пауза, недавний тик, авто-торговля выключена) или ошибка.
 * Может вызываться и без запущенного интервала — так её тестируют.
 */
export async function schedulerPass(): Promise<boolean> {
  if (passInFlight) return false;
  const st = engineState;
  if (st.tickInFlight) return false;
  if (st.lastTickStartedAtMs > 0 && Date.now() - st.lastTickStartedAtMs < TICK_SCHEDULER_RECENT_MS)
    return false;

  passInFlight = true;
  try {
    // база может быть ещё не готова при старте сервера — пропускаем проход
    let s;
    try {
      s = await getSettings();
    } catch {
      return false;
    }
    if (!s.autoTrade) return false;
    await tick();
    consecutiveFailures = 0;
    return true;
  } catch (e) {
    consecutiveFailures += 1;
    const msg = e instanceof Error ? e.message : String(e);
    // не спамим в лог каждый проход: первая ошибка и каждая десятая
    if (consecutiveFailures === 1 || consecutiveFailures % 10 === 0)
      console.error(`[tick-scheduler] тик не удался (${consecutiveFailures}-й подряд): ${msg}`);
    return false;
  } finally {
    passInFlight = false;
  }
}
