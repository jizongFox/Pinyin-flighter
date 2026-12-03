"""Draw the README figures (docs/images/*.png) with pycairo.

usage: /usr/bin/python3 docs/make_figures.py      (needs python3-cairo and the Noto Sans CJK fonts)

The candidate lists are real output of the installed configuration, captured key by key with
ai/eval/rime_keys (eval/rime_user = plain Rime, eval/rime_ai = with the AI layer and a test server,
no learned user data). Only the look of the candidate windows is illustrative.
"""

import math
from pathlib import Path

import cairo

OUT = Path(__file__).resolve().parent / "images"
FONT = "Noto Sans CJK SC"
S = 2  # pixel scale

BLUE, GREEN, RED, PURPLE, ORANGE = (0.15, 0.39, 0.92), (0.09, 0.64, 0.29), (0.86, 0.15, 0.15), (0.49, 0.23, 0.93), (0.85, 0.47, 0.02)
INK, GRAY, LIGHT, LINE, CARD, PAGE = (0.07, 0.09, 0.15), (0.42, 0.45, 0.50), (0.95, 0.96, 0.97), (0.88, 0.90, 0.92), (1, 1, 1), (0.97, 0.98, 0.99)

# (candidate, comment, mark): mark "ok" = what the writer meant, "bad" = a wrong first choice
PANELS = [
    {
        "title": "结合上文：同一个拼音，上文不同，首选不同",
        "sub": "输入 dongliang（纯 Rime 两种情况都是：栋梁、动量、动力）",
        "cols": [
            ("上文“我在研究量化交易的”", [("动量", "", "ok"), ("定量", "〔dingliang〕", ""), ("栋梁", "", "")]),
            ("上文“年轻人是国家的”", [("栋梁", "", "ok"), ("动量", "", ""), ("栋粱", "〔AI〕", "")]),
        ],
    },
    {
        "title": "错字纠正：打错一个字母，正确的词照样出来",
        "sub": "上文“我们讨论到”，想打 zuihou，打成了 zuohou",
        "cols": [
            ("纯 Rime", [("左后", "", ""), ("做", "", ""), ("作", "", "")]),
            ("加 AI 层", [("左后", "", ""), ("最后", "〔zuihou〕", "ok"), ("做后", "〔AI〕", "")]),
        ],
    },
    {
        "title": "整句生成：Rime 组错的长句，模型直接写对",
        "sub": "输入 mingtianzaoshangbadianzaishiyanshijian",
        "cols": [
            ("纯 Rime", [("明天早上八点在实验时间", "", "bad"), ("明天早上", "", ""), ("明天", "", "")]),
            ("加 AI 层", [("明天早上八点在实验时间", "", ""), ("明天早上八点在实验室家", "〔…jia〕", ""),
                         ("明天早上八点在实验室见", "〔AI〕", "ok")]),
        ],
    },
    {
        "title": "联想：上屏后不用打字，直接给出下一个词",
        "sub": "上文“我们明天”，输入 kaihui 按空格上屏“开会”之后",
        "cols": [
            ("纯 Rime", []),
            ("加 AI 层（按 1 上屏“讨论”）", [("讨论", "", "ok"), ("的", "", ""), ("要", "", ""), ("需要", "", ""), ("了", "", "")]),
        ],
    },
]


def font(cr, size, bold=False):
    cr.select_font_face(FONT, cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL)
    cr.set_font_size(size)


def text(cr, x, y, s, size, color=INK, bold=False):
    font(cr, size, bold)
    cr.set_source_rgb(*color)
    cr.move_to(x, y)
    cr.show_text(s)
    return cr.text_extents(s).x_advance


def width(cr, s, size, bold=False):
    font(cr, size, bold)
    return cr.text_extents(s).x_advance


def rounded(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def window(cr, x, y, w, rows):
    """A vertical candidate window; the first row is highlighted as an IME does."""
    rh, pad = 44, 8
    h = max(1, len(rows)) * rh + 2 * pad
    rounded(cr, x, y, w, h, 10)
    cr.set_source_rgb(*CARD)
    cr.fill_preserve()
    cr.set_source_rgb(*LINE)
    cr.set_line_width(1.5)
    cr.stroke()
    if not rows:
        text(cr, x + 18, y + pad + 29, "（候选框消失，什么都没有）", 18, GRAY)
        return h
    for i, (cand, comment, mark) in enumerate(rows):
        ry = y + pad + i * rh
        if i == 0:
            rounded(cr, x + 6, ry + 2, w - 12, rh - 4, 7)
            cr.set_source_rgb(0.90, 0.94, 1.0)
            cr.fill()
        cx = x + 18 + text(cr, x + 18, ry + 29, f"{i + 1}.", 18, GRAY) + 10
        cx += text(cr, cx, ry + 30, cand, 22, BLUE if i == 0 else INK, bold=i == 0)
        if comment:
            text(cr, cx + 4, ry + 29, comment, 17, PURPLE if comment == "〔AI〕" else ORANGE)
        if mark:
            sym, color = ("✓", GREEN) if mark == "ok" else ("×", RED)
            text(cr, x + w - 18 - width(cr, sym, 24, True), ry + 31, sym, 24, color, bold=True)
    return h


def demo():
    pw, gap, margin = 820, 36, 36
    heights = []
    for p in PANELS:
        rows = max(len(c[1]) for c in p["cols"])
        heights.append(120 + 40 + max(1, rows) * 44 + 16 + 30)
    W = margin * 2 + pw * 2 + gap
    H = margin * 2 + max(heights[0], heights[1]) + gap + max(heights[2], heights[3]) + 40
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W * S, H * S)
    cr = cairo.Context(surf)
    cr.scale(S, S)
    cr.set_source_rgb(*PAGE)
    cr.paint()
    for i, p in enumerate(PANELS):
        col, row = i % 2, i // 2
        x = margin + col * (pw + gap)
        y = margin + (0 if row == 0 else max(heights[0], heights[1]) + gap)
        ph = max(heights[2 * row], heights[2 * row + 1])
        rounded(cr, x, y, pw, ph, 16)
        cr.set_source_rgb(*CARD)
        cr.fill_preserve()
        cr.set_source_rgb(*LINE)
        cr.set_line_width(1.5)
        cr.stroke()
        text(cr, x + 28, y + 50, p["title"], 26, INK, bold=True)
        text(cr, x + 28, y + 88, p["sub"], 18, GRAY)
        cw = (pw - 28 * 2 - 24) / 2
        for j, (head, rows) in enumerate(p["cols"]):
            cx = x + 28 + j * (cw + 24)
            text(cr, cx, y + 136, head, 18, BLUE if j == 1 or i == 0 else GRAY, bold=True)
            window(cr, cx, y + 150, cw, rows)
    text(cr, margin, H - 18, "✓ 想打的词　× 组错的句子　〔AI〕模型生成　〔拼音〕纠错。候选内容与顺序为实测输出（雾凇拼音 + 万象语法模型，"
         "未学习用户词频，ai/eval/rime_keys 逐键输入），候选框样式为示意。", 16, GRAY)
    OUT.mkdir(parents=True, exist_ok=True)
    surf.write_to_png(str(OUT / "demo.png"))


def banner():
    W, H = 1600, 400
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, W * S, H * S)
    cr = cairo.Context(surf)
    cr.scale(S, S)
    g = cairo.LinearGradient(0, 0, W, H)
    g.add_color_stop_rgb(0, 0.09, 0.13, 0.33)
    g.add_color_stop_rgb(1, 0.33, 0.16, 0.55)
    cr.set_source(g)
    cr.paint()
    text(cr, 80, 150, "Pinyin-flighter", 80, (1, 1, 1), bold=True)
    text(cr, 84, 215, "本地大模型加持的 Rime 拼音输入法", 38, (0.93, 0.93, 1.0), bold=True)
    text(cr, 86, 262, "fcitx5 · Linux · Qwen3-1.7B · 不联网、不上传，打字内容只在你的电脑上", 22, (0.80, 0.82, 0.95))
    x = 86
    for chip in ("结合上文重排", "错字纠正", "整句生成", "联想", "一键安装 / 卸载"):
        w = width(cr, chip, 22, True) + 36
        rounded(cr, x, 300, w, 48, 24)
        cr.set_source_rgba(1, 1, 1, 0.16)
        cr.fill()
        text(cr, x + 18, 332, chip, 22, (1, 1, 1), bold=True)
        x += w + 16
    # a small candidate window on the right
    wx, wy, ww = 1130, 70, 400
    rounded(cr, wx, wy, ww, 262, 14)
    cr.set_source_rgba(1, 1, 1, 0.96)
    cr.fill()
    text(cr, wx + 20, wy + 38, "…研究量化交易的  dongliang", 20, GRAY)
    rows = [("动量", "", True), ("定量", "〔dingliang〕", False), ("栋梁", "", False)]
    for i, (c, comment, hl) in enumerate(rows):
        ry = wy + 56 + i * 46
        if hl:
            rounded(cr, wx + 8, ry, ww - 16, 42, 8)
            cr.set_source_rgb(0.90, 0.94, 1.0)
            cr.fill()
        cx = wx + 22 + text(cr, wx + 22, ry + 29, f"{i + 1}.", 18, GRAY) + 10
        cx += text(cr, cx, ry + 30, c, 22, BLUE if hl else INK, bold=hl)
        if comment:
            text(cr, cx + 4, ry + 29, comment, 17, PURPLE if comment == "〔AI〕" else ORANGE)
    text(cr, wx + 20, wy + 222, "“开会”上屏后联想：讨论 · 的 · 要 · 需要", 18, GRAY)
    OUT.mkdir(parents=True, exist_ok=True)
    surf.write_to_png(str(OUT / "banner.png"))


if __name__ == "__main__":
    demo()
    banner()
    print("wrote", *sorted(p.name for p in OUT.glob("*.png")))
