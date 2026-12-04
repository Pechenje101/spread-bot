/**
 * Общий модуль шлюза доступа. Его импортируют и src/middleware.ts, и
 * src/app/api/auth/route.ts — формат сессии и проверка живут в одном месте.
 *
 * Модель сессии. Браузер никогда не получает сам TERMINAL_TOKEN. Кука
 * `farb_term` имеет вид `<nonce>.<sid>`, где
 *   nonce = 32 случайных байта в hex;
 *   sid   = HMAC-SHA256(key = TERMINAL_TOKEN, msg = nonce) в hex.
 * Раньше значением куки был сам мастер-токен: любой доступ к cookie-хранилищу
 * браузера означал компрометацию токена. Теперь подделать куку без токена
 * нельзя (HMAC односторонний), а утечка куки токен не раскрывает.
 *
 * Решение по рантайму. Middleware собирается в Edge-пакет
 * (.next/server/edge/…), где модуль node:crypto (createHmac, randomBytes,
 * timingSafeEqual) недоступен. Поэтому здесь используется только стандартный
 * Web Crypto (crypto.subtle, crypto.getRandomValues): одна реализация
 * работает и в Edge-middleware, и в Node-обработчике маршрута. Тег sid
 * сверяется через crypto.subtle.verify — проверка HMAC без раннего выхода по
 * первому несовпавшему байту. Вариант subtle.timingSafeEqual не подходит:
 * его нет ни в Node 24, ни в Bun 1.3.14 (typeof === "undefined").
 * Сравнение САМОГО токена при логине остаётся в Node-рутине
 * (src/app/api/auth/route.ts) на node:crypto timingSafeEqual.
 */

export const SESSION_COOKIE = "farb_term";
export const SESSION_MAX_AGE_SEC = 60 * 60 * 24 * 30; // 30 дней

/** Инструкция для production без токена: её печатает старт сервера (src/instrumentation.ts)
 *  и возвращает middleware (503). */
export const MISSING_TOKEN_MESSAGE =
  "TERMINAL_TOKEN is required in production. Generate one: openssl rand -hex 32";

const HEX_BYTES = 32; // nonce и sid — по 32 байта
const HEX_RE = /^[0-9a-f]{64}$/;

/** Единственное место в src/, где читается TERMINAL_TOKEN. */
export function readTerminalToken(): string {
  return process.env.TERMINAL_TOKEN?.trim() ?? "";
}

/** UTF-8-байты в буфере типа ArrayBuffer — так требует BufferSource в tsc. */
const utf8 = (s: string): Uint8Array<ArrayBuffer> => {
  const src = new TextEncoder().encode(s);
  const out = new Uint8Array(new ArrayBuffer(src.byteLength));
  out.set(src);
  return out;
};

const toHex = (bytes: Uint8Array): string =>
  Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");

async function hmacKey(token: string): Promise<CryptoKey> {
  return crypto.subtle.importKey(
    "raw",
    utf8(token),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign", "verify"]
  );
}

export interface Session {
  nonce: string;
  sid: string;
  /** Готовое значение куки: `<nonce>.<sid>`. */
  cookieValue: string;
}

/** Выдать новую сессию: случайный nonce и подписанный им sid. */
export async function createSession(token: string): Promise<Session> {
  const nonce = toHex(crypto.getRandomValues(new Uint8Array(HEX_BYTES)));
  const key = await hmacKey(token);
  const sid = toHex(new Uint8Array(await crypto.subtle.sign("HMAC", key, utf8(nonce))));
  return { nonce, sid, cookieValue: `${nonce}.${sid}` };
}

/** Строгий разбор `<nonce>.<sid>`; любой другой формат → null. */
export function parseSession(
  cookieValue: string | null | undefined
): { nonce: string; sid: Uint8Array<ArrayBuffer> } | null {
  if (!cookieValue || cookieValue.length !== HEX_BYTES * 4 + 1) return null;
  const nonce = cookieValue.slice(0, HEX_BYTES * 2);
  const sidHex = cookieValue.slice(HEX_BYTES * 2 + 1);
  if (!HEX_RE.test(nonce) || !HEX_RE.test(sidHex)) return null;
  const sid = new Uint8Array(new ArrayBuffer(HEX_BYTES));
  for (let i = 0; i < HEX_BYTES; i++) {
    sid[i] = parseInt(sidHex.slice(i * 2, i * 2 + 2), 16);
  }
  return { nonce, sid };
}

/**
 * Проверить куку сессии по текущему токену. Любой сбой — чужой формат,
 * подделанный sid, ошибка криптографии — даёт false: шлюз закрывается.
 */
export async function verifySession(
  cookieValue: string | null | undefined,
  token: string
): Promise<boolean> {
  const parsed = parseSession(cookieValue);
  if (!parsed || !token) return false;
  try {
    const key = await hmacKey(token);
    return await crypto.subtle.verify("HMAC", key, parsed.sid, utf8(parsed.nonce));
  } catch {
    // ошибка проверки = нет доказательства сессии; пропустить нельзя
    return false;
  }
}
