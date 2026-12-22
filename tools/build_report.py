"""把五章合成一份黑白的設計報告 PDF（§6.2 繳交項目第 2 項）。

    python -X utf8 tools/build_report.py [輸出檔]

規範要的是「設計報告（PDF，建議 10–15 頁）」——**一份**，不是四五個各自
排版的草稿。三個人用不同工具寫出來的章節，字型、行距、強調色都不一樣，
直接疊在一起交出去比分開交還難看，所以這支腳本做兩件事：**統一排版**與
**統一色盤**。

排版一律走 `md2pdf.py`，連唐偉捷原本用自己的 `build_protocol_report.py`
排的那章也重新排一次。那章的兩張圖不是點陣圖也不是外部 SVG 檔，而是他用
reportlab 的 `Drawing` **程式化畫出來**的，所以這裡直接 import 他的模組取得
Drawing 物件當 flowable 用，不必 svglib、也不會因為轉檔而糊掉。

黑白的作法見 `md2pdf.monochrome()`：不是把彩色轉灰，是重新指定明度。
他的圖則逐一節點改色（`desaturate()`），因為那是向量圖形不是文字樣式。

**三位作者的 .md 原始檔一律不動。** 下面兩處刪節只發生在這份合併輸出裡：

* 古晏慈那章的「二、100 局實驗與統計誤差」——該節已與彭明山的實驗草稿
  合併成第四章，留著會讓同一個實驗在報告裡出現兩次。
* 唐偉捷那章章末的「本章生成式 AI 使用聲明」——第五章已有涵蓋三人的
  完整聲明（§7.2 要的是全組的聲明，不是每章各講一次）。

兩處刪的都只是**重複**，沒有任何內容因此從報告裡消失。
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import md2pdf as M                                            # noqa: E402

from reportlab.lib import colors                              # noqa: E402
from reportlab.lib.pagesizes import A4                         # noqa: E402
from reportlab.lib.units import mm                             # noqa: E402
from reportlab.platypus import (BaseDocTemplate, Frame, HRFlowable,  # noqa: E402
                               PageBreak, PageTemplate, Paragraph, Spacer,
                               Table, TableStyle)
from reportlab.platypus.tableofcontents import TableOfContents  # noqa: E402

TITLE = "網路應用軟體設計 期末專題 設計報告 · 第 07 組"


# ── 章節 ───────────────────────────────────────────────────────────────
# (原始檔, 合併後的章名, 這一章要做的刪節)

def drop_section(start, end):
    """刪掉從 `start` 標題起、到 `end` 標題前（end 為 None 則到檔尾）的整節。

    用標題文字定位而不是行號：三位作者還在各自改自己的檔案，行號隨時會動，
    但標題不會。找不到 start 就讓它炸掉，不要默默少刪——少刪的後果是報告裡
    同一件事講兩次，而那正是這支腳本要避免的。
    """
    def apply(text):
        lines = text.splitlines()
        try:
            a = next(k for k, ln in enumerate(lines) if ln.strip().startswith(start))
        except StopIteration:
            raise SystemExit("找不到要刪的標題：%r（作者改過標題？）" % start)
        if end is None:
            b = len(lines)
        else:
            b = next((k for k in range(a + 1, len(lines))
                      if lines[k].strip().startswith(end)), len(lines))
        return "\n".join(lines[:a] + lines[b:])
    return apply


def renumber(pairs):
    """刪掉一節之後，把後面的節號往前遞補。

    刪了「二、100 局實驗」卻留著「三、客戶端設計」，目錄上會看到
    一、之後直接跳到三、——讀者只會以為漏印了一頁。原始檔不動，
    只在合併輸出裡改標題的序號。
    """
    def apply(text):
        for a, b in pairs:
            assert text.count(a) == 1, "要改的節號找不到或不唯一：%r" % a
            text = text.replace(a, b, 1)
        return text
    return apply


def chain(*steps):
    def apply(text):
        for s in steps:
            text = s(text)
        return text
    return apply


CHAPTERS = [
    ("docs/系統架構與協定設計.md",
     "第一章　系統架構、並行模型與協定處理",
     drop_section("### 本章生成式 AI 使用聲明", None)),
    ("docs/報告/報告草稿-彭明山.md",
     "第二章　伺服器狀態機、穩健性與測試",
     None),
    ("docs/報告/報告草稿-古晏慈.md",
     "第三章　AI 策略與客戶端設計",
     chain(drop_section("## 二、100 局實驗與統計誤差", "## 三、客戶端設計"),
           renumber([("## 三、客戶端設計", "## 二、客戶端設計")]))),
    ("docs/報告/報告草稿-100局實驗.md",
     "第四章　100 局實驗：本組 AI 對課程參考 AI",
     None),
    ("docs/報告/報告草稿-分工與貢獻.md",
     "第五章　組員分工與貢獻比例",
     None),
]


# ── 唐偉捷那章的兩張圖 ─────────────────────────────────────────────────

def _grey(c):
    """照亮度轉灰，再把對比往中間壓一點。

    直接用亮度的話，他的淺藍底（#e7f0fb）會變成幾乎純白、深藍線條會變成
    近黑，兩者都貼到端點去，印出來反而比原圖更沒有層次。壓到 0.08–0.93
    之間，淺底仍看得出是個框，深線也還是深線。
    """
    if c is None:
        return None
    try:
        y = 0.299 * c.red + 0.587 * c.green + 0.114 * c.blue
    except AttributeError:
        return c
    y = 0.08 + y * 0.85
    return colors.Color(y, y, y, getattr(c, "alpha", 1))


def desaturate(node):
    """把 Drawing 整棵樹的填色與線色轉灰（Group、Drawing 都有 contents）。"""
    for attr in ("fillColor", "strokeColor"):
        if hasattr(node, attr):
            setattr(node, attr, _grey(getattr(node, attr)))
    for child in getattr(node, "contents", []):
        desaturate(child)
    return node


def fit(drawing, maxw):
    """等比縮放到版面寬度。Drawing 的 width/height 要自己跟著改，不然
    reportlab 仍按原尺寸配置空間，圖會跟下一段文字重疊。"""
    k = maxw / drawing.width
    drawing.scale(k, k)
    drawing.width *= k
    drawing.height *= k
    drawing.hAlign = "CENTER"
    return drawing


CAPTION = M.style("caption", fontSize=8.8, leading=13.4, spaceBefore=4,
                  spaceAfter=10, textColor=colors.HexColor("#404040"))


def figure_resolver(path, caption, width):
    """![說明](figures/xxx.svg) → 他程式畫出來的 Drawing + 圖說。"""
    import build_protocol_report as P
    makers = {"protocol-architecture": P.architecture,
              "protocol-concurrency": P.concurrency}
    key = Path(path).stem
    if key not in makers:
        raise SystemExit("第一章出現不認得的圖：%s" % path)
    return [Spacer(1, 4),
            fit(desaturate(makers[key]()), width),
            Paragraph(M.inline(caption), CAPTION)]


# ── 封面與目錄 ─────────────────────────────────────────────────────────

def cover(width):
    """封面。字串一律不走 Markdown：這裡自己排版，`反引號` 之類的標記
    直接進 Paragraph 會照字面印出來。學號用等寬字型對齊。"""
    big = M.style("cover_title", fontName="CJKb", fontSize=21, leading=31,
                  textColor=colors.HexColor("#181818"))
    sub = M.style("cover_sub", fontSize=11.6, leading=19,
                  textColor=colors.HexColor("#181818"))
    small = M.style("cover_small", fontSize=9.8, leading=16,
                    textColor=colors.HexColor("#3a3a3a"))
    sid = M.style("cover_id", fontName="Mono", fontSize=9.6, leading=16,
                  textColor=colors.HexColor("#3a3a3a"))
    rows = [("B1329009", "彭明山", "B 遊戲引擎"),
            ("B1329023", "古晏慈", "C 玩家端"),
            ("B1329036", "唐偉捷", "A 協定層")]
    table = Table([[Paragraph(a, sid), Paragraph("<b>%s</b>" % b, small),
                    Paragraph(c, small)] for a, b, c in rows],
                  colWidths=[72, 56, 150], hAlign="LEFT",
                  style=TableStyle([
                      ("VALIGN", (0, 0), (-1, -1), "TOP"),
                      ("LEFTPADDING", (0, 0), (-1, -1), 0),
                      ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                      ("TOPPADDING", (0, 0), (-1, -1), 2),
                      ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
    return [Spacer(1, 96),
            Paragraph("多人幾A幾B網路對戰系統", big),
            Paragraph("BC/1.0 應用層通訊協定實作", big),
            Spacer(1, 15),
            HRFlowable(width="34%", color=colors.black, thickness=1.1,
                       hAlign="LEFT"),
            Spacer(1, 19),
            Paragraph("網路應用軟體設計　期末專題　設計報告", sub),
            Paragraph("第 07 組（組別代碼 <b>G07</b>）", sub),
            Spacer(1, 34),
            table,
            Spacer(1, 30),
            Paragraph("https://github.com/Smaxoi/netapp-final-g09", small),
            Paragraph("2026 年 12 月 22 日", small)]


def toc():
    # 28 筆條目，鬆一點就會為了最後一行溢到第二頁——目錄只為了一行
    # 多翻一頁最難看。行距壓緊讓它整份放在一頁內。
    lv0 = M.style("toc0", fontName="CJKb", fontSize=10.6, leading=17,
                  spaceBefore=5, textColor=colors.HexColor("#181818"))
    lv1 = M.style("toc1", fontSize=9.4, leading=14.2, leftIndent=17,
                  textColor=colors.HexColor("#303030"))
    t = TableOfContents()
    t.levelStyles = [lv0, lv1]
    t.dotsMinLevel = 0
    return [Paragraph("目錄", M.H1), Spacer(1, 6), t]


# ── 文件 ───────────────────────────────────────────────────────────────

class Report(BaseDocTemplate):
    """多跑一次 build 讓目錄的頁碼對得上，順手掛 PDF 書籤。"""

    def afterFlowable(self, flowable):
        if not isinstance(flowable, Paragraph):
            return
        name = flowable.style.name
        level = {"h1": 0, "h2": 1}.get(name)
        if level is None:
            return
        text = flowable.getPlainText()
        if text == "目錄":
            return
        key = "sec%d" % id(flowable)
        self.canv.bookmarkPage(key)
        self.canv.addOutlineEntry(text, key, level=level, closed=(level > 0))
        self.notify("TOCEntry", (level, text, self.page, key))


def main(dst):
    M.monochrome()
    M.IMAGE_RESOLVER = figure_resolver

    page = A4
    lm = rm = 20 * mm
    tm, bm = 18 * mm, 18 * mm
    width = page[0] - lm - rm

    def decorate(canvas, doc):
        if doc.page == 1:                 # 封面不加頁眉頁腳
            return
        canvas.saveState()
        canvas.setFont("CJK", 8)
        canvas.setFillColor(colors.HexColor("#5a5a5a"))
        canvas.drawString(lm, bm - 10, TITLE)
        canvas.drawRightString(page[0] - rm, bm - 10, "第 %d 頁" % doc.page)
        canvas.setStrokeColor(colors.HexColor("#9a9a9a"))
        canvas.setLineWidth(0.4)
        canvas.line(lm, bm - 4, page[0] - rm, bm - 4)
        canvas.restoreState()

    story = cover(width) + [PageBreak()] + toc() + [PageBreak()]
    for rel, name, edit in CHAPTERS:
        md = (ROOT / rel).read_text(encoding="utf-8")
        if edit:
            md = edit(md)
        # 把各章原本的 # 標題換成統一的章名：原標題是草稿用的
        # （「設計報告草稿 · 彭明山（B1329009）負責章節」之類），
        # 合成一份之後要的是「第二章　…」。
        md = re.sub(r"^#\s+.*$", "# " + name, md, count=1, flags=re.M)
        story += M.build(md, width) + [PageBreak()]
    story.pop()                            # 最後一章後面不要空白頁

    doc = Report(dst, pagesize=page, leftMargin=lm, rightMargin=rm,
                 topMargin=tm, bottomMargin=bm, title=TITLE,
                 author="彭明山、古晏慈、唐偉捷")
    doc.addPageTemplates([PageTemplate(
        id="main",
        frames=[Frame(lm, bm, width, page[1] - tm - bm, id="f", leftPadding=0,
                      rightPadding=0, topPadding=0, bottomPadding=0)],
        onPage=decorate)])
    doc.multiBuild(story)
    print("WROTE", dst)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "設計報告-G07.pdf"))
