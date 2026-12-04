# Spread-Convergence Web Terminal

Веб-терминал для демо-исполнения спред-конвергенции (long на дешёвой бирже / short на дорогой, выход при схождении спреда) поверх того же сигнального слоя, что и CLI-бот `funding-arb-upstream/scripts` (сигналы — 1:1 порт `market/spread_signal.py`). В режиме `real` терминал не исполняет ордера: он показывает сигналы и экспортирует конфиг для локального CLI-бота (`/api/export-config`).

## Запуск

```bash
bun install
bunx prisma generate && bun run db:push   # SQLite: db/custom.db
bun run build && bun run start             # прод-сервер на :3000
bun run dev                                # или dev-режим
```

Котировки: WS-хаб `mini-services/quotes-ws` (порт 3030 — socket.io, 3031 — HTTP для движка). Без него терминал автоматически деградирует на REST-снапшоты бирж.

## Переменные окружения

| Переменная | Назначение |
|---|---|
| `DATABASE_URL` | SQLite-файл (например `file:./db/custom.db`) |
| `TERMINAL_TOKEN` | **Ключ доступа**: страница и все `/api/*` (включая `/api/tick` с auto-trade, `/api/reset`, `/api/settings`) доступны только после входа через `/auth` (HttpOnly-cookie на 30 дней; в куке не сам ключ, а HMAC-идентификатор сессии). **В production сервер без ключа не стартует** — завершается с кодом 1 и подсказкой `openssl rand -hex 32`. Не задан в dev — режим «localhost для одного пользователя» с предупреждением в лог |
| `QUOTES_WS_HTTP` | Адрес HTTP-лица WS-хаба (по умолчанию `http://127.0.0.1:3031`) |
| `FARB_PYTHON` | Интерпретатор для `credential_status.py` (по умолчанию `python3`) |

## Проверки

```bash
bun run lint        # eslint
bunx tsc --noEmit   # типы (проверка также включена в next build)
bun run test        # vitest: сигнальный слой, движок, шлюз доступа, ограничитель частоты
bun run build       # прод-сборка
```

Сигнальный слой существует в двух видах — Python (`funding-arb-upstream/scripts/market/spread_signal.py`) и его порт `src/lib/signal.ts`. Их соответствие держит golden-тест `src/lib/__tests__/signal.parity.test.ts`: он сверяет порт с ответами Python из `tests/fixtures/signal-cases.json` (66 кейсов, допуск `1e-6`). Если формулу в Python меняют намеренно, фикстуры пересчитываются тем же изменением: `python3 tests/gen_signal_fixtures.py` (а `--check` сверяет файл с эталоном, не записывая ничего).

CI: `.github/workflows/web-ci.yml` (lint + tsc + vitest + build на каждый push/PR).

## Деплой за прокси

В корне лежат два конфига Caddy — каждый для своего окружения:

| Файл | Где применять | Что делает |
|---|---|---|
| `Caddyfile` | Прод-сервер (конфиг по умолчанию) | Порт :81 проксирует только на терминал :3000 и больше никуда |
| `Caddyfile.preview` | Только изолированное превью-окружение | То же самое плюс маршрут `?XTransformPort=<порт>`: браузерный клиент котировок (`src/lib/quotes-ws.ts`, socket.io с `?XTransformPort=3030`) достаёт WS-хаб `mini-services/quotes-ws` через тот же порт |

Маршрут `?XTransformPort=` — открытый прокси на произвольный localhost-порт: посетитель сам выбирает, к какой локальной службе достучаться. Поэтому в прод-конфиге его нет, а `Caddyfile.preview` на внешнем сервере использовать нельзя. Без этого маршрута терминал продолжает работать: движок читает котировки хаба по HTTP напрямую (`QUOTES_WS_HTTP`), а если хаб недоступен — падает на REST-снапшоты бирж.

Ограничение частоты запросов (`src/lib/rate-limit.ts`, в памяти процесса): `/api/tick` — 20 за 10 с, `/api/credentials` — 5 за 60 с, `/api/positions/open` и `/api/positions/close` вместе — 10 за 60 с; сверх лимита приходит `429` с заголовком `Retry-After`. Счётчик ведётся по первому IP из `X-Forwarded-For` (без заголовка — общий ключ `local`), поэтому прокси должен перезаписывать этот заголовок адресом клиента, как делает `Caddyfile`.

В проде держите `TERMINAL_TOKEN` заданным.
