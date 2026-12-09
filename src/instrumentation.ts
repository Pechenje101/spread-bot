import { MISSING_TOKEN_MESSAGE, readTerminalToken } from "@/lib/auth-token";

/**
 * Проверка окружения при старте сервера: Next вызывает register() один раз
 * при запуске, до обслуживания запросов.
 *
 * В production без TERMINAL_TOKEN шлюз (src/middleware.ts) пропускал бы
 * любого посетителя — включая /api/tick с auto-trade и /api/settings. Такой
 * запуск теперь прекращается с инструкцией вместо тихо открытого терминала.
 * В dev терминал по-прежнему доступен без токена (режим «localhost для одного
 * пользователя»), middleware пишет об этом предупреждение.
 *
 * Почему процесс завершается явно, а не через throw: Next 16.1.3 ловит
 * исключение из instrumentation hook, печатает его в лог и оставляет процесс
 * живым (проверено на standalone-сервере). Если завершение всё же не сработало,
 * middleware отвечает 503 на каждый запрос — доступ закрыт в любом случае.
 *
 * Почему не next.config.ts: конфиг вычисляется и во время `next build`, где
 * NODE_ENV тоже равен production, а сборка обязана проходить без секрета.
 * Проект размещается self-hosted (standalone-сервер за Caddy), поэтому
 * завершение процесса при старте здесь допустимо.
 */
export async function register() {
  if (process.env.NEXT_RUNTIME !== "nodejs") return;
  if (process.env.NODE_ENV === "production" && !readTerminalToken()) {
    console.error(MISSING_TOKEN_MESSAGE);
    process.exit(1);
    return; // process.exit замокан в unit-тестах — не продолжаем
  }

  // Серверный тик-планировщик: авто-торговля и сбор истории не должны
  // зависеть от открытой вкладки — браузер ставит таймеры фоновой вкладки
  // на паузу (document.hidden). Планировщик сам пропускает проход, если
  // свежий тик уже сделал браузер (tick-scheduler.ts), поэтому при открытой
  // вкладке поведение прежнее. В unit-тестах register() проверяется без
  // базы — планировщик там не нужен (VITEST выставляет сам vitest).
  if (process.env.VITEST) return;
  try {
    const { startTickScheduler } = await import("@/lib/tick-scheduler");
    startTickScheduler();
  } catch (e) {
    // планировщик — усиление, а не критичный путь: браузерный цикл вкладки
    // продолжает работать как раньше
    console.error(
      `[instrumentation] tick-scheduler не запущен: ${e instanceof Error ? e.message : e}`
    );
  }
}
