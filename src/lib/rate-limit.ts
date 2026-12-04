import { NextResponse } from "next/server";

/**
 * Ограничение частоты запросов к дорогим и меняющим состояние маршрутам
 * (token bucket, состояние в памяти процесса).
 *
 * Ключ корзины = правило + адрес клиента. Адрес — первый IP из заголовка
 * x-forwarded-for, иначе "local". Заголовку можно доверять ровно настолько,
 * насколько прокси перед терминалом перезаписывает его адресом клиента
 * (Caddyfile в корне так и делает: header_up X-Forwarded-For {remote_host});
 * при прямом обращении к терминалу без прокси клиент может подменить адрес
 * и получить отдельную корзину — это ограничение самой схемы, а не кода.
 *
 * Правила (RATE_LIMITS): тик — 20 запросов за 10 с, статус ключей — 5 за
 * 60 с, открытие/закрытие позиций (общая корзина) — 10 за 60 с. Интерфейс
 * терминала укладывается в них с запасом: опрос тика идёт раз в 3 с.
 *
 * Fail closed: состояние корзины должно быть конечными числами в допустимых
 * пределах; повреждённая запись или ошибка при чтении/записи блокирует
 * запрос, а не пропускает его. Память ограничена: при переполнении таблицы
 * вытесняются давно не использовавшиеся корзины, чтобы анонимный клиент не
 * растил таблицу бесконечно, подставляя новые адреса.
 */

export interface RateLimitRule {
  /** Имя правила — часть ключа корзины. */
  name: string;
  /** Вместимость корзины: сколько запросов доступно подряд. */
  capacity: number;
  /** За это время пустая корзина наполняется полностью, мс. */
  windowMs: number;
}

export const RATE_LIMITS = {
  tick: { name: "tick", capacity: 20, windowMs: 10_000 },
  credentials: { name: "credentials", capacity: 5, windowMs: 60_000 },
  positions: { name: "positions", capacity: 10, windowMs: 60_000 },
} as const satisfies Record<string, RateLimitRule>;

export interface RateLimitVerdict {
  ok: boolean;
  /** Через сколько секунд повторить запрос (только при ok = false). */
  retryAfterSec: number;
}

interface Bucket {
  tokens: number;
  updatedAt: number;
}

const MAX_TRACKED_CLIENTS = 10_000;
const LONGEST_WINDOW_MS = 60_000; // окно самой широкой корзины
const buckets = new Map<string, Bucket>();

/** Адрес клиента: первый IP из x-forwarded-for, иначе "local". */
export function clientKey(headers: Headers): string {
  const first = headers.get("x-forwarded-for")?.split(",")[0]?.trim();
  return first ? `ip:${first}` : "local";
}

/** Очистить все корзины (используется тестами). */
export function resetRateLimits(): void {
  buckets.clear();
}

/** Сколько корзин сейчас в памяти (используется тестами). */
export function trackedBucketCount(): number {
  return buckets.size;
}

function deny(retryAfterSec: number): RateLimitVerdict {
  return { ok: false, retryAfterSec: Math.max(1, Math.ceil(retryAfterSec)) };
}

/** Вытеснить корзины, которые дольше окна никто не использовал. */
function evictIdle(now: number): void {
  for (const [key, b] of buckets) {
    if (now - b.updatedAt >= LONGEST_WINDOW_MS) buckets.delete(key);
  }
  // всё ещё полно — убираем самую старую, чтобы место нашлось всегда
  while (buckets.size >= MAX_TRACKED_CLIENTS) {
    let oldestKey = "";
    let oldestAt = Infinity;
    for (const [key, b] of buckets) {
      if (b.updatedAt < oldestAt) {
        oldestAt = b.updatedAt;
        oldestKey = key;
      }
    }
    if (!oldestKey) break;
    buckets.delete(oldestKey);
  }
}

/**
 * Снять один жетон из корзины ключа. `now` передаётся, чтобы тесты могли
 * управлять временем; в запросах это Date.now().
 */
export function takeToken(key: string, rule: RateLimitRule, now: number): RateLimitVerdict {
  const refillPerMs = rule.capacity / rule.windowMs;
  const timeToTokenSec = 1 / refillPerMs / 1000;
  try {
    const stored = buckets.get(key);
    if (stored) {
      const readable =
        Number.isFinite(stored.tokens) &&
        Number.isFinite(stored.updatedAt) &&
        stored.tokens >= 0 &&
        stored.tokens <= rule.capacity &&
        stored.updatedAt <= now;
      if (!readable) {
        // повреждённое состояние не трактуем в пользу клиента
        buckets.delete(key);
        return deny(timeToTokenSec);
      }
    }
    // запас времени не нужен: для новой корзины elapsed = 0, filled = capacity
    const elapsed = stored ? now - stored.updatedAt : 0;
    const filled = Math.min(rule.capacity, (stored?.tokens ?? rule.capacity) + elapsed * refillPerMs);
    if (filled < 1) {
      if (stored) stored.tokens = filled; // время не трогаем: долив считается от него же
      return deny((1 - filled) * timeToTokenSec);
    }
    if (!stored && buckets.size >= MAX_TRACKED_CLIENTS) evictIdle(now);
    buckets.set(key, { tokens: filled - 1, updatedAt: now });
    return { ok: true, retryAfterSec: 0 };
  } catch {
    // состояние корзины недоступно — пропустить запрос нельзя
    return deny(rule.windowMs / 1000);
  }
}

function limitReason(rule: RateLimitRule, retryAfterSec: number): string {
  const label =
    rule.name === "tick"
      ? "Обновление котировок"
      : rule.name === "credentials"
        ? "Статус ключей"
        : "Операции с позициями";
  return `${label}: слишком много запросов. Повторите через ${retryAfterSec} с.`;
}

/**
 * Проверить лимит для запроса. При превышении возвращает готовый ответ 429
 * (с Retry-After и запретом кэширования), иначе null — маршрут работает дальше.
 */
export function enforceRateLimit(
  req: Pick<Request, "headers">,
  rule: RateLimitRule,
  now: number = Date.now()
): NextResponse | null {
  const verdict = takeToken(`${rule.name}|${clientKey(req.headers)}`, rule, now);
  if (verdict.ok) return null;
  const reason = limitReason(rule, verdict.retryAfterSec);
  return NextResponse.json(
    { ok: false, error: reason, reason },
    {
      status: 429,
      headers: { "Retry-After": String(verdict.retryAfterSec), "Cache-Control": "no-store" },
    }
  );
}
