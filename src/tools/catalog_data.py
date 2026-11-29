#!/usr/bin/env python3
r"""目录数据的抓取与校正 —— 一个入口，两种模式（合并自原来两个脚本）。

    --mode fetch   抓目录（收藏品/箱的内容物）；`--container-ids` 可按需补抓
    --mode fix     区间校正（把"皮肤整款区间"写进数据集并标可信度）

为什么合并：这两步是**连着做的**——先抓原始档位区间，再校正成整款区间。
分成两个脚本时，顺序与前置条件只能靠文档记（"先 fetch 再 fix"），
而放在一个入口里就能在 `fix` 时检查"抓过没有"。

用法：

    python src\tools\catalog_data.py --mode fetch --container-ids 545,455
    python src\tools\catalog_data.py --mode fix
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PKG = Path(__file__).resolve().parent.parent
if str(_PKG) not in sys.path:
    sys.path.insert(0, str(_PKG))


def main() -> int:
    ap = argparse.ArgumentParser(description="目录数据：抓取 / 区间校正")
    ap.add_argument("--mode", choices=("fetch", "fix"), required=True)
    args, rest = ap.parse_known_args()
    if args.mode == "fetch":
        from tools._impl import fetch_catalog as impl
    else:
        from tools._impl import fix_ranges as impl
    sys.argv = [impl.__name__, *rest]
    return impl.main()


if __name__ == "__main__":
    sys.exit(main())
