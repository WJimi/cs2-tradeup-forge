#!/usr/bin/env python3
r"""把 `lists/` 里每份清单的**材料明细行**按磨损升序重排（只动顺序，不动数值）。

为什么：清单是事后复算磨损的唯一凭据；同款饰品的磨损按升序排，
一眼就能看出这份料买在区间的哪一段、有没有贴边。

安全措施：写之前先把整份 `lists/` 备份到 `tmp/lists-backup-<时间>/`；
只改材料小节里的表格行（`| # | 磨损 | 价格 |`），其它文字一个不动。

用法：

    python src\tools\sort_lists.py --dry-run   # 只看会改哪些文件
    python src\tools\sort_lists.py             # 备份 + 就地重排
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import shutil
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from paths import LISTS, TMP

SECTION_RE = re.compile(r"(?m)^##\s*\d+\.\s+.+$")
ROW_RE = re.compile(r"^\|\s*(\d+)\s*\|\s*([0-9.]+)\s*\|\s*([¥￥][0-9.]+)\s*\|(?:\s*(?:[0-9]+|—)\s*\|)?\s*$")
# 产物表：`| 1 | 名字 | 磨损品质 | 15.0% | ¥13.40 |`（名字里可能有 `\|` 转义）
OUT_ROW_RE = re.compile(
    r"^\|\s*(\d+)\s*\|(?P<mid>.*)\|\s*(?P<prob>[0-9.]+)%\s*\|\s*(?P<price>[^|]*?)\s*\|\s*$")


def sort_section(text: str) -> tuple[str, bool]:
    """重排一个材料小节里的表格行；返回 (新文本, 是否有变化)。"""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    changed = False
    while i < len(lines):
        if ROW_RE.match(lines[i].strip()):
            block = []
            while i < len(lines) and ROW_RE.match(lines[i].strip()):
                block.append(lines[i])
                i += 1
            rows = []
            for line in block:
                m = ROW_RE.match(line.strip())
                assert m is not None
                rows.append((float(m.group(2)), float(m.group(3)[1:]), line))
            ordered = sorted(rows, key=lambda r: (r[0], r[1]))
            for n, (_w, _p, line) in enumerate(ordered, 1):
                m = ROW_RE.match(line.strip())
                assert m is not None
                ordered_line = line.replace(f"| {m.group(1)} |", f"| {n} |", 1)
                out.append(ordered_line)
                if ordered_line != line:
                    changed = True
            continue
        out.append(lines[i])
        i += 1
    return "".join(out), changed


def _price_value(text: str) -> float:
    m = re.search(r"[¥￥]\s*([0-9]+(?:\.[0-9]+)?)", str(text or ""))
    return float(m.group(1)) if m else -1.0


def sort_output_table(text: str) -> tuple[str, bool]:
    """产物表按**表里记录的报价**降序（同价按概率降序；缺价排最后）。"""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    i = 0
    changed = False
    while i < len(lines):
        if OUT_ROW_RE.match(lines[i].strip()):
            block = []
            while i < len(lines) and OUT_ROW_RE.match(lines[i].strip()):
                block.append(lines[i])
                i += 1
            rows = []
            for line in block:
                m = OUT_ROW_RE.match(line.strip())
                assert m is not None
                rows.append((_price_value(m.group("price")),
                             float(m.group("prob")), line))
            ordered = sorted(rows, key=lambda r: (-r[0], -r[1]))
            for n, (_p, _pr, line) in enumerate(ordered, 1):
                m = OUT_ROW_RE.match(line.strip())
                assert m is not None
                new = line.replace(f"| {m.group(1)} |", f"| {n} |", 1)
                out.append(new)
                if new != line:
                    changed = True
            continue
        out.append(lines[i])
        i += 1
    return "".join(out), changed


def sort_file(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    parts = SECTION_RE.split(text)
    heads = SECTION_RE.findall(text)
    if not heads:
        return False
    # 第一个 part 是文件头（含「可能产出」之前的内容），原样保留
    new_parts = [parts[0]]
    changed = False
    for head, body in zip(heads, parts[1:]):
        # 材料小节里可能混着「可能产出」：只处理到下一个 `##` 已被切开的 body
        new_body, ch = sort_section(body)
        changed = changed or ch
        new_parts.append(head + new_body)
    text2 = "".join(new_parts)
    text2, ch2 = sort_output_table(text2)
    changed = changed or ch2
    if not changed:
        return False
    path.write_text(text2, encoding="utf-8")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="按磨损升序重排清单材料行")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不写文件")
    ap.add_argument("--lists", type=Path, default=LISTS)
    args = ap.parse_args()

    files = sorted(args.lists.glob("buy_list_*.md"))
    if not files:
        raise SystemExit(f"{args.lists} 下没有清单")
    if not args.dry_run:
        backup = TMP / f"lists-backup-{dt.datetime.now():%Y%m%d-%H%M%S}"
        backup.mkdir(parents=True, exist_ok=True)
        for f in files:
            shutil.copy2(f, backup / f.name)
        print(f"已备份 {len(files)} 份 → {backup}")
    changed = [f.name for f in files if sort_file(f)] if not args.dry_run else []
    if args.dry_run:
        for f in files:
            text = f.read_text(encoding="utf-8")
            new, ch = sort_section(text)
            new2, ch2 = sort_output_table(new)
            if ch or ch2:
                changed.append(f.name)
        print(f"会改动 {len(changed)} 份：")
        for n in changed[:20]:
            print("  ", n)
    else:
        print(f"重排完成：改动 {len(changed)} 份")
        for n in changed[:20]:
            print("  ", n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
