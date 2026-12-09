---
Task ID: 28
Agent: Z.ai (main)
Task: Четыре дефекта из ревью веб-терминала: автоторговля замирает в фоновой вкладке; комиссии закрытия считаются по текущим настройкам; настройки не валидируются (venueA == venueB, exit ≥ entry); нет защиты от «мусорных» спредов (1000PEPE / kPEPE / разные контракты под одним тикером).

Work Log:
- Авто-торговля без вкладки: тик-планировщик на сервере (src/lib/tick-scheduler.ts) — проход каждые 5 с, пока включена autoTrade; engineState в engine.ts (lastTickStartedAtMs/lastTickFinishedAtMs/tickInFlight) отсекает дубли: проход пропускается, если тик исполняется или свежий тик сделал браузер (< 4.5 с — приоритет браузерного цикла при открытой вкладке); запуск в register() instrumentation.ts через динамический импорт (guard process.env.VITEST — register проверяется unit-тестами без базы); браузерный цикл вкладки не менялся
- Комиссии позиции: Position.feeLongPct/feeShortPct (nullable, prisma db push) фиксируются при открытии; закрытие и нереализованный PnL тика считают по ставкам позиции (closeFeesForPosition), а не по текущим настройкам — смена бирж/комиссий при открытой позиции больше не искажает PnL; позиции старого формата (null) — запасной вариант из текущих настроек; живой WS-оверлей терминала — паритет (PositionRow получил поля)
- Валидация настроек: updateSettings проверяет ИТОГОВОЕ состояние (patch поверх текущего) — venueA == venueB и exitThresholdPct ≥ entryThresholdPct отклоняются с 400 и понятным текстом (панель настроек показывает его тостом); watchlist отклоняет один базовый актив под разными множителями (PEPE + 1000PEPE) — гарантированный ложный спред
- Мусорные спреды: src/lib/contract.ts — parseContract/contractKey (свертка числовых множителей 1000X/10000X/1000000X; K-префикс сознательно не сворачивается — неоднозначен с реальными тикерами KAVA/KEY) и priceScaleMismatch (mid-цены двух бирж различаются больше чем в 5× — разные контракты). Страж в tick: сигнал не считается, сэмпл истории не пишется, авто-вход блокирован, при открытой позиции — громкая пометка «мониторинг остановлен»; страж в openPosition: отказ с объяснением. Спред PEPE против 1000PEPE больше не доходит до сигнальной математики
- Проверки: vitest 230 passed (+30: contract, tick-scheduler, фиксация комиссий, legacy-запаска, перекрёстная валидация, страж контрактов); tsc ok; eslint 0 errors / 23 warnings (+1 no-console от логов планировщика — в рамках политики warn); next build ok (предупреждение Turbopack про process.exit в edge-бандле instrumentation существовало и раньше); prisma db push; smoke прод-сервера 25 с — планировщик стартует, тики пишут SpreadSample без браузера. Все прогоны — demo / dry-run, реальная торговля не включалась

Stage Summary: Авто-торговля и история спреда живут на сервере и не зависят от вкладки; PnL закрытия детерминирован ставками момента открытия; настройки не принимают взаимоисключающие значения; «мусорные» пары отсекаются двумя независимыми уровнями (watchlist + ценовой страж) до сигнальной математики. Python-часть не менялась — signal.ts не тронут, golden-parity тесты зелёные.

---
Task ID: 27
Agent: Z.ai (main)
Task: Доработка spread-bot по списку дефектов: блокеры безопасности, корректность, гигиена (без реальной торговли).

Work Log:
- P0 (безопасность): Caddyfile больше не открытый прокси (маршрут ?XTransformPort= вынесен в Caddyfile.preview); кука сессии — HMAC-идентификатор вместо самого токена (src/lib/auth-token.ts); в production без TERMINAL_TOKEN сервер завершается с кодом 1 (src/instrumentation.ts); ограничитель частоты для /api/tick, /api/credentials, open/close (src/lib/rate-limit.ts)
- P1 (корректность): golden-тест соответствия Python ↔ TypeScript сигналов (66 кейсов); состояние breaker под файловой блокировкой, чтение при ошибке — fail closed; maker-вход в настройках и экспорте конфига; 61 тест движка, покрытие engine.ts 95.78% строк; результаты без модели слиппеджа помечены в worklog, в README добавлен раздел «Экономика и ограничения»
- P2 (гигиена): удалены 10 неиспользуемых зависимостей; шесть правил ESLint включены как warn; .env.example и правило для абсолютного DATABASE_URL; артефакты выдачи не трекаются (55 файлов), имена PDF-отчётов приведены к ASCII; матчер middleware стал разрешающим списком
- Проверки: pytest 844 passed; vitest 200 passed; tsc ok; eslint 0 errors / 22 warnings; build ok; E2E шлюза и .env.example — PASSED. Все прогоны — demo / dry-run.
- Отчёт: download/spread-bot_report.md

Stage Summary: Все пункты P0–P2 закрыты коммитами; отложенных пунктов нет. Реальная торговля не включалась ни в одном конфиге, тесте или скрипте.

---
Task ID: 6
Agent: Z.ai (main)
Task: Два режима торговли — demo (бумажная торговля, любые суммы и монеты) и real (реальные ордера).

Work Log:
- core/trading_mode.py: resolve_mode() с приоритетом FARB_MODE env → FARB_LIVE/FARB_DRY_RUN env → config "mode" → config "dry_run" (legacy) → default demo; ledger_path_for() (positions.demo.json / positions.json); VENUE_CRED_KEYS для 9 бирж + missing_credentials(); assert_real_mode_ready() — fail-fast без ключей + интерактивное подтверждение (FARB_LIVE_CONFIRM=1 для systemd); position_mode() для legacy-записей (dry_run bool → demo/real, безопасный дефолт demo)
- core/demo_account.py: виртуальный счёт (demo_account.json, атомарная запись): starting/balance, gross/fees/net PnL, wins/losses, история до 1000 записей; compute_close_pnl — gross по обеим ногам (exit−entry цены), fees = 4 taker-филла × notional × takerFeePct из конфига; record_demo_close, reset_demo_account, demo_summary (winrate, return%); стартовый баланс sticky к правкам конфига (меняется только через reset)
- spread_convergence_executor.py: open/close принимают mode (явный > derived из dry_run); в позицию пишется "mode"; demo: min-notional → warning вместо abort («любые суммы»), после открытия лог [DEMO] balance/locked/free (margin 1x, negative free = предупреждение); demo-close: PnL по исполняемым ценам закрытия (compute_exit_signal long/short_exit_price) минус круг комиссий, поля gross_pnl_usd/fees_usd/net_pnl_usd/balance_after_usdt в close_info; legacy dry_run-позиции закрываются как demo (учёт по position_mode)
- run_spread_convergence.py: режим через resolve_mode, ledger по режиму, real → assert_real_mode_ready до цикла; journal пишет "mode"; баннер mode=DEMO/REAL (source)
- spread_watcher.py: КЛЮЧЕВАЯ правка — demo-позиции исключены из биржевой проверки ног (виртуальные ноги давали бы ложное both_missing → wrongful close); venue-снапшоты запрашиваются только для real-позиций; exit-условия (схождение/стоп/максхолд/скью) работают для обоих режимов
- cli/spread_trade.py: флаги --demo/--live (взаимоисключающие) на open/close/list; open --trade-usd — разовый объём любой суммы (сигнал считается с той же суммой — найден и исправлен баг рассинхрона sizing: сигнал был по конфигу, позиция по оверрайду); новая команда demo (--reset, --starting-balance, --last N: баланс, gross/fees/net, winrate, история сделок); list по ledger активного режима (+--ledger demo|real, демо-сводка внизу)
- templates (оба конфига): "mode": "demo" + _modeNote, demoStartingBalanceUsdt 10000 + note, dry_run помечен legacy
- Тесты test_trading_modes.py (20 hermetic): приоритеты resolve_mode, position_mode legacy, distinct ledger, missing_credentials, compute_close_pnl hand-computed ($1.00 gross / $0.191025 fees), demo account sticky/reset/corrupt-recreate, executor demo open (mode в записи, [DEMO] баланс, изоляция ledger), min-notional demo-warning vs real-abort, demo close с патчем fetch_books (PnL и баланс сходятся), legacy-позиция закрывается как demo, watcher не ходит в API для demo-ног
- Smoke live: demo reset 1000 → open ERA --trade-usd 300 (qty 3580 = $300, locked 600/free 400) → close (демо-счёт по VWAP живого стакана, без отдельной модели слиппеджа: net −1.8895 = gross −1.3194 − fees 0.5701; fees = ровно $600×(0.04%+0.055%)×2) → demo-статистика/история; open --live без ключей → SystemExit с перечнем недостающих ключей; runner --once в demo (баннер mode=DEMO, journal mode=demo); runner FARB_MODE=real без ключей → fail-fast
- Прогон: 407/407 (387 старых + 20 новых); README_SPREAD_RU.md — раздел «Два режима: demo и real», таблица конфига, ledger-раздел, CLI-примеры, счётчик тестов; zip пересобран (286 файлов)

Stage Summary:
- У бота два явных режима: demo (дефолт: реальные стаканы/VWAP-цены, виртуальный баланс, любые суммы через --trade-usd и любые монеты, без ключей, отдельный ledger + демо-счёт с PnL/fees/winrate) и real (реальные ордера, fail-fast проверка ключей обеих бирж, интерактивное подтверждение)
- Изоляция полная: positions.demo.json vs positions.json; демо-учёт PnL сопоставим с реалом (исполняемые цены закрытия + круг taker-комиссий из конфига)
- Исправлен латентный баг старого watcher: dry-run-позиции могли ложно закрываться через both_missing при настроенных ключах
- Приоритет режима: FARB_MODE env > CLI --demo/--live > config mode > config dry_run (legacy) > demo

---
Task ID: 5
Agent: Z.ai (main)
Task: Бэктест бота на ERAUSDT (Aster ↔ Bybit), 24 часа, вход 0.6% / выход 0.2% — PDF-отчёт + CSV сделок.

Work Log:
- Живая проверка листинга: ERAUSDT linear Trading на Bybit (tick 0.00001, qtyStep 1, funding 4ч) и на Aster fapi (24h оборот ~$235k); цена ~$0.084
- scripts/fetch_era.py: 1440 минут Bybit / 1439 Aster за окно 27.10 11:56 — 28.10 11:54 МСК, пересечение 1439 минут
- scripts/backtest_era.py: тот же конечный автомат, что у DOOD (вход ≥0.6%, выход ≤0.2%, 1000 USDT/ногу, taker A 0.04% / B 0.1%, Bybit 0.055%, форс-клоуз на границе): 44 сделки, 100% winrate, gross $265.91, net +$182.31 (A) / +$129.51 (B), avg $4.14, best $8.27, worst $0.68 (принудительный), время в позиции 36.3% [без слиппеджа — верхняя граница: исполнение по одной цене минуты, фандинг исключён]; спред mean -0.371%, min -2.003%, max +0.959%; 42 лонг-Aster / 2 шорт-Aster; sensitivity-сетка 5×3 (лучший 0.5|0.2 $216.67, выбранная 0.6|0.2 $182.31; тоже без слиппеджа); честный прогон с калибровкой слиппеджа по стакану и фандингом — download/backtest_ERA_full_summary.json: 6 сделок, 50% в плюс, net +$9.92 (General) / +$2.72 (Group B)
- scripts/extra_stats_era.py → backtest_era_extra.json (число циклов на сетке, длительности: mean 11.9 / median 7 / max 85 мин, top-5, направления — всё по прогону без слиппеджа, верхняя граница)
- scripts/measure_era_live.py: живой замер глубины ERA через production-путь бота (futures_depth.fetch_futures_depth, VWAP $1000 по 50 уровням): Aster top-spread 0.557%, slip buy/sell 0.43/0.61%; Bybit 0.048%, 0.09/0.09%; исполнимый net_edge (лонг Aster) +0.075% сейчас; полный круг трения ~1.4% vs гарантированный захват 0.4% → taker-версия на ERA требует порога ≥1.5-2% или maker
- Фандинг (в отчёт): Aster -0.309%/4ч, Bybit -0.281%/4ч; для хеджа лонг Aster/шорт Bybit нетто ≈ +0.03%/интервал — почти нейтрально
- Графики: make_charts_era.py → download/assets/era_spread.png, era_equity.png, era_hist.png (DejaVu Sans, подписи «Рис. N» в PDF)
- PDF (полная цепочка pdf-скилла перечитана: SKILL.md, fonts.md, report.md целиком, cover.md T07, palette, charts, overflow, pagination, typography, fill-engine, cover-backgrounds, geometry): build_report_era.py (8 разделов, TocDocTemplate+multiBuild, Template 07 palette, install_font_fallback, таблицы Paragraph-only, KPI-карточки, живой замер глубины в разделе 7), cover_era.html (Template 07 Crystal Blue) → poster_validate PASS → cover_validate PASS → html2poster 794px → merge_pdf_era.py (normalize A4) → meta.brand, font.check 0 issues, pages.clean 0 blank, pdf_qa PASS 12/12, визуальный QA страниц 1/2/4/8
- Деливераблы [без слиппеджа — верхняя граница]: download/backtest_ERAUSDT_Aster_Bybit.pdf (11 стр., 868 KB), download/backtest_ERA_trades.csv (44 сделки); честный прогон со слиппеджем и фандингом: download/backtest_ERA_full_summary.json, download/backtest_ERA_full_trades.csv

Stage Summary:
- ERAUSDT [без слиппеджа — верхняя граница]: 44 цикла/24ч, 100% в плюс, net +$182.31 (General) / +$129.51 (Group B); гарантированный захват 0.4%=$4.00 покрывает комиссию B с запасом $0.90 — ровно до тех пор, пока слиппедж равен нулю. Честный прогон (калибровка слиппеджа по стакану, фандинг, вход 0.7/выход 0.2, окно 28.10.2026 00:21 — 29.10.2026 00:20 МСК): 6 сделок, 50% в плюс, net +$9.92 (General) / +$2.72 (Group B) — download/backtest_ERA_full_summary.json. Экономика цикла остаётся прочнее, чем у DOOD при 0.5/0.2 (+$9.92 против −$11.65 в честных прогонах), но это уже не 100% в плюс
- КЛЮЧЕВАЯ НАХОДКА: стакан Aster по ERA в ~10 раз шире Bybit; полный круг taker-трения ~1.4% > захвата 0.4% → для live: maker-исполнение (порог 0.6/0.2 снова прибыльный — расчётное допущение: maker-исполнение в бэктесте не моделировалось) или порог ≥1.5-2% при taker, или нога $300-400 (последние два варианта бэктестом со слиппеджем не проверялись: в честном прогоне варьировались объём и фильтр ликвидности, а не пороги)
- Рекомендованные пары для taker-режима — ликвидные из watchlist (SOL, DOGE); ERA — кандидат на maker
- Пайплайн бэктеста параметризован: fetch_era/backtest_era/extra_stats_era/make_charts_era/build_report_era/merge_pdf_era — переиспользуется для любой монеты сменой SYMBOL/порогов

---
Task ID: 4
Agent: Z.ai (main)
Task: Свобода выбора монет — мультисимвольный watchlist + pre-flight проверка любой монеты.

Work Log:
- run_spread_convergence.py: _resolve_bases() — конфиг-поле symbols:[...] (список любых монет) с fallback на одиночный symbol; entry-pass сканирует ВЕСЬ список за цикл (каждый символ в try/except — чужой символ не валит цикл), открытая пара по символу -> skip (нет двойной экспозиции), триггеры сортируются по net_edge desc, открытие лучших пока есть слоты maxConcurrentPairs; journal: signals[] + entries[] вместо одиночных signal/entry
- cli/spread_trade.py: команда check-symbol --symbol <ТИКЕР> — pre-flight любой монеты на паре бирж: стакан (листинг/пустота), глубина ±0.3% vs trade_usd, правила биржи (min notional, точность qty), живой сигнал production-путём; вердикт READY / OK-WAIT / CAUTION / NOT TRADEABLE с причиной; cmd_signal теперь по всем монетам watchlist; cmd_open --symbol для конкретной монеты
- templates (оба): symbols[] + _symbolsNote (как выбирать, как проверять), symbol как резерв; aster_hl default watchlist SOL/DOGE/AAVE
- Тесты: +8 hermetic (resolve_bases dedup/fallback, best-edge-first, skip при открытой позиции, max_concurrent, плохой символ не валит цикл, depth_shortfall не открывает, back-compat одиночного symbol) — сьют 26/26, полный upstream 387/387 PASS
- Live-проверка: runner symbols=['SOL','DOGE','AAVE'] (3 сигнала в journal за цикл), signal CLI по всем монетам, check-symbol HYPE -> OK-WAIT (net_edge -0.105% < 0.5%), check-symbol DOOD на aster_hl -> NOT TRADEABLE (пустой стакан HL), open --symbol DOGE dry-run + close --all
- Выявлен артефакт отображения чата: последовательность "[h" в выводе съедается терминалом чата (ANSI cursor-home); байты в файле корректны (проверено od), бага в боте нет
- README_SPREAD_RU.md: раздел «Выбор монет: любой тикер + watchlist», строка symbols в таблице конфига, обновлённые CLI-примеры; zip пересобран (282 файла)

Stage Summary:
- Монеты полностью в руках пользователя: symbols[] (любой набор, бот сканирует все и берёт лучшие по edge) или одиночный symbol; проверка любой монеты до добавления через check-symbol (NOT TRADEABLE отсекает мёртвые/отсутствующие)
- Семантика: 1 символ = максимум 1 открытая пара; всего не более maxConcurrentPairs; открытие best-edge-first
- Обратная совместимость: старые конфиги с одиночным symbol работают без изменений (387/387)

---
Task ID: 3
Agent: Z.ai (main)
Task: Добавить подключение бирж Aster и Hyperliquid к spread-боту.

Work Log:
- Изучил venues/aster.py (Binance-fapi-совместимый, ключи ASTER_API_KEY/SECRET) и venues/hyperliquid.py (чтение — публичный Info POST; ордера — hyperliquid-python-sdk, HYPERLIQUID_WALLET_ADDRESS + HYPERLIQUID_PRIVATE_KEY / TRADE_SIGNER_URL); оба уже в реестре venues/__init__.py (lazy-load) и в futures_depth.py (aster fapi depth + HL l2Book)
- Тесты upstream: test_aster_venue + test_hyperliquid_integration + test_spread_convergence — 54/54 PASS
- Установил hyperliquid-python-sdk 0.24.0 (+eth-account и зависимости) — нужен только для live-ордеров/баланса HL
- scripts/check_venues_aster_hl.py: живая проверка обеих бирж — Aster 570 USDT-перпов, HL 235 монет, 157 общих символов; стаканы/тикеры обеих бирж отвечают (латентность 60–200 мс)
- КРИТИЧЕСКАЯ НАХОДКА: DOOD листингован на HL, но мёртв — dayNtlVlm=0, openInterest=0, стакан пуст, mark 0.00141 протух против 0.00206 на Aster. Для DOOD рабочая пара остаётся aster↔bybit
- scripts/scan_aster_hl_candidates.py: прогнал все 157 общих символов через полный сигнальный путь (VWAP, auto-direction, net_edge с комиссиями aster 0.04 / HL 0.045); 142 вычислимы; сейчас разворотов net_edge>=0.5% нет; MEME +1448% корректно отбракован depth_shortfall; снапшот scripts/scan_aster_hl_snapshot.json
- templates/config.spread_convergence.aster_hl.json: пара aster↔hyperliquid, symbol SOLUSDT (дефолт — глубокий стакан; DOOD недоступен на HL), пороги 0.5/0.2, объём 1000, комиссии, _note-поля
- Live-проверка полного цикла на SOL aster↔HL: signal (gross -0.0098%, net_edge -0.18%, WAIT) → open dry-run (ledger, VWAP-цены) → list → close --all (capture посчитан) → watcher --once → run_spread_convergence --once (WAIT по порогу). Всё работает
- README_SPREAD_RU.md: раздел «Подключённые биржи: Aster и Hyperliquid» (ключи, USDC-маржа HL, SDK, 157 символов, сканеры, предупреждение DOOD, круг комиссий 0.17%)
- Пересобран download/spread_convergence_bot_funding-arb.zip (282 файла, без .git/__pycache__/data/.env)

Stage Summary:
- Aster и Hyperliquid полностью подключены и проверены живьём: стаканы, сигнал, dry-run цикл open→ledger→close, watcher, раннер
- Для live HL: pip install hyperliquid-python-sdk + HYPERLIQUID_WALLET_ADDRESS/HYPERLIQUID_PRIVATE_KEY в scripts/.env + USDC на HL-аккаунте (маржа HL в USDC, не USDT); для live Aster: ASTER_API_KEY/SECRET
- Готовый конфиг пары: templates/config.spread_convergence.aster_hl.json (дефолт SOLUSDT); DOOD на HL не торгуется
- Инструменты: check_venues_aster_hl.py (подключение/общие символы), scan_aster_hl_candidates.py (скан спредов всех 157 символов)

---
Task ID: 2
Agent: Z.ai (main)
Task: Взять counterfactual5/funding-arb за основу и создать бота spread-стратегии (вход при расхождении цен, выход при схождении) с конфигурируемыми порогами, монетой и биржами.

Work Log:
- Склонировал counterfactual5/funding-arb в funding-arb-upstream/; изучил архитектуру (venues/9 бирж, pure_futures_executor, watcher, futures_depth, core/*)
- Карта адаптации: переиспользованы коннекторы бирж, стаканы (aster/bybit есть), ledger с atomic write + file lock, rollback/rebalance/single-leg-close, notify; сигнал и выход написаны с нуля
- market/spread_signal.py: VWAP-проход по стакану, авто-направление (дешёвая→long), gross/net_edge c комиссиями и буферами, свежесть котировок, exit-сигнал по закрывающим bid/ask
- execution/spread_convergence_executor.py: 9-шаговая схема исполнения (freshness→margin→size→нога1→fill-verify→нога2→reconcile→rebalance/rollback→реальные цены в ledger); dry-run пишет сигнальные VWAP-цены и симулированный exit-спред (сигнал vs факт)
- execution/spread_watcher.py: выход по схождению ≤ exitThresholdPct, стоп-лосс (stopLossWidenPct), maxHoldMinutes, ребаланс перекоса, детекция исчезнувшей ноги (ошибка API ≠ пропавшая нога), watcher.jsonl
- execution/run_spread_convergence.py: главный цикл (exit-pass через watch_once → entry-pass), журнал journal.jsonl; cli/spread_trade.py: signal/open/list/close
- templates/config.spread_convergence.json: symbol, venues[2], entryThresholdPct 0.5, exitThresholdPct 0.2, tradeUsdPerPair 1000, takerFeePct aster 0.04/bybit 0.055, буферы, стоп/холд, autoDirection
- tests/test_spread_convergence.py: 18 hermetic-тестов (vwap, направление в обе стороны, пороги, exit, стоп-лосс через monkeypatch, ноги) — 18/18 PASS; upstream-сьют 379/379 PASS
- Live-проверка на DOOD aster↔bybit: сигнал считается (спред 0.29–0.48% за сессию, bot WAIT при net_edge<threshold); dry-run цикл open→ledger→close отработал; наблюдение: закрывающий спред шире входного на ширину стаканов (taker-taker платит обе ширины)
- Документация: README_SPREAD_RU.md (быстрый старт, все параметры, схема исполнения, риски); упаковка download/spread_convergence_bot_funding-arb.zip (719K, без .git)

Stage Summary:
- Готов бот spread_convergence на базе upstream: конфигурируемые entry/exit-пороги (0.5/0.2 по бэктесту), монета (DOODUSDT), биржи (aster↔bybit), объём, комиссии, направление авто/фикс
- Ключевые файлы: scripts/market/spread_signal.py, scripts/execution/spread_convergence_executor.py, scripts/execution/spread_watcher.py, scripts/execution/run_spread_convergence.py, scripts/cli/spread_trade.py, templates/config.spread_convergence.json, README_SPREAD_RU.md
- Live-требования: ключи ASTER_API_KEY/SECRET, BYBIT_API_KEY/SECRET в scripts/.env; dry_run:false или FARB_LIVE=1
- Вывод для пользователя: порог 0.5% вживую мал (ширина стаканов DOOD ~0.3-0.5 п.п. на круг), ориентир 1.2-1.5% или maker; dry-run capture_pct в ledger = метрика «сигнал vs факт»

---
Task ID: 1
Agent: Z.ai (main)
Task: Дневной бэктест спред-арбитража DOODUSDT (AsterDex ↔ Bybit): вход 0.5%, выход 0.2%, 1000 USDT на ногу, без фандинга; результат — PDF-отчёт + CSV сделок.

Work Log:
- Восстановил по partage-ссылке файлы прошлой беседы (ERA-отчёт) в download/
- Проверил API: Bybit v5 (DOODUSDT linear, Trading) и Aster fapi (Binance-совместимый)
- Уточнил комиссии Aster по docs.asterdex.com: Crypto General taker 0.04% / Group B 0.1%; Bybit taker 0.055%
- scripts/fetch_dood.py: 1439 минутных свечей за 24ч с обеих бирж (пересечение меток)
- scripts/backtest_dood.py: конечный автомат вход/выход, P&L двух ног, taker-комиссии; 116 сделок, все в плюс [без слиппеджа — верхняя граница]; sensitivity-сетка 5×3 (тоже без слиппеджа)
- scripts/make_charts.py: 3 графика (спред, equity, гистограмма) — DejaVu Sans, без внутренних заголовков (подписи «Рис. N» в PDF)
- Прочитал полную цепочку pdf-скилла: SKILL.md, fonts.md, report.md, cover.md, overflow.md, charts.md, palette.md, pagination.md, typography.md, fill-engine.md, cover-backgrounds.md
- Outline зафиксирован (10 секций)
- Обложка Template 07 Crystal Blue → poster_validate PASS, cover_validate PASS → html2poster.js 794px
- Тело: ReportLab, ReportDoc(BaseDocTemplate)+multiBuild, кликабельный TOC, палитра T07, FreeSerif + install_font_fallback
- Фиксы: вариативный NotoSansSC не читается ReportLab (убран, fallback безопасно пропускает); %-форматирование → .format; рассинхрон номеров TOC (page-1); жёсткая нормализация A4 в merge; bulletFontName FreeSerif; добран финал раздела 8
- QA: code.sanitize, meta.brand, pages.clean (0 пустых), font.check (0), toc.check (только эвристик-warning TOC_NOT_FOUND), pdf_qa.py → PASS (12/12)

Stage Summary:
- Итог бэктеста [без слиппеджа и фандинга — верхняя граница]: 116 сделок/24ч, 100% в плюс, gross $726.31, net +$505.91 (Aster General) / +$366.71 (Group B); спред −1.72%…+0.63%, mean −0.42%; медиана длительности 5.5 мин; чувствительность: оптимум 0.5/0.3 ($575.93), входы 0.4–0.6% робастны. Честный прогон со слиппеджем (калибровка по стакану) и фандингом — scripts/dood_full_results.json, окно 28.10.2026 00:41 — 29.10.2026 00:40 МСК, вход 0.7/выход 0.2: 17 сделок, 52.9% в плюс, net −$11.65 (General) / −$32.05 (Group B)
- Ключевой вывод отчёта: результат — верхняя граница «идеального исполнения»; при реалистичном слиппедже 0.5–0.8%/круг нужен порог входа ~1.2–1.5% или maker-исполнение; расчёт со слиппеджем и фандингом это подтверждает: scripts/dood_full_results.json
- Артефакты [без слиппеджа — верхняя граница]: download/backtest_DOODUSDT_Aster_Bybit.pdf (10 стр.), download/backtest_DOOD_trades.csv, download/assets/bt_*.png, download/assets/cover_dood_source.html
- Скрипты (персистентные): scripts/fetch_dood.py, backtest_dood.py, extra_stats.py, make_charts.py, build_report.py, merge_pdf.py; данные scripts/data_*.json, backtest_*.json

---
Task ID: 5
Agent: Z.ai (main)
Task: Веб-интерфейс для спред-бота — Spread Arb Terminal (Next.js 16): красивый и простой терминал с живым мониторингом, демо-режимом (любые суммы/монеты) и режимом real.

Work Log:
- Инициализировал fullstack-окружение (Next.js 16 + TypeScript + Tailwind 4 + shadcn/ui + Prisma/SQLite)
- Прочитал scripts/market/spread_signal.py и scripts/core/demo_account.py — портировал сигнальную математику и демо-учёт 1:1 в TS
- prisma/schema.prisma: BotSettings (singleton: mode, symbols, venues, fees, пороги, объём, буферы, SL, maxHold, autoTrade, стартовый баланс), Position (полный цикл пары: вход/выход, комиссии, gross/net PnL, причина закрытия), SpreadSample (история спреда для графика, prune до 400 точек/символ)
- src/lib/venues.ts: адаптеры 6 бирж (aster, bybit, binance, bitget, okx, hyperliquid) — унифицированный стакан [price, qtyBase], OKX ctVal-конверсия с кэшем, таймауты 7с
- src/lib/signal.ts: vwapFill / computeEntrySignal / computeExitSignal / decideEntry — точный порт spread_signal.py (только исполняемые цены, авто-направление по топ-ask)
- src/lib/engine.ts: getSettings/updateSettings (валидация), computeAccount (баланс = стартовый + Σ net PnL закрытых, маржа 1x = 2×объём, freeMargin, эквити), openPosition/closePosition (мьютекс), tick (скан watchlist, авто-вход net_edge≥порога, авто-выход: сигнал/стоп-лосс «шире входа»/maxHold — только в demo), buildCliConfig (экспорт в формат funding-arb)
- API: POST /api/tick, GET /api/state, GET+PUT /api/settings, POST /api/positions/{open,close}, POST /api/reset, GET /api/export-config
- UI (src/components/terminal/*): тёмная тема (emerald/violet, oklch), шапка с переключателем ДЕМО/РЕАЛ и эквити; watchlist-чипы с живыми net-edge бейджами; монитор (gross/net крупно, статус-пилюля, кнопки открыть/закрыть); recharts-график gross+net с линией порога входа; карточки ног ЛОНГ/ШОРТ с VWAP/худшим уровнем/комиссией; демо-счёт (эквити, маржа, PnL, winrate), позиции, история циклов; панель настроек; диалог экспорта конфига для CLI
- Режим real: баннер-инструкция, исполнение у локального CLI-бота (экспорт config.json), ордера из веба не отправляются
- Фиксы по ходу: computeAccount не экспортировалась; symbols приходил JSON-строкой → serializeSettings; float-артефакты SQLite REAL (r6-округление); draft watchlist не обновлялся при точечном сохранении; ось Y графика обрезалась
- QA: ESLint 0 ошибок (funding-arb-upstream исключён из линта); agent-browser: рендер, открытие/закрытие спреда кнопками (PnL и баланс корректны: цикл ERA net −7.01$ при мгновенном закрытии — физично; демо-счёт по VWAP живого стакана, без отдельной модели слиппеджа), добавление SOL, переключение режимов, экспорт, сброс, мобильная раскладка 390px и широкая 1720px — всё ок

Stage Summary:
- Spread Arb Terminal работает на живых стаканах Aster↔Bybit (ERA, SOL проверены): сигнал строго по ask/bid с VWAP 50 уровней, net_edge после круга taker-комиссий и буферов, гистерезис порогов вход/выход
- Демо-режим полностью автономен: виртуальный баланс (стартовый настраивается), маржа 1x, любые монеты (до 8) и суммы, авто- и ручное исполнение, стоп-лосс/maxHold, отдельная история; сброс кнопкой
- Real-режим — мост к CLI-боту: те же сигналы + генерация config.json (mode/dry_run/пороги/биржи/комиссии) для run_spread_convergence.py; ключи только на машине пользователя
- Файлы: src/lib/{venues,signal,engine,terminal-types,format}.ts, src/app/api/{tick,state,settings,positions/*,reset,export-config}/route.ts, src/components/terminal/{terminal,monitor,settings-panel,positions-panel,export-dialog}.tsx

---
Task ID: 6
Agent: Z.ai (main)
Task: Реал-тайм графики в Spread Arb Terminal: расхождение (gross/net) + цена рабочей монеты по обеим биржам.

Work Log:
- prisma/schema.prisma: SpreadSample += midA/midB (mid bid/ask на момент тика; nullable для старых строк); prisma db push применён
- src/lib/engine.ts: tick пишет midA/midB в сэмплы активного символа (round6)
- terminal.tsx: ChartPoint += pxA/pxB (живые точки из bookA/bookB, история из midA/midB); пауза (paused — заморозка тика и бейдж ПАУЗА), интервал опроса 3/5/10/30 сек (Select, перезапуск интервала); selectSymbol() — сброс графика и подсадка истории /api/state?symbol=X при смене монеты (раньше точки разных монет смешивались в одном окне — исправлено); chartMarkers useMemo: вход (зелёный, openedAt открытых позиций) и выход (жёлтый, closedAt последних 12 закрытых) по активной монете
- monitor.tsx: ось времени числовая (type="number", tickFormatter fmtTime) — ReferenceLine-маркеры позиционируются точно; Y-домен расхождения всегда вмещает оба порога (spreadDomain: min/max данных ∪ {0, entry, exit} + паддинг); линия порога выхода (циан, пунктир) в дополнение к входу; маркеры вход/выход вертикальными линиями на обоих графиках; второй график «Цена · {символ}» — линии mid обеих бирж (AsterDex cyan #22d3ee / Bybit orange #fb923c), connectNulls=false, тултип с ценами и именами бирж; контролы в шапке карточки: интервал (Select 3/5/10/30), Пауза/Пуск, бейдж ПАУЗА
- Фиксы по ходу: перезапуск dev-сервера (старый процесс держал премаегрированный Prisma-клиент без midA → tick 500 «Invalid spreadSample.create() invocation»)
- QA: ESLint 0, next build PASS; agent-browser: живые точкиgross/net и цен обеих бирж (ERA ~0.0792, SOL ~101.03), пороги вход/выход всегда в кадре, пауза замораживает тики (обновлено 16:06:59 → 16:06:59), пуск возобновляет, интервал 10 сек соблюдён, смена монеты ERA↔SOL сбрасывает график и подсаживает историю, маркер «выход» виден после цикла открыть→авто-закрыть по сигналу (SOL: вход +0.020% → выход +0.040%, net −2.10$ по демо-счёту с VWAP живого стакана, без отдельной модели слиппеджа — гистерезис штатно закрыл спред, уже сошедшийся ниже порога выхода)

Stage Summary:
- Реал-тайм графики работают: расхождение gross/net с порогами и отметками сделок + цена монеты по обеим биржам, обновление каждые 3/5/10/30 сек (выбирается), пауза для рассмотрения
- История спреда теперь с ценами: после перезапуска график цены подсаживается из БД вместе с расхождением
- Смена рабочей монеты корректно пересобирает графики (раньше была смесь точек разных монет)

---
Task ID: 7
Agent: Z.ai (main)
Task: Полный аудит кода (веб-терминал + Python-ядро) на баги и логические ошибки; исправление веб-багов.

Work Log:
- Прочитан весь TS: signal.ts, venues.ts, engine.ts, db.ts, все 7 API-роутов, terminal/monitor/settings-panel/positions-panel/export-dialog
- Прочитан Python: spread_signal.py (сверка формул порта — 1:1), run_spread_convergence.py, spread_watcher.py, demo_account.py, trading_mode.py, executor (demo-путь)
- Исправлено в вебе:
  1) engine.tick: exit открытой позиции считался по стаканам ТЕКУЩЕЙ пары настроек — при смене пары бирж после открытия позиции (aster↔bybit → binance↔okx) использовались чужие книги → ложные "выход по сигналу" и мусорный PnL; добавлен guard pairMatched (venueLong/venueShort позиции должны совпадать с настройкой)
  2) settings-panel: полный draft не синхронизировался с сервером → переключение ДЕМО/РЕАЛ в шапке + последующее «Сохранить настройки» молча откатывало режим; добавлена синхронизация draft.mode
  3) engine.tick: монета, убранная из watchlist при открытой позиции, выпадала из мониторинга (нет unrealized/авто-выхода); tick теперь сканирует union(watchlist, монеты открытых позиций)
  4) computeAccount: маржа = count×2×текущий tradeUsdPerPair вместо Σ2×tradeUsd каждой позиции (ломалось при смене объёма с открытыми позициями); исправлено
  5) terminal.loadState: /api/state без symbol-параметра отдавал сэмплы первой монеты списка + каждые 15 с перезаписывал живой график историей из БД; теперь ?symbol=активной + подсадка только в пустой график
  6) удаление активной монеты замораживало мониторинг — авто-переключение на первую доступную (useEffect)
  7) closePosition: предупреждение при exitShortfall (стакан не вмещает объём ноги — exit-цены оптимистичны), показ toast.warning при ручном закрытии
  8) чистка: мёртвый modeRef, неиспользуемый import Skeleton, log:['query'] у PrismaClient
- Зафиксировано БЕЗ изменений (решение за пользователем):
  A) нет кулдауна ре-входа после стоп-лосса (и CLI, и веб): после аварийного закрытия спред ещё шире → net_edge выше порога → немедленный перезаход; кандидат: reentryCooldownSec / блок ре-входа до схождения
  B) рассинхрон сайзинга: signal qty_base = tradeUsd/min(ask) (дешёвая биржа), executor base_amount = tradeUsd/max(long_px, short_px); CLI-demo пишет signal-qty, real — свою; выровнять на signal.qty_base_target
  C) spread_watcher._leg_qty_from_snapshot: startswith(base) — "SOL" матчит "SOLVUSDT"; неожиданный формат символа у биржи даёт qty=0 → «нога пропала» → аварийное закрытие уцелевшей ноги; нужен точный матч (sym==base или sym==base+quote) с аудитом форматов всех venue
  D) принятые упрощения (не баги): комиссии закрытия по текущему конфигу (не зафиксированные при входе); эквити в /api/state без unrealized (мигает между тиками, косметика)
- QA: ESLint 0, next build OK, Python 407/407, браузер-смоук: tick LIVE, графики живые, ошибок консоли нет

Stage Summary:
- Веб-терминал: 7 багов исправлено (2 логических средней тяжести — чужие стаканы для exit и откат режима при сохранении, 5 пограничных/UX)
- Python-ядро корректно (формулы, 9-шаговое исполнение, watcher, demo-учёт); 3 рекомендации к обсуждению: кулдаун после стоп-лосса, выравнивание сайзинга, строгий матч ног в leg-health

---
Task ID: 8
Agent: Z.ai (main)
Task: Исправление А/Б/В из аудита (Python-ядро) + скринер с реал-тайм графиками по всем монетам (веб).

Work Log:
- А (кулдаун ре-входа): run_spread_convergence.py — _emergency_close_ts() ищет в ledger последний закрытый stop_loss/max_hold по символу (stateless, closed_at/close_info); run_once читает reentryCooldownSec и пропускает entry с записью в журнал «reentry cooldown: Ns left». Обычные закрытия по схождению кулдаун НЕ включают. Ключ добавлен в оба шаблона конфигов (300с) + README_SPREAD_RU.md
- Б (сайзинг): spread_convergence_executor.py — новый resolve_base_amount(): приоритет signal.qty_base_target (тот размер, что видел пользователь в сигнале), fallback trade_usd/max(px) при отсутствии сигнала; лог provenance в logs
- В (матч ног): spread_watcher.py — _base_from_venue_symbol() нормализует символы бирж (SOLUSDT / SOL-USDT-SWAP / SOLUSDTSWAP / SOL.PERP / SOL → SOL; SOLVUSDT → SOLV — коллизия устранена), _leg_qty_from_snapshot матчит ТОЧНО по базе (quote из конфига + фолбэк USDT/USDC/USD), check_legs прокидывает quote
- Тесты: +9 в test_spread_convergence.py (кулдаун блокирует/истекает/не действует на convergence/выкл по умолчанию; сайзинг signal/fallback/zero; нормализатор форматов; коллизия SOLV даёт leg_missing_long; OKX-формат ок; missing_short регресс) — весь сьют 418/418
- Веб-паритет кулдауна: prisma BotSettings.reentryCooldownSec (default 300) + db push; serializeSettings/updateSettings (clamp 0..7d); tick: перед auto-open запрос последней закрытой stoploss/maxhold позиции по символу → блок с snap.action «ре-вход заблокирован кулдауном… ещё Nс»; поле в settings-panel; buildCliConfig отдаёт reentryCooldownSec в конфиг CLI
- Скринер: engine.tick пишет сэмплы (gross/net/midA/midB) для ВСЕХ сканируемых символов (prune 400/символ); /api/state без symbol → последние 90 сэмплов на каждую монету; terminal.tsx — histories (Record<string, ChartPoint[]>) с подсадкой из БД + живые тики по всем snapshot'ам, cap 120; новый screener-panel.tsx — сетка карточек (2-3 колонки): статус-точка+лейбл (ожидание/ВХОД/В ПОЗИЦИИ/ВЫХОД/НЕТ ДАННЫХ), net-бейдж, SVG-спарклайн расхождения (gross area + net, zero-line) и цены (обе биржи), mid-цены в футере, клик → selectSymbol; спарклайны чистый SVG (vectorEffect non-scaling-stroke) — 8×2 графиков без оверхеда recharts
- QA: pytest 418/418; ESLint 0; next build OK; браузер: скринер с WLD+SOL живой (спарклайны копятся с каждого тика), поле кулдауна в панели, state API отдаёт все монеты; dev-hydration warning — pre-existing (был и до задачи), prod-сборку не затрагивает

Stage Summary:
- Python: А/Б/В исправлены с тестами (418/418); поведение live-ядра: кулдаун после стоп-лосса (по умолчанию 300с в шаблонах), сайзинг = сигнальный, проверка ног без ложных срабатываний на похожие тикеры
- Веб: скринер с живыми графиками спреда и цены по всем монетам watchlist + кулдаун ре-входа как в CLI (настраивается в панели, экспортируется в конфиг)

---
Task ID: 9
Agent: Z.ai (main)
Task: WebSocket-котировки в реальном времени — живые стаканы с минимальной задержкой (market/ws_books.py).

Work Log:
- market/ws_books.py (новый, ~780 строк): процессный менеджер живых L2-стаканов. Один WS-коннект на биржу (все символы на одном сокете), daemon-поток на биржу; websockets.sync. BookState: словари price→qty + apply_snapshot/apply_delta (qty 0 = удаление), to_book() (bids desc / asks asc) — формат 1:1 с REST-стаканом
- Парсеры 6 бирж: bybit (orderbook.50 linear, snapshot/delta, u+1), binance/aster (combined /stream?streams=, @depth@100ms, U/u/pu-цепочка + REST-seed lastUpdateId), okx (books, snapshot/update, контракты × ctVal из futures_depth, континуити через prevSeqId — seqId глобальный счётчик с шагом >1), bitget (v2 books, snapshot/update, prevSeqId+seqId), hyperliquid (l2Book, полный снапшот на каждое сообщение, уровни {px,sz}). lighter/edgex/dydx — REST-фоллбек (WS-коннекторы не заявлены)
- Корректность данных: строгая проверка последовательностей (gap → gap-флаг → реконнект с серверным ре-снапшотом для bybit/okx/bitget); binance: строгий стрэддл-сидинг (U ≤ lastUpdateId+1 ≤ u), события старше снапшота из буфера сокета дренируются молча (без REST-шторма), разрыв pu-цепи мгновенно скрывает книгу (get_book → REST); aster: REST id-пространство отстаёт от WS (~10k) → STRICT_CHAIN=False — первое «новое» событие становится головой цепочки без применения дельты, периодический ре-сид 60с лечит дрейф
- Устойчивость: adaptive backoff на REST-ре-сиды (2с → ×2 → 30с, reset при успешной цепочке — не штормим забаненный/медленный REST); culling «мёртвых» инструментов (3 коротких коннекта без сообщений → символ в REST-фоллбек, здоровые символы того же сокета не страдают — случай несуществующей монеты на бирже); keepalive по требованиям биржи (bybit {"op":"ping"} 18с, okx/bitget текст "ping" 25с, HL {"method":"ping"} 45с); реконнект с экспоненциальным backoff (1с → 30с); REST-сбой не роняет сокет-цикл
- Интеграция: spread_signal.fetch_books — WS-книга первична, REST автоматический фоллбек (источник в entries: "source": "ws"/"rest"); books_fresh не изменён (WS-свежесть управляется самим потоком: wsMaxStaleSec 10с гейтит возраст последнего сообщения, тихий рынок ≠ устаревшая книга); entry_decision/exit_decision прокидывают quote_sources в сигнал; runner journal сохраняет quote_sources (_SIG_KEYS)
- Запуск: run_spread_convergence.main + spread_watcher.main — ws_books.ensure_started_for_cfg() каждый цикл (идемпотентно; watchlist + все открытые позиции — их биржи/монеты, включая позиции вне текущего watchlist), stop_all в finally; ensure_started_for_cfg отключает поток при quoteStream=false; запуск/остановка стрима печатается в баннере (quotes=ws|rest)
- Конфиг (шаблон + комментарии): "quoteStream": true, "wsMaxStaleSec": 10.0 — все параметры настраиваемые; requirements.txt: websockets>=12.0 (фоллбек на REST работает и без библиотеки)
- Тесты test_ws_books.py (28, без сокетов): snapshot/delta/удаление уровней, все 6 парсеров (цепочки, гэпы, pre-snapshot дельты, ctVal-скейлинг OKX, HL dict-уровни), stale-гейт, WsQuoteStream (get_book/stats/unsupported), fetch_books (WS-приоритет, REST-фоллбек, сбой REST), ensure_started_for_cfg (выкл/подписки watchlist/позиции из ledger), quote_sources в решениях
- Живая проверка (песочница): bybit/aster/bitget/okx WS = REST (drift 0%), по 90-250 сообщений за 25с, 1 коннект без разрывов; hyperliquid BTC/SOL по 20 уровней (DOOD у HL пуст — данные биржи); binance: WS-поток жив, REST 418 (бан IP песочницы — на локальной машине пользователя REST работает, adaptive backoff от построения); okx URL мигрирован на порт 443 (8443 устарел). Энд-ту-энд: entry_decision по DOOD aster↔bybit 3 цикла подряд sources=ws/ws, сигнал и net_edge по живым книгам
- Прогон: pytest 446/446 (418 + 28 новых); worklog обновлён

Stage Summary:
- Сигналы входа/выхода читают стаканы из памяти с задержкой обновления в миллисекунды вместо REST round-trip ~300-800мс на каждый цикл; 6 из 9 бирж на WS, остальные и любые сбои автоматически на REST
- Строгость данных не ослаблена: последовательности проверяются, любая неполность скрывает WS-книгу и уводит сигнал на REST; всё выключается одним флагом quoteStream=false

---
Task ID: 10
Agent: Z.ai (main)
Task: WebSocket-стаканы в веб-терминале — мини-сервис quotes-ws + живой оверлей сигнала + быстрый путь тика.

Work Log:
- Python фикс (ws_books.py): binance/aster при несинхронизированной книге буферизуют входящие depthUpdate (cap 300) и после REST-снапшота реплеят буфер — стрэддл-событие почти всегда уже в буфере, цепочка стартует с первой попытки (раньше гонка с фидом 100мс давала бесконечный resync у binance). _binance_event() вынесен отдельно (live + replay пути); все 28 тестов на месте + живой smoke: binance DOOD синхронизировался и совпал с REST
- mini-services/quotes-ws (bun, port 3030 socket.io / HTTP 3031): TS-порт логики ws_books.py — 6 бирж (bybit/binance/aster/okx/bitget/hyperliquid), один WS-коннект на биржу, BookState с проверкой последовательностей, буфер-реплей снапшота, culling битых инструментов, keepalive, реконнект с backoff. Публичные фиды, без ключей
- socket.io (path "/", Caddy XTransformPort=3030): refcounted подписки per (venue|base) на соединение, события books ~4 Гц (top-50 уровней) + статус раз в 3с; мгновенный снапшот новому подписчику; автоотписка и удаление зеркала при disconnect
- HTTP /books?venues=&bases= на отдельном порту 3031 (socket.io path "/" владеет всем 3030-м портом): книги <5с для движка Next.js; параметр ensure=1 — серверные подписки-«watchlist» без refcount (быстрый путь работает и без открытого браузера)
- Гонка фиксована: символ, добавленный на binance/aster ВО ВРЕМЯ handshake (ws ещё null), теперь тоже триггерит reconnect (loopPromise вместо this.ws) — иначе сокет открывался со старым URL без нового символа; needsReconsume сбрасывается после pump, не после connect
- src/lib/quotes-ws.ts: синглтон socket.io-клиента io("/?XTransformPort=3030"), зеркало книг + статусы, refcount-подписки с диффом, flush слушателей 250мс, freshness-гейт 10с; useLiveQuotes() хук (re-render ~4 Гц)
- engine.ts: fetchBooksAuto() — WS-книги из мини-сервиса первичны (таймаут 800мс, circuit-breaker 5с при лежащем сервисе), REST фоллбек; tick/openPosition/closePosition переведены на него; SymbolSnapshot.quoteSource = "ws"|"rest" (обе ноги WS)
- terminal.tsx: живой оверлей — computeEntrySignal/computeExitSignal по WS-книгам (та же математика, что на сервере) на каждую выдачу хука; position/action наследуются от тика; живой unrealized PnL по открытой позиции; график и истории скринера толкаются из WS ~1 Гц (между 3с тиками); mergedSnapshots для всех панелей
- monitor.tsx: бейдж «⚡ WS» / «REST», в шапке «WS-стаканы · N.N с назад»
- Верификация: lint 0/0; /api/tick отдаёт quoteSource=ws для aster↔bybit WLD и SOL; стабильность стаканов 30с (все OK, возраст 16-46мс); браузер через Caddy (:81): WS-бейдж, значения сигнала меняются каждые ~сек, золотой путь — открытие демо-позиции по WS-книгам → живой PnL → автозакрытие по WS-сигналу → маркер «выход» на графике; мобильный 375px без поломок; dev.log и quotes-ws.log чистые
- Запуск сервиса: cd mini-services/quotes-ws && bun run dev (порт 3030 + HTTP 3031, лог scripts/../../quotes-ws.log); деградация в REST полная — сервис можно не запускать, всё продолжает работать как раньше

Stage Summary:
- Веб-терминал видит рынок в реальном времени: сигнал, спред и PnL обновляются от WS-стаканов (~4 Гц), графики сэмплируются ~1 Гц между тиками; демо-движок открывает/закрывает позиции по тем же WS-книгам с REST-фоллбеком на каждый сбой
- Единый источник истины по данным: и Python-бот, и веб-терминал используют идентичную логику стаканов (снапшот+дельты+континуити), любая неполность автоматически уводит на REST

---
Task ID: 11
Agent: Z.ai (main)
Task: Ревью проекта (P0/P1) — безопасность live-исполнения Bybit/executor + веб-фиксы.

Work Log:
- Вердикт по ревью: P0-претензии к Bybit-адаптеру и executor подтверждены кодом (reduceOnly отсутствовал, exec_qty/order_status подставлялись), P1 по вебу (stop-loss по входному сигналу вместо exit-спреда) подтверждены. Часть пунктов ревью уже была реализована ранее (атомарная запись ledger, гистерезис, depth-check, rollback-ветки, WS-стаканы с sequence-валидацией)
- venues/bybit.py: place_futures_order переписан — reduceOnly=true для close_long/close_short + positionIdx=0 (one-way); _await_futures_fill() опрашивает /v5/order/realtime до терминального статуса (Filled/PartiallyFilledCanceled/Rejected/Cancelled) и возвращает РЕАЛЬНЫЕ cumExecQty/avgPrice/cumExecFee/order_status; частичный fill → status="partial"; незатерминальный после поллинга → ok=False + order_status="unknown" (никогда не "filled"); сбой submit → запрос по orderLinkId (таймаут ≠ rejection); initialize_futures_symbol логирует ошибки в stderr вместо молчаливого глотания
- venues/aster.py: подтверждение fill — поллинг /fapi/v1/order по origClientOrderId до терминала (NEW/PARTIALLY_FILLED при наличии executedQty ускоряют выход), tri-state status (filled/partial), reduceOnly уже был
- venues/bitget.py: исправлен ИНВАЛИДНЫЙ side ("open_long" в API-теле → buy/sell по маппингу), reduceOnly=true для close, fill из order/detail (fillQuantity/fillPrice/status) с ретраями, tri-state
- cross_venue_executor.py: _fill_state() — три-состояние (filled/partial/failed) поверх _filled
- spread_convergence_executor.py: _verify_leg_qty() — фактический объём ноги из positions API (0.0 = верифицированный flat, None = неизвестно), _sym_is_base() (WLDUSDT/WLD-USDT-SWAP/WLD без prefix-коллизий), _verified_rollback_leg() (ордер + независимая проверка позиции; unknown → UNKNOWN + notify, остаток → NAKED + notify); OPEN: failed-ответ первой ноги разрешается через positions API (таймаут ≠ rejected), price protection (maxFillDeviationPct=0.5: fill хуже worst-price сигнала → rollback; при проскальзывании — перерасчёт hedge-спреда по ТЕКУЩЕМУ стакану короткой ноги, отрицательный gross → rollback), partial short → запись реальных ног + verified rebalance; CLOSE: верификация ног ДО ордеров (уже flat → self-heal ledger без doomed reduce-only), закрытие по ФАКТИЧЕСКИМ размерам ног, post-close верификация — _mark_closed ТОЛЬКО при подтверждённом flat обеих бирж (verified=true), частичный close → ledger остаётся открыт с фактическими ногами (partial/skewed), naked → генерализованный re-hedge (открытие противоположной ноги) с верификацией, close при недоступной верификации ОТКЛОНЁН (fail-closed, state=close_unverified); _reconcile верифицирует rebalance и обновляет ledger фактическими объёмами + передаёт инжектированные venue-объекты (раньше создавал новые адаптеры из конфига)
- run_spread_convergence.py: символ с open, закончившимся naked/unknown, блокируется для повторных входов (_OPEN_BLOCKED + notify) — никогда не доливать ордера поверх возможной живой позиции
- Веб (P1): engine.ts stop-loss теперь по exit.exitSpreadPct позиции (а не по gross спреду входного сигнала), closePosition берёт стаканы по ПАРЕ ПОЗИЦИИ (venueLong/venueShort), а не по текущим настройкам; terminal.tsx оверлей — паритетный stop-loss по exit-спреду
- P1 свежесть REST: futures_depth отдаёт ts биржи для aster (E) и bybit (result.ts), spread_signal.fetch_books прокидывает exchange_ts, books_fresh проверяет ОБА часа (получение + публикация биржи) — кэшированный/задержавшийся снапшот не пройдёт как свежий
- Доки: шаблон конфига и README_SPREAD_RU.md — устранена двусмысленность entryThresholdPct (это порог ЧИСТОЙ прибыли после издержек, не сырой спред), stop-loss описан через выходной спред, добавлен maxFillDeviationPct
- mini-services/quotes-ws: фикс самозаживления — повторно запрошенный символ снимает culling (временный сбой биржи больше не отключает символ навсегда)
- Тесты: tests/test_spread_executor_safety.py (21): reduceOnly bodies bybit/aster/bitget, реальный exec_qty≠запрошенный, partial→"partial", Rejected→fail, незатерминальный→unknown, submit-timeout→orderLinkId-резолв, verified close, close refused при недоступной верификации (fail-closed, 0 ордеров), partial close держит позицию с фактическими ногами, re-hedge по нетто-стороне с верификацией, already-flat self-heal без ордеров, price protection rollback, late-fill резолв через positions API, unknown-состояние без слепого rollback, partial short + verified rebalance trim. Прогон: 467 passed (446 + 21 новых); compileall OK; ESLint 0; браузер: WS-стаканы живые, ошибок нет

Stage Summary:
- Блокирующие P0 из ревью закрыты: Bybit больше не считает HTTP-accept = fill, закрытия идут с reduceOnly, частичные исполнения видны как partial и проходят reconciliation через positions API; ledger закрывается только по верифицированному flat обеих бирж; rollback требует независимого подтверждения; первая нога защищена price protection (worst-price + перерасчёт hedge-спреда)
- Честные ограничения (не сделано из ревью, Этап 2-3): funding не прогнозируется (ручной буфер), ledger JSON а не SQLite, нет private user streams (fills поллингом), нет kill-switch команды/полной state machine — до реальных денег сверх минимальных нужно Этап 2/3 и testnet

---
Task ID: 7
Agent: Z.ai (main)
Task: Графическая оболочка — выбор монет (каталог), размер позиции + плечо, до 6 одновременных позиций (3 монеты × 2 ноги), аудит багов фронта.

Work Log:
- prisma/schema.prisma: BotSettings.leverage (Float, default 1) + BotSettings.maxOpenPairs (Int, default 3, паритет с maxConcurrentPairs CLI-бота); Position.leverage (плечо на момент открытия); db:push
- engine.ts: глобальный лимит одновременных спред-пар в openPosition() и в auto-open тика (кап молчит в steady-state, чтобы не спамить тостами); маржа пары = 2×объём/плечо (pairMargin) — marginLocked и unrealizedPct теперь от залога позиции с ЕЁ плечом (не текущей настройкой); serializeSettings/updateSettings: leverage 1..25, maxOpenPairs 1..8; buildCliConfig: maxConcurrentPairs = s.maxOpenPairs (было Math.max(1, symbols.length)) + информационный leverage
- api/symbols/route.ts (новый): каталог монет — пересечение перпетуалов пары бирж (aster/bybit/binance/bitget/okx/hyperliquid, публичные 24h-тикеры), сортировка по min(объём), кэш 10 мин, частичный отказ при падении одной биржи
- symbols-dialog.tsx (новый): диалог «Каталог монет» — поиск по тикеру, объём 24ч, суточный % обеих бирж, добавление в один клик, «в списке»/disabled
- num-field.tsx (новый): NumField с draft-or-external паттерном — фикс бага «прилипания к нулю» при стирании в числовых полях
- settings-panel.tsx: кнопка каталога в watchlist; поля Плечо + Макс. одновременных пар с подсказкой «1 пара = лонг+шорт = 2 биржевые позиции → до 6 позиций (по 3 монетам)»; draft-синхронизация: серверные изменения применяются к панели при чистом черновике, при dirty — только mode (фикс рассинхрона quick-контрол ↔ панель)
- monitor.tsx: блок «Размер / плечо» прямо в мониторе (объём ноги, плечо, маржа пары ≈ 2×объём/плечо; сохранение сразу); понятные тултипы кнопки открытия
- terminal.tsx: quickSettings PUT /api/settings; мгновенный loadState() после ручного open/close И при расхождении account.openCount на тике (движок сам открыл/закрыл — UI узнаёт за тик, не за 15 с); liveOverlay PnL% от маржи с плечом позиции
- positions-panel.tsx: строки «слоты пар: X/N · биржевых позиций: 2X/2N», в позиции «1000$ × 1x»
- terminal-types.ts: leverage/maxOpenPairs в TerminalSettings, leverage в PositionRow, SymbolCatalogItem/Response

QA (agent-browser): каталог загрузил 300 пар aster×bybit (DOOD/ERA в списке), поиск+добавление DOOD одним кликом; quick-плечо 5 → сервер 5 → панель 5, маржа $2000→$400; цикл открыть→авто-закрытие по сигналу (вход 0.086% < порога выхода 0.2% — корректно); глобальный лимит: maxOpenPairs=1 → вторая пара отклонена «Достигнут лимит…»; экспорт конфига: maxConcurrentPairs=3, leverage=1; мобильная вёрстка 390px ок; hydration-error на чистой загрузке отсутствует (был артефактом HMR); lint чист, 0 ошибок консоли, 0 500-х в dev.log. Демо-счёт сброшен после тестов, настройки восстановлены (exit 0.2, maxOpenPairs 3, leverage 1).

---
Task ID: 12
Agent: Z.ai (main)
Task: Глубокое ревью (PDF, 2026-10-29) — аудит внедрения правок, завершение оставшихся фиксов.

Work Log:
- Найдено и прочитано ревью полностью: upload/«Глубокое ревью обновлённого проекта spread-convergence bot.pdf» (22 стр.): P0.1–P0.4, P1.1–P1.7, §7 веб, §8 бэктест, §10 фазы A–D, §11 release gates, §13 гигиена
- Аудит показал: предыдущая сессия уже внедрила Фазу A (пп.1–7) и Фазу B (intent journal + recovery, strategy_lock, reconcile startup+периодический) и веб-фиксы 7.2/7.3/7.4/7.5 — тесты test_phase_a_safety.py (30) + test_phase_b_reliability.py покрывают каждый пункт ссылками на ревью; полный pytest собирался и проходил (534)
- ДОДЕЛАНО (оставшийся пробел Фазы A-2): run_cash_and_carry.py — legacy cash-and-carry контур слал реальные spot+фьючерс ордера БЕЗ allowlist-гейта (дефолт binance); добавлен assert_live_ready_venues([venue_type]) в run_cycle при dry_run=False — та же модель, что у spread-convergence; demo не затронут; override FARB_ALLOW_UNSAFE_VENUES_LIVE=1 сохранён
- Тесты: +5 в test_phase_a_safety.py (§10): binance/okx/hyperliquid REAL → SystemExit; bybit REAL → проходит гейт (sentinel killed-state); demo binance → без гейта; оператор-override работает. Прогон: 539 passed (534+5)
- Гигиена репо (§13): в КОРНЕВОМ репо .env и db/custom.db оказались ЗАСЛЕЖЕНЫ git'ом (правило .env* добавлено позже файлов — ревью прямо предупреждало «не считать .gitignore доказательством»); git rm --cached оба, /db/ добавлен в .gitignore; секретов не было (только DATABASE_URL) — отзыв ключей не требуется; upstream .gitignore уже покрывает data/ (ledger'ы, journal'ы, *.jsonl)
- Release gates (§11) прогнаны: pytest 539/539, compileall OK, ESLint 0, next build PASS

Stage Summary:
- Все пункты Фазы A ревью закрыты и покрыты тестами: allowlist только aster/bybit/bitget для real-ордеров во ВСЕХ контурах (spread-convergence, legacy pure-futures — полный блок, cash-and-carry — новый гейт); P1.1 ok=False при naked/skewed/unknown; P1.5 Bitget reduceOnly через реальный execute_trades; P1.6 ошибки position API ≠ flat
- Фаза B в рабочем объёме: durable intent journal с детерминированными client_oid + recovery по старту, межпроцессный лок на symbol, source-of-truth reconciliation (hedged/skewed/naked/flat-self-heal/unverified) в runner и watcher
- Отложено осознанно (не «фиксы», а следующая фаза ревью): единый OrderResult dataclass и типизированные состояния (B-1/B-7), операционка Фазы C (systemd/healthcheck/metrics), исследовательская Фаза D (walk-forward, out-of-sample, execution-failure simulation) — allowlist уже закрывает практический риск непроверенных адаптеров

---
Task ID: 13
Agent: Z.ai (main)
Task: Второе ревью («Единый технический отчёт по доработке», v3, 2026-10-29) — P0.1/P0.2 + Фаза A: периметр безопасности.

Work Log:
- Прочитан отчёт полностью (upload/, ~20 стр.). Аудит показал: сигнальный слой, intent journal, локи, reconciliation, None-семантика адаптеров уже на месте (Фазы A/B ревью #1); в новом отчёте критичны P0.1 (обход legacy live) и P0.2 (override), плюс конкретика §5.2/§6.1/§6.4/§7.1
- P0.1 (обход legacy live): гейты assert_not_real_mode поставлены ВНУТРИ open_pure_futures_pair (до конструирования venue) и close_pure_futures_pair (после резолва dry_run из записи, до сетевых вызовов) — теперь никакой CLI/скрипт/рефакторинг не минует защиту; close_pure_futures_leg НЕ гейтится (им пользуется новый watcher в real mode для emergency close одной ноги)
- cli/pure_futures_trade.py: --live (open и close) отклоняется до вызова executor'а с exit code 3 и подсказкой перейти на spread-convergence; докстринг переписан (DEMO-ONLY)
- P0.2 (unsafe override): live_venue_override_enabled() хардненинг — при FARB_ENV=production SystemExit (fail-closed), в dev/staging — CRITICAL-алерт в stderr (once per process); deployment_env() читает FARB_ENV (default development)
- §6.4 (single-symbol bug): normalize_symbols() в reconcile.py (строка/список/None/mixed-casing → чистый список upper); detect_orphans переведён на него — symbol:"ERAUSDT" больше не итерируется посимвольно (раньше давал ложные orphan-алерты на полностью обеспеченные позиции)
- §6.1 (лок вокруг reconciliation): reconcile_real_positions берёт per-symbol execution_lock на каждую позицию; LockBusy → finding outcome=reconciliation_busy, skipped, ledger НЕ трогается (не может перезаписать ledger посреди open/close по устаревшему снапшоту); тело вынесено в _reconcile_one() под локом
- §5.2 (None≠[]): if positions is None → return None добавлен в _verify_leg_qty (spread_convergence_executor), _venue_position_qty (intent_journal), _verify_leg_qty + _leg_qty_from_venue (pure_futures_executor), detect_orphans: rows None → venue пропускается (safe-направление: пропущенный алерт, а не ложное all-clear)
- §7.1 (grace window): recover_pending_intents переписан на лестницу 0/1/3/10с (RECOVERY_GRACE_LADDER_SEC) — оба проба на каждой попытке; терминальные исходы: ордер найден → filled/partial/failed; позиция есть → position_exists; ордер-запрос авторитетно «нет ордера» → clean; оба проба недоступны всё окно → PENDING + алерт; позиции flat БЕЗ авторитетного order query → resolve manual_review + CRITICAL-алерт (больше нельзя объявить clean по одному flat-ответу positions API)
- Тесты: +12 (phase A §11: блок прямых open/close, close-demo проходит гейт, CLI --live = 3, override запрещён в production + CRITICAL в dev, normalize_symbols 8 кейсов, orphan на строковом symbol, reconcile busy-skip с нетронутым ledger, None→unknown во всех 4 хелперах; phase B: manual_review после лестницы с проверкой слипов 1/3/10, ретрай после транзиентного сбоя проб)
- Фикстуры: test_pure_futures_executor.py и test_hyperliquid_integration.py — autouse _legacy_mechanics_guard_off (unit-тесты механики на FakeVenue отключают гейт на уровне фикстуры; сам гейт покрыт тестами phase A)
- Доки: README_SPREAD_RU.md — новая секция «Периметр безопасности»: таблица контуров (spread-convergence real на allowlist; legacy pure-futures demo-only; cash-and-carry demo-only вне allowlist), политика override, инварианты (гейты внутри executor'ов, intent journal, локи, reconciliation)
- Start-скрипты (start.sh/start.ps1) проверены — legacy live path в production-запуске отсутствует
- Прогон: pytest 551 passed (539+12), compileall OK, ESLint 0, next build OK

Stage Summary:
- Периметр безопасности ревью #2 закрыт: все обходные legacy live-входы заблокированы на уровне executor'а (launcher/CLI/прямой вызов), override выгнан из production с критическим алертом, reconciliation сериализован с order lifecycle одним локом, None никогда не превращается в verified flat (5 хелперов), строковый single-symbol конфиг больше не ядовит, recovery не объявляет clean без order-level доказательства
- Осознанно отложено (крупные фазы отчёта, не «фиксы периметра»): Phase C (OrderResult dataclass + contract tests + testnet-валидация Binance/OKX + DEX order query), Phase D (риск-движок с лимитами notional/loss/latency + circuit breakers + kill switch CLI), Phase E (SQLite/PostgreSQL persistence + event sourcing + метрики), Phase F (shadow mode, walk-forward, execution-failure simulation) — рекомендованный отчётом порядок: micro-live только после этих фаз

---
Task ID: 14
Agent: Z.ai (main)
Task: Фазы C/D (Единый технический отчёт v3) — реализация восстановлена из утерянной сессии, полный аудит свежим взглядом, устранение находок, хвосты C/D.

Work Log:
- Контекст предыдущей сессии потерян (чат недоступен), восстановлен из архива workspace + shared-ссылки: реализация Фаз C/D уже была в коде (core/order_result.py, core/risk_engine.py, core/kill_switch.py, cli/botctl.py, интеграции в runner/watcher/executor, 551→607 тестов), но без worklog-записи — эта запись закрывает пробел
- Release gates перепроверены на распакованном архиве: pytest 607/607, compileall OK, ESLint 0 (после bun install --frozen-lockfile), next build PASS
- Аудит Фаз C/D свежим взглядом (8 находок, все устранены в этой же задаче):
  1. HIGH: исходы recovery position_exists/manual_review НЕ блокировали повторный вход по символу (§6.3 пробел): _OPEN_BLOCKED только in-memory, теряется при рестарте; новый position_id → новый client_oid → реальные ордера поверх неразобранной позиции на бирже. Фикс: intent_journal.adverse_intents() (резолвнутые adverse-исходы до операторского подтверждения) + гейт 4b в pre_trade_check (блок входа по символу) + botctl clear-intents (--confirm, [--base]) для операторского сброса + adverse-блокировки в botctl status
  2. HIGH: unresolved-состояния ledger (naked/skewed/legs_unverified) не блокировали входы в pre_trade_check (§8.1 «отсутствие orphan/naked/skewed» не был enforced, botctl только показывал). Фикс: гейт 2b — ЛЮБОЕ unresolved-состояние блокирует все новые входы (§6.3 «entries blocked by ANY unresolved state»)
  3. MEDIUM-HIGH: cli/spread_trade.py open шёл МИМО risk engine (включая kill switch) — §13.3 требует «kill switch блокирует entry во всех process paths». Фикс: cmd_open прогоняет pre_trade_check; --force снимает только порог входа, не гейты; докстринг обновлён
  4. MEDIUM: order-level UNKNOWN (потерянный ответ ордера) не питал брейкер API-ошибок — cycle-level обработчики его никогда не видят (адаптер глотает). Фикс: _exec_with_intent зовёт note_api_error на UNKNOWN и REJECTED (исходниках §8.3)
  5. LOW-MEDIUM: kill_switch._read был fail-open на нечитаемом/битом файле (молча «не остановлено»). Фикс: FileNotFoundError → не остановлено; прочие ошибки чтения/парсинга → синтетический HALT (fail-closed); halt() идемпотентен по СУЩЕСТВОВАНИЮ файла (реальный halt перезаписывает битый файл); resume не архивирует синтетику; тест переписан
  6. LOW: margin-проверка executor'а fail-open при ошибке API (документированный trade-off доступности); компенсируется новой опциональной fail-closed пробой движка (п.8)
  7. LOW: apiErrorWindowSec не был конфигурируемым → добавлен в limits_from_cfg
  8. INFO: RMW-гонка breaker-state файла (runner+watcher) принята дизайном (~1 запись/мин, недоучёт одной ошибки не критичен при пороге 20); trigger_kill_switch в run_cash_and_carry — несвязанный legacy NAV-unwind (только коллизия имени); DEX-адаптеры без query_futures_order_by_client → recovery уходит в manual_review (safe-направление, задокументировано)
- Хвосты Фазы D (§8: «notional/margin/loss/latency/slippage limits» — не хватало latency и margin):
  - latency-лимит: гейт 4c — сигнал старше maxSignalAgeSec (default 15с) отклоняется; runner штампует sig_ts при вычислении сигнала (защита от торговли по протухшему сигналу после длинного скана watchlist); freshness самих котировок остаётся в books_fresh
  - margin-лимит: гейт 4d — опциональная caller-supplied margin-проба (riskManagement.marginCheck + marginReserveBufferPct, требуемое = trade_usd × (1+reserve) на каждую площадку); движок остаётся офлайн (пробу передаёт runner), ошибка/None/NaN пробы = fail-closed; runner строит пробу лениво с кэшем адаптеров
  - maxSignalAgeSec/marginCheck/marginReserveBufferPct/apiErrorWindowSec — новые ключи riskManagement с документированными дефолтами
- Тесты: +6 (unresolved-state блок; adverse-intent блок только своего символа; journal-roundtrip adverse_intents/clear_intent на tmp-журнале, двойной clear = no-op; signal-age fresh/stale/no-ts; margin-проба ok/low/None/NaN/exception/disabled; парсинг новых лимитов) + переписан тест kill-switch на fail-closed семантику. Прогон: pytest 613 passed (607+6), compileall OK
- Доки: README_SPREAD_RU.md — новая секция «Risk engine и kill switch (Фазы C/D)»: контракт OrderResult (инвариант submit-acceptance ≠ FILLED), полный список гейтов pre_trade_check с ключами конфига, botctl halt/resume/status/clear-intents с семантикой §13.3 и fail-closed чтением
- Переносимость: e2e_dryrun_final_params.py — захардкоженный путь старой песочницы /home/z/my-project/funding-arb-upstream заменён на ROOT от __file__ (скрипт снова запускается из любого клона репо)
- Отмечено для Фаз E/F: DEX-адаптеры без order query по client_oid (hyperliquid/edgex/lighter/dydx) — recovery для них ограничен manual_review; §13.2 метрики (signal-to-submit, submit-to-fill, hedge latency и др.) — следующий шаг (Phase E)

Stage Summary:
- Фазы C/D закрыты полностью (включая acceptance отчёта): каждый entry проходит risk engine (runner И ручной CLI), движок учитывает реальные позиции (fail-closed на нечитаемом ledger + optional margin probe), kill switch блокирует входы во всех process paths и fail-closed на нечитаемом файле, emergency close остаётся доступным (watcher гейт не спрашивает), лимиты notional/margin/loss/latency/slippage + circuit breakers (unknown, API-errors, daily loss, adverse recovery) — всё покрыто тестами (613)
- Риски «свежего взгляда» устранены до наращивания функционала: §6.3 теперь enforced (unresolved states + adverse recovery outcomes), обход ручного CLI закрыт, брейкер API-ошибок видит потерянные ордера
- Next: Phase E (SQLite persistence, event journal, §13.2 метрики — botctl status как заготовка дашборда), Phase F (shadow mode, walk-forward 2–4 нед × 3–5 монет с замороженными параметрами, подготовка micro-live); testnet-валидация Binance/OKX требует живых testnet-ключей от оператора

---
Task ID: 15
Agent: Z.ai (main)
Task: Фаза E (SQLite persistence + event journal + метрики) и Фаза F (shadow mode, заморозка параметров, walk-forward, failure simulation, micro-live gates) — отчёт v3.

Work Log:
- Phase E (§12/§13.1/§13.2, single-host pilot → SQLite по рекомендации отчёта): core/persistence.py — зеркало с таблицами events/intents/orders/positions (WAL, busy_timeout), JSONL остаётся источником истины для recovery; всё best-effort («observability must never break trading»)
- UNIQUE(client_oid) в таблице intents: дубликат client id физически невозможен; нарушение → IntegrityError перехватывается, первая запись не трогается, событие duplicate_client_oid с existing_intent в аудит (INSERT OR REPLACE молча удалял бы первую строку — найдено тестом и заменено на UPDATE-переходы / INSERT-новых)
- Хуки событий §13.1: intent_journal (intent_created/submitted_unknown/resolved/cleared), kill_switch (enabled/disabled), executor (orders-строки с sig_ts, rollback_started/verified/failed), reconcile (reconciliation_started/mismatch), detect_orphans (orphan_detected), ledger-примитивы pure_futures_executor (position_opened/updated/closed + upsert позиции)
- Метрики §13.2 (SQL по зеркалу): partial/unknown ratios, p50/p95 signal→submit (sig_ts через json_extract; CAST AS INTEGER резал дробную секунду — до 1000мс джиттера, найдено тестом и исправлено умножением до каста), submit→fill (exchange_ts − ts), first-leg→hedge (open_short.ts − open_long.ts per position), rollback success ratio, reconciliation mismatch rate, realized net PnL (demo exact / real estimator); botctl metrics — новый дашборд
- botctl status синкает positions-зеркало (ремонтный путь); conftest._isolated_runtime_state — autouse изоляция ВСЕХ runtime-файлов (killswitch, breaker state, SQLite, intents journal) на tmp для каждого теста: прогон тестов больше не пишет в операторские счётчики (раньше новая note_api_error в executor копила ошибки в реальном risk_state.json и брейкер блокировал входы в соседних тестах — найдено по падению 6 runner-тестов)
- Phase F (§14/§15/§17): core/param_freeze.py — заморозка spreadConvergence+riskManagement (sha256, цепочка previous_hash при re-freeze); shadow_runner.py — режим «реальные стаканы, ноль ордеров»: виртуальные входы/выходы в отдельный ledger positions.shadow.json, метки книги (MFE/MAE материал), shadow-журнал, события shadow_entry/exit, отказ при отсутствии/несовпадении заморозки (exit 3); cli/shadow_report.py — win rate, net paper PnL, MFE/MAE спреда по меткам, вердикт PASS/WEAK/FAIL; backtest/walk_forward.py — train 60/val 20/OOS 20 поверх существующего run_backtest: грид ТОЛЬКО на train, верификация победителя на validation, финальная статистика на out-of-sample, sharpe decay + вердикт обобщаемости; botctl freeze-params и botctl micro-live-gates (§17 offline-часть: unresolved intents/позиции, заморозка, лимиты, ≥10 закрытий shadow с net PnL>0 и win≥50%; testnet/trade-only/IP — ручной чеклист)
- tests/e2e_failure_simulation.py — §15.2 сценарии на реальном executor с ScriptVenue: partial first leg → trim rebalance → hedged (trim РЕЖЕТ большую ногу, не увеличивает), timeout после acceptance → abort без hedge + intent PENDING, reject второй ноги → verified rollback, отказ rollback → NAKED, отказ биржи при close → fail-closed unknown (позиция открыта), неаverified close → позиция не считается закрытой. 6/6; fetch_books заглушен (иначе живой стакан bybit делал сценарий недетерминированным)
- Тесты: +8 (Phase E: schema/events, UNIQUE client_oid, полный lifecycle mirror, латентности/ратио, rollback/reconciliation, net PnL, sync-ремонт зеркала, never-raises; Phase F: freeze roundtrip+chain, отказ без заморозки, shadow entry→exit с PnL-математикой, max_hold close, report MFE/MAE, walk-forward guard+split). Прогон: pytest 627 passed, compileall OK
- Баг по ходу: shadow_cycle имел дефолт-аргумент ledger_path=SHADOW_LEDGER (захват при определении) — monkeypatch не работал, тесты писали в реальный ledger; переведён на call-time резолв (как _journal_file), загрязнённый runtime-состояние очищен

Stage Summary:
- Все фазы отчёта v3 (A–F) закрыты в коде: 627 тестов, compileall OK; недоступное offline — честно помечено: testnet-репетиция Binance/OKX и trade-only/IP ключи требуют живых ключей оператора (ручной чеклист в botctl micro-live-gates), micro-live запуск — операторское действие
- Конвейер валидации готов: freeze → shadow (2–4 нед, 3–5 монет по плану отчёта) → shadow_report → walk_forward на собранных снапшотах → micro-live gates → micro-live; каждый шаг с количественным вердиктом, растяжение размера — только по фактической статистике

---
Task ID: 16
Agent: Z.ai (main)
Task: Продолжение после Фаз E/F — операционка (§13.3 alert, systemd, healthcheck), интеграционная верификация E2E.

Work Log:
- §13.3 пробел закрыт: `halt` обязан отправлять critical alert — botctl cmd_halt теперь шлёт KILL SWITCH ACTIVE через send_notification (Telegram при настроенных ключах, всегда видимый stderr), dedup-окно гасит повторы идемпотентного halt; тест test_halt_sends_critical_alert
- Операционка Фазы C (отложенная ещё в Task 12) закрыта: scripts/deploy/ — systemd-юниты farb-spread.service (раннер) / farb-spread-watcher.service (watcher-only) / farb-healthcheck.{service,timer} (проба каждые 2 мин), deploy/README.md с инструкцией и замечанием о keyring/systemd-creds
- deploy/healthcheck.py — офлайн-проба (без обращений к биржам): свежесть journal (max(interval×3, 90с)), kill switch (ACTIVE виден, не ошибка), unresolved-состояния ledger, pending/adverse intents, SQLite-зеркало; коды 0/1/2 HEALTHY/UNHEALTHY/DEGRADED, --json для мониторинга
- Баг найден и исправлен: раннер штампует journal в фиксированной UTC+8 БЕЗ суффикса офсета — healthcheck парсил как локальное время, возраст цикла уезжал на 8 часов (отрицательный возраст молча считался здоровым → теперь 0 <= age <= limit и парсинг с явным +8); тесты на все вердикты: healthy/stale/missing/degraded + kill switch active visible
- Интеграционная верификация: tests/e2e_dryrun_final_params.py прогнан на ЖИВЫХ стаканах (WS aster+bybit, demo, изолированный ledger) — E2E OK: entry scan → risk gate → demo open → convergence close → reopen → pre_funding_close; весь контур Фаз A–F работает end-to-end
- DEX-адаптеры (hyperliquid/edgex/dydx): подтверждено, что client_oid вообще не передаётся на биржу (у lighter свой timestamp-based client_order_index) — order query по client id для них требует live-API работ с testnet-верификацией, вне offline-скоупа; fail-safe путь (manual_review) задокументирован в intent journal (§7.1)
- Загрязнение runtime-состояния от тестов/e2e чистится перед архивом (state.db, risk_state.json, e2e-артефакты)

Stage Summary:
- Все требования отчёта v3, проверяемые offline, закрыты: 633 теста (627+6 deploy), compileall OK, ESLint 0, next build PASS, интеграционный E2E на живых стаканах зелёный
- Для оператора остаются только живые шаги: testnet-репетиция Binance/OKX (ключи), trade-only ключи + IP-ограничения, заморозка параметров → shadow-период (2–4 нед × 3–5 монет) → walk-forward на собранной истории → botctl micro-live-gates → micro-live

---
Task ID: 17
Agent: Z.ai (main)
Task: Дорожная карта улучшений → реализовано: метрики §13.2 (funding PnL, fee deviation, stale-book rate), три недостающих алерта §13.3, юнит сборщика снапшотов, гейты качества в CI.

Work Log:
- **core/funding_pnl.py** (нов): оценка funding PnL закрытых позиций по ПУБЛИЧНОЙ истории ставок (bybit /v5/market/funding/history, aster /fapi/v1/fundingRate — без ключей), аппроксимация нотациала по ценам входа (документирована); per settlement: rate×(V_short−V_long); недерживаемые venue'ы собираются в "unsupported", не угадываются; кэш (venue,base) 30 мин; интегрировано в `botctl metrics` (+ --config для quote)
- **fee deviation** в compute_metrics: фактические комиссии из orders.fee (реальные fill'ы, venue-commissioned) против оценки taker-ставка×нотационал из core/fee_providers; появляется только с реальными fill'ами; `botctl metrics` печатает ratio и ⚠ при >25% превышения
- **stale-book rate**: счётчик fresh/stale в market/spread_signal.books_fresh (обёртка impl+counter, atomic write в data/book_freshness.json, redirect в conftest); `botctl metrics` печатает долю отказов из-за устаревших стаканов
- **Алерты §13.3 закрыты до конца**: adverse outcome intent'а теперь пушит уведомление прямо из resolve_intent (position_exists/manual_review → оператор не узнает о блокировке из status); fail-closed synthetic halt в kill_switch._read шлёт "KILL SWITCH FILE UNREADABLE" (стабильное сообщение для dedup); healthcheck UNHEALTHY пушит список проваленных проверок (--no-notify для ручных запусков); таблица «кто и когда пушит» в deploy/README.md
- Попутная находка ruff: **venues/aster.py не записывал slippage в detail** ордера (считал и терял) — bybit пишет "slippage" в тот же dict; восстановлено (поле нужно и для метрики slippage §13.2)
- Ещё 7 находок ruff (F841, всё до-задачи): мёртвые переменные в funding_providers/orchestrate_funding/pure_futures_watcher/binance/dydx/test_trading_modes/botctl убраны; ruff check --select E9,F63,F7,F82,F841,B006 = 0 находок
- **deploy/systemd/farb-snapshot-collector.service**: юнит сбора funding-снапшотов (scan_pure_futures_spreads --watch 5 --venues aster,bybit → data/pure_futures_spreads.jsonl) — данные walk-forward; в README помечен «запускать как можно раньше, история копится только реальным временем»
- **CI усилен** (.github/workflows/ci.yml): +ruff (E9,F63,F7,F82,F841,B006 — политика нуля находок) и +pytest-cov (coverage core/execution/cli/market, report term-missing); локально проверено: ruff чист, coverage ~52% TOTAL, spread_signal 88%, ws_books 69%
- README_SPREAD_RU.md: секции «Метрики §13.2» и «Алерты §13.3» с описанием всех источников данных

Stage Summary:
- Отчёт v3 §13.2/§13.3 закрыты полностью в offline-доступной части: 647 тестов (+14: funding PnL знаки/окно/кэш/unsupported, fee deviation из зеркала, stale-счётчик, 3 алерта, healthcheck push/no-notify/healthy-silent), compileall OK, ruff 0, ESLint OK, next build OK
- Оператору: запустить farb-snapshot-collector.service на сервере (единственный пункт, который нельзя сделать в коде — время сбора), далее прежний путь: testnet-ключи → заморозка → shadow → walk-forward → micro-live-gates

Task ID: 18
Agent: Z.ai (main)
Task: Бэклог улучшений: A1/A3 разобраны по фактам и сняты с обоснованием, A2/B2/B3/B1 реализованы — Telegram-секция в шаблон, coverage-скоуп legacy, maker-вход (§maker) для тонких книг, coverage активного контура до 99%, 800 тестов.

Work Log:
- A1 (marginCheck в bybit real-ордера) — СНЯТ по фактам: в текущих Bybit V5 /v5/order/create параметра marginCheck НЕТ (сверено с bybit-exchange.github.io/docs/v5/order/create-order: 30+ параметров, marginCheck отсутствует); недокументированный параметр биржа молча проигнорирует = ложная безопасность. Защита маржи уже на движке: Gate 4d (riskManagement.marginCheck + marginReserveBufferPct, fail-closed, тесты test_risk_engine.py). download/readiness_report.md и improvement_backlog.md исправлены
- A3 (push adverse reconcile findings) — СНЯТ по фактам: reconcile.py сам пушит все adverse-исходы (RECONCILE UNVERIFIED :163, NAKED POSITION :191, SKEWED :210, ORPHAN :297 через core.notify); stdout-печать в цикле раннера — только консольный дубль; второй пуш создал бы дубликаты каждые reconcileIntervalSec
- A2: templates/config.spread_convergence.json — ключи telegram_bot_token/telegram_chat_id (+инструкция BotFather/getUpdates и пояснение «не влияет на торговлю») — раньше алерты §13.3 молча деградировали до stderr при незаполненных ключах
- B2: .coveragerc в корне репо (работает при CI-прогоне из корня) — omit для legacy: run_cash_and_carry, cross_venue_executor, delta_neutral_executor (импортируется ТОЛЬКО legacy-C&C — проверено grep'ом), price_oracle; пометки LEGACY в docstring'ах всех четырёх; cross_venue_executor оставлен импортируемым — активные исполнители берут из него CrossVenueResult/_exec_qty/_filled
- B3 (§maker) venues: bybit place_futures_order(+post_only, +limit_price) — Limit/timeInForce=PostOnly, price_precision из priceFilter.tickSize (добавлена в rules), cancel_futures_order (POST /v5/order/cancel по orderLinkId); aster — LIMIT/timeInForce=GTX (цена из quote_precision rules), cancel_futures_order (DELETE /fapi/v1/order); оба возвращают submit-снапшот БЕЗ fill-wait (покоящийся ордер не терминален)
- B3 executor: _maker_open_long — intent (детерминированный client_oid, attempt=1) → post-only лимит по лучшему биду СВЕЖЕГО стакана (fetch_books, не сигнального) → опрос до makerTimeoutSec → отмена остатка (retry ×3) → re-read FINAL fill → контрактный результат; хедж-нога тейкером на фактический объём (частичный maker-fill = позиция меньше, это норма); taker-fallback ТОЛЬКО при подтверждённом терминальном статусе maker-ордера — иначе риск двойного ордера (находка в ходе написания тестов); нечитаемый статус/невозможная отмена → UNKNOWN fail-closed → существующий adverse-путь; хук в sequential-open перед taker (parallelLegs не затронут); конфиг makerEntryVenues/makerTimeoutSec (дефолт [] = везде taker, прежнее поведение); README_SPREAD_RU секция «Maker-вход»; 8 тестов test_maker_entry.py: full fill→hedge, partial→remainder cancel, zero→taker attempt=2 (client_oid другой), reject→taker, no-book→taker без maker-ордера, ambiguous-cancel→UNKNOWN+intent submitted_unknown, settings (строка/junk/floor), venue-not-listed→taker
- B1 (три параллельных агента, только новые тест-файлы): +135 тестов — test_pfw_watch_loop.py 32 (watch_cycle: выходы/стоп-лосс/naked/manual_review/rebalance/mark-price TTL/prefetch; main: --once/--json/режимы/FARB_LIVE-блок), test_sw_loop.py 31 (convergence close/leg health/rebalance под lock/pre-settlement/stop-loss/кооллизии SOLV-SOL/main), test_rsc_loop_cov.py 13 (startup safety pass/периодическая реконсиляция с фейковым монотонным временем/run_once ветки/margin-probe), test_ws_books_cov.py 28 (worker _run на fake connect: subscribe/keepalive/sequence-gap reconnect/backoff/culling по venue-гвам/REST fallback), test_market_small_cov.py 41 (settlement все venue-ветки, parallel_fetch timeout-семантика, futures_depth парсеры URL/лимиты/ctVal/hyperliquid-dydx)
- Coverage активного контура: pure_futures_watcher 43→99%, spread_watcher 58→99%, run_spread_convergence 61→99%, ws_books 69→99%, futures_depth 58→96%, parallel_fetch 38→93%, settlement_schedule 48→100%, spread_convergence_executor 78→82% (с учётом нового maker-кода); TOTAL 52→65%
- Баг найден агентом и исправлен: pure_futures_watcher.watch_cycle при rate-fetch-failure возвращался до копирования alerts в cycle_result — «rate_fetch_error» молча терялся из summary и ledger-записи; цикл-результат теперь несёт алерты при раннем return
- Стабильность: полный suite 3× подряд зелёный (800 passed, 21-24 с), флагманские concurrency-файлы 91 тест × 3 зелёные; ruff (E9,F63,F7,F82,F841,B006) 0 находок; compileall OK

Stage Summary:
- 800 тестов (+153 к 647), ruff 0, compileall OK; ESLint/next build не затрагивались (webapp без изменений)
- A-пункты разобраны честно: 2 из 4 оказались ложными предпосылками — исправлены документы, а не код; реальный код: Telegram-шаблон, maker-вход, coverage
- Для оператора прежний путь + maker: collector на сервере → testnet (теперь и PostOnly/GTX: точности цен, поведение при пересечении книги) → trade-only ключи → freeze-params → shadow → walk-forward → micro-live-gates

Task ID: 19
Agent: Z.ai (main)
Task: Аудит «что улучшить ещё» → найден и закрыт реальный пробел recovery × maker: незавершённый (NEW) post-only ордер после краша рантайма оставался ЖИВЫМ на бирже.

Work Log:
- Пробел: recover_pending_intents по строке NEW/qty=0 шёл в positions-пробу → flat → resolved «clean» — покоящийся maker-ордер оставался на бирже и мог исполниться позже (orphan, обнаружение только на следующем reconcile); строка NEW/qty>0 резолвилась «partial» с висящим остатком
- Фикс (execution/intent_journal.py): _order_state_from_row — мёртвый ордер (CANCELED/EXPIRED/...) с executedQty>0 теперь venue-confirmed «partial», а не «failed» (fill реален и должен реконцилироваться); в лестнице recovery: строка в WORKING_ORDER_STATUSES (new/pending_new/partially_filled/open/live/working/submitted) → cancel_futures_order best-effort (retry каждую попытку лестницы) → re-probe; ордер, переживший все попытки отмены → manual_review + алерт «LIVE ORDER LEFT AFTER RECOVERY» (никогда «clean»); адаптер без cancel → manual_review с честным detail
- recover_pending_intents по-прежнему НИКОГДА не шлёт ордера — cancel не является сабмитом; гонка «cancel проиграл fill» безопасна: следующая проба читает терминальное состояние (Filled → filled/partial)
- Тесты: tests/test_recovery_working_order.py — 4 сценария (cancel-ok zero→failed; cancel-гонка с fill→partial; cancel-fails×4→manual_review+алерт; адаптер без cancel→manual_review)
- Прогон: 804 passed (+4), ruff 0

Stage Summary:
- Recovery теперь полон для maker-пути: краш в любом месте maker-ожидания завершается либо терминальной реконсиляцией, либо fail-closed manual_review — живых ордеров после recovery не остаётся
- Единственный оставшийся для этого пункта live-шаг: убедиться на testnet, что cancel по origClientOrderId/orderLinkId отрабатывает у aster/bybit так, как ожидает лестница

Task ID: 20
Agent: Z.ai (main)
Task: Закрыть весь офлайн-скоуп «что ещё улучшить» (P1-список): maker-offset, nag-алерты, botctl doctor, coverage-гейт, добивка покрытия, maker-выход.

Work Log:
- §maker-offset: makerOffsetBps (clamp 0..50, junk→0) — входной post-only ордер улучшает цену от best bid на N bps, строго ниже best ask, округление ВНИЗ до тика (round-half-even форматирования адаптера не может вытолкнуть на crossing); 4 теста (improve/cap/junk/subtick)
- §nag: send_notification теперь хранит (ts, normalized_body) — цифры тела схлопываются (age=305s ≡ age=605s), sticky-состояние пушит раз в max(dedup, nag)=30 мин вместо спама каждые 5 мин, ИЗМЕНЁННОЕ тело (эскалация) идёт мгновенно; 2 новых теста, старые обновлены под nag-семантику
- botctl doctor: предполётник оператора — конфиг-санити (pollInterval/makerTimeout/makerOffsetBps), запись data-dir, presence-only проверка ключей 8 площадок (env + credentials.json, значения НИКОГДА не печатаются), telegram (+--telegram-test), systemd-юниты (SKIP без systemctl), clock-skew (--net, binance serverTime, порог 2с), deploy-healthcheck влит секцией (ok=None→FAIL); exit 1 на FAIL; 4 теста + живой прогон
- Coverage-гейт: tools/coverage_gate.py — per-module floors (11 активных модулей) + TOTAL≥65, exit 1 при провале; полы зафиксированы по факту измерения
- Coverage добивка: run_pure_futures_spread 65→86.9 (close-ветка run_once + CLI main + _load_json), strategy_config 73→92.9 (save/load/roundtrip/corrupt/fail-path/_optional_float/allow_mismatch); strategy_lock 75.8 уже ≥75
- §maker-exit: makerExitVenues/makerExitTimeoutSec (default 15s — короче входа: медленное закрытие держит ВСЮ позицию под рыночным риском); _maker_close_leg — post-only reduce-only закрытие ноги: SELL улучшает ask вниз (строго выше bid), BUY улучшает bid вверх (строго ниже ask), _maker_limit_price с округлением от crossing-стороны; дедлайн→cancel×3→re-read; ПОЛНЫЙ fill → нога закрыта без taker-fee; ЧАСТИЧНЫЙ → остаток taker немедленно (attempt=2, закрытие обязано завершиться — асимметрия с входом); reject/zero/no-book → полный taker-fallback (attempt=2); непонятное состояние после cancel → fail-closed UNKNOWN (никогда taker поверх возможно-живого ордера); интент maker attempt=1 до ордера, mirror reduce_only=True; проводка в обе ноги close_spread_pair (короткая первой); 6 тестов (full/partial/zero/stuck/settings/price)
- Прогон: 826 passed (+22), ruff 0, coverage gate PASSED (TOTAL 66.2%, executor 83.9 → пол поднят до 83.5)

Stage Summary:
- Весь офлайн-улучшайзинг из P1-списка закрыт: экономика maker теперь на обеих сторонах сделки (вход И выход), алерты не спамят, у оператора есть doctor и зафиксированные полы покрытия
- Осталось вне кода (P0, wall-clock): collector на сервере, testnet-репетиция (вход+выход maker, cancel по orderLinkId), trade-only ключи, freeze→shadow→walk-forward→micro-live; P2 (только с живой биржей): DEX client_oid, калибровка fee/slippage по реальным fill'ам, soak ws_books на живых сокетах

Task ID: 21
Agent: Z.ai (main)
Task: Ревью всего проекта (веб-терминал + Python-бот) по запросу «что можно/нужно улучшить»; спор «607/607 vs красный CI» разрешён фактами.

Work Log:
- Факты: CI-конфигов в репо НЕТ; локально: eslint 0, next build OK, tsc src 0 ошибок (22 ошибки — вне src: старая Vue-папка funding-arb-upstream/web, mini-services, examples), Python 829 passed, ruff 0, coverage-гейт PASSED. «607» — цифра старого снапшота
- Найден и закрыт дефект P1: наборы терминальных статусов maker (вход И выход) не знали bybit "PartiallyFilledCanceled" / bitget "filled_partial" → рутинный частичный maker-fill = fail-closed UNKNOWN-инцидент (интент PENDING, позиция не закрыта, алерт). Фикс: общий _maker_terminal() с нормализацией (lowercase, без разделителей), наборы удалены; +3 теста (в т.ч. регресс: "PartiallyFilled" — РАБОЧИЙ статус, cancel-цикл не должен на нём останавливаться)
- Найден и закрыт дефект P2 (web): engine.ts fetchLiveBooks принимал пустые стаканы ws-хаба → tick() падал на bids[0][0] до валидации → 500 всего тика. Фикс: пустая сторона = книги нет → REST-фолбэк (паритет с REST-контрактом "empty book"); tsc 0, build OK
- Мусор: scripts/coverage.json удалён из дерева (генерится гейтом)
- Ревью остального: список улучшений (auth на API, Caddy XTransformPort-прокси, немониторинг позиции при смене пары бирж, производительность tick, отсутствие тестов веб-части, ignoreBuildErrors, широкие excludes tsconfig, отсутствие CI-пайплайна, мелочи doctor/notify) — сохранён в download/code_review_2026-11-25.md
- Прогон: 829 passed (+3), ruff 0, build ✓

Stage Summary:
- Оба компонента реально зелёные; спор о CI снят (CI просто не существует — предложен Actions-пайплайн)
- Два настоящих дефекта найдены ревью и закрыты с тестами; остальное — приоритизированный бэклог в отчёте

Task ID: 22
Agent: Z.ai (main)
Task: «Окей, делай что нужно» — разрешить спор о красном CI и довести рекомендации ревью до фактов.

Work Log:
- Ключевой факт: у funding-arb-upstream ЕСТЬ свой CI (.github/workflows/ci.yml: job test = ruff+pytest+coverage на ubuntu+windows, job docs-sync). Прошлое утверждение «CI не существует» относилось только к внешнему репо веб-терминала
- РЕШЕНИЕ СПОРА: CI был ДЕЙСТВИТЕЛЬНО красный. Воспроизвёл шаги CI 1:1 из корня репо: `pytest scripts/tests/` падал на collection — ImportError: No module named 'market' (scripts/tests/conftest.py:20). Причина: conftest импортирует market.spread_signal без настройки sys.path; локально маскировалось тем, что запуск из scripts/ через `python -m pytest` кладёт CWD в sys.path[0]
- Фикс F4: conftest теперь сам вставляет scripts/ в sys.path (parents[1]) — набор запускается из ЛЮБОГО CWD. Полный CI-прогон из корня: 829 passed, ruff 0
- Фикс F5: check_docs_sync.sh краснел на mode-битах (распаковка tar/песочница chmod +x даёт дифф «31 files changed, 0 insertions») при идентичном контенте — git -c core.fileMode=false diff; проверено: контент синхронен, exit 0
- Верифицированы спорные пункты плана: Gate fail-closed (test_risk_engine 25 passed: unreadable/corrupt ledger, signal age, slippage gates), funding-учёт (cross_interval_funding + funding_batch + metrics_funding), maker fill simulation (test_maker_entry/test_maker_exit, 21) — всё зелёное, регрессий нет
- «cf07796 / wave 6b / _no_live_books» в репо не существуют — мусор сжатого контекста; реальные пункты закрыты выше
- Отчёт ревью обновлён: code_review_2026-11-25.md (секция 1 переписана: CI есть, красный был, причина+фикс; F4/F5 добавлены в секцию 2)

Stage Summary:
- CI dispute закрыт фактами: ревьюер был прав (красный), причина найдена и устранена; все 3 CI-шага зелёные локально 1:1 (829 passed из корня, ruff 0, docs-sync in sync)
- Оба порядка запуска тестов работают (из корня и из scripts/); артефакты в download/ обновлены

Task ID: 23
Agent: Z.ai (main)
Task: «что ещё нужно улучшить?» — реализованы оставшиеся P1/P2 веб-терминала из code_review_2026-11-25.md.

Work Log:
- A (P1 security): токен-гейт терминала. TERMINAL_TOKEN (env, opt-in) → src/middleware.ts защищает ГЛАВНУЮ СТРАНИЦУ (редирект /auth) и ВСЕ /api/* (401), включая tick с auto-trade, reset, settings; /auth (page) + POST /api/auth (timingSafeEqual, HttpOnly cookie farb_term на 30 дней, Secure за https) + DELETE /api/auth (logout). Без TERMINAL_TOKEN — прежний режим localhost. Задокументировано в новом bot/README.md (env-таблица, деплой, предупреждение про Caddy XTransformPort)
- Свой баг, найденный смоук-тестом: middleware блокировал и /api/auth (замкнутый круг) — исправлено пропуском логин-эндпоинта до проверки cookie
- B (P1 correctness): позиция при ИЗМЕНЁННОЙ паре бирж в настройках больше не выпадает из мониторинга — контролируется по ПАРЕ ПОЗИЦИИ (fetchBooksAuto по venueLong/venueShort), stop-loss/maxhold/auto-close работают, в snapshot пишется pairNote («контролируется по своей паре» / «стаканы недоступны — мониторинг остановлен»); closePosition принимает opts.books — авто-закрытие в tick больше не качает книги повторно (было 2 сетевых захода на close)
- C (P1 tests): vitest (dev-dep), «test»: «vitest run»; src/lib/__tests__/signal.test.ts — 15 тестов сигнального слоя (направление long/short, VWAP с точными числами, roundtrip/netEdge арифметика, буфер funding, depth shortfall, гистерезис входа, exit/capture, fail-closed на пустых сторонах). Первые автотесты веб-части
- D (P2): tsconfig exclude += funding-arb-upstream, mini-services, examples; next.config.ts убран ignoreBuildErrors — сборка теперь ПРОВЕРЯЕТ ТИПЫ; tsc --noEmit: 0 ошибок (было 22 в монорепо-мусоре)
- E: .github/workflows/web-ci.yml — bun: install → prisma generate → lint → tsc → vitest → build
- Верификация: tsc 0, eslint 0, vitest 15/15, next build ✓ (страниц 5 — /auth добавлена, типы проверены в сборке); смоук прод-сервера с TERMINAL_TOKEN: 401 без cookie (api) + 307→/auth (страница), 401 неверный токен, 200+cookie логин, state/tick/reset 200 с cookie (tick живой: снапшот ERA, reset удалил сэмпл), /auth 200, logout сбрасывает cookie; найден и закрыт баг гейта /api/auth
- Заметка окружения: SQLite создан (DATABASE_URL=file:/home/z/my-project/db/custom.db, prisma db push)

Stage Summary:
- Все P1 веб-терминала из ревью закрыты (auth, мониторинг чужой пары, двойной сетевой заход, ноль тестов); P2 типизации закрыты; CI-workflow добавлен; всё зелёное: 15 vitest + tsc 0 + lint 0 + build + смоук
- Остались: операторские шаги (P0 wall-clock), Caddy XTransformPort в прод-конфиге, P3-мелочи (doctor multi-unit, notify nag межпроцессный, N+1 в tick)

Task ID: 24
Agent: Z.ai (main)
Task: «доделай что ещё можешь» — остаток бэклога ревью: N+1 в tick, §5 Python-мелочи, интеграционный тест engine.

Work Log:
- N+1 в tick() (web): убраны 2 запроса БД НА СИМВОЛ (findFirst stillOpen + COUNT пар) — счётчик openPairsNow ведётся в памяти от снимка начала тика, авто-закрытие помечает pos.status="closed" и декрементирует, авто-открытие инкрементирует. Межпроцессная гонка не хуже прежней (count+create и так не атомарны)
- §5 п.9: botctl doctor — systemctl is-enabled теперь по юниту за вызов (списком работает только с systemd v237, на старых zip() смещал статусы)
- §5 п.10: notify nag-кэш стал МЕЖПРОЦЕССНЫМ: общий lock-фаил (core.file_lock, fcntl/msvcrt) + атомарный JSON в data/notify_cache.json (env FARB_NOTIFY_CACHE), time.time() вместо monotonic; сбой файла молча деградирует на in-process; +2 теста (кросс-процессная дедупликация через файл; деградация при незаписываемом пути), тесты изолированы в tmp через env
- §5 п.11: scan_aster_hl_candidates.py пишет снапшот в scripts/data/ (конвенция уже есть), артефакт перенесён из scripts/; в кодовой директории данных больше нет
- Интеграционный тест engine (первое покрытие движка!): src/lib/__tests__/engine.integration.test.ts + vitest.config.ts (alias @) — настоящий SQLite (.test-tmp, prisma db push в beforeAll) + мок quotes-ws (stubGlobal fetch). 2 теста: (1) авто-закрытие stoploss — РОВНО ОДИН сетевой заход на tick (регрессия на двойной fetch), счётчик пар не теряется; (2) позиция при сменённой venueB мониторится по СВОЕЙ паре — exit-спред 0.700701% (по чужой было бы 1.501502%) + пометка «по своей паре» в snapshot
- Верификация: Python 831 passed (+2 notify) + ruff 0; web: tsc 0, eslint 0, vitest 17/17 (+2 integration), build ✓ (типы проверяются), смоук прод-сервера: auth 200, tick 200 (живой снапшот ERA), state 200
- .gitignore += /.test-tmp

Stage Summary:
- Закрыто: N+1 в tick, п.9 (doctor), п.10 (notify межпроцессный), п.11 (data/), интеграционное покрытие engine (2 теста, регрессионная защита обоих фиксов тика)
- Веб: 17 автотестов (было 0 в начале сессии), движок покрыт интеграционно
- Осталось только операторское (§6 wall-clock) и Caddy XTransformPort в прод-конфиге

Task ID: 25
Agent: Z.ai (main)
Task: «весь актуальный код проекта — на гите»

Work Log:
- Инспекция: funding-arb-upstream оказался вложенным репо (клон counterfactual5/funding-arb, shallow). Секретов нет (.env отсутствует, только .env.example; regex-скан токенов пуст)
- funding-arb-upstream: коммит d03399c (291 файл, 23k строк — вся работа задач 1-24), main ff, git fetch --unshallow (полная история upstream + тег v0.1.0), бандл → download/funding-arb-python.bundle
- bot/: платформенный gitlink funding-arb-upstream @789f268 в индексе блокировал файлы — убран rm --cached; код поглощён как обычные файлы (293); prisma/db/ и tool-results/ в .gitignore; PDF из upload/ восстановлены из HEAD; коммит 8bc16ae (435 файлов, 81k строк), main ff
- Верификация бандла: «records a complete history», 653 файла, все ключевые пути на месте
- Внешний репо: коммит 377c92a (gitlink + 2 бандла), main ff
- gh CLI отсутствует → пуш снаружи; бандл — самодостаточный транспорт (git clone прямо из файла)

Stage Summary:
- Код проекта полностью под git: python d03399c, bot 8bc16ae, внешний 377c92a; для переноса — spread-bot-full.bundle (17.7 MB, вся история)
- origin funding-arb-upstream = апстрейм counterfactual5/funding-arb — туда НЕ пушить

Task ID: 26
Agent: Z.ai (main)
Task: доработать UI терминала — «дружелюбный и понятный»

Work Log:
- Аудит: запуск dev-сервера + accessibility-снапшоты (1440/375px). Проблемы: жаргон без расшифровки (gross, net edge, VWAP, кулдаун), статус «ОЖИДАНИЕ РАСХОЖДЕНИЯ» без «что делать», настройки — плоская стена из 15 полей, РЕАЛ переключался без подтверждения, жаргонный футер, бейдж с nowrap давал горизонтальный перелив на мобильном (баг был и до правок)
- Новые файлы: hint.tsx (ⓘ-глоссарий на месте: TooltipProvider+Info), help-dialog.tsx (онбординг «Как это работает»: идея простыми словами, цикл, главные числа, демо/реал, карта экрана; авто-показ при первом визите через localStorage-флаг, открытие after-paint — мимо lint-правила set-state-in-effect)
- terminal.tsx: кнопка «Как это работает» в шапке, AlertDialog-подтверждение перехода в РЕАЛ (объяснение: веб ордеров не шлёт, исполняет CLI-бот), тултип на эквити, футер переписан человеческим языком
- monitor.tsx: строка «итог простыми словами» под шапкой монитора (4 состояния: ждём/можно входить/в позиции/пора закрывать, обновляется живьём), тултипы на gross, net edge, объём, PnL, VWAP, худший уровень, маржу
- settings-panel.tsx: «Стратегия» разделена на основное (пороги, объём, плечо, макс пар, авто-торговля) и сворачиваемые «Продвинутые» (запасы на проскальзывание/funding, стоп-лосс, время удержания, пауза ре-входа, демо-баланс); подписи переформулированы («Слиппедж-буфер» → «Запас на проскальзывание», «Кулдаун ре-входа» → «Пауза перед повторным входом»), у каждого поля ⓘ
- num-field.tsx: prop tooltip → ⓘ у label; screener-panel.tsx: «ожидание» → «ждём сигнал»; бейдж настроек: whitespace-normal (фикс мобильного перелива 511→375px)
- Верификация в браузере (agent-browser): авто-онбординг ✓, клик-открытие ✓, РЕАЛ-диалог ✓, тултипы ✓, сворачиваемость ✓, 375px без horizontal scroll ✓, desktop 1440 ✓
- lint ✓ (eslint чист), vitest 17/17 ✓, production build ✓ (попутно: terminal-types.mode — string, добавлен каст в union для пропа HelpDialog)
- Скриншоты: download/ui-preview/ (онбординг, терминал, мобильный)

Stage Summary:
- Понятность без потери точности: жаргон остался рядом с расшифровкой (ⓘ), а не вместо неё; ключевые термины не переименованы в коде/API — только в подписях
- 2 новых компонента, 5 файлов правки; бэка не касались (API/схема не изменились), тесты зелёные
