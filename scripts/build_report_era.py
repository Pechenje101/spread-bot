# -*- coding: utf-8 -*-
"""Build body PDF for ERAUSDT backtest report (Report route, ReportLab, Template 07 body palette)."""
import hashlib
import json
import os
import sys

PDF_SKILL_DIR = "/home/z/my-project/skills/pdf"
sys.path.insert(0, os.path.join(PDF_SKILL_DIR, "scripts"))

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import registerFontFamily
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Frame, HRFlowable,
                                Image, KeepTogether, PageBreak, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle)
from reportlab.platypus.tableofcontents import TableOfContents
from PIL import Image as PILImage

# ---------------- fonts ----------------
FONT_DIR = "/usr/share/fonts"
pdfmetrics.registerFont(TTFont("NotoSerifSC", f"{FONT_DIR}/truetype/noto-serif-sc/NotoSerifSC-Regular.ttf"))
pdfmetrics.registerFont(TTFont("NotoSerifSC-Bold", f"{FONT_DIR}/truetype/noto-serif-sc/NotoSerifSC-Bold.ttf"))
pdfmetrics.registerFont(TTFont("SarasaMonoSC", f"{FONT_DIR}/truetype/chinese/SarasaMonoSC-Regular.ttf"))
pdfmetrics.registerFont(TTFont("FreeSerif", f"{FONT_DIR}/truetype/freefont/FreeSerif.ttf"))
pdfmetrics.registerFont(TTFont("FreeSerif-Bold", f"{FONT_DIR}/truetype/freefont/FreeSerifBold.ttf"))
pdfmetrics.registerFont(TTFont("FreeSerif-Italic", f"{FONT_DIR}/truetype/freefont/FreeSerifItalic.ttf"))
pdfmetrics.registerFont(TTFont("FreeSerif-BoldItalic", f"{FONT_DIR}/truetype/freefont/FreeSerifBoldItalic.ttf"))
pdfmetrics.registerFont(TTFont("DejaVuSans", f"{FONT_DIR}/truetype/dejavu/DejaVuSansMono.ttf"))

registerFontFamily("NotoSerifSC", normal="NotoSerifSC", bold="NotoSerifSC-Bold")
registerFontFamily("FreeSerif", normal="FreeSerif", bold="FreeSerif-Bold",
                   italic="FreeSerif-Italic", boldItalic="FreeSerif-BoldItalic")
registerFontFamily("DejaVuSans", normal="DejaVuSans", bold="DejaVuSans")

from pdf import install_font_fallback  # noqa: E402
install_font_fallback()

# ---------------- Template 07 Crystal Blue body palette (fixed, per typesetting/cover.md) ----------------
PAGE_BG      = colors.HexColor("#f5f8fc")
SECTION_BG   = colors.HexColor("#edf2f9")
CARD_BG      = colors.HexColor("#e4ecf5")
TABLE_STRIPE = colors.HexColor("#eef3fa")
HEADER_FILL  = colors.HexColor("#1a4a7a")
BORDER       = colors.HexColor("#c0d0e2")
ACCENT       = colors.HexColor("#2d7ab3")
TEXT_PRIMARY = colors.HexColor("#142840")
TEXT_MUTED   = colors.HexColor("#5a7a96")

TABLE_HEADER_COLOR = HEADER_FILL
TABLE_ROW_EVEN = colors.white
TABLE_ROW_ODD = TABLE_STRIPE

# ---------------- layout constants ----------------
PAGE_W, PAGE_H = A4
MARGIN = 58.0
TOP_MARGIN = 64.0
BOTTOM_MARGIN = 56.0
AVAIL_W = PAGE_W - 2 * MARGIN
AVAIL_H = PAGE_H - TOP_MARGIN - BOTTOM_MARGIN

SCRIPTS = "/home/z/my-project/scripts"
ASSETS = "/home/z/my-project/download/assets"
OUT = "/home/z/my-project/scripts/body_era.pdf"

NBSP = "\u00a0"

# ---------------- styles ----------------
S = {}
S["body"] = ParagraphStyle("Body", fontName="FreeSerif", fontSize=10.5, leading=17,
                           alignment=TA_JUSTIFY, textColor=TEXT_PRIMARY,
                           spaceBefore=0, spaceAfter=8)
S["bullet"] = ParagraphStyle("Bullet", parent=S["body"], alignment=TA_LEFT,
                             leftIndent=16, bulletIndent=4, spaceAfter=5,
                             bulletFontName="FreeSerif")
S["h1"] = ParagraphStyle("H1", fontName="FreeSerif-Bold", fontSize=20, leading=25,
                         textColor=HEADER_FILL, spaceBefore=0, spaceAfter=4)
S["h2"] = ParagraphStyle("H2", fontName="FreeSerif-Bold", fontSize=13.5, leading=18,
                         textColor=TEXT_PRIMARY, spaceBefore=14, spaceAfter=6)
S["caption"] = ParagraphStyle("Caption", fontName="FreeSerif", fontSize=8.5, leading=12,
                              alignment=TA_CENTER, textColor=TEXT_MUTED,
                              spaceBefore=0, spaceAfter=0)
S["toc_title"] = ParagraphStyle("TocTitle", fontName="FreeSerif-Bold", fontSize=20,
                                leading=26, textColor=HEADER_FILL, spaceAfter=14)
S["quote"] = ParagraphStyle("Quote", fontName="FreeSerif-Italic", fontSize=10.5, leading=17,
                            leftIndent=24, textColor=TEXT_PRIMARY, spaceBefore=6, spaceAfter=10)
S["th"] = ParagraphStyle("TH", fontName="FreeSerif", fontSize=9.5, leading=12.5,
                         alignment=TA_CENTER, textColor=colors.white)
S["tc"] = ParagraphStyle("TC", fontName="FreeSerif", fontSize=9.5, leading=12.5,
                         alignment=TA_CENTER, textColor=TEXT_PRIMARY)
S["tl"] = ParagraphStyle("TL", fontName="FreeSerif", fontSize=9.5, leading=12.5,
                         alignment=TA_LEFT, textColor=TEXT_PRIMARY)
S["stat_big"] = ParagraphStyle("StatBig", fontName="FreeSerif-Bold", fontSize=19, leading=23,
                               textColor=ACCENT, alignment=TA_CENTER)
S["stat_lbl"] = ParagraphStyle("StatLbl", fontName="FreeSerif", fontSize=8, leading=10.5,
                               textColor=TEXT_MUTED, alignment=TA_CENTER)

# ---------------- data ----------------
with open(f"{SCRIPTS}/backtest_era_results.json") as f:
    R = json.load(f)
with open(f"{SCRIPTS}/backtest_era_extra.json") as f:
    X = json.load(f)
with open(f"{SCRIPTS}/era_live_depth.json") as f:
    D = json.load(f)

A = R["scenario_a"]
B = R["scenario_b"]
SP = R["spread_stats"]
SEN = R["sensitivity"]
SEN_CNT = X["sens_counts"]
DUR = X["dur"]
TOP5 = X["top5"]
LS = X["long_short"]

# ---------------- doc template ----------------
def draw_page(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(PAGE_BG)
    canvas.rect(0, 0, PAGE_W, PAGE_H, fill=1, stroke=0)
    # header
    canvas.setFont("FreeSerif", 7.5)
    canvas.setFillColor(TEXT_MUTED)
    canvas.drawString(MARGIN, PAGE_H - 40, "Бэктест спред-арбитража ERAUSDT · AsterDex / Bybit")
    canvas.setStrokeColor(ACCENT)
    canvas.setLineWidth(1.2)
    canvas.line(MARGIN, PAGE_H - 46, PAGE_W - MARGIN, PAGE_H - 46)
    # footer
    canvas.setFont("FreeSerif", 9)
    canvas.setFillColor(TEXT_MUTED)
    num = "i" if doc.page == 1 else str(doc.page - 1)
    canvas.drawCentredString(PAGE_W / 2.0, 0.5 * inch, num)
    canvas.restoreState()


class ReportDoc(BaseDocTemplate):
    def __init__(self, filename, **kw):
        super().__init__(filename, **kw)
        frame = Frame(MARGIN, BOTTOM_MARGIN, AVAIL_W, AVAIL_H, id="F",
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        self.addPageTemplates([PageTemplate(id="main", frames=[frame], onPage=draw_page)])

    def afterFlowable(self, flowable):
        if hasattr(flowable, "bookmark_name"):
            level = getattr(flowable, "bookmark_level", 0)
            text = getattr(flowable, "bookmark_text", "")
            key = getattr(flowable, "bookmark_key", "")
            # TOC page shows roman 'i'; visible body numbering = doc.page - 1
            self.notify("TOCEntry", (level, text, self.page - 1, key))


# ---------------- helpers ----------------
def add_heading(text, style, level=0):
    key = "h_" + hashlib.md5(text.encode()).hexdigest()[:8]
    p = Paragraph('<a name="%s"/><b>%s</b>' % (key, text), style)
    p.bookmark_name = key
    p.bookmark_level = level
    p.bookmark_text = text
    p.bookmark_key = key
    return p


def h1_block(text, first_flowable=None):
    """H1 with accent rule; orphan prevention via CondPageBreak."""
    items = [add_heading(text, S["h1"], level=0),
             HRFlowable(width="100%", color=ACCENT, thickness=1.2,
                        spaceBefore=2, spaceAfter=10)]
    if first_flowable is not None:
        items.append(first_flowable)
    return [CondPageBreak(AVAIL_H * 0.25), KeepTogether(items)]


def para(text):
    return Paragraph(text, S["body"])


def embed_image(path, max_width=AVAIL_W, max_height=A4[1] * 0.35):
    pil = PILImage.open(path)
    ow, oh = pil.size
    ratio = min(max_width / ow if ow > max_width else 1.0,
                max_height / oh if oh > max_height else 1.0)
    return Image(path, width=ow * ratio, height=oh * ratio)


def figure(path, caption_text, max_height=A4[1] * 0.35):
    img = embed_image(path, max_width=AVAIL_W, max_height=max_height)
    cap = Paragraph(caption_text, S["caption"])
    return [Spacer(1, 16), KeepTogether([img, Spacer(1, 8), cap]), Spacer(1, 16)]


def make_table(header_row, rows, ratios, align_first_left=True):
    """All cells wrapped in Paragraph. ratios sum to 1.0."""
    col_widths = [r * AVAIL_W for r in ratios]
    assert sum(col_widths) <= AVAIL_W + 0.5
    data = [[Paragraph("<b>%s</b>" % h, S["th"]) for h in header_row]]
    for row in rows:
        cells = []
        for j, cell in enumerate(row):
            st = S["tl"] if (j == 0 and align_first_left) else S["tc"]
            cells.append(Paragraph(str(cell), st))
        data.append(cells)
    t = Table(data, colWidths=col_widths, hAlign="CENTER", repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), TABLE_HEADER_COLOR),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    for i in range(1, len(data)):
        style.append(("BACKGROUND", (0, i), (-1, i),
                      TABLE_ROW_EVEN if i % 2 == 1 else TABLE_ROW_ODD))
    t.setStyle(TableStyle(style))
    return t


def kpi_row(cards):
    """Row of KPI cards: list of (value, label)."""
    n = len(cards)
    gap = 10
    card_w = (AVAIL_W - gap * (n - 1)) / n
    cells = []
    for v, l in cards:
        inner = Table(
            [[Paragraph("<b>%s</b>" % v, S["stat_big"])],
             [Paragraph(l, S["stat_lbl"])]],
            colWidths=[card_w - 2])
        inner.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
            ("BOX", (0, 0), (-1, -1), 1, ACCENT),
            ("TOPPADDING", (0, 0), (-1, 0), 9),
            ("BOTTOMPADDING", (0, 1), (-1, 1), 9),
            ("TOPPADDING", (0, 1), (-1, 1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]))
        cells.append(inner)
    outer = Table([cells], colWidths=[card_w] * n, hAlign="CENTER")
    outer.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), gap if n > 1 else 0),
        ("RIGHTPADDING", (-1, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return outer


def fmt_usd(v, sign=False):
    s = ("+" if (sign and v >= 0) else "") + ("-" if v < 0 else "")
    a = abs(v)
    whole = int(a)
    frac = int(round((a - whole) * 100))
    if frac == 100:
        whole += 1
        frac = 0
    return "%s$%d.%02d" % (s, whole, frac)


# ---------------- story ----------------
story = []

# --- TOC (page i) ---
toc = TableOfContents()
toc.levelStyles = [
    ParagraphStyle("TOC0", fontName="FreeSerif", fontSize=11, leading=19,
                   leftIndent=6, textColor=TEXT_PRIMARY),
]
toc.dotsMinLevel = 0
story.append(Paragraph("<b>Содержание</b>", S["toc_title"]))
story.append(HRFlowable(width="100%", color=ACCENT, thickness=1.2, spaceBefore=0, spaceAfter=12))
story.append(toc)
story.append(PageBreak())

# ================= 1. Резюме =================
story += h1_block("1. Резюме", para(
    "В отчёте представлены результаты суточного бэктеста межбиржевой спредовой стратегии на перпетуале "
    "ERAUSDT (токен Caldera): одна и та же монета торгуется на бирже AsterDex и на Bybit, а робот покупает "
    "фьючерс там, где дешевле, и одновременно продаёт там, где дороже. Вход в позицию выполняется при "
    "расхождении цен на 0.6% и более, выход - при схождении спреда до 0.2%. Объём каждой ноги зафиксирован "
    "на уровне 1000{nb}USDT, совокупная экспозиция одной сделки составляет 2000{nb}USDT. Как и в предыдущем "
    "тесте на DOODUSDT, финансирование (funding) в расчёт не включалось: тест изолирует чистую механику "
    "спреда и комиссионные издержки; текущие ставки фандинга обеих площадок разобраны отдельно в разделе 7."
    .format(nb=NBSP)))

story.append(Spacer(1, 6))
story.append(kpi_row([
    ("44", "сделки за 24 часа"),
    (fmt_usd(A["total_net_usd"], sign=True), "чистый результат (General)"),
    ("100%", "прибыльных сделок"),
    ("36.3%", "времени в позиции"),
]))
story.append(Spacer(1, 14))

story.append(para(
    "За окно наблюдения с 11:56 до 11:54 МСК следующих суток (1439 минутных свечей) стратегия совершила "
    "44 полных цикла «вход-выход» и ещё одну позицию, закрытую принудительно на границе окна. Валовая "
    "прибыль от захвата спреда составила {gross}, комиссионные издержки четырёх taker-ног - {rt_a} за цикл "
    "в сценарии A (Aster, группа General, taker 0.04%) и {rt_b} в сценарии B (Aster, группа B, taker 0.1%). "
    "Чистый итог - {net_a} в сценарии A и {net_b} в сценарии B - эквивалентен примерно 9% и 6.5% "
    "задействованного капитала за сутки. Все 43 цикла, завершённые схождением, закрылись с прибылью: "
    "минимальная чистая прибыль обычной сделки - {worst}, максимальная - {best}; единственная "
    "принудительная ликвидация позиции на границе окна принесла {forced} и выделена в анализе отдельно."
    .format(gross=fmt_usd(A["total_gross_usd"]), rt_a=fmt_usd(1.90), rt_b=fmt_usd(3.10),
            net_a=fmt_usd(A["total_net_usd"], sign=True), net_b=fmt_usd(B["total_net_usd"], sign=True),
            worst=fmt_usd(2.33, sign=True), best=fmt_usd(A["best_trade"], sign=True),
            forced=fmt_usd(0.68, sign=True))))

story.append(para(
    "Режим рынка за сутки отличался от наблюдавшегося на DOODUSDT. Спред ERAUSDT между Aster и Bybit был "
    "устойчиво отрицательным (Aster дешевле Bybit в среднем на {mean:.2f}%), однако выходил за порог 0.6% "
    "лишь {ge:.1f}% времени - вдвое реже, чем за порог 0.5% у DOOD. Циклов меньше, но каждый цикл "
    "экономически прочнее: гарантированный минимальный захват вырос с 0.3% до 0.4% (разница порогов "
    "0.6 - 0.2), а средняя чистая прибыль сделки составила {avg} - на уровне лучшего показателя DOOD-теста "
    "при заметно меньшем комиссионном обороте. Это классический трейдофф частоты и качества входа, и на "
    "данных ERA он разрешился в пользу качества.".format(mean=SP["mean"], ge=SP["pct_time_ge_entry"],
                                                          avg=fmt_usd(A["avg_net_per_trade"], sign=True))))

story.append(para(
    "Столь ровный результат - следствие допущений «идеального исполнения», а не готовый прогноз доходности. "
    "Модель заполняет ордера по цене закрытия минутной свечи без проскальзывания, без задержек между "
    "биржами и без учёта разницы между последней сделкой и исполняемой ценой в стакане. Для ERA это "
    "особенно важно: живой замер стакана, выполненный сразу после окна теста, показал, что ордербук Aster "
    "в 10-12 раз шире бука Bybit, и полный круг taker-исполнения съедает больше гарантированного захвата. "
    "Раздел 7 количественно разбирает эти издержки и формулирует, при каком пороге входа и каком способе "
    "исполнения стратегия остаётся прибыльной в реальных условиях."))

# ================= 2. Методика =================
story += h1_block("2. Методика и параметры", para(
    "Бэктест построен на минутных свечах (close-ценах) ERAUSDT, полученных напрямую из публичных API "
    "обеих бирж: Bybit v5 (категория linear) и AsterDex (Binance-совместимый REST-интерфейс fapi). "
    "Минутные метки времени выровнены по пересечению: в расчёт вошли 1439 минут, в которых есть данные "
    "обоих рынков. Спред определяется как относительное отклонение цены Aster от цены Bybit: "
    "spread = (P<sub>aster</sub> - P<sub>bybit</sub>) / P<sub>bybit</sub> × 100%. Положительный спред "
    "означает, что Aster дороже, отрицательный - что дешевле."))

story.append(Spacer(1, 10))
story.append(make_table(
    ["Параметр", "Значение"],
    [
        ["Инструмент", "ERAUSDT, USDT-маржированный перпетуал (Caldera)"],
        ["Биржи", "AsterDex (DEX, ордербук) и Bybit (CEX)"],
        ["Период", "27.10.2026 11:56 - 28.10.2026 11:54 МСК (24 часа)"],
        ["Разрешение данных", "минутные свечи, 1439 наблюдений"],
        ["Порог входа", "расхождение |спред| ≥ 0.6%"],
        ["Порог выхода", "схождение |спред| ≤ 0.2%"],
        ["Направление", "лонг дешёвой ноги, шорт дорогой ноги (market-neutral)"],
        ["Объём позиции", "1000{nb}USDT на каждую ногу (2000{nb}USDT на цикл)".format(nb=NBSP)],
        ["Комиссия Bybit, taker", "0.055% за ордер"],
        ["Комиссия Aster, taker", "сценарий A: 0.04% (General); сценарий B: 0.1% (группа B)"],
        ["Фандинг", "исключён из расчёта (ставки на момент теста: см. раздел 7)"],
        ["Проскальзывание", "не моделируется (заполнение по close минутной свечи)"],
        ["Открытая позиция в конце", "принудительное закрытие по последним ценам"],
    ],
    [0.34, 0.66]))
story.append(Spacer(1, 6))
story.append(Paragraph("Таблица 1. Параметры бэктеста", S["caption"]))
story.append(Spacer(1, 14))

story.append(para(
    "Логика симуляции - конечный автомат с двумя состояниями, идентичный тесту DOODUSDT. Пока позиции нет, "
    "на каждой минуте проверяется условие входа: если модуль спреда достиг 0.6%%, открываются обе ноги - "
    "лонг на бирже с меньшей ценой и шорт на бирже с большей. Пока позиция открыта, проверяется условие "
    "выхода: схождение спреда обратно в коридор |спред| ≤ 0.2%% закрывает обе ноги рыночными ордерами. "
    "Одновременная работа нескольких позиций не допускается. Прибыль цикла складывается из дохода двух ног "
    "(рост цены лонга и падение цены шорта), из которой вычитаются комиссии четырёх taker-сделок. На "
    "границе окна одна позиция осталась открытой и закрыта по последним ценам - корректная консервативная "
    "практика, не улучшающая результат."))

story.append(para(
    "Комиссионная модель использует две оценки для Aster, потому что ставка зависит от группы контракта: "
    "для «Crypto General» документация Aster указывает taker 0.04%, для группы B (часть новых и мелких "
    "листингов) - 0.1%. Куда именно отнесён ERAUSDT в момент торговли, из открытой документации однозначно "
    "не видно, поэтому оба сценария приводятся параллельно: круг из четырёх taker-ног стоит {rt_a} в "
    "сценарии A и {rt_b} в сценарии B; комиссия Bybit фиксирована - 0.055% за ногу. Гарантированный "
    "минимальный захват стратегии равен разнице порогов: (0.6 - 0.2)% от 1000{nb}USDT = $4.00 за цикл - "
    "он покрывает комиссию сценария A с запасом $2.10 и комиссию сценария B с запасом $0.90. Даже "
    "худший пессимистический цикл «вошли ровно на пороге, вышли ровно на пороге» остаётся прибыльным "
    "в обоих сценариях - принципиальное преимущество порога 0.6% перед 0.5%, где запас сценария B "
    "составлял лишь $0.10.".format(rt_a=fmt_usd(1.90), rt_b=fmt_usd(3.10), nb=NBSP)))

# ================= 3. Спред =================
story += h1_block("3. Спред: данные и динамика", para(
    "За сутки спред ERAUSDT между Aster и Bybit держался в диапазоне от +{max:.3f}% (Aster дороже) до "
    "{min:.3f}% (Aster дешевле) со средним {mean:.3f}%, медианой {median:.3f}% и стандартным отклонением "
    "{std:.3f} п.п. Как и у DOOD, доминирует устойчивый дисконт DEX-площадки: рынок большую часть суток "
    "жил с ценой Aster ниже цены Bybit примерно на треть процента. Зона входа |спред| ≥ 0.6% наблюдалась "
    "в {ge:.1f}% всех минут, зона схождения |спред| ≤ 0.2% - в {le:.1f}% минут; обе цифры ниже, чем у "
    "DOOD (36.3% и 27.6% соответственно), что и объясняет меньшее число циклов: ERA торгуется на двух "
    "более связанных рынках, и его спред реже выходит на такие расстояния.".format(
        max=SP["max"], min=SP["min"], mean=SP["mean"], median=SP["median"], std=SP["std"],
        ge=SP["pct_time_ge_entry"], le=SP["pct_time_le_exit"])))

story += figure(f"{ASSETS}/era_spread.png",
                "Рис. 1. Спред ERAUSDT (Aster - Bybit) на минутных данных, 27-28.10.2026, МСК. "
                "Зелёный пунктир - пороги входа ±0.6%, красные точки - пороги выхода ±0.2%, "
                "голубая заливка - минуты, когда позиция была открыта.")

story.append(Spacer(1, 8))
story.append(make_table(
    ["Показатель", "Значение"],
    [
        ["Максимум спреда", "+%.3f%%" % SP["max"]],
        ["Минимум спреда", "%.3f%%" % SP["min"]],
        ["Среднее", "%.3f%%" % SP["mean"]],
        ["Медиана", "%.3f%%" % SP["median"]],
        ["Стандартное отклонение", "%.3f п.п." % SP["std"]],
        ["Доля минут с |спред| ≥ 0.6%", "%.1f%%" % SP["pct_time_ge_entry"]],
        ["Доля минут с |спред| ≤ 0.2%", "%.1f%%" % SP["pct_time_le_exit"]],
        ["Сделок «лонг Aster»", "%d из %d" % (LS["long_aster"], A["n_trades"])],
        ["Сделок «шорт Aster»", "%d из %d" % (LS["short_aster"], A["n_trades"])],
    ],
    [0.5, 0.5]))
story.append(Spacer(1, 6))
story.append(Paragraph("Таблица 2. Статистика спреда за окно наблюдения", S["caption"]))
story.append(Spacer(1, 12))

story.append(para(
    "Асимметрия направлений ещё сильнее, чем у DOOD: {la} из {n} сделок открыты лонгом по Aster против "
    "Bybit и лишь {sa} - в обратную сторону ({sa_list}). Весь день Aster в среднем был дешевле Bybit, и "
    "практически каждый выход спреда ниже -0.6% возвращался в коридор за считанные минуты. Два исключения "
    "приходятся на момент, когда дисконт почти закрылся и спред коротко вышел в плюс. Такая "
    "направленность предсказуема и удобна для исполнения, но одновременно напоминает: устойчивый дисконт "
    "существует потому, что его «бесплатный» арбитраж невозможен - издержки перевода капитала между "
    "биржами, ширина стакана Aster и различия фандинга создают естественный буфер, который и кормит "
    "стратегию, и одновременно ограничивает её живую доходность (раздел 7).".format(
        la=LS["long_aster"], n=A["n_trades"], sa=LS["short_aster"],
        sa_list="№20 и №37")))

# ================= 4. Результаты =================
story += h1_block("4. Результаты бэктеста", para(
    "Кривая накопленного чистого результата растёт равномерно, без просадок: 43 цикла закрылись схождением "
    "в плюс, и лишь финальная позиция, не успевшая сойтись к границе окна, была закрыта принудительно с "
    "минимальным плюсом. К вечеру 27 октября (около 20:00 МСК) накоплено ~$100 в сценарии A, основная "
    "часть результата собрана ночным окном повышенной волатильности, к концу суток - {net_a}. В сценарии B "
    "(комиссия Aster 0.1%) итог ниже - {net_b}; разрыв между кривыми равен ровно разнице комиссий: "
    "{rt_b} против {rt_a} за цикл, умноженной на 44 цикла.".format(
        net_a=fmt_usd(A["total_net_usd"], sign=True), net_b=fmt_usd(B["total_net_usd"], sign=True),
        rt_a=fmt_usd(1.90), rt_b=fmt_usd(3.10))))

story += figure(f"{ASSETS}/era_equity.png",
                "Рис. 2. Накопленный чистый результат по двум сценариям комиссии Aster, "
                "1000 USDT на ногу, фандинг исключён.")

story.append(Spacer(1, 8))
story.append(make_table(
    ["Показатель", "Сценарий A (General)", "Сценарий B (группа B)"],
    [
        ["Число сделок", "44", "44"],
        ["Прибыльных / убыточных", "44 / 0", "44 / 0"],
        ["из них схождение / принудительное", "43 / 1", "43 / 1"],
        ["Валовая прибыль (спред)", fmt_usd(A["total_gross_usd"]), fmt_usd(B["total_gross_usd"])],
        ["Комиссии всего", fmt_usd(A["total_fees_usd"]), fmt_usd(B["total_fees_usd"])],
        ["Чистый результат", fmt_usd(A["total_net_usd"], sign=True), fmt_usd(B["total_net_usd"], sign=True)],
        ["Средняя чистая прибыль на сделку", fmt_usd(A["avg_net_per_trade"], sign=True),
         fmt_usd(B["avg_net_per_trade"], sign=True)],
        ["Лучшая сделка", fmt_usd(A["best_trade"], sign=True), fmt_usd(A["best_trade"] - 1.20, sign=True)],
        ["Худшая сделка (без принудительной)", fmt_usd(2.33, sign=True), fmt_usd(1.13, sign=True)],
        ["Время в позиции", "523 мин (36.3%)", "523 мин (36.3%)"],
    ],
    [0.4, 0.3, 0.3]))
story.append(Spacer(1, 6))
story.append(Paragraph("Таблица 3. Сводные результаты бэктеста по сценариям комиссий", S["caption"]))
story.append(Spacer(1, 12))

story.append(para(
    "Экономика отдельного цикла прочная. Валовый захват между порогами варьировался от 0.40% "
    "(минимально возможный) до 1.03% (вход на проколе +0.96% с выходом у нуля - сделка №20); в денежном "
    "выражении - от $4.00 до $10.17 на объём 1000{nb}USDT. После вычитания {rt_a} комиссий сценария A "
    "чистый диапазон обычных сделок составил {lo} - {hi}; принудительное закрытие на границе окна "
    "добавило {forced}. Существенно, что нижняя граница чистого захвата ($2.10 в сценарии A, $0.90 в "
    "сценарии B) гарантирована конструкцией порогов, а не везением: любой цикл, завершившийся схождением, "
    "не может стоить дешевле разницы порогов минус комиссия. Повышение комиссии Aster до 0.1% отбирает "
    "28.9% чистого результата ({delta} за сутки) - меньше, чем 24-26% у DOOD, потому что валовый захват "
    "на цикл здесь выше.".format(nb=NBSP, rt_a=fmt_usd(1.90), lo=fmt_usd(2.10, sign=True),
                                  hi=fmt_usd(8.27, sign=True), forced=fmt_usd(0.68, sign=True),
                                  delta=fmt_usd(52.80))))

# ================= 5. Анализ сделок =================
story += h1_block("5. Анализ сделок", para(
    "Средняя длительность цикла - {mean:.1f} минуты, медианная - {med:.0f} минут; 31.8% сделок завершились "
    "за 5 минут или быстрее, а самая долгая позиция держалась 85 минут (сделка №39 во время ночного "
    "затишья, когда спред «залип» у уровня -0.8%). Четыре сделки длились дольше 30 минут - это естественный "
    "хвост распределения: вход на экстремуме спреда случается как раз тогда, когда рынки разошлись "
    "сильнее обычного, и возврат занимает больше времени. Короткий медианный цикл - залог низкой "
    "чувствительности к фандингу: при интервале начисления 4 часа большинство позиций либо вообще не "
    "пересекают момент выплаты, либо пересекают один раз.".format(mean=DUR["mean"], med=DUR["median"])))

story += figure(f"{ASSETS}/era_hist.png",
                "Рис. 3. Распределение минутных значений спреда за 24 часа: максимум массы "
                "сосредоточен в зоне -0.2…-0.6%, левый хвост до -2.0% короткий, положительные "
                "значения редки.")

story.append(Spacer(1, 8))
story.append(make_table(
    ["#", "Направление", "Вход, %", "Выход, %", "Минут", "Чистая P&L"],
    [[str(t["n"]),
      "лонг Aster" if t["dir"] == "long_aster" else "шорт Aster",
      "%.3f" % t["spread_in"], "%.3f" % t["spread_out"],
      str(t["dur"]), fmt_usd(t["net"], sign=True)] for t in TOP5],
    [0.08, 0.26, 0.16, 0.16, 0.14, 0.2]))
story.append(Spacer(1, 6))
story.append(Paragraph("Таблица 4. Пять лучших сделок бэктеста (сценарий A)", S["caption"]))
story.append(Spacer(1, 12))

story.append(para(
    "Лучшие сделки объединяет одна черта: вход на резких проколах спреда за пределы -0.85% или +0.7% с "
    "быстрым возвратом. Такие проколы обычно вызваны крупным рыночным ордером на одной из площадок, "
    "временно сдвинувшим цену относительно другой биржи. Сделка №20 показательна: спред +0.96% схлопнулся "
    "до -0.07% за десять минут, принеся {best} чистыми - это единственная крупная сделка в «непривычном» "
    "направлении (шорт Aster), и она совпала с моментом почти полного закрытия суточного дисконта. "
    "В реальном исполнении именно прокольные сделки наиболее уязвимы: пока рыночный ордер объёмом "
    "1000{nb}USDT дойдёт до стакана тонкой монеты, цена «прокола» может уйти, а фактическая цена "
    "заполнения окажется заметно хуже свечной - количественная оценка этого эффекта дана в разделе 7."
    .format(best=fmt_usd(A["best_trade"], sign=True), nb=NBSP)))

# ================= 6. Чувствительность =================
story += h1_block("6. Чувствительность к порогам", para(
    "Чтобы оценить устойчивость результата к выбору параметров, прогон выполнен на сетке порогов: вход "
    "0.4-1.0% с шагом 0.2 п.п., выход 0.1-0.3%. Ниже приведены чистый результат (сценарий A) и число "
    "совершённых циклов для каждой комбинации."))

grid_rows = []
for e in SEN["entries"]:
    row = ["%.1f%%" % e]
    for x in SEN["exits"]:
        net = SEN["net"]["%s|%s" % (e, x)]
        cnt = SEN_CNT["%s|%s" % (e, x)]
        row.append("%s<br/><font size=7.5 color='#5a7a96'>%d цикл.</font>" % (fmt_usd(net, sign=True), cnt))
    grid_rows.append(row)
story.append(Spacer(1, 10))
story.append(make_table(
    ["Вход \\ Выход", "выход 0.1%", "выход 0.2%", "выход 0.3%"],
    grid_rows,
    [0.25, 0.25, 0.25, 0.25]))
story.append(Spacer(1, 6))
story.append(Paragraph("Таблица 5. Чистый результат (сценарий A) и число циклов на сетке порогов", S["caption"]))
story.append(Spacer(1, 12))

story.append(para(
    "Три наблюдения. Первое: выбранная комбинация 0.6/0.2 устойчива и близка к оптимуму - {sel}, тогда "
    "как максимум сетки достигается на шаг левее (вход 0.5%, выход 0.2% - {best_cell} на 68 циклах). "
    "Разница в 18% покупается удвоением числа входов с 44 до 68, то есть удвоением комиссионного оборота "
    "и операционной нагрузки; в живом исполнении, где каждый вход платит реальный слиппедж, преимущество "
    "0.5% сходит на нет. Второе: результат робастен в блоке входов 0.4-0.6% ({lo} - {hi} на девяти "
    "комбинациях) - стратегия не подгонялась под единичный эпизод. Третье: пороги 0.8-1.0% дают {p8} и "
    "{p10} соответственно: сделок слишком мало (18 и 7 за сутки), и редкость входов не компенсирует "
    "выросший захват. В этих данных стратегия живёт за счёт баланса частоты и качества, и точка 0.6/0.2 "
    "лежит практически в оптимуме этого баланса.".format(
        sel=fmt_usd(182.31, sign=True), best_cell=fmt_usd(216.67, sign=True),
        lo=fmt_usd(167.50, sign=True), hi=fmt_usd(216.67, sign=True),
        p8=fmt_usd(111.64, sign=True), p10=fmt_usd(55.84, sign=True))))

# ================= 7. Ограничения =================
story += h1_block("7. Ограничения и риски реального исполнения", para(
    "Полученные цифры следует читать как верхнюю границу возможностей стратегии в идеальных условиях, "
    "а не как ожидаемый доход. Ниже перечислены издержки и риски, которые бэктест сознательно не учитывает. "
    "Ключевое отличие от теста DOODUSDT: для ERA мы дополнили теоретическую оценку живым замером глубины "
    "стакана обеих бирж сразу после окна теста (1000{nb}USDT на ногу, снапшот 28.10.2026 12:22 МСК)."
    .format(nb=NBSP)))

story.append(Spacer(1, 8))
story.append(make_table(
    ["Показатель (1000 USDT на ногу)", "Aster", "Bybit"],
    [
        ["Ширина top-of-book, %", "0.557%", "0.048%"],
        ["Слиппедж покупки $1000 (к mid)", "+0.43%", "+0.09%"],
        ["Слиппедж продажи $1000 (к mid)", "0.61%", "0.09%"],
        ["Исполнимый спред «лонг Aster / шорт Bybit», gross", "+0.265%", "-"],
        ["Исполнимый спред «лонг Bybit / шорт Aster», gross", "-1.475%", "-"],
        ["net_edge после комиссий круга 0.19%", "+0.075%", "-"],
    ],
    [0.46, 0.27, 0.27]))
story.append(Spacer(1, 6))
story.append(Paragraph("Таблица 6. Живой замер стакана ERAUSDT сразу после окна теста (VWAP по 50 уровням)", S["caption"]))
story.append(Spacer(1, 12))

story.append(Paragraph("<b>1. Проскальзывание и спред bid-ask.</b> Модель заполняет обе ноги по цене "
    "закрытия минуты. Реально каждая из четырёх ног исполняется рыночным ордером против стакана. Замер "
    "показывает: полный круг трения (ширина бука + глубинный слиппедж обеих площадок, туда-обратно) "
    "составляет сейчас ~1.4% - Aster даёт ~1.04% из них, Bybit ~0.18%, комиссии ~0.19%. Это в 3.5 раза "
    "больше гарантированного захвата 0.4%: в текущем состоянии стакана типичный цикл 0.6/0.2 при "
    "taker-taker исполнении убыточен, несмотря на идеальную бэктест-механику. На DOOD оценка круга была "
    "0.5-0.8% - стакан ERA на Aster заметно тоньше.".format(nb=NBSP), S["body"]))
story.append(Spacer(1, 6))
story.append(Paragraph("<b>2. Что с этим делать: порог или maker.</b> Два рабочих пути. Либо поднять порог "
    "входа до уровня, покрывающего круг трения с запасом (ориентир 1.5-2.0% для taker-taker при текущей "
    "глубине - таких минут в сутках почти нет), либо перейти на лимитные ордера: maker-заявка на Aster "
    "устраняет 0.5+ п.п. ширины бука и режет комиссию, ценой риска незаполнения одной из ног. Промежуточный "
    "вариант - smaller notional: слиппедж глубины масштабируется с объёмом, и при $300-400 на ногу круг "
    "трения сжимается до ~0.9-1.0%. Практический вердикт: для ERA taker-версия окупается только на редких "
    "экстремумах спреда ≥1.5%, базовым режимом должна быть maker-пара или сидеть вне рынка.", S["body"]))
story.append(Spacer(1, 6))
story.append(Paragraph("<b>3. Латентность и внутриминутная траектория.</b> Минутная свеча не показывает, "
    "в какой момент внутри минуты спред коснулся порога и успел ли он продержаться до одновременного "
    "исполнения обеих ног. При задержке 0.5-2 секунды между биржами цена второй ноги может отъехать на "
    "несколько базисных пунктов. Окно «нога-в-одиночестве» между заполнениями - прямой ценовой риск, "
    "который в боте покрывается 9-шаговой схемой исполнения с проверками заполнения и откатом.", S["body"]))
story.append(Spacer(1, 6))
story.append(Paragraph("<b>4. Фандинг исключён.</b> На момент теста обе площадки показывали отрицательный "
    "фандинг: Aster -0.31% и Bybit -0.28% за 4-часовой интервал (шорт платит лонгу). Для хеджа «лонг "
    "Aster + шорт Bybit» эффект почти нейтрален: лонг-нога получает ~0.31%, шорт-нога платит ~0.28%, "
    "нетто ≈ +0.03% за интервал в пользу позиции. Со средней длительностью цикла 11.9 минут момент выплаты "
    "пересекают единицы сделок из 44. Однако ставки такого масштаба волатильны и могут сменить знак; перед "
    "боевым запуском фандинг стоит вернуть в модель фильтром «не открывать за N минут до начисления» - в "
    "конфиге бота для этого есть поле fundingBufferPct.", S["body"]))
story.append(Spacer(1, 6))
story.append(Paragraph("<b>5. Специфика DEX-исполнения.</b> На Aster добавляются издержки, которых нет у "
    "CEX-пары: комиссии сети при переводе маржи, необходимость держать запас USDT под оба плеча, механизмы "
    "ADL и ликвидаций при изолированной марже. Ни одна из этих статей не учтена; при активной торговле "
    "каждая съедает доли процента с оборота. Дополнительный фактор - сама ликвидность: оборот ERA на Aster "
    "за сутки ~$235 тыс. против $6.7 млн на Bybit, поэтому любое крупное движение цены сначала происходит "
    "на Bybit, а Aster догоняет с задержкой и уширенным буком - именно это создаёт и спред, и его "
    "стоимость захвата.", S["body"]))
story.append(Spacer(1, 10))

story.append(para(
    "Сводная оценка: бэктест подтверждает, что спред ERA жив, стабильно смещён в сторону дисконта Aster и "
    "возвращается к нулю 44 раза в сутки, но при taker-исполнении и текущей глубине стакана экономику цикла "
    "0.6/0.2 съедает ширина бука Aster. Безубыточная конфигурация для живой торговли - либо maker-исполнение "
    "на обеих ногах (тогда круг трения сжимается до ~0.2-0.3% и порог 0.6/0.2 снова становится прибыльным), "
    "либо ожидание экстремумов ≥1.5-2.0% при taker, либо снижение объёма ноги до $300-400 с компенсирующим "
    "ростом частоты. Все три режима настраиваются в боте без изменения кода: пороги - полями "
    "entryThresholdPct/exitThresholdPct, объём - tradeUsdPerPair, сценарии комиссий - takerFeePct."))

# ================= 8. Выводы =================
story += h1_block("8. Выводы и следующие шаги", para(
    "Логика стратегии на данных ERAUSDT подтверждается: за сутки спред между Aster и Bybit 12.9% времени "
    "находился за порогом 0.6%, все 43 цикла, завершённые схождением, закрылись в плюс, чистый результат "
    "после комиссий - {net_b}-{net_a} в зависимости от тарифной группы Aster. Порог входа 0.6% дал более "
    "прочную экономику цикла, чем 0.5% в тесте DOODUSDT: гарантированный захват $4.00 покрывает комиссию "
    "даже дорогого сценария B с запасом, а средняя чистая прибыль сделки {avg} - на уровне лучших "
    "показателей предыдущего теста. Робастность в блоке входов 0.4-0.6% говорит о том, что результат не "
    "подгонка под единичный эпизод.".format(net_b=fmt_usd(B["total_net_usd"], sign=True),
                                             net_a=fmt_usd(A["total_net_usd"], sign=True),
                                             avg=fmt_usd(A["avg_net_per_trade"], sign=True))))

story.append(para(
    "Одновременно тест с живым замером стакана зафиксировал главный практический риск: при захвате 0.4% за "
    "цикл текущая ширина бука Aster (0.56% top-of-book, ~1.04% круг) делает taker-исполнение убыточным. "
    "Практическая ценность бэктеста - подтверждение жизни спреда и его структурного смещения, а также "
    "количественная рамка для выбора режима исполнения. Разумная последовательность действий:"))

for b in [
    "запустить бумажную торговлю на ERA с maker-исполнением (лимитные заявки на обеих ногах, отмена по таймауту) и логировать фактические цены заполнения против свечных - в ledger бота для этого уже пишется capture_pct «сигнал против факта»;",
    "для taker-сценария поднять порог входа до 1.5-2.0% и включить в сигнал проверку глубины: бот отбраковывает вход, когда объём $1000 не помещается в ±0.3% от mid (depth_shortfall);",
    "вернуть фандинг в модель фильтром входа через fundingBufferPct и мониторинг ставок: текущие -0.31%/-0.28% за 4 часа почти нейтральны для хеджа, но знак не гарантирован;",
    "проверить пару на соседних монетах с более плотным буком Aster (SOL, DOGE из watchlist по умолчанию): там круг трения 0.2-0.3%, и порог 0.6/0.2 жизнеспособен при появлении расхождений;",
    "ограничить частоту и объём: лимит на число входов в час и объём ноги $300-400 снижают износ капитала комиссиями и газом до подтверждения живой экономики;",
    "повторить бэктест на 3-7 днях, чтобы отличить устойчивый режим «Aster дешевле Bybit» от суточного эпизода и собрать распределение числа циклов по дням недели.",
]:
    story.append(Paragraph(b, S["bullet"], bulletText="•"))

story.append(Spacer(1, 8))
story.append(para(
    "Следующий естественный шаг - сравнительный прогон ERA, DOOD и ликвидной пары из watchlist на одном и "
    "том же окне с одинаковой моделью издержек: это покажет, какая монета даёт лучший баланс «число циклов "
    "× захват × ширина стакана». Критерий перехода к боевому объёму остаётся прежним: если за неделю "
    "бумажной торговли фактический чистый захват после всех издержек удерживается не ниже 0.25-0.30% на "
    "цикл, а доля незаполненных maker-заявок не превышает трети циклов, стратегию можно выводить на малый "
    "боевой объём с жёстким лимитом риска на ногу; если нет - порог входа поднимается до уровня, который "
    "подскажет журнал «сигнал против исполнения»."))

# ---------------- build ----------------
doc = ReportDoc(OUT, pagesize=A4,
                leftMargin=MARGIN, rightMargin=MARGIN,
                topMargin=TOP_MARGIN, bottomMargin=BOTTOM_MARGIN,
                title="Бэктест спред-арбитража ERAUSDT (AsterDex / Bybit)",
                author="Z.ai", creator="Z.ai",
                subject="Суточный бэктест межбиржевой спред-стратегии: вход 0.6%, выход 0.2%, 1000 USDT на ногу")
doc.multiBuild(story)
print("body built:", OUT)
