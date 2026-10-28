# -*- coding: utf-8 -*-
"""Merge cover + body into final PDF with normalized A4 pages."""
from pypdf import PdfReader, PdfWriter

A4_W, A4_H = 595.28, 841.89

COVER = "/home/z/my-project/scripts/cover_dood.pdf"
BODY = "/home/z/my-project/scripts/body_dood.pdf"
OUT = "/home/z/my-project/download/Бэктест_DOODUSDT_AsterDex_Bybit.pdf"


def normalize(page):
    box = page.mediabox
    w, h = float(box.width), float(box.height)
    if abs(w - A4_W) > 0.1 or abs(h - A4_H) > 0.1:
        page.scale_to(A4_W, A4_H)
    return page


writer = PdfWriter()
writer.add_page(normalize(PdfReader(COVER).pages[0]))
for p in PdfReader(BODY).pages:
    writer.add_page(normalize(p))
writer.add_metadata({
    "/Title": "Бэктест спред-арбитража DOODUSDT (AsterDex / Bybit)",
    "/Author": "Z.ai",
    "/Creator": "Z.ai",
    "/Subject": "Суточный бэктест межбиржевой спред-стратегии: вход 0.5%, выход 0.2%, 1000 USDT на ногу, без фандинга",
})
with open(OUT, "wb") as f:
    writer.write(f)
print("merged:", OUT, "pages:", len(writer.pages))
