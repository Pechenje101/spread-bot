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
