#!/usr/bin/env python3
"""命令行呈现的小工具：颜色、条形图、对齐（含中文宽度）。

单独放一个文件，是因为"好不好看"和"做什么"应该分开——
以后想换风格只动这里。

中文在终端里占两个字符宽，直接用 str.ljust 会歪，所以这里有个按显示宽度算的 pad()。
"""

from __future__ import annotations

import os
import shutil
import sys
import unicodedata


def _enable_windows_vt() -> bool:
    """Windows 老控制台默认不认 ANSI 颜色，这条让它可以认。"""
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        return bool(kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7))
    except Exception:  # noqa: BLE001
        return False


_TTY = sys.stdout.isatty()
_ANSI_OK = _enable_windows_vt() if _TTY else False
_COLOR = _TTY and _ANSI_OK and not os.environ.get("NO_COLOR") and not os.environ.get("BUFF_NO_COLOR")
_CLEAR = True


def clear() -> None:
    """真正擦掉屏幕内容，连滚动历史一起丢——相当于 PowerShell 的 `clear`。

    三个转义连用：`3J` 抹掉滚动缓冲（少了它，往上滚还能看到旧内容，PowerShell 的
    clear 是抹掉的），`2J` 抹可见屏，`H` 把光标挪回左上角。

    只在真终端里做：输出被重定向到文件时，写转义字符会把文件搞脏。
    """
    if not (_TTY and _ANSI_OK and _CLEAR):
        return
    sys.stdout.write("\033[3J\033[2J\033[H")
    sys.stdout.flush()


def terminal_rows() -> int:
    return shutil.get_terminal_size((80, 24)).lines


def scroll_off(lines: int) -> None:
    """把上面 lines 行「顶」进滚动历史，再把光标挪回左上角。

    这才是终端里 Ctrl+L 的感觉：屏幕上重新空出来，但刚才那些内容还在上面，
    往上滚就能看到。做法是输出若干空行让它自然滚上去——
    不是用擦屏转义，擦屏会把内容真正抹掉、滚不回来。
    """
    if not (_TTY and _ANSI_OK and _CLEAR):
        return
    n = max(0, int(lines))
    if n:
        sys.stdout.write("\n" * n)
    sys.stdout.write("\033[H")
    sys.stdout.flush()


def set_clear(enabled: bool) -> None:
    global _CLEAR
    _CLEAR = bool(enabled)


def set_color(enabled: bool | None) -> None:
    """命令行传了 --no-color 就调用这个关掉。"""
    global _COLOR
    if enabled is False:
        _COLOR = False


def c(text, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else str(text)


def dim(t) -> str:
    return c(t, "2")


def bold(t) -> str:
    return c(t, "1")


def green(t) -> str:
    return c(t, "32")


def yellow(t) -> str:
    return c(t, "33")


def red(t) -> str:
    return c(t, "31")


def cyan(t) -> str:
    return c(t, "36")


def money(x) -> str:
    try:
        return f"¥{float(x):.2f}"
    except (TypeError, ValueError):
        return "¥-"


def price(x, over=None) -> str:
    """产物价格的统一渲染：有价就写金额，**超过成本就标绿**，缺价写「—」。

    为什么单独一个函数：产物表在四个地方画（推荐详情、命令行详情、
    验价表、回填清单），口径必须完全一致——"高于成本标绿"不能各写一套。
    """
    try:
        v = float(x)
    except (TypeError, ValueError):
        return dim("—")
    if v <= 0:
        return dim("—")
    s = money(v)
    return green(s) if (over is not None and v > float(over)) else s


# CS2 的五个磨损档位（按磨损值分档，边界是游戏自己的定义）
WEAR_TIERS = [
    (0.07, "崭新出厂", "32"),   # Factory New
    (0.15, "略有磨损", "32"),   # Minimal Wear
    (0.38, "久经沙场", "33"),   # Field-Tested
    (0.45, "破损不堪", "33"),   # Well-Worn
    (1.01, "战痕累累", "31"),   # Battle-Scarred
]


def wear_tier(x) -> str:
    """把一个磨损值翻成中文档位名。"""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "-"
    for upper, name, code in WEAR_TIERS:
        if v < upper:
            return c(name, code)
    return "-"


def pct(x, digits: int = 1) -> str:
    try:
        return f"{float(x) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "-"


def pct_colored(x, good: float = 0.6, ok: float = 0.4) -> str:
    """百分数上色：达到 good 绿、达到 ok 黄、否则红。"""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "-"
    s = f"{v * 100:5.1f}%"
    if v >= good:
        return green(s)
    if v >= ok:
        return yellow(s)
    return red(s)


def bar(x, width: int = 14, good: float = 0.6, ok: float = 0.4,
        colorize: bool = True) -> str:
    """把 0~1 的比例画成一条横条，一眼能比大小。

    colorize=False 时只画条不上色——当"大小本身"要单独用文字表达颜色时用得上。
    """
    try:
        v = max(0.0, min(1.0, float(x)))
    except (TypeError, ValueError):
        return " " * width
    filled = int(round(v * width))
    block = "█" * filled + "░" * (width - filled)
    if not colorize:
        return block
    if v >= good:
        return green(block)
    if v >= ok:
        return yellow(block)
    return red(block)


def dwidth(s: str) -> int:
    """字符串在终端里占几个字符宽（中文算 2）。"""
    s = strip_ansi(s)
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in s)


def strip_ansi(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        if s[i] == "\033":
            j = s.find("m", i)
            i = len(s) if j < 0 else j + 1
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def pad(s, width: int, align: str = "<") -> str:
    """按显示宽度补齐（这样中文列的竖线才对齐）。"""
    s = "" if s is None else str(s)
    gap = max(0, width - dwidth(s))
    if align == ">":
        return " " * gap + s
    if align == "^":
        left = gap // 2
        return " " * left + s + " " * (gap - left)
    return s + " " * gap


def term_width(default: int = 100) -> int:
    """终端有多少列。读不到（重定向、管道）就给个默认值。"""
    try:
        return shutil.get_terminal_size(fallback=(default, 24)).columns
    except OSError:
        return default


def split_ansi(s: str) -> tuple[str, str, str]:
    """把 `\\033[32m正文\\033[0m` 拆成（前缀, 正文, 后缀）。

    折行要按**正文**量宽度，再把颜色前缀/后缀给每一折补回去；
    直接切带颜色的字符串会切到转义序列中间，输出就花了。
    """
    i = 0
    while i < len(s) and s[i] == "\033":
        j = s.find("m", i)
        if j < 0:
            break
        i = j + 1
    k = len(s)
    while True:                      # 尾部连续的转义序列算后缀
        j = s.rfind("\033", i, k)
        if j < 0:
            break
        t, ok = j, True
        while t < k:
            if s[t] != "\033":
                ok = False
                break
            e = s.find("m", t)
            if e < 0 or e >= k:
                ok = False
                break
            t = e + 1
        if not ok:
            break
        k = j
    return s[:i], s[i:k], s[k:]


def wrap_text(s: str, width: int, seps: str = " ｜/，、") -> list[str]:
    """按显示宽度折行，尽量在空格或分隔符处断开，别把中文词拦腰砍。"""
    s = "" if s is None else str(s)
    if width <= 0 or dwidth(s) <= width:
        return [s]
    prefix, body, suffix = split_ansi(s)
    out: list[str] = []
    line, line_w, brk = "", 0, -1
    for ch in body:
        cw = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        if line and line_w + cw > width:
            if 0 < brk < len(line):
                out.append(line[:brk].rstrip())
                line = line[brk:].lstrip()
            else:
                out.append(line)
                line = ""
            line_w = dwidth(line)
            brk = -1
        line += ch
        line_w += cw
        if ch in seps:
            brk = len(line)
    if line:
        out.append(line)
    return [f"{prefix}{x}{suffix}" for x in out]


def para(s: str, width: int | None = None, indent: str = "  ") -> str:
    """一段话按终端宽度折行，续行缩进——避免长句在窄窗口里贴着左边断掉。"""
    w = width or max(20, term_width() - dwidth(indent))
    # 断点只认标点和空格；括号不作为断点，否则会出现"（"孤零零留在行尾
    parts = wrap_text(s, w, seps=" ，、；：/｜")
    return "\n".join([parts[0]] + [indent + p for p in parts[1:]])


def clip(s, width: int, mark: str = "…") -> str:
    """按显示宽度截断（中文算两格），超出的用省略号收尾。"""
    s = "" if s is None else str(s)
    if width <= 0 or dwidth(s) <= width:
        return s
    prefix, body, suffix = split_ansi(s)
    out, w = "", 0
    for ch in body:
        cw = 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        if w + cw > width - dwidth(mark):
            break
        out += ch
        w += cw
    return f"{prefix}{out}{mark}{suffix}"


def table(headers: list[str], rows: list[list], aligns: list[str] | None = None,
          gap: str = "  ", max_width: int | None = None,
          optional: list[int] | None = None) -> str:
    """画一张对齐的表。aligns 用 '<' / '>' / '^'。

    窄窗口不交给终端硬折行（那样续行会跑到行首，看着像散了）：
    先按 `optional` 里的顺序**丢掉可省列**（放得下就不丢），
    再把过宽的**左对齐文本列**压缩，最后把单元格自己折行、续行补空格对齐到同一列起点——
    也就是"内容落在正下方"。数字列（`>`）不参与压缩，免得把数字切断。
    """
    aligns = aligns or ["<"] * len(headers)
    n = len(headers)
    widths = [dwidth(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row[:n]):
            widths[i] = max(widths[i], dwidth(cell))

    limit = max_width or max(40, term_width() - 1)
    cols = list(range(n))
    total = sum(widths) + dwidth(gap) * (n - 1)
    for i in (optional or []):                    # 先丢可省列：列少但每列都完整，好过每列都被切
        if total <= limit or i not in cols:
            continue
        cols.remove(i)
        total -= widths[i] + dwidth(gap)
    floors = {i: max(8, min(dwidth(headers[i]), 14))
              for i in cols if aligns[i] == "<"}
    while total > limit:
        cands = [i for i in floors if widths[i] > floors[i]]
        if not cands:
            break
        i = max(cands, key=lambda x: (x, widths[x]))  # 从最后一列往前压（名字那列先让位）
        widths[i] -= 1
        total -= 1

    lines = [gap.join(pad(bold(headers[i]), widths[i], aligns[i]) for i in cols)]
    lines.append(gap.join(dim("─" * widths[i]) for i in cols))
    for row in rows:
        cells = [wrap_text(row[i] if i < len(row) else "", widths[i]) for i in cols]
        for k in range(max(len(c) for c in cells)):
            lines.append(gap.join(
                pad(cells[j][k] if k < len(cells[j]) else "", widths[i], aligns[i])
                for j, i in enumerate(cols)).rstrip())
    return "\n".join(lines)
