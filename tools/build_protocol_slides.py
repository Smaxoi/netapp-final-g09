"""Build Tang's editable S16 slides and a printable, self-contained HTML copy.

Install optional dependencies: python -m pip install -r tools/requirements-slides.txt
"""

import html
import json
from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.util import Inches, Pt

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
BASE = "唐偉捷協定層簡報"
NAVY, TEAL, INK = "17324D", "087E8B", "24364B"
PALE, MUTED = "EFF5F8", "5D6C7D"
FONT = "Microsoft JhengHei"


def color(value):
    return RGBColor.from_string(value)


def box(slide, x, y, width, height, fill):
    shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y),
                                   Inches(width), Inches(height))
    shape.fill.solid()
    shape.fill.fore_color.rgb = color(fill)
    shape.line.fill.background()
    return shape


def text(slide, x, y, width, height, content, size, fill=INK, bold=False, center=False):
    shape = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(width), Inches(height))
    frame = shape.text_frame
    frame.word_wrap = True
    frame.margin_left = frame.margin_right = Inches(0.03)
    frame.margin_top = frame.margin_bottom = 0
    for index, line in enumerate(content.split("\n")):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.text = line
        paragraph.font.name = FONT
        paragraph.font.size = Pt(size)
        paragraph.font.bold = bold
        paragraph.font.color.rgb = color(fill)
        paragraph.space_after = Pt(3)
        if center:
            paragraph.alignment = PP_ALIGN.CENTER
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    return shape


def build_pptx(slides):
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333333), Inches(7.5)
    prs.core_properties.title = "G09 唐偉捷：協定層與訊息處理"
    prs.core_properties.author = "G09 唐偉捷；OpenAI Codex 協助整理"
    for index, data in enumerate(slides, 1):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        box(slide, 0, 0, 13.333333, 1.5, NAVY)
        box(slide, 0, 0, 0.13, 1.5, TEAL)
        text(slide, .55, .20, 12.2, .28, "G09 / BC 1.0 / PROTOCOL", 11, "98E3E5", True)
        text(slide, .55, .55, 12.2, .51, data["title"], 27, "FFFFFF", True)
        text(slide, .55, 1.10, 12.2, .24, data["lead"], 12, "D9E6EE")
        for number, point in enumerate(data["points"]):
            y = 1.85 + number * 1.5
            box(slide, .55, y, 6.55, 1.3, PALE)
            box(slide, .55, y, .05, 1.3, TEAL)
            text(slide, .76, y + .10, 6.10, .32, point["title"], 18, TEAL, True)
            text(slide, .76, y + .48, 6.10, .64, point["body"], 16)
        text(slide, 7.57, 1.77, 5.13, .32, "處理路徑", 13, TEAL, True)
        count = len(data["flow"])
        step = min(.87, 4.40 / count)
        for number, label in enumerate(data["flow"]):
            y = 2.24 + number * step
            box(slide, 7.57, y, 5.13, step - .20, NAVY)
            text(slide, 7.70, y + .02, 4.87, step - .24, label, 15, "FFFFFF", center=True)
            if number < count - 1:
                text(slide, 9.64, y + step - .18, 1, .18, "↓", 12, TEAL, center=True)
        text(slide, .55, 6.86, 11.7, .32, data["source"], 9, MUTED)
        text(slide, 12.25, 6.85, .5, .34, f"{index:02}", 13, TEAL, True, center=True)
        slide.notes_slide.notes_text_frame.text = data["notes"]
    target = DOCS / f"{BASE}.pptx"
    prs.save(target)
    return target


def build_html(slides):
    escape = html.escape
    pages = []
    for index, data in enumerate(slides, 1):
        cards = "".join(f'<article><h2>{escape(p["title"])}</h2><p>{escape(p["body"])}</p></article>'
                        for p in data["points"])
        flow = '<span class="arrow">↓</span>'.join(f'<div class="node">{escape(s)}</div>'
                                                  for s in data["flow"])
        pages.append(f'''<section class="slide" id="slide-{index}">
<header><small>G09 / BC 1.0 / PROTOCOL</small><h1>{escape(data["title"])}</h1><p>{escape(data["lead"])}</p></header>
<main>{cards}</main><aside><h2>處理路徑</h2>{flow}</aside>
<footer>{escape(data["source"])}</footer><b class="page">{index:02}</b></section>''')
    css = '''
@page { size: 13.333333in 7.5in; margin: 0; }
* { box-sizing: border-box; }
body { margin: 0; background: #dce5ed; color: #24364b; font-family: "Microsoft JhengHei", sans-serif; }
.slide { position: relative; width: 13.333333in; height: 7.5in; background: white; overflow: hidden; break-after: page; }
.slide:last-child { break-after: auto; }
header { height: 1.5in; background: #17324d; color: white; padding: .20in .55in; border-left: .13in solid #087e8b; }
small { color: #98e3e5; font-size: 11pt; font-weight: bold; }
h1 { font-size: 27pt; line-height: 1.18; margin: .10in 0 .10in; }
header p { font-size: 12pt; color: #d9e6ee; margin: 0; }
main { position: absolute; left: .55in; top: 1.85in; width: 6.55in; }
article { height: 1.3in; margin-bottom: .20in; padding: .10in .18in; background: #eff5f8; border-left: .05in solid #087e8b; }
article h2 { font-size: 18pt; color: #087e8b; margin: 0 0 .10in; }
article p { font-size: 16pt; line-height: 1.28; white-space: pre-line; margin: 0; }
aside { position: absolute; left: 7.57in; top: 1.80in; width: 5.13in; }
aside h2 { font-size: 13pt; color: #087e8b; margin: 0 0 .20in; }
.node { min-height: .50in; padding: .10in; color: white; background: #17324d; text-align: center; font-size: 15pt; }
.arrow { display: block; text-align: center; height: .19in; color: #087e8b; font-size: 12pt; }
footer { position: absolute; left: .55in; bottom: .33in; width: 11.7in; font-size: 9pt; color: #5d6c7d; }
.page { position: absolute; right: .55in; bottom: .35in; font-size: 13pt; color: #087e8b; }
@media print { body { background: white; } .slide { -webkit-print-color-adjust: exact; print-color-adjust: exact; } }
'''
    target = DOCS / f"{BASE}.html"
    target.write_text('<!doctype html><html lang="zh-Hant"><meta charset="utf-8">'
                      f'<title>{BASE}</title><style>{css}</style><body>'
                      + "\n".join(pages) + '</body></html>', encoding="utf-8")
    return target


def main():
    slides = json.loads((DOCS / "唐偉捷簡報資料.json").read_text(encoding="utf-8"))
    pptx_path = build_pptx(slides)
    html_path = build_html(slides)
    print(pptx_path)
    print(html_path)


if __name__ == "__main__":
    main()
