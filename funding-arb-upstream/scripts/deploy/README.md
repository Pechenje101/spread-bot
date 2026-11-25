# Deploy (systemd / healthcheck) — операционка Фазы C (отчёт §13)

## 1. Юниты

В `deploy/systemd/`:

| Юнит | Что делает |
|---|---|
| `farb-spread.service` | Основной раннер: циклы «выходы + входы», restart on-failure |
| `farb-spread-watcher.service` | Отдельный watcher (только выходы/аварийные закрытия) — включать ВМЕСТО раннера для watcher-only деплоя; не запускать оба как entry-пути на одном хосте без понимания symbol-lock'ов |
| `farb-snapshot-collector.service` | Сборщик funding-снапшотов в `data/pure_futures_spreads.jsonl` (данные для walk-forward, §17). **Запускать как можно раньше** — история копится только реальным временем |
| `farb-healthcheck.service` + `farb-healthcheck.timer` | Офлайн-проба здоровья каждые 2 минуты (exit 0/1/2), UNHEALTHY пушит уведомление |

Установка:

```bash
# подставить __USER__ и __REPO_ROOT__ (см. заголовки файлов):
cp scripts/deploy/systemd/farb-spread.service /etc/systemd/system/
cp scripts/deploy/systemd/farb-snapshot-collector.service /etc/systemd/system/  # снести --venues под свои пары
systemctl daemon-reload
systemctl enable --now farb-spread
systemctl enable --now farb-snapshot-collector

systemctl enable --now farb-healthcheck.timer
```

Ключи: `core/credentials.py` поддерживает keyring / systemd-creds / age /
`credentials.json` — в systemd рекомендованный путь `systemd-creds`; env-переменные
(`EnvironmentFile=-/etc/farb/env`) имеют высший приоритет.

## 2. Healthcheck

`scripts/deploy/healthcheck.py` — офлайн-проба (никогда не ходит на биржи):

| Проверка | Здоровье |
|---|---|
| `journal_fresh` | последний цикл раннера не старше max(pollInterval×3, 90с) |
| `kill_switch` | видим (ACTIVE — не ошибка: осознанная остановка, но видна) |
| `ledger_unresolved` | naked/skewed/legs_unverified/close_unverified = 0 |
| `intents` | pending = 0 (зависшая отправка) и adverse = 0 (нужен `botctl clear-intents`) |
| `sqlite_mirror` | state.db открывается, схема на месте |

Коды выхода: `0` HEALTHY, `1` UNHEALTHY (есть проваленные проверки),
`2` DEGRADED (проверки не смогли выполниться). UNHEALTHY также отправляет
уведомление (Telegram при настроенных ключах, всегда видимый stderr);
`--no-notify` отключает пуш (для ручных запусков). Примеры:

```bash
python3 scripts/deploy/healthcheck.py --config templates/config.spread_convergence.json
python3 scripts/deploy/healthcheck.py --json   # для мониторинга
```

Замечание о времени: раннер штампует строки journal в фиксированной зоне UTC+8
без суффикса офсета — healthcheck парсит с учётом этого (иначе возраст цикла
уезжает на 8 часов).

## 3. Операционное управление

```bash
python3 scripts/cli/botctl.py status  [--config ...] [--deep]  # дашборд
python3 scripts/cli/botctl.py halt   --reason "..."            # + CRITICAL alert
python3 scripts/cli/botctl.py resume --confirm
python3 scripts/cli/botctl.py metrics [--config ...]           # метрики §13.2
journalctl -u farb-spread -f                                   # живой лог
```

`halt` при настроенном Telegram (`telegram_bot_token`/`telegram_chat_id` в конфиге)
отправляет CRITICAL-уведомление (§13.3) и всегда дублирует видимый warning в stderr.

## 4. Алерты (§13.3) — кто и когда пушит

| Событие | Кто шлёт | Сообщение |
|---|---|---|
| `botctl halt` | botctl | CRITICAL: KILL SWITCH ACTIVE + причина |
| kill switch файл нечитаем (fail-closed halt) | core/kill_switch | KILL SWITCH FILE UNREADABLE — входы заблокированы везде |
| intent завершился adverse outcome (`position_exists` / `manual_review`) | execution/intent_journal | intent ID + что делать (`botctl clear-intents`) |
| healthcheck UNHEALTHY (таймер каждые 2 мин) | deploy/healthcheck | список проваленных проверок |
| открытие/закрытие позиции, net-loss закрытие, ошибка цикла, реконсиляция | раннер/watcher/executor | как раньше (Фазы A–D) |

Все пуши идут через `core/notify.send_notification`: Telegram при настроенных
ключах + видимый stderr всегда; dedup 5 минут гасит повторы одного события.
