"""重建協定設計章節的 SVG 圖與 PDF；使用 requirements-dev.txt 的 reportlab。"""

from __future__ import annotations

from html import escape
import importlib.util
import math
import re
from pathlib import Path

from reportlab.graphics import renderSVG
from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs" / "系統架構與協定設計.md"
DESTINATION = SOURCE.with_suffix(".pdf")
INK = colors.HexColor("#1f3a5f")
EDGE = colors.HexColor("#657a93")
PALE = colors.HexColor("#f3f6fa")
BLUE = colors.HexColor("#e7f0fb")
GREEN = colors.HexColor("#eaf5ef")
GOLD = colors.HexColor("#fcf3df")


def label(drawing, x, y, text, *, size=14, bold=False, anchor="middle", color=INK):
    drawing.add(String(x, y, text, fontName="CJKb" if bold else "CJK",
                       fontSize=size, textAnchor=anchor, fillColor=color))


def box(drawing, x, y, width, height, title, subtitle="", *, fill=colors.white):
    drawing.add(Rect(x, y, width, height, rx=8, ry=8, fillColor=fill,
                     strokeColor=colors.HexColor("#a6b5c7"), strokeWidth=1))
    label(drawing, x + width / 2, y + height / 2 + (5 if subtitle else -4),
          title, bold=True)
    if subtitle:
        label(drawing, x + width / 2, y + height / 2 - 14, subtitle, size=12)


def arrow(drawing, points):
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        drawing.add(Line(x1, y1, x2, y2, strokeColor=EDGE, strokeWidth=1.3))
    (x1, y1), (x2, y2) = points[-2:]
    angle = math.atan2(y2 - y1, x2 - x1)
    size = 6
    drawing.add(Polygon([
        x2, y2,
        x2 - size * math.cos(angle - 0.45), y2 - size * math.sin(angle - 0.45),
        x2 - size * math.cos(angle + 0.45), y2 - size * math.sin(angle + 0.45),
    ], fillColor=EDGE, strokeColor=EDGE))


def architecture():
    drawing = Drawing(720, 395)
    actors = [
        (8, "人類玩家", "bc.py client"),
        (186, "本組 AI", "bc.py ai"),
        (364, "本機 AI 子行程", "由 --bots 啟動"),
        (542, "他組玩家", "BC/1.0 程式"),
    ]
    drawing.add(Rect(7, 6, 706, 280, rx=12, ry=12, fillColor=PALE,
                     strokeColor=EDGE, strokeWidth=1.2))
    for x, title, subtitle in actors:
        box(drawing, x, 329, 170, 55, title, subtitle, fill=BLUE)
        arrow(drawing, [(x + 79, 329), (x + 79, 287)])
        arrow(drawing, [(x + 91, 287), (x + 91, 329)])
    label(drawing, 28, 259, "bc.py server", bold=True, size=16, anchor="start")
    label(drawing, 690, 259, "每位玩家各自建立 TCP 連線　／　UTF-8 JSON Lines", anchor="end")

    box(drawing, 27, 173, 190, 62, "接收與解碼", "handle_conn → decode_line")
    box(drawing, 263, 173, 194, 62, "分派前的檢查", "dispatch → check_message")
    box(drawing, 503, 173, 190, 62, "訊息處理器", "on_* 寫入合法行動", fill=GOLD)
    arrow(drawing, [(217, 204), (263, 204)])
    arrow(drawing, [(457, 204), (503, 204)])
    label(drawing, 480, 214, "通過", size=11)

    box(drawing, 27, 42, 190, 65, "每局一份伺服器日誌", "ts / dir / peer / msg")
    box(drawing, 263, 42, 194, 65, "各連線的傳送路徑", "Conn.send → FIFO → TCP", fill=BLUE)
    box(drawing, 503, 42, 190, 65, "遊戲引擎 GameMixin", "推進回合、驗證、排名", fill=GREEN)
    arrow(drawing, [(122, 173), (122, 107)])
    label(drawing, 132, 135, "recv", size=12, anchor="start")
    arrow(drawing, [(263, 73), (217, 73)])
    label(drawing, 240, 84, "send", size=11)
    arrow(drawing, [(360, 173), (360, 107)])
    label(drawing, 370, 135, "拒絕時回 ERROR", size=12, anchor="start")
    arrow(drawing, [(598, 173), (598, 107)])
    label(drawing, 588, 135, "通知狀態改變", size=12, anchor="end")
    arrow(drawing, [(503, 73), (457, 73)])
    label(drawing, 480, 84, "送出", size=11)
    label(drawing, 360, 19, "圖示以遊戲行動為例。解碼錯誤由接收端直接回覆，PING 由處理器直接回覆 PONG。", size=12)
    return drawing


def concurrency():
    drawing = Drawing(720, 327)
    # 圖中時間由上往下。狀態與事件位於同一個 Server 物件內。
    for x, title, subtitle, fill in [
            (8, "連線接收任務", "handle_conn()", BLUE),
            (250, "Server 共用狀態", "欄位與 changed 事件", GOLD),
            (492, "遊戲主流程", "collect_guess()", GREEN)]:
        box(drawing, x, 262, 220, 56, title, subtitle, fill=fill)
        drawing.add(Line(x + 110, 262, x + 110, 22, strokeColor=colors.HexColor("#bccad8"),
                         strokeWidth=1, strokeDashArray=[4, 4]))
    for y, start, end, caption in [
            (223, 602, 360, "1. 開啟 guess_open"),
            (160, 118, 360, "2. 寫入 cur_guess，關閉視窗"),
            (108, 118, 360, "3. changed.set()"),
            (55, 360, 602, "4. 喚醒後重查條件")]:
        arrow(drawing, [(start, y), (end, y)])
        label(drawing, (start + end) / 2, y + 9, caption, size=13, bold=True)
    for x, y, note in [(602, 196, "廣播 TURN 後等待"), (118, 196, "收到並驗證 GUESS"),
                       (602, 27, "取得喊數，準備收回報")]:
        drawing.add(Rect(x - 80, y - 5, 160, 20, fillColor=colors.white, strokeColor=None))
        label(drawing, x, y, note, size=13)
    return drawing


def main():
    # 沿用全組的文字排版，只在本章加入向量圖；不更動共用轉檔器。
    spec = importlib.util.spec_from_file_location("report_layout", ROOT / "tools" / "md2pdf.py")
    layout = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(layout)
    for heading in (layout.H1, layout.H2, layout.H3):
        heading.keepWithNext = True

    layout.BODY.leading = 15.1
    layout.CELL.leading = 12.5
    # 兩張圖在 Markdown 和 PDF 使用同一份圖說。
    image_line = re.compile(r"^!\[([^\]]+)\]\(([^)]+)\)\s*$", re.MULTILINE)
    captions = {path: title for title, path in image_line.findall(SOURCE.read_text(encoding="utf-8"))}
    figures = {
        "figures/protocol-architecture.svg": architecture,
        "figures/protocol-concurrency.svg": concurrency,
    }
    for relative, create in figures.items():
        path = SOURCE.parent / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        renderSVG.drawToFile(create(), str(path))
        svg = path.read_text(encoding="utf-8")
        title = escape(captions[relative])
        svg = svg.replace("<title>...</title>", f"<title>{title}</title>")
        svg = svg.replace("\t<desc>...</desc>\n", "")
        svg = svg.replace("font-family: CJKb;", "font-family: 'Microsoft JhengHei', sans-serif; font-weight: bold;")
        svg = svg.replace("font-family: CJK;", "font-family: 'Microsoft JhengHei', sans-serif;")
        path.write_text(svg, encoding="utf-8")
        print("WROTE", path.relative_to(ROOT))

    build_text = layout.build

    def build_section(md, width):
        result = []
        start = 0
        for match in image_line.finditer(md):
            result.extend(build_text(md[start:match.start()], width))
            drawing = figures[match.group(2)]()
            scale = width / drawing.width
            drawing.scale(scale, scale)
            drawing.width *= scale
            drawing.height *= scale
            result.append(KeepTogether([
                drawing, Spacer(1, 5), Paragraph(match.group(1), layout.CELL), Spacer(1, 10),
            ]))
            start = match.end()
        result.extend(build_text(md[start:], width))
        for item in result:
            if isinstance(item, Table):
                item.setStyle(TableStyle([
                    ("TOPPADDING", (0, 0), (-1, -1), 2.25),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2.25),
                ]))
        return result

    def build_with_figures(md, width):
        pages = []
        for section in re.split(r"^---[ \t]*$", md, flags=re.MULTILINE):
            if pages:
                pages.append(PageBreak())
            pages.extend(build_section(section, width))
        return pages

    layout.build = build_with_figures
    layout.main(str(SOURCE), str(DESTINATION), "系統架構、並行模型與協定處理")


if __name__ == "__main__":
    main()
