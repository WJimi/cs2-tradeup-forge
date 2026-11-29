#!/usr/bin/env python3
r"""把 `lists/*.md` 的采购清单迁移进 SQLite 账本（幂等），并报告账实一致性风险。

这是重构方案阶段 3 的落地：**账本入库，Markdown 降级为视图**。
本工具只读 Markdown、只写数据库，不改任何清单文件。

顺带回答一个真实踩到的问题：**同一款皮肤、磨损相近的货，会不会被放进不同的方案？**
用户手动从库存挑材料时，两个方案的清单里都有 `MAC-10（纪念品）| 赭色大马士革`、
磨损只差 0.0003 —— 肉眼分不出来。这事在 Markdown 里看不见，在库里一句 SQL 就能列出来。

用法：

    python src\tools\migrate_lists.py                 # 迁移 + 报告
    python src\tools\migrate_lists.py --eps 1e-3      # 自定义"相近"阈值
    python src\tools\migrate_lists.py --db x.db
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PKG = Path(__file__).resolve().parent.parent
_ROOT = _PKG.parent
if str(_PKG) not in sys.path:
    sys.path.insert(0, str(_PKG))

from store.ledger_md import read_all_lists          # noqa: E402
from store.db import open_ledger              # noqa: E402

DEFAULT_DB = _ROOT / "tmp" / "ledger.db"
LISTS_DIR = _ROOT / "lists"


def main() -> int:
    ap = argparse.ArgumentParser(description="迁移采购清单到 SQLite 账本")
    ap.add_argument("--db", type=Path, default=DEFAULT_DB, help="账本文件（默认 tmp/ledger.db）")
    ap.add_argument("--lists", type=Path, default=LISTS_DIR, help="清单目录")
    ap.add_argument("--eps", type=float, default=1e-3,
                    help="『磨损相近』的阈值（默认 0.001）")
    args = ap.parse_args()

    lists = read_all_lists(args.lists)
    if not lists:
        raise SystemExit(f"{args.lists} 下没有可用的清单")

    args.db.parent.mkdir(parents=True, exist_ok=True)
    led = open_ledger(args.db)
    for pl in lists:
        led.upsert(pl)
    led.commit()

    c = led.counts()
    print(f"迁移 {len(lists)} 份清单 → {args.db}")
    print(f"  合同 {c['contracts']} ｜ 材料 {c['materials']} 件 ｜ "
          f"可能产出 {c['outcomes']} 条 ｜ 已结算 {c['settled']}")

    # —— 账实一致性：跨方案的同款相近磨损 ——
    pairs = led.similar_across_contracts(args.eps)
    print()
    if not pairs:
        print(f"跨方案同款相近磨损（阈值 {args.eps:g}）：没有")
    else:
        summary = led.shared_skin_summary(args.eps)
        print(f"跨方案同款相近磨损（阈值 {args.eps:g}）：{len(pairs)} 对，"
              f"涉及 {len(summary)} 款皮肤")
        for d in summary:
            print(f"  · {d['skin']}　出现在 {d['plans']} 个方案，"
                  f"相近 {d['pairs']} 对，最小差 {d['min_delta']:.10f}")
        print()
        print("最小差的那几对（这些件最容易在手动挑货时串方案）：")
        for p in pairs[:6]:
            print(f"  {p.delta:.10f}  {p.wear_a:.10f} ({p.file_a[10:-3]})"
                  f"  ↔  {p.wear_b:.10f} ({p.file_b[10:-3]})")
    led.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
