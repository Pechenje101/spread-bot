# -*- coding: utf-8 -*-
"""Build body PDF for DOODUSDT backtest report (Report route, ReportLab, Template 07 body palette)."""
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
OUT = "/home/z/my-project/scripts/body_dood.pdf"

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
with open(f"{SCRIPTS}/backtest_results.json") as f:
    R = json.load(f)
with open(f"{SCRIPTS}/backtest_extra.json") as f:
    X = json.load(f)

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
    canvas.drawString(MARGIN, PAGE_H - 40, "Бэктест спред-арбитража DOODUSDT · AsterDex / Bybit")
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
    "DOODUSDT: одна и та же монета торгуется на бирже AsterDex и на Bybit, а робот покупает фьючерс там, "
    "где дешевле, и одновременно продаёт там, где дороже. Вход в позицию выполняется при расхождении цен "
    "на 0.5% и более, выход - при схождении спреда до 0.2%. Объём каждой ноги зафиксирован на уровне "
    "1000{nb}USDT, совокупная экспозиция одной сделки составляет 2000{nb}USDT. По требованию владельца "
    "стратегии финансирование (funding) в расчёт не включалось: тест изолирует чистую механику спреда и "
    "комиссионные издержки.".format(nb=NBSP)))

story.append(Spacer(1, 6))
story.append(kpi_row([
    ("116", "сделок за 24 часа"),
    (fmt_usd(A["total_net_usd"], sign=True), "чистый результат (General)"),
    ("100%", "прибыльных сделок"),
    ("64.6%", "времени в позиции"),
]))
story.append(Spacer(1, 14))

story.append(para(
    "За окно наблюдения с 04:14 до 04:12 МСК следующих суток (1439 минутных свечей) стратегия совершила "
    "116 полных циклов «вход-выход». Валовая прибыль от захвата спреда составила {gross}, комиссионные "
    "издержки четырёх taker-ног - {rt_a} за цикл в сценарии A (Aster, группа General, taker 0.04%) и "
    "{rt_b} в сценарии B (Aster, группа B, taker 0.1%). Чистый итог - {net_a} в сценарии A и {net_b} "
    "в сценарии B - эквивалентен примерно 25% и 18% от задействованного капитала за одни сутки. Ни одна "
    "из 116 сделок не закрылась с убытком: минимальная чистая прибыль сделки составила {worst}, "
    "максимальная - {best}.".format(
        gross=fmt_usd(A["total_gross_usd"]), rt_a=fmt_usd(1.90), rt_b=fmt_usd(3.10),
        net_a=fmt_usd(A["total_net_usd"], sign=True), net_b=fmt_usd(B["total_net_usd"], sign=True),
        worst=fmt_usd(A["worst_trade"], sign=True), best=fmt_usd(A["best_trade"], sign=True))))

story.append(para(
    "Столь высокий результат - прямое следствие допущений «идеального исполнения», а не готовый прогноз "
    "доходности. Модель заполняет ордера по цене закрытия минутной свечи без проскальзывания, без "
    "задержек между биржами и без учёта разницы между последней сделкой и исполняемой ценой в стакане. "
    "Реальный спред между ценами покупки и продажи (bid-ask), глубина стакана тонкого актива и сетевые "
    "задержки способны поглотить значительную часть захваченных 0.3%. Раздел 7 подробно разбирает, какие "
    "издержки остались за кадром и при каком пороге входа стратегия остаётся прибыльной в реальных "
    "условиях."))

# ================= 2. Методика =================
story += h1_block("2. Методика и параметры", para(
    "Бэктест построен на минутных свечах (close-ценах) DOODUSDT, полученных напрямую из публичных API "
    "обеих бирж: Bybit v5 (категория linear) и AsterDex (Binance-совместимый REST-интерфейс fapi). "
    "Минутные метки времени выровнены по пересечению: в расчёт вошли 1439 минут, в которых есть данные "
    "обоих рынков. Спред определяется как относительное отклонение цены Aster от цены Bybit: "
    "spread = (P<sub>aster</sub> - P<sub>bybit</sub>) / P<sub>bybit</sub> × 100%. Положительный спред "
    "означает, что Aster дороже, отрицательный - что дешевле."))

story.append(Spacer(1, 10))
story.append(make_table(
    ["Параметр", "Значение"],
    [
        ["Инструмент", "DOODUSDT, USDT-маржированный перпетуал"],
        ["Биржи", "AsterDex (DEX, ордербук) и Bybit (CEX)"],
        ["Период", "27.10.2026 04:14 - 28.10.2026 04:12 МСК (24 часа)"],
        ["Разрешение данных", "минутные свечи, 1439 наблюдений"],
        ["Порог входа", "расхождение |спред| ≥ 0.5%"],
        ["Порог выхода", "схождение |спред| ≤ 0.2%"],
        ["Направление", "лонг дешёвой ноги, шорт дорогой ноги (market-neutral)"],
        ["Объём позиции", "1000{nb}USDT на каждую ногу (2000{nb}USDT на цикл)".format(nb=NBSP)],
        ["Комиссия Bybit, taker", "0.055% за ордер"],
        ["Комиссия Aster, taker", "сценарий A: 0.04% (General); сценарий B: 0.1% (группа B)"],
        ["Фандинг", "исключён из расчёта (по требованию)"],
        ["Проскальзывание", "не моделируется (заполнение по close минутной свечи)"],
        ["Открытая позиция в конце", "принудительное закрытие по последним ценам"],
    ],
    [0.34, 0.66]))
story.append(Spacer(1, 6))
story.append(Paragraph("Таблица 1. Параметры бэктеста", S["caption"]))
story.append(Spacer(1, 14))

story.append(para(
    "Логика симуляции - конечный автомат с двумя состояниями. Пока позиции нет, на каждой минуте "
    "проверяется условие входа: если модуль спреда достиг 0.5%%, открываются обе ноги - лонг на бирже с "
    "меньшей ценой и шорт на бирже с большей ценой. Пока позиция открыта, проверяется условие выхода: "
    "схождение спреда обратно в коридор |спред| ≤ 0.2%% закрывает обе ноги рыночными ордерами. Одновременная "
    "работа нескольких позиций не допускается; после выхода цикл может начаться заново на той же минуте, "
    "если спред снова вышел за порог входа (в данных таких случаев не было). Прибыль цикла складывается "
    "из дохода двух ног: для лонга - рост цены инструмента, для шорта - падение; из неё вычитаются "
    "комиссии четырёх сделок."))

story.append(para(
    "Комиссионная модель использует две оценки для Aster, потому что ставка зависит от группы контракта: "
    "для «Crypto General» документация Aster указывает taker 0.04%, для группы B (часть новых и мелких "
    "листингов) - 0.1%. Куда именно отнесён DOODUSDT в момент торговли, из открытой документации "
    "однозначно не видно, поэтому оба сценария приводятся параллельно: сценарий A даёт стоимость круга "
    "{rt_a} (четыре taker-ноги), сценарий B - {rt_b}. Комиссия Bybit фиксирована - 0.055% за ногу. "
    "Отметим, что гарантированный минимальный захват стратегии равен разнице порогов: (0.5 - 0.2)% от "
    "1000{nb}USDT = $3.00 за цикл, что покрывает комиссию сценария A с запасом $1.10 и комиссию "
    "сценария B - лишь на $0.10.".format(rt_a=fmt_usd(1.90), rt_b=fmt_usd(3.10), nb=NBSP)))

# ================= 3. Спред =================
story += h1_block("3. Спред: данные и динамика", para(
    "За сутки спред DOODUSDT между Aster и Bybit вёл себя как устойчивая осциллирующая величина с "
    "выраженным отрицательным смещением: среднее значение составило {mean:.3f}%, медиана {median:.3f}% при "
    "стандартном отклонении {std:.3f} п.п. Экстремумы - от +{max:.3f}% (Aster дороже) до {min:.3f}% "
    "(Aster дешевле). Существенно, что коридор |спред| ≥ 0.5% наблюдался в {ge:.1f}% всех минут - больше "
    "трети суток, а зона схождения |спред| ≤ 0.2% - только {le:.1f}% минут. Иными словами, рынки "
    "значительную часть времени жили «врозь», что и создало сырьё для 116 циклов.".format(
        mean=SP["mean"], median=SP["median"], std=SP["std"], max=SP["max"], min=SP["min"],
        ge=SP["pct_time_ge_entry"], le=SP["pct_time_le_exit"])))

story += figure(f"{ASSETS}/bt_spread.png",
                "Рис. 1. Спред DOODUSDT (Aster - Bybit) на минутных данных, 27-28.10.2026, МСК. "
                "Зелёный пунктир - пороги входа ±0.5%, красные точки - пороги выхода ±0.2%, "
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
        ["Доля минут с |спред| ≥ 0.5%", "%.1f%%" % SP["pct_time_ge_entry"]],
        ["Доля минут с |спред| ≤ 0.2%", "%.1f%%" % SP["pct_time_le_exit"]],
        ["Сделок «лонг Aster»", "%d из %d" % (LS["long_aster"], A["n_trades"])],
        ["Сделок «шорт Aster»", "%d из %d" % (LS["short_aster"], A["n_trades"])],
    ],
    [0.5, 0.5]))
story.append(Spacer(1, 6))
story.append(Paragraph("Таблица 2. Статистика спреда за окно наблюдения", S["caption"]))
story.append(Spacer(1, 12))

story.append(para(
    "Главная структурная особенность - асимметрия направлений: {la} из {n} сделок открыты лонгом по Aster "
    "против Bybit, и лишь {sa} - в обратную сторону. Весь день Aster в среднем был дешевле Bybit на 0.4%, "
    "и практически каждый выход спреда за -0.5% возвращался в коридор за считанные минуты. Такая "
    "устойчивость дисконта у DEX-биржи относительно CEX - типичная картина для молодых площадок: она "
    "объясняется сочетанием меньшей арбитражной активности, издержек перевода капитала между venues и "
    "различий в базовой ставке фандинга. Для стратегии это означает, что направление сделок предсказуемо, "
    "но одновременно служит напоминанием: устойчивый дисконт существует потому, что его арбитраж не "
    "бесплатен (подробнее - в разделе 7).".format(la=LS["long_aster"], n=A["n_trades"],
                                                    sa=LS["short_aster"])))

# ================= 4. Результаты =================
story += h1_block("4. Результаты бэктеста", para(
    "Кривая накопленного чистого результата растёт почти линейно: сделок много, каждая короткая, "
    "просадки внутри дня отсутствуют, поскольку ни один цикл не закрылся в минус. К середине суток "
    "(около 13:00 МСК) накоплено ~$250 в сценарии A, к концу окна - {net_a}. В сценарии B (комиссия "
    "Aster 0.1%) итог ниже - {net_b}, причём разрыв между кривыми соответствует ровно разнице комиссий: "
    "{rt_a} за цикл против {rt_b}, умноженной на 116 циклов.".format(
        net_a=fmt_usd(A["total_net_usd"], sign=True), net_b=fmt_usd(B["total_net_usd"], sign=True),
        rt_a=fmt_usd(1.90), rt_b=fmt_usd(3.10))))

story += figure(f"{ASSETS}/bt_equity.png",
                "Рис. 2. Накопленный чистый результат по двум сценариям комиссии Aster, "
                "1000 USDT на ногу, фандинг исключён.")

story.append(Spacer(1, 8))
story.append(make_table(
    ["Показатель", "Сценарий A (General)", "Сценарий B (группа B)"],
    [
        ["Число сделок", "116", "116"],
        ["Прибыльных / убыточных", "116 / 0", "116 / 0"],
        ["Валовая прибыль (спред)", fmt_usd(A["total_gross_usd"]), fmt_usd(B["total_gross_usd"])],
        ["Комиссии всего", fmt_usd(A["total_fees_usd"]), fmt_usd(B["total_fees_usd"])],
        ["Чистый результат", fmt_usd(A["total_net_usd"], sign=True), fmt_usd(B["total_net_usd"], sign=True)],
        ["Средняя чистая прибыль на сделку", fmt_usd(A["avg_net_per_trade"], sign=True),
         fmt_usd(B["avg_net_per_trade"], sign=True)],
        ["Лучшая сделка", fmt_usd(A["best_trade"], sign=True), fmt_usd(A["best_trade"] - 1.20, sign=True)],
        ["Худшая сделка", fmt_usd(A["worst_trade"], sign=True), fmt_usd(A["worst_trade"] - 1.20, sign=True)],
        ["Время в позиции", "929 мин (64.6%)", "929 мин (64.6%)"],
        ["Принудительных закрытий", "0", "0"],
    ],
    [0.4, 0.3, 0.3]))
story.append(Spacer(1, 6))
story.append(Paragraph("Таблица 3. Сводные результаты бэктеста по сценариям комиссий", S["caption"]))
story.append(Spacer(1, 12))

story.append(para(
    "Экономика отдельного цикла устроена просто и прозрачно. Валовый захват между порогами варьировался "
    "от 0.30% (минимально возможный) до 1.75% (вход на экстремуме -1.55%); в денежном выражении - от "
    "$3.00 до $15.28 на объём 1000{nb}USDT. После вычитания {rt_a} комиссий сценария A чистый диапазон "
    "составил {lo} - {hi}. Обратите внимание на нижнюю границу: она всего на 10-25 центов выше нуля в "
    "сценарии B для маргинальных сделок. Именно поэтому повышение комиссии Aster до 0.1% отбирает у "
    "стратегии почти четверть чистого результата ($139.20 за сутки), хотя число и направление сделок "
    "не меняются вовсе.".format(nb=NBSP, rt_a=fmt_usd(1.90),
                                  lo=fmt_usd(1.10, sign=True), hi=fmt_usd(13.38, sign=True))))

# ================= 5. Анализ сделок =================
story += h1_block("5. Анализ сделок", para(
    "Средняя длительность цикла - {mean:.1f} минуты, медианная - {med:.1f} минуты; половина всех сделок "
    "завершилась за 5 минут или быстрее, а самая долгая позиция держалась 90 минут. Короткий жизненный "
    "цикл позиции - залог низкой чувствительности к фандингу: при типовых интервалах начисления 1-8 часов "
    "большинство циклов либо вообще не пересекают момент выплаты, либо пересекают один раз. Быстрые входы "
    "и выходы одновременно означают высокие требования к исполнению: 232 рыночных ордера за сутки - это "
    "примерно один ордер каждые шесть минут круглые сутки.".format(mean=DUR["mean"], med=DUR["median"])))

story += figure(f"{ASSETS}/bt_hist.png",
                "Рис. 3. Распределение минутных значений спреда за 24 часа: максимум массы "
                "сосредоточен в зоне -0.2…-0.6%, правый хвост положительных значений короткий.")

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
    "Лучшие сделки объединяет одна черта: вход на резких проколах спреда ниже -1.0% с быстрым возвратом. "
    "Такие проколы обычно вызваны крупным рыночным ордером на одной из площадок, который временно сдвигает "
    "цену относительно другой биржи. Сделка №44 показательна: спред -1.55% схлопнулся до -0.05% всего за "
    "одну минуту, принеся {best} чистыми. В реальном исполнении именно такие сделки наиболее уязвимы: пока "
    "рыночный ордер объёмом 1000{nb}USDT дойдёт до стакана тонкой монеты, цена «прокола» может уйти, а "
    "фактическая цена заполнения окажется заметно хуже свечной.".format(best=fmt_usd(13.38, sign=True),
                                                                          nb=NBSP)))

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
    "Три наблюдения. Первое: выбранная комбинация 0.5/0.2 почти оптимальна - максимум достигается лишь "
    "на один шаг правее, при выходе 0.3% ({best_cell}), потому что более ранний выход освобождает капитал "
    "и увеличивает число циклов со 116 до 167, что компенсирует снижение захвата с 0.3% до 0.2% на цикл. "
    "Второе: результат стабилен в широком диапазоне входов 0.4-0.6% - все девять комбинаций этого блока "
    "дают от {lo} до {hi}. Третье: высокие пороги входа 0.8-1.0% проигрывают вдвое-втрое: сделок мало "
    "(23-65 за сутки), и редкость входов не компенсирует выросший захват. Стратегия в этих данных живёт "
    "за счёт частоты, а не величины одиночного спреда.".format(
        best_cell=fmt_usd(575.93, sign=True), lo=fmt_usd(472.32, sign=True),
        hi=fmt_usd(575.93, sign=True))))

# ================= 7. Ограничения =================
story += h1_block("7. Ограничения и риски реального исполнения", para(
    "Полученные цифры следует читать как верхнюю границу возможностей стратегии в идеальных условиях, "
    "а не как ожидаемый доход. Ниже перечислены пять групп издержек и рисков, которые бэктест "
    "сознательно не учитывает, и их влияние на экономику цикла."))

story.append(Paragraph("<b>1. Проскальзывание и спред bid-ask.</b> Модель заполняет обе ноги по одной "
    "цене закрытия минуты. Реально каждая из четырёх ног исполняется рыночным ордером против стакана: "
    "покупка по ask, продажа по bid. Для смежного актива ERA при $500 на ногу суммарное проскальзывание "
    "круга оценивалось в ~0.52%, при $5000 - в 2.02%; для 1000{nb}USDT на ногу разумная оценка - "
    "0.5-0.8% за круг. Это в полтора-два раза больше всего валового захвата стратегии (0.3%), то есть "
    "с учётом слиппеджа типичный цикл при пороге 0.5/0.2 становится убыточным на 0.4-0.7%.".format(nb=NBSP),
    S["body"]))
story.append(Spacer(1, 6))
story.append(Paragraph("<b>2. Латентность и внутриминутная траектория.</b> Минутная свеча не показывает, "
    "в какой момент внутри минуты спред коснулся порога и успел ли он продержаться до одновременного "
    "исполнения обеих ног. При задержке 0.5-2 секунды между биржами цена второй ноги может отъехать на "
    "несколько базисных пунктов - на тонком рынке и это заметно. Кроме того, между сигналом и заполнением "
    "обе ноги исполняются не синхронно: окно «нога-в-одиночестве» - это прямой ценовой риск.", S["body"]))
story.append(Spacer(1, 6))
story.append(Paragraph("<b>3. Stale prices на DEX.</b> Цена last trade на молодой DEX-площадке может "
    "обновляться редко: «свежая» минутная цена Aster иногда отражает одну сделку малым объёмом. "
    "Исполняемая цена для 433 тысяч DOOD (~1000 USDT) определяется глубиной стакана, а не последней "
    "сделкой. Устойчивый средний дисконт Aster в -0.42% как раз и говорит о наличии структурных "
    "фрикций, которые не дают арбитражёрам его закрыть.", S["body"]))
story.append(Spacer(1, 6))
story.append(Paragraph("<b>4. Фандинг исключён.</b> По требованию владельца funding не учитывался. Для "
    "позиций со средней длительностью 8 минут влияние обычно мало (0-1 начисления за цикл), однако на "
    "мем-активах ставки бывают двузначными в годовом выражении и меняют знак; при отрицательном фандинге "
    "шорт-нога платит лонгу, что напрямую уменьшает чистый результат. Перед боевым запуском фандинг "
    "стоит вернуть в модель хотя бы фильтром «не открывать за N минут до начисления».", S["body"]))
story.append(Spacer(1, 6))
story.append(Paragraph("<b>5. Специфика DEX-исполнения.</b> На Aster добавляются издержки, которых нет "
    "у CEX-пары: комиссии сети при переводе маржи, необходимость держать запас USDT под оба плеча, "
    "механизмы ADL и ликвидаций при изолированной марже. Ни одна из этих статей не учтена; каждая "
    "съедает доли процента с оборота при активной торговле 116 циклов в сутки.", S["body"]))
story.append(Spacer(1, 10))

story.append(para(
    "Сводная оценка: чтобы цикл оставался безубыточным при taker-исполнении и реалистичном "
    "проскальзывании 0.5-0.8% за круг, порог входа должен быть не ниже примерно 1.2-1.5% при выходе "
    "0.2-0.3%, либо исполнение следует перевести на лимитные ордера (maker), которые срезают комиссию "
    "в 2.5 раза и устраняют большую часть слиппеджа ценой риска незаполнения одной из ног. Для сравнения: "
    "в текущих данных порог 1.0% давал бы лишь 23-28 циклов в сутки - доходность упала бы на порядок, "
    "но именно такая логика ближе к реальности."))

# ================= 8. Выводы =================
story += h1_block("8. Выводы и следующие шаги", para(
    "Логика стратегии на данных подтверждается: за сутки спред DOODUSDT между Aster и Bybit 36% времени "
    "находился за порогом 0.5%, все 116 циклов завершились схождением до 0.2% и в плюс, чистый результат "
    "после комиссий - {net_b}-{net_a} в зависимости от тарифной группы Aster. Параметры 0.5/0.2 оказались "
    "близки к оптимуму сетки, а робастность в диапазоне входов 0.4-0.6% говорит о том, что стратегия не "
    "подгонялась под единичный удачный эпизод.".format(
        net_b=fmt_usd(B["total_net_usd"], sign=True), net_a=fmt_usd(A["total_net_usd"], sign=True))))

story.append(para(
    "Одновременно тест зафиксировал главный риск: при захвате 0.3% за цикл любой реалистичный "
    "слиппедж перевешивает валовую прибыль. Практическая ценность бэктеста - не цифра доходности, а "
    "подтверждение, что спред живёт, часто возвращается и генерирует десятки циклов в сутки. Поэтому "
    "разумная последовательность действий на пути к боевому боту выглядит так:"))

for b in [
    "запустить бумажную торговлю с моделью исполнения по глубине стакана (скользящий объём 1000 USDT по bid/ask) и логировать фактические цены заполнения против свечных;",
    "протестировать maker-исполнение: лимитные заявки на обеих ногах с отменой по таймауту - сравнить долю незаполненных циклов с экономией комиссии;",
    "вернуть фандинг в модель как фильтр входа и как статью P&L, собрав историю ставок Aster/Bybit по DOODUSDT;",
    "поднять порог входа до 0.8-1.2% для taker-сценария либо оставить 0.5% только для maker-версии;",
    "ограничить частоту: лимит на число входов в час и пауза после серии циклов снижают износ капитала комиссиями и газом.",
    "вести журнал расхождений «сигнал - исполнение» по каждой ноге: именно этот лог покажет фактический слиппедж и определит реальный безубыточный порог.",
]:
    story.append(Paragraph(b, S["bullet"], bulletText="•"))

story.append(Spacer(1, 8))
story.append(para(
    "Следующий естественный шаг - недельно-месячный бэктест той же логики на DOODUSDT и 2-3 соседних "
    "парах, чтобы отличить устойчивый режим «рынки живут врозь» от разового эпизода 27-28 октября. "
    "Для бумажного прогона заранее задаётся критерий перехода к реальному объёму: если за семь дней "
    "фактический чистый захват после всех издержек удерживается не ниже 0.20-0.25% на цикл, а доля "
    "незаполненных maker-заявок не превышает трети циклов, стратегию можно выводить на малый боевой "
    "объём с жёстким лимитом риска на ногу. Если нет - порог входа поднимается до уровня, который "
    "подскажет журнал расхождений, либо пара признаётся слишком тонкой для автоматизации."))

# ---------------- build ----------------
doc = ReportDoc(OUT, pagesize=A4,
                leftMargin=MARGIN, rightMargin=MARGIN,
                topMargin=TOP_MARGIN, bottomMargin=BOTTOM_MARGIN,
                title="Бэктест спред-арбитража DOODUSDT (AsterDex / Bybit)",
                author="Z.ai", creator="Z.ai",
                subject="Суточный бэктест межбиржевой спред-стратегии на перпетуале DOODUSDT")
doc.multiBuild(story)
print("body built:", OUT)
