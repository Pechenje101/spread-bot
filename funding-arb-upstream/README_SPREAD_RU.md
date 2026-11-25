# Спред-конверженция: бот на базе counterfactual5/funding-arb

Бот для арбитража расхождения цен одного перпетуала между двумя биржами:
**лонг на дешёвой бирже + шорт на дорогой**, вход при расхождении цен,
выход при схождении. Логика сигнала и выхода полностью переделана под эту
стратегию; вся инфраструктура исполнения (коннекторы бирж, ордера, ledger,
rollback, rebalance) взята из upstream-репозитория `counterfactual5/funding-arb`.

```
ВХОД:  net_edge = (bid дорогой − ask дешёвой)/ask дешёвой − комиссии(круг) − буферы
       открываем, если net_edge ≥ entry_threshold_pct
ВЫХОД: закрываем, когда executable-спред (по bid/ask) сошёлся до exit_threshold_pct
```

Два разных порога образуют гистерезис — бот не «дребезгит» вокруг одного значения.

---

## Быстрый старт

```bash
pip install requests

# 1. Посмотреть живой сигнал (публичные эндпоинты, ключи не нужны)
python3 scripts/cli/spread_trade.py signal --config templates/config.spread_convergence.json

# 2. DEMO-режим: бумажная торговля на реальных стаканах (по умолчанию)
python3 scripts/execution/run_spread_convergence.py \
  --config templates/config.spread_convergence.json --once --verbose

# 3. Демон-режим (цикл каждые pollIntervalSec секунд)
python3 scripts/execution/run_spread_convergence.py \
  --config templates/config.spread_convergence.json

# 4. Только мониторинг уже открытых позиций (выход/стоп/ноги)
python3 scripts/execution/spread_watcher.py \
  --config templates/config.spread_convergence.json
```

Все команды по умолчанию работают в **demo**-режиме (бумажная торговля).

---

## Два режима: demo и real

| | **demo** (по умолчанию) | **real** |
|---|---|---|
| Ордера | симулируются по реальным стаканам (ask/bid, VWAP) | реальные taker-ордера на биржах |
| Деньги | виртуальный счёт `demoStartingBalanceUsdt` (старт 10 000 USDT) | ваш реальный баланс и маржа |
| Суммы и монеты | **любые** — даже ниже минимума биржи (бот предупредит) | ограничения бирж: мин. нотинал, глубина, маржа |
| Ключи бирж | не нужны | обязательны (бот проверяет до старта) |
| Ledger | `positions.demo.json` | `positions.json` |
| Учёт | баланс, gross/fees/net PnL, winrate в `demo_account.json` | реальная история позиций |

Как включить — поле верхнего уровня конфига:

```json
"mode": "demo"   // или "real"
```

Приоритет переопределений: `FARB_MODE` (env) → флаги CLI `--live` / `--demo` → поле `mode` → устаревшее `dry_run` → demo.

Демо-цикл вручную (любая монета, любая сумма, ключи не нужны):

```bash
python3 scripts/cli/spread_trade.py open --config templates/config.spread_convergence.json \
  --symbol ERA --trade-usd 300                # бумажная пара на $300/ногу
python3 scripts/cli/spread_trade.py list --config templates/config.spread_convergence.json
python3 scripts/cli/spread_trade.py close --all --config templates/config.spread_convergence.json
python3 scripts/cli/spread_trade.py demo --config templates/config.spread_convergence.json --last 10
python3 scripts/cli/spread_trade.py demo --config templates/config.spread_convergence.json --reset --starting-balance 1000
```

В demo каждое закрытие bookит PnL по исполняемым ценам закрытия минус круг taker-комиссий
(4 заполнения: вход/выход × обе ноги, комиссии из `takerFeePct`) — статистика демо сопоставима с реалом.
Watcher в demo не ходит в биржевой API за позициями (ноги виртуальны), схождение/стоп/максхолд/перекос
работают как в реале. В real-режиме бот перед стартом проверяет наличие API-ключей обеих бирж —
без них запуск прерывается с понятной ошибкой.

### Периметр безопасности (какие контуры могут торговать real)

| Контур | real-режим |
|---|---|
| spread-convergence (`run_spread_convergence.py`, `spread_trade.py`) | разрешён **только** на live-ready биржах |
| legacy pure-futures (`run_pure_futures_spread.py`, `pure_futures_trade.py`, `pure_futures_watcher.py`) | **demo-only** — гейт внутри самого executor'а, `--live` возвращает ошибку |
| cash-and-carry (`run_cash_and_carry.py`) | **demo-only** для бирж вне allowlist |

- **Live-ready биржи** (`LIVE_READY_VENUES`): `aster`, `bybit`, `bitget` — адаптеры с подтверждённым
  контрактом исполнения (поллинг фактических fill'ов, tri-state filled/partial/unknown, reduceOnly-закрытия,
  честный positions API). Остальные (binance, okx, hyperliquid, lighter, edgex, dydx) — demo до завершения контракта.
- **Override** `FARB_ALLOW_UNSAFE_VENUES_LIVE=1` — только для testnet/staging: в production
  (`FARB_ENV=production`) он запрещён, при активации пишется CRITICAL-алерт в stderr.
- Защита стоит **внутри** executor'ов (не только в launcher'ах): прямой вызов
  `open/close_pure_futures_pair(..., dry_run=False)` из любого кода завершается без сетевых вызовов.
- Дополнительно в real-контуре: durable intent journal с recovery по client_order_id (grace window
  0/1/3/10с → manual_review, авто-ретраев ордеров нет), межпроцессный per-symbol лок (open/close/rebalance/reconcile),
  source-of-truth reconciliation при старте и периодически (hedged/skewed/naked/flat-self-heal/unverified),
  блокировка новых входов при unresolved-состояниях.

---

## Конфигурация — `templates/config.spread_convergence.json`

Всё, чем вы управляете, лежит в секции `spreadConvergence`:

| Параметр | По умолчанию | Что делает |
|---|---|---|
| `mode` (верхний уровень) | `"demo"` | **Режим торговли**: `demo` — бумажная торговля, `real` — реальные ордера (см. раздел «Два режима») |
| `demoStartingBalanceUsdt` (верхний уровень) | `10000` | Стартовый баланс виртуального демо-счёта |
| `symbols` | `[]` → fallback `symbol` | **Ваш выбор монет — список.** Бот сканирует ВСЕ монеты из списка каждый цикл и открывает те, где net_edge прошёл порог (лучшие по edge первыми). На каждую монету не более одной пары; всего одновременно не более `maxConcurrentPairs`. Проверка любой монеты перед добавлением: `check-symbol` |
| `symbol` | `"DOODUSDT"` | Одиночная монета (используется, если `symbols` пуст) |
| `venues` | `["aster", "bybit"]` | **Две биржи** из: `aster, bybit, binance, bitget, okx, hyperliquid, lighter, edgex, dydx` |
| `entryThresholdPct` | `0.5` | **Порог входа** — порог ЧИСТОЙ прибыли: открытие при `net_edge ≥ порога`, где net_edge = gross spread − круг комиссий − буферы. Пример: порог 0.5 при круге комиссий 0.19 требует gross спред ≥ 0.69% |
| `exitThresholdPct` | `0.2` | **Порог выхода** — закрывать, когда ИСПОЛНЯЕМЫЙ выходной спред (цена закрытия обеих ног по bid/ask) сошёлся до этого уровня (%) |
| `tradeUsdPerPair` | `1000` | Объём ноги в USDT (в demo можно перекрыть разово: `open --trade-usd N`) |
| `maxConcurrentPairs` | `1` | Сколько одновременных позиций разрешено |
| `takerFeePct` | `{"aster": 0.04, "bybit": 0.055}` | Taker-комиссии в % на сторону (под ваш уровень аккаунта) |
| `slippageBufferPct` | `0` | Запас на слиппедж, вычитается из net_edge на входе |
| `fundingBufferPct` | `0` | Запас на фандинг при удержании через выплату |
| `autoDirection` | `true` | Направление автоматическое: лонг на дешёвой, шорт на дорогой. Оба направления поддерживаются |
| `fixedLongVenue` | `""` | При `autoDirection: false` — жёсткое закрепление лонга за биржей |
| `pollIntervalSec` | `10` | Период цикла раннера/watcher'а |
| `maxQuoteAgeSec` | `3` | Свежесть котировок: старше — сигнал отбрасывается |
| `parallelLegs` | `false` | `false` = последовательное открытие (первая нога → подтверждение fill → вторая). Надёжный режим |
| `qtyTolerancePct` | `0.1` | Допуск расхождения объёмов ног, % |
| `rebalanceSkewPct` | `1.0` | Порог перекоса объёмов для ребаланса, % |
| `autoRebalance` | `true` | Автоматически подрезать «толстую» ногу |
| `watcherCheckLegs` | `true` | Детекция исчезнувшей ноги (ликвидация/ADL) |
| `stopLossWidenPct` | `0` | `0` = выключен. Если `0.8` — аварийное закрытие, когда исполняемый ВЫХОДНОЙ спред позиции стал шире входного на 0.8 п.п. |
| `maxFillDeviationPct` | `0.5` | **Защита цены исполнения (real)**: если фактическая цена первой ноги хуже худшего уровня стакана из сигнала больше чем на этот % — вторая нога не открывается, нога откатывается. `0` = выключено |
| `maxHoldMinutes` | `0` | `0` = без лимита. Иначе принудительное закрытие спустя N минут |
| `reentryCooldownSec` | `300` | Кулдаун ре-входа после аварийного закрытия (stop_loss/max_hold), сек. После стоп-лосса спред ещё шире входного — без паузы бот немедленно перезашёл бы в убыток. `0` = выключено. Обычное закрытие по схождению кулдаун не включает |
| `bookLimit` | `50` | Глубина стакана для расчёта VWAP |

Пример: сменить монету и биржи —

```json
"symbol": "ERAUSDT",
"venues": ["aster", "binance"],
"takerFeePct": { "aster": 0.04, "binance": 0.045 },
"entryThresholdPct": 1.2,
"exitThresholdPct": 0.3
```

---

## Выбор монет: любой тикер + watchlist

Бот не привязан к одной монете. Два способа:

**1. Список монет в конфиге** (`symbols`) — бот каждый цикл сканирует весь
список, вычисляет net_edge по каждой и открывает лучшие по edge, пока есть
свободные слоты (`maxConcurrentPairs`). Монета, по которой уже открыта пара,
пропускается — двойной экспозиции на одну монету нет:

```json
"symbols": ["SOLUSDT", "DOGEUSDT", "AAVEUSDT", "HYPEUSDT"],
"maxConcurrentPairs": 2
```

**2. Проверка любой монеты перед добавлением** — `check-symbol` покажет
листинг, стакан, мин. номинал, глубину ±0.3% и живой сигнал по обеим биржам:

```bash
python3 scripts/cli/spread_trade.py check-symbol --symbol HYPEUSDT \
  --config templates/config.spread_convergence.aster_hl.json
# VERDICT: READY / OK — coin is tradeable; bot WAITs / NOT TRADEABLE + причина
```

Монета, которой нет на одной из бирж или с пустым стаканом, получит
`NOT TRADEABLE` — бот её не возьмёт (сигнал отбраковывается по пустой книге
и depth_shortfall, чужой символ не валит цикл сканирования).

Найти монеты с самым широким спредом на выбранной паре бирж:
`python3 scripts/scan_aster_hl_candidates.py` (для aster↔hyperliquid).

## Как считается сигнал (вход)

Используются только **исполняемые цены** из стаканов — никогда last/mark:

1. Скачиваются стаканы обеих бирж (`futures_depth.py`, публичные эндпоинты).
2. Проверяется свежесть (`maxQuoteAgeSec`) и полнота.
3. Целевое количество: `qty = tradeUsdPerPair / min(top_ask_A, top_ask_B)`.
4. VWAP-проход по нужной стороне стакана (ask для лонга, bid для шорта):
   если глубины не хватает на весь объём — сигнал отбраковывается
   (`depth_shortfall`).
5. Направление: биржа с более дешёвым ask → **long**, другая → **short**.
6. `gross_spread = (VWAP_bid_дорогой − VWAP_ask_дешёвой) / VWAP_ask_дешёвой × 100%`
7. `net_edge = gross_spread − 2×(taker_long + taker_short) − slippage_buffer − funding_buffer`
8. Вход, если `net_edge ≥ entryThresholdPct`.

## Как работает выход

Для открытой позиции (long@A, short@B) закрывающие цены — противоположные
стороны стаканов: **bid на A** (продаём лонг), **ask на B** (выкупаем шорт).

```
exit_spread = (VWAP_ask_B − VWAP_bid_A) / VWAP_bid_A × 100%
close, если exit_spread ≤ exitThresholdPct
```

Дополнительно watcher проверяет (по приоритету):

1. **Исчезновение ноги** — позиция на бирже пропала (ликвидация/ADL):
   немедленно закрывается уцелевшая нога. Ошибка API ≠ «нога пропала»:
   при неудачном запросе аварийное закрытие не запускается.
2. **Схождение** — основной выход (см. выше).
3. **Стоп-лосс** (`stopLossWidenPct`) — исполняемый выходной спред позиции разошёлся дальше порога.
4. **Максимальное удержание** (`maxHoldMinutes`).
5. **Перекос объёмов** — подрезка большей ноги (`rebalance`).

## Схема исполнения (9 шагов)

1. Проверка свежести котировок → 2. Проверка маржи на обеих биржах
(с автопереводом spot→futures) → 3. Объём по худшей ликвидности +
проверка глубины → 4. Открытие первой ноги → 5. **Подтверждение фактического
fill** (`exec_qty`, `exec_price` с биржи) → 6. Немедленное открытие второй
ноги фактическим объёмом → 7. Сверка фактических объёмов → 8. Расхождение:
дозаполнение/подрезка (`rebalance`), провал второй ноги: **rollback** первой
(если rollback тоже провалился — уведомление «NAKED POSITION» и ручной режим)
→ 9. Запись **реальных** цен исполнения в ledger.

Отправка ордера никогда не считается исполнением: в ledger попадают только
подтверждённые биржей `exec_qty`/`exec_price`, и `entry_spread_pct` на позиции —
фактический спред реальных fill-цен, а не сигнальный.

## Maker-вход (для тонких книг)

Проблема: на новых листингах круг taker-трения (комиссии двух ног + слиппедж
по широкому стакану) может превышать захватываемый edge — замер ERA дал
~1.4% трения против ~0.4% захвата, taker-вход на такой паре убыточен при любом
пороге выше трения.

Решение — `makerEntryVenues` в `spreadConvergence`: первая нога открывается
post-only лимитным ордером (Bybit `timeInForce=PostOnly`, Aster/Binance-совместимый
`timeInForce=GTX`) по лучшему биду свежего стакана. Maker-ордер не платит taker-комиссию
и не двигает цену. Жизненный цикл:

1. intent в journal (детерминированный client_oid) → post-only лимит;
2. опрос статуса до `makerTimeoutSec` (по умолчанию 20 с);
3. собралось ≥ минимума → отменить остаток → хедж-нога тейкером на **фактический**
   объём (частичный maker-fill = позиция меньшего размера, это норма);
4. ноль за окно или отклонение (post-only «пересёк бы книгу») → автоматический
   taker-вход по старой схеме (новый client_oid, attempt=2);
5. защита от двойного ордера: пока maker-ордер не подтверждён биржей
   терминальным статусом (Filled/Cancelled/...), taker-fallback запрещён —
   нечитаемый статус после неудачной отмены → UNKNOWN и resolve через
   positions API (fail-closed), как у остальных ордеров.

Безопасность цены не меняется: перед хедж-ногой работают те же Gate 1/Gate 2
(защита fill и перепроекция хедж-спреда). Отменить всё можно как раньше —
`botctl halt`, kill switch. По умолчанию `makerEntryVenues: []` — поведение
полностью прежнее (везде taker). Поддержка post-only реализована для
**bybit** и **aster**; перед реальными деньгами maker-путь должен пройти
testnet-репетицию (лимитные цены/точности, поведение GTX при пересечении).

## Состояние сделки (ledger)

Демо и реальные позиции — в РАЗНЫХ ledger (никогда не смешиваются):

- `scripts/data/spread-convergence/positions.demo.json` — demo-позиции;
- `scripts/data/spread-convergence/positions.json` — реальные позиции;
- `scripts/data/spread-convergence/demo_account.json` — виртуальный баланс и PnL демо-счёта.

Запись атомарная + file-lock, переживает перезапуск бота:

```json
{
  "id": "sc-DOOD-aster-bybit-1793152588-0678e2",
  "status": "open",
  "strategy": "spread_convergence",
  "mode": "demo",
  "base": "DOOD",
  "direction": "forward",
  "long_venue": "aster", "short_venue": "bybit",
  "long_qty": 452488.0, "short_qty": 452488.0,
  "long_price": 0.00221008, "short_price": 0.00221822,
  "entry_spread_pct": 0.3685,
  "signal": { "...полный снимок сигнала на вход..." },
  "opened_at": 1793152588000
}
```

При закрытии в `close_info` добавляются: `exit_reason`, реальные цены выхода,
`exit_spread_pct` и `capture_pct` (entry − exit) — готовая статистика сделок;
в demo ещё `gross_pnl_usd`, `fees_usd`, `net_pnl_usd` и `balance_after_usdt`.
Журналы: `journal.jsonl` (решения раннера), `watcher.jsonl` (события watcher'а).

---

## Ручное управление

```bash
python3 scripts/cli/spread_trade.py signal --config ...   # живой спред по каждой монете watchlist
python3 scripts/cli/spread_trade.py check-symbol --symbol HYPEUSDT --config ...  # проверка любой монеты
python3 scripts/cli/spread_trade.py open   --config ...   # открыть первую монету watchlist (demo)
python3 scripts/cli/spread_trade.py open   --symbol DOGE --config ...   # открыть конкретную монету (demo)
python3 scripts/cli/spread_trade.py open   --symbol ERA --trade-usd 300 --config ...  # любая сумма разово
python3 scripts/cli/spread_trade.py open   --config ... --check  # открыть только если порог пройден
python3 scripts/cli/spread_trade.py list   --config ...   # ledger активного режима (+демо-сводка)
python3 scripts/cli/spread_trade.py list   --config ... --ledger real  # реальный ledger из демы
python3 scripts/cli/spread_trade.py demo   --config ... --last 10       # демо-счёт: баланс, PnL, winrate
python3 scripts/cli/spread_trade.py demo   --config ... --reset --starting-balance 1000
python3 scripts/cli/spread_trade.py close  --config ... --all     # закрыть всё (demo)
python3 scripts/cli/spread_trade.py close  --config ... --id <id> --live  # реально закрыть
python3 scripts/cli/spread_trade.py open   --config ... --live    # реально открыть (нужны ключи)
```

Режим выбирается так: `--demo`/`--live` флаг → `FARB_MODE` (env) → `"mode"` в конфиге →
устаревшее `"dry_run"` → demo (по умолчанию).

## Risk engine и kill switch (Фазы C/D)

### Единый контракт результата ордера (Фаза C)

Каждый адаптер нормализует исход ордера в `core/order_result.OrderResult` — executor
принимает решения жизненного цикла ТОЛЬКО по контрактным состояниям
(`filled / partial / unknown / rejected / simulated`), никогда по сырому статус-строке
конкретной биржи. Ключевое правило: подтверждение приёма заявки (HTTP 200) никогда
не считается исполнением — `FILLED` требует биржевого терминального статуса и
положительного исполненного объёма (`is_venue_confirmed_fill`).

### Pre-trade risk engine (Фаза D) — `core/risk_engine.py`

Независимый модуль, вызывается ПЕРЕД каждым открытием пары — в runner'е, в ручном
`spread_trade.py open` (флаг `--force` снимает только порог входа, но не risk engine).
Он ничего не отправляет и не меняет ledger: читает ledger, kill switch и свои счётчики,
затем даёт вердикт с человекочитаемыми причинами (попадают в `journal.jsonl`).

Гейты (все обязаны пройти одновременно, отчёт §6.3/§8.1/§8.3):

- kill switch активен → блок;
- лимиты экспозиции: `maxOpenPairs`, `maxTotalNotionalUsd`, `maxVenueNotionalUsd`
  (обе ноги), `maxSymbolNotionalUsd`, `maxSingleLegNotionalUsd`;
- есть unresolved-позиция в ledger (naked / skewed / legs_unverified) → блок ВСЕХ
  новых входов, пока состояние не разобрано;
- дневной убыток: общий `maxLossPerDayUsd` и по символу `maxLossPerSymbolDayUsd`;
- unknown-ордера: `maxUnknownOrders` незакрытых intent'ов → блок;
- adverse-исходы реконсиляции (`position_exists` / `manual_review`) по символу → блок
  входов по нему до `botctl clear-intents`;
- частота API-ошибок: `maxApiErrors` в скользящем окне `apiErrorWindowSec` → блок;
- ожидаемый слиппейдж сигнала: `maxSlippageBps` (VWAP худшего уровня против entry);
- возраст сигнала: `maxSignalAgeSec` — протухший сигнал не торгует;
- свободная маржа (опционально, `marginCheck: true`): live-проба обеих площадок с
  резервом `marginReserveBufferPct`; ошибка пробы = fail-closed.

Fail-closed: нечитаемый или битый ledger блокирует входы (нельзя торговать поверх
неизвестной экспозиции). Пример конфигурации:

```json
"riskManagement": {
  "maxOpenPairs": 8, "maxTotalNotionalUsd": 8000,
  "maxVenueNotionalUsd": 4000, "maxSymbolNotionalUsd": 2000,
  "maxSingleLegNotionalUsd": 1000,
  "maxLossPerDayUsd": 50, "maxLossPerSymbolDayUsd": 25,
  "maxUnknownOrders": 3, "maxApiErrors": 20, "apiErrorWindowSec": 600,
  "maxSlippageBps": 50, "maxSignalAgeSec": 15,
  "marginCheck": false, "marginReserveBufferPct": 25
}
```

### Kill switch — `botctl halt / resume / status / clear-intents`

Файловый рубильник (`scripts/data/spread-convergence/killswitch.json`), который
уважает КАЖДЫЙ процессный путь. Семантика `halt` (отчёт §13.3): новые входы запрещены
везде; re-entry останавливается; аварийные закрытия остаются доступны (watcher не
спрашивает рубильник); причина и время сохраняются; запись атомарная, история — в
`killswitch.history.jsonl`. Читаемый битый файл = fail-closed (входы остановлены).
Resume — только явная ручная команда с `--confirm`.

```bash
python3 scripts/cli/botctl.py halt --reason "ручная остановка на выходные"
python3 scripts/cli/botctl.py status [--config ...] [--deep]  # дашборд: рубильник, лимиты,
                                                              # брейкеры, intents, ledger
python3 scripts/cli/botctl.py status --deep   # + live-реконсиляция с биржами
python3 scripts/cli/botctl.py resume --confirm
python3 scripts/cli/botctl.py clear-intents [--base ERA] --confirm  # снять adverse-блокировку
```

`botctl status` показывает: kill switch, экспозицию против лимитов, unresolved-состояния
ledger, pending и adverse intents, PnL за день, счётчик API-ошибок — всё офлайн, без
обращений к биржам (`--deep` добавляет live-реконсиляцию).

## Персистентность и наблюдаемость (Фаза E)

JSONL-файлы (ledger, intent journal) остаются источником истины для recovery; рядом
живёт SQLite-зеркало `scripts/data/spread-convergence/state.db` (WAL), которое пишется
best-effort в тех же точках и никогда не ломает торговлю:

- `intents` — зеркало intent journal с `UNIQUE(client_oid)`: дубликат client id
  физически невозможен, нарушение пишется событием `duplicate_client_oid`;
- `orders` — строка на каждый реальный ордер (нормализованный OrderResult);
- `positions` — зеркало ledger (синк на каждое изменение + ремонт в `botctl status`);
- `events` — аудит-журнал §13.1: intent_* / position_opened / position_updated /
  position_closed / rollback_* / reconciliation_* / orphan_detected /
  kill_switch_enabled|disabled / shadow_*.

```bash
python3 scripts/cli/botctl.py metrics   # метрики §13.2: partial/unknown ratios,
                                        # p50/p95 signal→submit, submit→fill,
                                        # first-leg→hedge, rollback success,
                                        # reconciliation mismatch rate, net PnL
```

## Shadow mode и walk-forward (Фаза F)

Shadow — третий режим между demo и live: реальные стаканы и сигналы, но ордера
структурно невозможны. Каждое виртуальное решение пишется в отдельный ledger
(`positions.shadow.json`) и сравнивается с фактическим движением рынка (MFE/MAE
спреда по меткам книги в каждой позиции). Дисциплина валидации (§14/§15.1):

```bash
# 1) заморозить параметры (spreadConvergence + riskManagement):
python3 scripts/cli/botctl.py freeze-params --config templates/config.spread_convergence.json
#    проверка: ... freeze-params --config ... --check   (несовпадение = exit 3)

# 2) прогнать shadow (отказ без заморозки):
python3 scripts/execution/shadow_runner.py --config ... --interval 30

# 3) оценить период shadow против движения рынка:
python3 scripts/cli/shadow_report.py            # win rate, net paper PnL, MFE/MAE

# 4) walk-forward / out-of-sample на собранной истории снапшотов:
python3 scripts/backtest/walk_forward.py --jsonl-file data/spreads.jsonl
#    train 60% / validation 20% / out-of-sample 20%; вердикт: PASS/WEAK/FAIL

# 5) гейты перед первым micro-live ордером (§17):
python3 scripts/cli/botctl.py micro-live-gates --config ...
```

Ключевые правила: параметры меняются только явным re-freeze (цепочка хэшей
архивируется, прежняя shadow-статистика обнуляется); walk-forward ищет параметры
ТОЛЬКО на train-срезе и отчитывается по out-of-sample; размер растёт только по
фактической статистике shadow/micro-live (`botctl micro-live-gates` проверяет
offline-часть: unresolved-состояния, заморозку, лимиты, ≥10 закрытий shadow с
положительным net PnL; testnet-репетиция и trade-only ключи — ручной чеклист).
Симуляция отказов исполнения: `python3 scripts/tests/e2e_failure_simulation.py`.

## Развертывание и здоровье (операционка)

- `scripts/deploy/systemd/` — юниты: `farb-spread.service` (раннер),
  `farb-spread-watcher.service` (watcher-only деплой),
  `farb-snapshot-collector.service` (сбор funding-снапшотов для walk-forward —
  запускать как можно раньше: история копится только реальным временем),
  `farb-healthcheck.{service,timer}` (офлайн-проба каждые 2 минуты);
- `scripts/deploy/healthcheck.py` — probe без обращений к биржам: свежесть
  journal, kill switch, unresolved-состояния ledger, pending/adverse intents,
  SQLite-зеркало; коды выхода 0/1/2 (HEALTHY/UNHEALTHY/DEGRADED), `--json` для
  мониторинга. UNHEALTHY пушит уведомление (`--no-notify` отключает). Раннер
  штампует journal в UTC+8 — probe учитывает это;
- Инструкция и таблица алертов: `scripts/deploy/README.md`.

### Метрики §13.2 (`botctl metrics`)

- latency: signal→submit, submit→fill, first leg→hedge (p50/p95);
- частичные заполнения и unknown-ордера, rollback-соотношение, reconciliation;
- **fee deviation** — фактические комиссии из реальных fill'ов против
  сконфигурированных taker-ставок (`core/fee_providers.py`); появляется только
  при наличии реальных fill'ов, `⚠` при превышении оценки на >25%;
- **funding PnL (est.)** — оценка funding-платежей закрытых позиций по публичной
  истории ставок (bybit/aster; HL — пока недоступна, честно помечается
  «skipped, not guessed»); аппроксимация нотациала по ценам входа;
- **stale-book rate** — доля отказов из-за устаревших/пустых стаканов
  (`data/book_freshness.json`, счётчик fresh/stale).

### Алерты (§13.3)

Все пуши через `core/notify.send_notification` (Telegram при настроенных
ключах + видимый stderr всегда, dedup 5 минут): halt, нечитаемый kill switch
(fail-closed), adverse outcome intent'а (`botctl clear-intents`),
healthcheck UNHEALTHY, открытия/закрытия/net-loss/реконсиляция/ошибки цикла.

## Подключённые биржи: Aster и Hyperliquid

Оба venue полностью подключены к `spread_convergence` (коннекторы, стаканы,
исполнение, позиции) и проверены живьём. Доступные биржи: `aster, bybit,
binance, bitget, okx, hyperliquid, lighter, edgex, dydx`.

### Aster (fapi.asterdex.com)

- Binance-fapi-совместимый API, маржа — **USDT**.
- Публичные данные (стаканы, тикеры) — без ключей.
- Для ордеров и балансов: `ASTER_API_KEY` / `ASTER_API_SECRET` в `scripts/.env`.

### Hyperliquid (mainnet)

- Чтение (стаканы, мид) — публичный Info-эндпоинт, без ключей.
- Маржа — **USDC** (не USDT!). Перед live-торговлей пополните USDC на HL-аккаунт.
- Для live-ордеров: `pip install hyperliquid-python-sdk` (для dry-run не нужен).
- Ключи в `scripts/.env`:

```
HYPERLIQUID_WALLET_ADDRESS=0x...
HYPERLIQUID_PRIVATE_KEY=0x...        # или TRADE_SIGNER_URL для внешнего подписанта
# HYPERLIQUID_NETWORK=testnet        # опционально: тестнет
```

- Мин. ордер ~10 USDC; taker-комиссия base tier 0.045%.

### Пара aster ↔ hyperliquid

- **157 общих символов** (BTC, ETH, SOL, HYPE, ASTER, DOGE, ADA …).
  Проверить подключение и общий список: `python3 scripts/check_venues_aster_hl.py`.
- Скан спредов по всем общим символам (полный сигнальный путь):
  `python3 scripts/scan_aster_hl_candidates.py` — ранжирует по gross/net_edge.
- Готовый конфиг: `templates/config.spread_convergence.aster_hl.json`.
- ⚠️ **DOOD листингован на Hyperliquid, но не торгуется там** (0 объёма,
  пустой стакан, mark-цена протухла). Для DOOD рабочая пара — `aster ↔ bybit`.
- Круг комиссий taker-taker aster+HL = 0.17% — ликвидные монеты почти всегда
  уже внутри этого коридора; для неликвидных общих символов ориентир порога
  входа 0.8–1.5%.

## API-ключи

Нужны только для реальной торговли (сигналы — публичные). Через `scripts/.env`
(`KEY=VALUE`) или `~/.funding-arb/credentials.json`:

```
ASTER_API_KEY=...
ASTER_API_SECRET=...
BYBIT_API_KEY=...
BYBIT_SECRET_KEY=...
HYPERLIQUID_WALLET_ADDRESS=0x...
HYPERLIQUID_PRIVATE_KEY=0x...
```

Поддерживаются и более безопасные бэкенды (keyring / systemd-creds) —
см. `scripts/core/credentials.py`.

## Тесты

```bash
python -m pytest scripts/tests/test_spread_convergence.py -v   # стратегия
python -m pytest scripts/tests/test_trading_modes.py -v        # режимы demo/real + демо-счёт (20)
python -m pytest scripts/tests/ -q                             # весь сьют (407)
```

---

## Важно знать до реальной торговли

- **Ширина стакана — главный скрытый cost.** Вход измеряется по
  `bid_дорогой − ask_дешёвой`, а выход по `ask_дорогой − bid_дешёвой`:
  круг при taker-taker платит обе ширины дважды. На неликвидных монетах
  (как DOOD в тихие периоды) закрывающий спред может быть на 0.5–0.7 п.п.
  шире входного — бот не войдёт, пока `net_edge` не покроет это с запасом.
  Бэктест по свечам этот эффект завышает; порог входа 0.5% вживую почти
  наверняка мал — ориентир 1.2–1.5% или maker-исполнение.
- **dry-run записи** (`capture_pct` в ledger) — это «сигнал vs факт» по
  котировкам, без реального слиппеджа. Погоняйте dry-run несколько дней
  и сравните `entry_spread_pct` сигнала с фактическим capture.
- **Фандинг** по умолчанию не учитывается (`fundingBufferPct: 0`) — при
  удержании дольше периода выплат включите буфер или учитывайте вручную.
- Кросс-биржевое исполнение **не атомарно**: rollback реализован, но
  хвостовой риск «голой ноги» остаётся — не ставьте объём, который страшно
  держать голым минуту-другую.
- Проверяйте комиссии под свои уровни аккаунтов — они прямо влияют на
  порог входа.
