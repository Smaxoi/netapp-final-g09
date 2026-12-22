# -*- coding: utf-8 -*-
"""把設計報告的 Markdown 排版成 PDF。

    python -X utf8 tools/md2pdf.py 來源.md 輸出.pdf "頁尾標題"

支援的 Markdown 子集：`#`～`###` 標題、段落、`-`／`1.` 清單、`|` 表格、
``` 區塊、`>` 引用、`---` 分隔線，以及行內的 `**粗體**`、`` `程式碼` ``、連結。
用不到的語法（圖片、巢狀清單、HTML）會原樣輸出，不會當掉。

相依 reportlab，屬於開發工具，列在 requirements-dev.txt；執行時相依仍為零。
三章湊齊後把各自的 .md 接成一個檔，用同一支就能出完整報告。
"""
import html as _html
import re
import sys
import unicodedata
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, Frame, HRFlowable, PageTemplate,
                                Paragraph, Spacer, Table, TableStyle,
                                XPreformatted)

# 中文字型必須自備：reportlab 內建的 14 支標準字型沒有一個含中日韓字。
# 每組依序試，找到就用；.ttc 是字型集合，subfontIndex 指定裡面第幾套。
CJK_FONTS = [
    ("C:/Windows/Fonts/msjh.ttc", 0, "C:/Windows/Fonts/msjhbd.ttc", 0),     # 微軟正黑體
    ("C:/Windows/Fonts/mingliu.ttc", 0, "C:/Windows/Fonts/mingliu.ttc", 0),  # 細明體
    ("/System/Library/Fonts/PingFang.ttc", 0,
     "/System/Library/Fonts/PingFang.ttc", 0),                               # macOS 蘋方
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0,
     "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0),              # Linux Noto
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0,
     "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),                     # 文泉驛
]
MONO_FONTS = [
    ("C:/Windows/Fonts/consola.ttf", "C:/Windows/Fonts/consolab.ttf"),
    ("/System/Library/Fonts/Menlo.ttc", "/System/Library/Fonts/Menlo.ttc"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"),
]


def _register():
    """註冊中文與等寬字型，失敗就講清楚缺什麼，不要讓 reportlab 丟看不懂的錯。"""
    for regular, ri, bold, bi in CJK_FONTS:
        if not Path(regular).exists():
            continue
        pdfmetrics.registerFont(TTFont("CJK", regular, subfontIndex=ri))
        pdfmetrics.registerFont(TTFont("CJKb", bold, subfontIndex=bi)
                                if Path(bold).exists()
                                else TTFont("CJKb", regular, subfontIndex=ri))
        break
    else:
        sys.exit("找不到中文字型，試過：\n  " + "\n  ".join(f[0] for f in CJK_FONTS))

    for regular, bold in MONO_FONTS:
        if not Path(regular).exists():
            continue
        pdfmetrics.registerFont(TTFont("Mono", regular))
        pdfmetrics.registerFont(TTFont("Monob", bold if Path(bold).exists() else regular))
        break
    else:                       # 等寬字型找不到就退回中文字型，排版醜一點但不會失敗
        pdfmetrics.registerFont(TTFont("Mono", regular))
        pdfmetrics.registerFont(TTFont("Monob", regular))


_register()
pdfmetrics.registerFontFamily("CJK", normal="CJK", bold="CJKb", italic="CJK", boldItalic="CJKb")
pdfmetrics.registerFontFamily("Mono", normal="Mono", bold="Monob", italic="Mono", boldItalic="Monob")

ACCENT = colors.HexColor("#1f3a5f")
RULE = colors.HexColor("#c7ccd1")
HEAD_BG = colors.HexColor("#eef1f5")
CODE_BG = colors.HexColor("#f5f6f8")
QUOTE_BG = colors.HexColor("#fbf7ec")
CODE_FG = colors.HexColor("#8a2f2f")
QUOTE_BAR = colors.HexColor("#d9ad4a")


def style(name, **kw):
    base = dict(fontName="CJK", fontSize=10.2, leading=16.2, alignment=TA_LEFT,
                textColor=colors.HexColor("#15181c"))
    base.update(kw)
    return ParagraphStyle(name, **base)


BODY = style("body", spaceAfter=5.5)
CELL = style("cell", fontSize=9.2, leading=13.4, spaceAfter=0)
CELLH = style("cellh", fontSize=9.2, leading=13.4, fontName="CJKb", spaceAfter=0,
              textColor=ACCENT)
H1 = style("h1", fontName="CJKb", fontSize=17, leading=24, textColor=ACCENT,
           spaceBefore=2, spaceAfter=11)
H2 = style("h2", fontName="CJKb", fontSize=13.4, leading=20, textColor=ACCENT,
           spaceBefore=15, spaceAfter=7)
H3 = style("h3", fontName="CJKb", fontSize=11.2, leading=17, spaceBefore=11, spaceAfter=5)
QUOTE = style("quote", fontSize=9.5, leading=15, spaceAfter=4,
              textColor=colors.HexColor("#4a4336"))
LI = style("li", spaceAfter=3.5, leftIndent=13, bulletIndent=3)

# 圖片掛鉤。本檔不內建任何圖形後端：![說明](路徑) 預設直接略過。
# 合併報告的腳本會把這個換成自己的解析函式，簽名是
# resolver(路徑, 說明, 可用寬度) -> flowable 串列。
IMAGE_RESOLVER = None

INLINE_CODE = re.compile(r"`([^`]+)`")
BOLD = re.compile(r"\*\*([^*]+)\*\*")
# 單星號斜體。必須在 BOLD 之後才替換，否則 ** 會先被這條吃掉半邊。
ITALIC = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


def monochrome():
    """把色盤整組換成灰階，給合併版的設計報告用。

    單章各自輸出時用藍色強調色沒問題，但五章合成一份要黑白印，
    藍色標題印出來會變成一片中灰，跟內文的深灰分不開——螢幕上看得出
    層次，印出來反而比純黑的標題更難讀。所以不是「把藍色轉灰」，
    而是**重新指定**：標題給純黑，底色與格線自己挑過明度。

    style() 產生的 ParagraphStyle 在 import 時就把顏色記下來了，改全域
    變數不會回頭影響它們，所以要逐一改 textColor；build() 裡的底色與
    格線則是呼叫當下才讀全域，改變數就夠。
    """
    global ACCENT, RULE, HEAD_BG, CODE_BG, QUOTE_BG, CODE_FG, QUOTE_BAR
    ACCENT = colors.HexColor("#000000")
    RULE = colors.HexColor("#8c8c8c")
    HEAD_BG = colors.HexColor("#e6e6e6")
    CODE_BG = colors.HexColor("#f3f3f3")
    QUOTE_BG = colors.HexColor("#eeeeee")
    CODE_FG = colors.HexColor("#1a1a1a")
    QUOTE_BAR = colors.HexColor("#4d4d4d")
    for st in (H1, H2, CELLH):
        st.textColor = ACCENT
    QUOTE.textColor = colors.HexColor("#303030")
    # 內文預設的 #15181c 帶一點藍，三個通道差 7——螢幕上看不出來，
    # 但這份報告的用意就是整份無彩，留著就不算做到。改成中性近黑。
    for st in (BODY, CELL, H3, LI):
        st.textColor = colors.HexColor("#181818")


def inline(text):
    text = LINK.sub(r"\1", text)
    holes = []

    def stash(m):
        holes.append(m.group(1))
        return "\x00%d\x00" % (len(holes) - 1)

    text = INLINE_CODE.sub(stash, text)
    text = _html.escape(text, quote=False)
    text = BOLD.sub(r"<b>\1</b>", text)
    text = ITALIC.sub(r"<i>\1</i>", text)
    text = text.replace("→", "&#8594;").replace("—", "&#8212;")
    for i, raw in enumerate(holes):
        text = text.replace("\x00%d\x00" % i, code_runs(raw))
    return text


def cjk_has(ch, _cmap={}):
    """中文字型有沒有這個字。第一次呼叫時才去讀字型的 cmap。"""
    if not _cmap:
        _cmap.update(pdfmetrics.getFont("CJK").face.charToGlyph)
    return ord(ch) in _cmap


def code_runs(raw):
    """把行內程式碼排成 <font> 片段，中文不能交給等寬字型。

    Consolas、Menlo、DejaVu Sans Mono 都沒有中日韓字符。整段用 Mono 排，
    像 `docs/協定陷阱核對.md` 這種中文檔名會**整段空白**地印出來——不是
    豆腐框，是什麼都沒有，讀者看不出少了字。所以按字元切成 ASCII 與
    非 ASCII 兩種連續段落，前者用 Mono，後者用中文字型，顏色一致。
    """
    hexc = CODE_FG.hexval()[2:]
    out, buf, buf_mono = [], [], None

    def flush():
        if not buf:
            return
        face, size = ("Mono", 9) if buf_mono else ("CJK", 9.6)
        out.append('<font face="%s" size="%s" color="#%s">%s</font>'
                   % (face, size, hexc, _html.escape("".join(buf), quote=False)))
        buf.clear()

    for ch in raw:
        # 判斷依據是「哪個字型畫得出這個字」，不是「是不是 ASCII」——
        # ASCII 只是個好用的代理條件，會在邊界上出錯。實際踩到的是
        # 下標數字：微軟正黑體沒有 ₁ ₂（上標 ² ³ 倒是有），按 ASCII 分
        # 會把它丟給中文字型，印出來是一片空白，而 Consolas 其實畫得出來。
        use_mono = ch.isascii() or not cjk_has(ch)
        if buf and use_mono != buf_mono:
            flush()
        buf_mono = use_mono
        buf.append(ch)
    flush()
    return "".join(out)


def dispw(text):
    """顯示寬度：中日韓全形字算 2，其餘算 1；Markdown 的標記不計入。"""
    plain = LINK.sub(r"\1", str(text)).replace("**", "").replace("`", "")
    plain = ITALIC.sub(r"\1", plain)
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in plain)


def split_row(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def build(md, width):
    out = []
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        s = line.strip()

        if not s:
            i += 1
            continue

        m = re.match(r"^!\[(.*)\]\((.*)\)$", s)
        if m:
            if IMAGE_RESOLVER is not None:
                out.extend(IMAGE_RESOLVER(m.group(2), m.group(1), width))
            i += 1
            continue

        if s.startswith("```"):
            j = i + 1
            buf = []
            while j < len(lines) and not lines[j].strip().startswith("```"):
                buf.append(lines[j])
                j += 1
            # 用 XPreformatted 而不是 Preformatted：前者吃 <font> 標記，
            # 空白與換行一樣照留。中文註解若整塊交給 Mono 會印成空白
            # （見 code_runs 的說明），所以逐行切成 ASCII／中文兩種字型。
            body = "\n".join(code_runs(ln) for ln in buf)
            code = XPreformatted(body, style("code", fontName="Mono", fontSize=8.4,
                                             leading=11.8, spaceAfter=0))
            out.append(Table([[code]], colWidths=[width],
                             style=TableStyle([
                                 ("BACKGROUND", (0, 0), (-1, -1), CODE_BG),
                                 ("BOX", (0, 0), (-1, -1), 0.5, RULE),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 8),
                                 ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                                 ("TOPPADDING", (0, 0), (-1, -1), 7),
                                 ("BOTTOMPADDING", (0, 0), (-1, -1), 7)])))
            out.append(Spacer(1, 7))
            i = j + 1
            continue

        if s.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip()):
            header = split_row(s)
            j = i + 2
            rows = []
            while j < len(lines) and lines[j].strip().startswith("|"):
                rows.append(split_row(lines[j]))
                j += 1
            n = len(header)
            data = [[Paragraph(inline(c), CELLH) for c in header]]
            for r in rows:
                r = (r + [""] * n)[:n]
                data.append([Paragraph(inline(c), CELL) for c in r])
            weight = [max(dispw(r[k]) for r in [header] + rows) for k in range(n)]
            weight = [min(w, 46) ** 0.78 for w in weight]
            total = sum(weight) or 1
            cols = [max(width * 0.085, width * w / total) for w in weight]
            cols = [c * width / sum(cols) for c in cols]
            out.append(Table(data, colWidths=cols, repeatRows=1, hAlign="LEFT",
                             style=TableStyle([
                                 ("BACKGROUND", (0, 0), (-1, 0), HEAD_BG),
                                 ("LINEBELOW", (0, 0), (-1, 0), 0.8, ACCENT),
                                 ("GRID", (0, 0), (-1, -1), 0.4, RULE),
                                 ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 5),
                                 ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                                 ("TOPPADDING", (0, 0), (-1, -1), 4),
                                 ("BOTTOMPADDING", (0, 0), (-1, -1), 4)])))
            out.append(Spacer(1, 9))
            i = j
            continue

        if s.startswith(">"):
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip()[1:].strip())
                i += 1
            paras = []
            cur = []
            for b in buf:
                if b:
                    cur.append(b)
                elif cur:
                    paras.append(" ".join(cur))
                    cur = []
            if cur:
                paras.append(" ".join(cur))
            cells = [[Paragraph(inline(p), QUOTE)] for p in paras]
            out.append(Table(cells, colWidths=[width],
                             style=TableStyle([
                                 ("BACKGROUND", (0, 0), (-1, -1), QUOTE_BG),
                                 ("LINEBEFORE", (0, 0), (0, -1), 2.2, QUOTE_BAR),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 9),
                                 ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                                 ("TOPPADDING", (0, 0), (-1, -1), 5),
                                 ("BOTTOMPADDING", (0, 0), (-1, -1), 5)])))
            out.append(Spacer(1, 8))
            continue

        if s == "---":
            out.append(Spacer(1, 3))
            out.append(HRFlowable(width="100%", color=RULE, thickness=0.6))
            out.append(Spacer(1, 7))
            i += 1
            continue

        m = re.match(r"^(#{1,3})\s+(.*)$", s)
        if m:
            st = (H1, H2, H3)[len(m.group(1)) - 1]
            out.append(Paragraph(inline(m.group(2)), st))
            i += 1
            continue

        m = re.match(r"^(\d+)\.\s+(.*)$", s)
        if m:
            body = [m.group(2)]
            i += 1
            while i < len(lines) and lines[i].startswith("   ") and lines[i].strip():
                body.append(lines[i].strip())
                i += 1
            out.append(Paragraph(inline(" ".join(body)), LI, bulletText=m.group(1) + "."))
            continue

        if re.match(r"^[-*]\s+", s):
            body = [re.sub(r"^[-*]\s+", "", s)]
            i += 1
            while i < len(lines) and lines[i].startswith("  ") and lines[i].strip():
                body.append(lines[i].strip())
                i += 1
            out.append(Paragraph(inline(" ".join(body)), LI, bulletText="\u2022"))
            continue

        buf = []
        while i < len(lines) and lines[i].strip() and not re.match(
                r"^\s*(#{1,3}\s|[-*]\s|\d+\.\s|>|\||```|---$)", lines[i]):
            buf.append(lines[i].strip())
            i += 1
        out.append(Paragraph(inline(" ".join(buf)), BODY))
    return out


def main(src, dst, title):
    md = open(src, encoding="utf-8").read()
    page = A4
    lm = rm = 20 * mm
    tm = 18 * mm
    bm = 18 * mm
    width = page[0] - lm - rm

    def decorate(canvas, doc):
        canvas.saveState()
        canvas.setFont("CJK", 8)
        canvas.setFillColor(colors.HexColor("#8a9099"))
        canvas.drawString(lm, bm - 10, title)
        canvas.drawRightString(page[0] - rm, bm - 10, "第 %d 頁" % doc.page)
        canvas.setStrokeColor(RULE)
        canvas.setLineWidth(0.4)
        canvas.line(lm, bm - 4, page[0] - rm, bm - 4)
        canvas.restoreState()

    doc = BaseDocTemplate(dst, pagesize=page, leftMargin=lm, rightMargin=rm,
                          topMargin=tm, bottomMargin=bm, title=title)
    doc.addPageTemplates([PageTemplate(
        id="main",
        frames=[Frame(lm, bm, width, page[1] - tm - bm, id="f", leftPadding=0,
                      rightPadding=0, topPadding=0, bottomPadding=0)],
        onPage=decorate)])
    doc.build(build(md, width))
    print("WROTE", dst)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2],
         sys.argv[3] if len(sys.argv) > 3 else Path(sys.argv[1]).stem)
