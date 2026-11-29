#!/usr/bin/env python3
"""迁移与交接体检：确认项目移动后，路径、依赖和数据都还对得上。

这个脚本只读，不联网、不打印令牌内容、不改清单。

用法（Windows PowerShell）：

    python src\\tools\\doctor.py
    python src\\tools\\doctor.py --strict     # 缺少必需项时返回非零
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
import paths


def main() -> int:
    ap = argparse.ArgumentParser(description="检查项目路径、依赖与数据文件")
    ap.add_argument("--strict", action="store_true",
                    help="缺少必需项时返回非零退出码")
    args = ap.parse_args()

    failures: list[str] = []
    warnings: list[str] = []

    def need(path: Path, label: str) -> None:
        if path.exists():
            print(f"  OK    {label}: {path}")
        else:
            failures.append(f"{label} 缺失: {path}")
            print(f"  FAIL  {label}: {path}")

    def optional(path: Path, label: str) -> None:
        if path.exists():
            print(f"  OK    {label}: {path}")
        else:
            warnings.append(f"{label} 不存在: {path}")
            print(f"  WARN  {label}: {path}（可选）")

    print("buff-trade 交接体检")
    print("=" * 60)
    print(f"  Python: {sys.version.split()[0]} ({sys.executable})")
    print(f"  当前目录: {Path.cwd()}")
    print(f"  项目根: {paths.ROOT}")
    print(f"  源码目录: {paths.SRC}")
    if Path.cwd().resolve() != paths.ROOT.resolve():
        print("  NOTE  不是从项目根启动；路径仍由 src/paths.py 计算，不依赖当前目录")
    if sys.version_info < (3, 11):
        failures.append("Python 版本低于 3.11")
        print("  FAIL  Python 需要 3.11+")
    else:
        print("  OK    Python 3.11+")

    print()
    print("必需项")
    need(paths.SRC, "src/")
    need(paths.ROOT / "README.md", "README.md")
    need(paths.ROOT / "docs" / "CS2 汰换系统底层定义.md", "规则真相")
    need(paths.ROOT / "tests", "tests/")
    need(paths.SRC / "data", "内核数据集 src/data/")
    optional(paths.LISTS, "lists/（首次采购后生成）")
    optional(paths.FILTERS, "filters.json（首次运行后生成）")

    print()
    print("可选但日常会用")
    optional(paths.LEDGER, "records.jsonl")
    try:
        from services.local_search import mapping_gaps
        gaps = mapping_gaps()
        if gaps["normal_no_mhn"] or gaps["normal_no_buff_id"]:
            print(f"  WARN  十合一普通武器缺映射：{gaps['normal_items']} 件里 "
                  f"mhn 缺 {gaps['normal_no_mhn']}、buff_id 缺 {gaps['normal_no_buff_id']}")
        else:
            print(f"  OK    十合一普通武器映射完整（{gaps['normal_items']} 件）")
        if gaps.get("normal_incomplete_tiers"):
            print(f"  WARN  {gaps['normal_incomplete_tiers']} 款皮肤缺档位行"
                  f"（多为 CSQAQ 无该档商品；实测落到该档会显示「—」）："
                  f"{'、'.join(gaps.get('incomplete_examples') or [])}")
        if gaps["no_mhn"] or gaps["no_buff_id"]:
            print(f"  INFO  全表另有 {gaps['no_mhn']} 件缺 mhn / {gaps['no_buff_id']} 件缺 buff_id"
                  f"（刀/手套与纪念品，五合一暂不接入）")
    except Exception as e:                        # noqa: BLE001
        print(f"  INFO  映射检查跳过：{type(e).__name__}")
    optional(paths.CSQAQ_TOKEN, "CSQAQ 令牌")
    optional(paths.CS2UP_TOKEN, "cs2up 令牌")
    optional(paths.PROFILE, ".browser-profile/")
    optional(paths.REPORTS, "reports/")
    optional(paths.TMP, "tmp/")

    print()
    if importlib.util.find_spec("playwright") is None:
        warnings.append("未安装 playwright")
        print("  WARN  playwright 未安装（运行 python -m pip install playwright）")
    else:
        print("  OK    playwright 已安装")
    try:
        from importlib.metadata import version

        print(f"  INFO  playwright {version('playwright')}")
    except Exception:                     # noqa: BLE001
        pass

    lists = sorted(paths.LISTS.glob("buy_list_*.md")) if paths.LISTS.is_dir() else []
    print(f"  INFO  采购清单 {len(lists)} 份")
    if not lists:
        warnings.append("lists/ 里没有采购清单")

    print()
    if warnings:
        print("警告：")
        for item in warnings:
            print("  -", item)
    if failures:
        print("失败：")
        for item in failures:
            print("  -", item)
        print("\n先按 README.md 的「快速开始」检查表处理。")
        return 1 if args.strict else 0
    print("全部必需项通过。下一步：按 README 快速开始运行 python src/shell.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
