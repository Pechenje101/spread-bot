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
| `TERMINAL_TOKEN` | **Ключ доступа**: если задан — страница и все `/api/*` (включая `/api/tick` с auto-trade, `/api/reset`, `/api/settings`) доступны только после входа через `/auth` (HttpOnly-cookie на 30 дней). Не задан — режим «localhost для одного пользователя»; выставлять терминал в сеть без токена не рекомендуется |
| `QUOTES_WS_HTTP` | Адрес HTTP-лица WS-хаба (по умолчанию `http://127.0.0.1:3031`) |
| `FARB_PYTHON` | Интерпретатор для `credential_status.py` (по умолчанию `python3`) |

## Проверки

```bash
bun run lint        # eslint
bunx tsc --noEmit   # типы (проверка также включена в next build)
bun run test        # vitest: сигнальный слой lib/signal.ts
bun run build       # прод-сборка
```

CI: `.github/workflows/web-ci.yml` (lint + tsc + vitest + build на каждый push/PR).

## Деплой за прокси

`Caddyfile` в корне — конфиг превью-окружения: порт :81 проксирует на :3000 и умеет `?XTransformPort=`. Для прод-сервера уберите `XTransformPort`-хендл (открытый прокси на произвольный localhost-порт) и держите `TERMINAL_TOKEN` заданным.
