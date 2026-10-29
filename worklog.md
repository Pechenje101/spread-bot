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
- Smoke live: demo reset 1000 → open ERA --trade-usd 300 (qty 3580 = $300, locked 600/free 400) → close (net −1.8895 = gross −1.3194 − fees 0.5701; fees = ровно $600×(0.04%+0.055%)×2) → demo-статистика/история; open --live без ключей → SystemExit с перечнем недостающих ключей; runner --once в demo (баннер mode=DEMO, journal mode=demo); runner FARB_MODE=real без ключей → fail-fast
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
- scripts/backtest_era.py: тот же конечный автомат, что у DOOD (вход ≥0.6%, выход ≤0.2%, 1000 USDT/ногу, taker A 0.04% / B 0.1%, Bybit 0.055%, форс-клоуз на границе): 44 сделки, 100% winrate, gross $265.91, net +$182.31 (A) / +$129.51 (B), avg $4.14, best $8.27, worst $0.68 (принудительный), время в позиции 36.3%; спред mean -0.371%, min -2.003%, max +0.959%; 42 лонг-Aster / 2 шорт-Aster; sensitivity-сетка 5×3 (лучший 0.5|0.2 $216.67, выбранная 0.6|0.2 $182.31)
- scripts/extra_stats_era.py → backtest_era_extra.json (число циклов на сетке, длительности: mean 11.9 / median 7 / max 85 мин, top-5, направления)
- scripts/measure_era_live.py: живой замер глубины ERA через production-путь бота (futures_depth.fetch_futures_depth, VWAP $1000 по 50 уровням): Aster top-spread 0.557%, slip buy/sell 0.43/0.61%; Bybit 0.048%, 0.09/0.09%; исполнимый net_edge (лонг Aster) +0.075% сейчас; полный круг трения ~1.4% vs гарантированный захват 0.4% → taker-версия на ERA требует порога ≥1.5-2% или maker
- Фандинг (в отчёт): Aster -0.309%/4ч, Bybit -0.281%/4ч; для хеджа лонг Aster/шорт Bybit нетто ≈ +0.03%/интервал — почти нейтрально
- Графики: make_charts_era.py → download/assets/era_spread.png, era_equity.png, era_hist.png (DejaVu Sans, подписи «Рис. N» в PDF)
- PDF (полная цепочка pdf-скилла перечитана: SKILL.md, fonts.md, report.md целиком, cover.md T07, palette, charts, overflow, pagination, typography, fill-engine, cover-backgrounds, geometry): build_report_era.py (8 разделов, TocDocTemplate+multiBuild, Template 07 palette, install_font_fallback, таблицы Paragraph-only, KPI-карточки, живой замер глубины в разделе 7), cover_era.html (Template 07 Crystal Blue) → poster_validate PASS → cover_validate PASS → html2poster 794px → merge_pdf_era.py (normalize A4) → meta.brand, font.check 0 issues, pages.clean 0 blank, pdf_qa PASS 12/12, визуальный QA страниц 1/2/4/8
- Деливераблы: download/Бэктест_ERAUSDT_AsterDex_Bybit.pdf (11 стр., 868 KB), download/backtest_ERA_trades.csv (44 сделки)

Stage Summary:
- ERAUSDT: 44 цикла/24ч, 100% в плюс, net +$182.31 (General) / +$129.51 (Group B); гарантированный захват 0.4%=$4.00 покрывает комиссию B с запасом $0.90 — экономика цикла прочнее, чем у DOOD при 0.5/0.2
- КЛЮЧЕВАЯ НАХОДКА: стакан Aster по ERA в ~10 раз шире Bybit; полный круг taker-трения ~1.4% > захвата 0.4% → для live: maker-исполнение (порог 0.6/0.2 снова прибыльный) или порог ≥1.5-2% при taker, или нога $300-400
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
- scripts/backtest_dood.py: конечный автомат вход/выход, P&L двух ног, taker-комиссии; 116 сделок, все в плюс; sensitivity-сетка 5×3
- scripts/make_charts.py: 3 графика (спред, equity, гистограмма) — DejaVu Sans, без внутренних заголовков (подписи «Рис. N» в PDF)
- Прочитал полную цепочку pdf-скилла: SKILL.md, fonts.md, report.md, cover.md, overflow.md, charts.md, palette.md, pagination.md, typography.md, fill-engine.md, cover-backgrounds.md
- Outline зафиксирован (10 секций)
- Обложка Template 07 Crystal Blue → poster_validate PASS, cover_validate PASS → html2poster.js 794px
- Тело: ReportLab, ReportDoc(BaseDocTemplate)+multiBuild, кликабельный TOC, палитра T07, FreeSerif + install_font_fallback
- Фиксы: вариативный NotoSansSC не читается ReportLab (убран, fallback безопасно пропускает); %-форматирование → .format; рассинхрон номеров TOC (page-1); жёсткая нормализация A4 в merge; bulletFontName FreeSerif; добран финал раздела 8
- QA: code.sanitize, meta.brand, pages.clean (0 пустых), font.check (0), toc.check (только эвристик-warning TOC_NOT_FOUND), pdf_qa.py → PASS (12/12)

Stage Summary:
- Итог бэктеста: 116 сделок/24ч, 100% в плюс, gross $726.31, net +$505.91 (Aster General) / +$366.71 (Group B); спред −1.72%…+0.63%, mean −0.42%; медиана длительности 5.5 мин; чувствительность: оптимум 0.5/0.3 ($575.93), входы 0.4–0.6% робастны
- Ключевой вывод отчёта: результат — верхняя граница «идеального исполнения»; при реалистичном слиппедже 0.5–0.8%/круг нужен порог входа ~1.2–1.5% или maker-исполнение
- Артефакты: download/Бэктест_DOODUSDT_AsterDex_Bybit.pdf (10 стр.), download/backtest_DOOD_trades.csv, download/assets/bt_*.png, download/assets/cover_dood_source.html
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
- QA: ESLint 0 ошибок (funding-arb-upstream исключён из линта); agent-browser: рендер, открытие/закрытие спреда кнопками (PnL и баланс корректны: цикл ERA net −7.01$ при мгновенном закрытии — физично), добавление SOL, переключение режимов, экспорт, сброс, мобильная раскладка 390px и широкая 1720px — всё ок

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
- QA: ESLint 0, next build PASS; agent-browser: живые точкиgross/net и цен обеих бирж (ERA ~0.0792, SOL ~101.03), пороги вход/выход всегда в кадре, пауза замораживает тики (обновлено 16:06:59 → 16:06:59), пуск возобновляет, интервал 10 сек соблюдён, смена монеты ERA↔SOL сбрасывает график и подсаживает историю, маркер «выход» виден после цикла открыть→авто-закрыть по сигналу (SOL: вход +0.020% → выход +0.040%, net −2.10$ — гистерезис штатно закрыл спред, уже сошедшийся ниже порога выхода)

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
