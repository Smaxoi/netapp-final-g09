"""重建協定設計章節的 SVG 圖與 PDF；使用 requirements-dev.txt 的 reportlab。"""

from __future__ import annotations

import importlib.util
import math
import re
from pathlib import Path

from reportlab.graphics import renderSVG
from reportlab.graphics.shapes import Drawing, Line, Polygon, Rect, String
from reportlab.lib import colors
from reportlab.platypus import KeepTogether, Paragraph, Spacer


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs" / "系統架構與協定設計.md"
DESTINATION = SOURCE.with_suffix(".pdf")
INK = colors.HexColor("#1f3a5f")
EDGE = colors.HexColor("#657a93")
PALE = colors.HexColor("#f3f6fa")
BLUE = colors.HexColor("#e7f0fb")
GREEN = colors.HexColor("#eaf5ef")
GOLD = colors.HexColor("#fcf3df")


def label(drawing, x, y, text, *, size=13, bold=False, anchor="middle", color=INK):
    drawing.add(String(x, y, text, fontName="CJKb" if bold else "CJK",
                       fontSize=size, textAnchor=anchor, fillColor=color))


def box(drawing, x, y, width, height, title, subtitle="", *, fill=colors.white):
    drawing.add(Rect(x, y, width, height, rx=8, ry=8, fillColor=fill,
                     strokeColor=colors.HexColor("#a6b5c7"), strokeWidth=1))
    label(drawing, x + width / 2, y + height / 2 + (5 if subtitle else -4),
          title, bold=True)
    if subtitle:
        label(drawing, x + width / 2, y + height / 2 - 14, subtitle, size=11)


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
    drawing = Drawing(720, 570)
    actors = [
        (10, "人類玩家", "bc.py client"),
        (188, "本組 AI", "bc.py ai"),
        (366, "AI 子行程", "server --bots K"),
        (544, "他組玩家", "BC/1.0 程式"),
    ]
    for x, title, subtitle in actors:
        box(drawing, x, 500, 166, 48, title, subtitle, fill=BLUE)
        drawing.add(Line(x + 83, 500, x + 83, 480, strokeColor=EDGE))
    drawing.add(Line(93, 480, 627, 480, strokeColor=EDGE))
    arrow(drawing, [(360, 480), (360, 443)])
    label(drawing, 374, 457, "TCP 雙向通訊／UTF-8 JSON Lines", size=11, anchor="start")

    drawing.add(Rect(10, 122, 700, 320, rx=12, ry=12, fillColor=PALE,
                     strokeColor=EDGE, strokeWidth=1.2))
    label(drawing, 28, 418, "伺服器行程：bc.py server", bold=True, anchor="start")
    box(drawing, 28, 333, 180, 56, "A9 接收與切行", "handle_conn()")
    box(drawing, 248, 333, 180, 56, "A2 JSON 解碼", "decode_line() → dict")
    box(drawing, 468, 333, 222, 56, "欄位與狀態檢查", "A3／訊息 schema／A7")
    arrow(drawing, [(208, 361), (248, 361)])
    arrow(drawing, [(428, 361), (468, 361)])

    box(drawing, 28, 240, 300, 58, "遊戲引擎 GameMixin", "階段／回合／判定／廣播", fill=GREEN)
    box(drawing, 430, 240, 260, 58, "Server／Player 共用狀態", "on_* 填答、changed.set()", fill=GOLD)
    arrow(drawing, [(579, 333), (579, 298)])
    label(drawing, 589, 313, "合法訊息", size=10, anchor="start")
    arrow(drawing, [(430, 273), (328, 273)])
    arrow(drawing, [(328, 258), (430, 258)])
    label(drawing, 379, 290, "讀寫／事件喚醒", size=10)

    box(drawing, 28, 142, 300, 58, "B16 JSON Lines 日誌", "{ts, dir, peer, msg}／UTF-8")
    box(drawing, 430, 142, 260, 58, "A8 Conn.send() → 佇列", "獨立 writer task → TCP", fill=BLUE)
    arrow(drawing, [(178, 240), (178, 200)])
    arrow(drawing, [(270, 240), (270, 220), (560, 220), (560, 200)])
    label(drawing, 402, 226, "broadcast()／send()", size=10)
    label(drawing, 28, 88, "共用模組：wire.py、messages.py、validators.py、errors.py", size=12, anchor="start")
    label(drawing, 28, 63, "生命週期：LOBBY → COMMIT → PLAY → END → OVER", size=12, anchor="start")
    label(drawing, 28, 35, "接收經檢查後才填答；送出依每連線 FIFO；所有玩家走同一套協定。", size=12, anchor="start")
    return drawing


def concurrency():
    drawing = Drawing(720, 410)
    drawing.add(Rect(12, 85, 696, 300, rx=12, ry=12, fillColor=PALE,
                     strokeColor=EDGE, strokeWidth=1.2))
    label(drawing, 28, 363, "伺服器：同一個 asyncio 事件迴圈", bold=True, anchor="start")
    box(drawing, 28, 310, 210, 38, "各連線的接收任務", fill=BLUE)
    box(drawing, 482, 310, 210, 38, "遊戲任務 run_game()", fill=GREEN)
    box(drawing, 28, 230, 210, 48, "check_message() → on_*", "檢查與填答之間無 await")
    box(drawing, 269, 230, 182, 48, "Server 共用欄位", "cur_guess／feedback", fill=GOLD)
    box(drawing, 482, 230, 210, 48, "wait_until(cond)", "changed 喚醒後重查條件")
    arrow(drawing, [(133, 310), (133, 278)])
    arrow(drawing, [(587, 310), (587, 278)])
    arrow(drawing, [(238, 254), (269, 254)])
    arrow(drawing, [(451, 254), (482, 254)])
    label(drawing, 595, 289, "開窗後等待", size=10, anchor="start")
    box(drawing, 28, 117, 664, 59, "每連線：Conn.send() → 有界 Queue → writer task → TCP",
        "入列不等待網路；慢速或故障連線各自處理", fill=BLUE)
    arrow(drawing, [(133, 230), (133, 176)])
    arrow(drawing, [(587, 230), (587, 176)])
    label(drawing, 142, 198, "ERROR／PONG／CHAT", size=11, anchor="start")
    label(drawing, 578, 198, "broadcast()／send()", size=11, anchor="end")
    label(drawing, 28, 52, "人類端：stdin 執行緒 → asyncio.Queue → 提示任務", size=12, anchor="start")
    label(drawing, 28, 27, "網路接收獨立運作；PING、畫面更新與自動揭示不必等待人類輸入。", size=12, anchor="start")
    return drawing


def main():
    # 沿用全組的文字排版，只在本章加入向量圖；不更動共用轉檔器。
    spec = importlib.util.spec_from_file_location("report_layout", ROOT / "tools" / "md2pdf.py")
    layout = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(layout)
    for heading in (layout.H1, layout.H2, layout.H3):
        heading.keepWithNext = True

    figures = {
        "figures/protocol-architecture.svg": architecture,
        "figures/protocol-concurrency.svg": concurrency,
    }
    for relative, create in figures.items():
        path = SOURCE.parent / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        renderSVG.drawToFile(create(), str(path))
        svg = path.read_text(encoding="utf-8")
        svg = svg.replace("font-family: CJKb;", "font-family: 'Microsoft JhengHei', sans-serif; font-weight: bold;")
        svg = svg.replace("font-family: CJK;", "font-family: 'Microsoft JhengHei', sans-serif;")
        path.write_text(svg, encoding="utf-8")
        print("WROTE", path.relative_to(ROOT))

    build_text = layout.build
    image_line = re.compile(r"^!\[([^\]]+)\]\(([^)]+)\)\s*$", re.MULTILINE)

    def build_with_figures(md, width):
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
        return result

    layout.build = build_with_figures
    layout.main(str(SOURCE), str(DESTINATION), "系統架構、並行模型與協定處理")


if __name__ == "__main__":
    main()
