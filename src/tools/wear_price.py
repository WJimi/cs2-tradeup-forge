#!/usr/bin/env python3
r"""按**磨损分布**给一份配方的产物定价：把结果摆出来给人看。

它回答的是"这份配方到底值多少钱"里最容易被忽略的一段：

    配方站说"这件产物是「久经沙场」，¥2.06"，
    可你这批材料算下来它只有 62% 落在久经沙场、38% 落在略有磨损（¥2.83）——
    真实期望不是 2.06，也不是 2.83，而是两个价按质量加权的结果。

做法（每一步都落在代码里，可追）：

    材料区间 → `domain/wear.forecast_output_wear` → 各档位质量 mass(q)
    皮肤档位 → `catalog/tier_index.TierIndex`     → 各档位真实价 price(q)
    期望到手 → `services/tier_prices.price_recipe` = Σ_q mass(q)·price(q)·(1−费率)

缺一档的价就**不给结论**（退回配方站口径）并写明缺哪一档 —— 不许把缺的当 0。

用法（在项目根目录下执行；脚本内部用 `__file__` 定位，换目录也不用改路径）：

    python src\tools\wear_price.py --recipe 45972
    python src\tools\wear_price.py --recipe 45972 --offline

`--offline` 只用已经缓存下来的档位价（`tmp/csqaq_cache.json` +
`tmp/tier-index.json`）；不加则会对缺档位价的皮肤**现查**（每款皮肤 2 次调用）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import json                                                      # noqa: E402

from adapters import recipe_ids                                                # noqa: E402
import ui                                                        # noqa: E402
from adapters.csqaq import CsqaqClient                 # noqa: E402
from domain.enums import WearQuality                   # noqa: E402
from services import tier_prices as TP                 # noqa: E402
from tools._impl.verify_pool_index import (Cache,      # noqa: E402
                                                      CACHE_PATH)


class _CachedClient:
    """把 `Cache` 包成"查过就不再查"的客户端（接口只要这两个方法）。"""

    def __init__(self, cache: Cache):
        self.cache = cache

    def search_good_id(self, text: str, *, page_size: int = 50,
                       page_index: int = 1) -> list[dict]:
        return self.cache.search(text, page=page_index)

    def price_batch(self, names) -> dict:
        return self.cache.prices(list(names))


def _tier_label(q: WearQuality) -> str:
    # 缺档位（理论上不会发生）时不要炸
    return {
        WearQuality.FN: "崭新出厂", WearQuality.MW: "略有磨损",
        WearQuality.FT: "久经沙场", WearQuality.WW: "破损不堪",
        WearQuality.BS: "战痕累累",
    }.get(q, "—") if q is not None else "—"


def _money(value: float | None) -> str:
    return ui.dim("—") if value is None else ui.money(value)


def _load_recipe_file(path: Path) -> tuple[dict, float | None]:
    """读一份保存下来的配方：既认裸配方，也认 `reports/*.json` 里那种带 `plan` 的。

    返回 `(配方, 真实成本)`。真实成本只在 reports 那份里有——**有就用它**，
    否则同一份配方会出现两个 ROI（配方价算一遍、真实成本再算一遍），
    那是这个项目踩过的坑。
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        data = data[0] if data else {}
    real: float | None = None
    if isinstance(data, dict):
        real = data.get("real_cost")
        real = float(real) if real else None
    if isinstance(data, dict) and isinstance(data.get("plan"), dict):
        data = data["plan"]
    recipe = data.get("recipe") if isinstance(data, dict) else None
    recipe = recipe if isinstance(recipe, dict) else (data if isinstance(data, dict) else {})
    return recipe, real


def render(wp: TP.WearPricing, *, name_width: int = 30) -> None:
    """两张表：① 产物按档位的分布与价 ② 汇总（期望/ROI 两个口径）。"""
    rows = []
    # 产物表统一按价格降序（这里用配方站价；分档价在右侧列展示）
    for o in sorted(wp.outcomes, key=lambda x: -(x.listed_price or 0)):
        mass = " / ".join(f"{_tier_label(q)} {m * 100:.0f}%"
                          for q, m in sorted(o.mass.items(), key=lambda kv: -kv[1])
                          if m >= TP.MIN_MASS)
        price = " / ".join(f"{_money(o.tier_price[q])}（{_tier_label(q)}）"
                           for q in sorted(o.tier_price, key=lambda q: -o.mass[q]))
        rows.append([
            ui.clip(o.skin, name_width),
            f"{o.probability * 100:.1f}%",
            _tier_label(o.listed_tier) if o.listed_tier else "—",
            _money(o.listed_price),
            f"{o.net_single:.2f}",
            ui.bold(f"{o.net_wear:.2f}") if o.covered else ui.dim("—"),
            mass if o.covered else ui.dim(mass),
            o.note or ui.dim(""),
        ])
    print()
    print(ui.table(["产物", "概率", "站说档位", "站价", "站口径到手",
                    "分档到手", "本地磨损分布", "说明"],
                   rows, ["<", ">", "<", ">", ">", ">", "<", "<"],
                   optional=[7, 3, 4, 5]))
    print(ui.dim("  站口径 = 配方站那一档的价 × 概率；"
                 "分档到手 = 各档位价按本地磨损质量加权。"))
    print(ui.dim("  站价 = 配方站那一档的报价；分档价 = BUFF 在售最低（y 验价同一套）。"))

    print()
    print("  " + wp.line())
    if wp.notes:
        for note in wp.notes[:6]:
            print(ui.dim(f"  · {note}"))
        if len(wp.notes) > 6:
            print(ui.dim(f"  · …另有 {len(wp.notes) - 6} 件同类"))
    if not wp.all_covered:
        print(ui.dim("  覆盖不完整时，这份的期望里仍有配方站口径的部分——"
                     "上面的『说明』列写了是哪几件、缺哪一档。"))


def main() -> int:
    ap = argparse.ArgumentParser(description="按磨损分布给配方产物定价")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--recipe", type=int, help="cs2up 配方 id")
    src.add_argument("--from-file", type=Path,
                     help="改读保存好的配方（reports/*.json 或裸配方 JSON）")
    ap.add_argument("--offline", action="store_true",
                    help="只用已缓存的档位价，不联网")
    ap.add_argument("--fee", type=float, default=0.0, help="卖出费率（默认 0，项目口径）")
    ap.add_argument("--cost", type=float, default=None,
                    help="成本（默认用配方站给的成本）")
    ap.add_argument("--interval", type=float, default=1.5, help="联网调用间隔（秒）")
    args = ap.parse_args()

    token = ""
    if not args.offline:
        try:
            token = recipe_ids.resolve_token(None)
        except SystemExit:
            print(ui.yellow("没找到 CSQAQ 令牌，只能按已缓存的数据算（等于 --offline）。"))
            args.offline = True
    client = None if args.offline else CsqaqClient(token=token, interval=args.interval,
                                                   log=lambda m: print(ui.dim(m)))
    cache = Cache(CACHE_PATH, client, args.offline)

    real_cost: float | None = None
    if args.from_file:
        recipe, real_cost = _load_recipe_file(args.from_file)
    else:
        recipe = recipe_ids.fetch_recipe(args.recipe)
    if not recipe:
        print(ui.yellow("没读到配方内容。"))
        return 1
    print()
    print(ui.bold(str(recipe.get("recipe") or "")))
    index = TP.load_index()
    if not args.offline:
        need = TP.missing_variants(recipe, index)
        if need:
            print(ui.dim(f"  手上缺 {len(need)} 款皮肤的档位价，现查"
                         f"（每款 2 次调用，约 {len(need) * 2 * args.interval:.0f} 秒）"))
            quotes = TP.fetch_variants(need, client=_CachedClient(cache),
                                       log=lambda m: print(ui.dim(m)))
            if quotes:
                TP.save_live(quotes)
                for q in quotes:
                    index.add(q)
            cache.save()
        else:
            print(ui.dim("  档位价已在缓存里，不联网。"))
    wp = TP.price_recipe(recipe, index, fee=args.fee,
                         cost=args.cost if args.cost is not None else real_cost)
    if wp is None:
        print(ui.yellow("\n  这份配方算不了（材料或产物的磨损区间不全）。"))
        return 1
    render(wp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
