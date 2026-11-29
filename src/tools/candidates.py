#!/usr/bin/env python3
r"""本地候选生成器：不依赖配方站，直接从自己的目录/池数据枚举可行的炼金配方。

它回答"结构上可能有哪些配方、产物概率是多少"。**不回答价格**——成本和卖价是
会变的盘口事实，必须由下游核价（BUFF / CSQAQ）填；这里的 `cost` / `price` 一律为空。

用法（在项目根目录执行）：

    python src\tools\candidates.py --rarity 军规级
    python src\tools\candidates.py --contract five --limit 10
    python src\tools\candidates.py --max-collections 2 --limit 30
    python src\tools\candidates.py --rarity 受限级 --band 0.15 0.18 \
        --require-trusted-wear
    python src\tools\candidates.py --rarity 军规级 --json > candidates.json

`--band` 是材料要买的绝对 Float Value 窗口。只有**可信整款区间**能覆盖该窗口的
皮肤才会被选中；`--require-trusted-wear` 再要求产物区间也可信（磨损才算得出来）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import ui                                                       # noqa: E402
from domain.enums import ContractType, Rarity         # noqa: E402
from domain.enums import RARITY_ZH_NAME              # noqa: E402
from services import local_candidates as LC          # noqa: E402

WEAR_STATUS_ZH = {
    "computed": "已算",
    "partial": "部分",
    "no_band": "未给窗口",
    "untrusted_materials": "材料区间缺",
    "untrusted_outputs": "产物区间缺",
}


def _rarity_label(r: Rarity) -> str:
    return RARITY_ZH_NAME.get(r, r.value)


def _matchup(recipe) -> str:
    counts = [k for _cid, k in recipe.collections]
    return "打".join(str(c) for c in counts)


def _top_outcome(recipe):
    return max(recipe.outcomes, key=lambda o: o.probability) if recipe.outcomes else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="本地枚举炼金候选配方（概率本地算，价格不猜）")
    ap.add_argument("--contract", default="ten",
                    help="ten（十合一，默认）或 five（五合一）")
    ap.add_argument("--rarity", action="append", default=None,
                    help="材料稀有度（中文/英文/枚举，可重复或用逗号分隔）；默认全部")
    ap.add_argument("--max-collections", type=int, default=1,
                    help="最多混几个收藏品（默认 1；2 以上组合数增长很快）")
    ap.add_argument("--band", nargs=2, type=float, metavar=("LO", "HI"), default=None,
                    help="材料磨损窗口（绝对 Float Value），如 0.15 0.18")
    ap.add_argument("--require-trusted-wear", action="store_true",
                    help="只要磨损算得出来的配方（需要 --band）")
    ap.add_argument("--limit", type=int, default=20,
                    help="最多输出几份（默认 20；0 = 不限）")
    ap.add_argument("--json", action="store_true", help="输出完整配方字典（JSON）")
    args = ap.parse_args(argv)

    rarity = None
    if args.rarity:
        rarity = [x.strip() for raw in args.rarity for x in raw.split(",") if x.strip()]
    limit = None if int(args.limit) <= 0 else int(args.limit)
    band = tuple(args.band) if args.band else None

    try:
        ct = LC.parse_contract(args.contract)
        recipes = LC.generate(contract_type=ct, rarity=rarity,
                              max_collections=max(1, int(args.max_collections)),
                              band=band, limit=limit,
                              require_trusted_wear=args.require_trusted_wear)
    except ValueError as e:
        print(f"参数或数据有问题：{e}", file=sys.stderr)
        return 2

    ctx = LC.load_context()
    if args.json:
        json.dump(LC.as_recipe_dicts(recipes, ctx), sys.stdout,
                  ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0

    if not recipes:
        print("没有枚举出配方。")
        if band is not None:
            print("  给了 --band 时只接受**可信整款区间**覆盖该窗口的皮肤；"
                  "数据集里可信区间很少，先跑 tools/catalog_data.py --mode fix 补，"
                  "或者去掉 --band。")
        if args.require_trusted_wear:
            print("  --require-trusted-wear 还要求产物区间也可信，条件更严。")
        return 0

    print(ui.bold(f"本地候选：{ct.value}，{len(recipes)} 份"
                  f"（最多混 {max(1, int(args.max_collections))} 个收藏品）"))
    if band is not None:
        print(ui.dim(f"  材料磨损窗口 {band[0]:.4f} ~ {band[1]:.4f}；"
                     "只选可信区间覆盖该窗口的皮肤"))
    print(ui.dim("  价格未填：cost / price 为空是刻意的，核价请走 scan / verify 那条链路"))
    print()

    rows = []
    for i, r in enumerate(recipes, 1):
        top = _top_outcome(r)
        rows.append([
            str(i),
            _rarity_label(r.rarity),
            _matchup(r),
            str(len(r.outcomes)),
            (top.item.cn_name if top else "-"),
            (f"{top.probability * 100:.1f}%" if top else "-"),
            WEAR_STATUS_ZH.get(r.wear_status, r.wear_status),
            " X ".join(ctx.names.get(cid, str(cid)) for cid, _k in r.collections),
        ])
    print(ui.table(["#", "稀有度", "配对", "产物", "头号产物", "概率", "磨损", "收藏品"],
                   rows, ["<", "<", "<", ">", "<", ">", "<", "<"],
                   optional=[7, 4, 0]))
    print()
    print(ui.dim("  概率由 domain.contract.probabilities_from_counts 本地计算；"
                 "每份配方的原始材料槽与产物表用 --json 看。"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
