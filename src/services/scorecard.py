#!/usr/bin/env python3
"""记分卡：把"程序当时的评价"和"最后真赚了多少"对起来。

存在的理由（这是这个项目最诚实的一块）：

    smart.py 里那套评分公式，**参数是我拍的**，没有回测过。
    想让它从"我说它可信"变成"数据说它可信"，只有一条路——
    每次下单都记下程序当时的评分，**实际解锁后**把结果填回清单，攒够样本再回头算。

    没有这条记录，评分永远只是一个说法。

所以：
    采购清单里现在有一行「- 综合评价：…」
    开头那行「合计 ￥X，售出 ￥（待填）」是你回填结果的地方（shell 里按 w 就能填）

用法（Windows PowerShell）：

    python scorecard.py
"""

from __future__ import annotations

import sys

from pathlib import Path
_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
import ui
from store import ledger
from paths import LISTS


def parse() -> list[dict]:
    """只挑记分卡要用的几列，并顺手算 roi（要等你填了售出才有）。"""
    out = []
    for r in ledger.read_all():
        cost, sold = r["cost"], r["sold"]
        out.append({
            "file": r["file"],
            "when": r["bought"],
            "cost": cost,
            "sold": sold,
            "score": r["score"],
            "roi": (sold / cost - 1) if (sold is not None and cost) else None,
        })
    return out


def main() -> int:
    rows = parse()
    if not rows:
        print(ui.yellow(f"{LISTS} 里还没有采购清单。"))
        return 0

    filled = [r for r in rows if r["roi"] is not None]
    scored = [r for r in filled if r["score"] is not None]

    print(ui.bold(f"采购记录 {len(rows)} 份，已回填结果 {len(filled)} 份，"
                  f"其中带评分的 {len(scored)} 份"))
    print()
    print(ui.table(
        ["清单", "下单时间", "投入", "售出", "实际ROI", "当时的综合分"],
        [[r["file"].replace("buy_list_", "").replace(".md", ""),
          f"{r['when']:%m-%d %H:%M}", ui.money(r["cost"]),
          ui.money(r["sold"]) if r["sold"] is not None else ui.dim("待填"),
          (f"{r['roi'] * 100:+.0f}%" if r["roi"] is not None else ui.dim("—")),
          (f"{r['score']:.3f}" if r["score"] is not None else ui.dim("—"))]
         for r in rows],
        ["<", "<", ">", ">", ">", ">"]))

    total_cost = sum(r["cost"] for r in filled)
    total_sold = sum(r["sold"] for r in filled)
    if filled:
        print()
        print(f"  已回填的 {len(filled)} 份：投入 {ui.money(total_cost)}，"
              f"回款 {ui.money(total_sold)}，"
              f"净 {(total_sold - total_cost):+.2f}")

    print()
    r = ledger.pearson([(x["score"], x["roi"]) for x in scored])
    if r is None:
        need = max(0, 3 - len(scored))
        print(ui.yellow(f"  评分 vs 实际收益 的相关性：还不够算——"
                        f"至少要有 3 份「既带评分、又填了售出」的记录，现在 {len(scored)} 份。"))
        if need:
            print(ui.dim(f"  再攒 {need} 份就能算了。"))
    else:
        verdict = ("评分有效" if r > 0.3 else
                   "评分和结果没关系，得改" if abs(r) <= 0.3 else "评分反了")
        print(f"  评分 vs 实际收益 的相关系数：{ui.bold(f'{r:+.2f}')}　→ {verdict}")
        print(ui.dim("  样本还少的时候这个数不能当真，只能当趋势看。"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
