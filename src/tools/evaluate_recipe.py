#!/usr/bin/env python3
r"""双算并行：用**本地模型**算一份真实配方的概率与磨损，和第三方逐项对照。

这是阶段 4 的第一步。之前两步证明的是"公式对"（§10.1）与"池数据对"（§10.3）；
这一步把两者合起来用：**对一份真实配方，本地算出完整的产物概率分布**，
再与 cs2up 报的概率逐项比对。

为什么先"并行"而不是直接替换：池索引只验收过 6 个收藏品、5 份配方，样本还小。
按 `README.md` 硬约束 1，不一致时必须先补数据缺口、而不是静默采用本地值。
所以现在只**报告差异**，不参与任何决策。

对照口径：

* 本地：`P(skin) = Σ_c (k_c / N) · (1 / n_c)`，`n_c` 来自我们自己的池（按皮肤去重）；
* 第三方：cs2up 的 `outputs[].probability`；
* 比较键用**归一后的名字**（武器 + 皮肤 + 是否纪念品），避开中英/空格/标记差异；
* 磨损预测（`wear_mean` / `p10` / `p90`）只在产物皮肤的**整款区间可信**时给出，
  否则明确写"目标区间未知，跳过"——不猜。

用法：

    python src\tools\evaluate_recipe.py --top 5
    python src\tools\evaluate_recipe.py --recipe 49357 --verbose
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

_PKG = Path(__file__).resolve().parent.parent
_SRC = _PKG
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from adapters import recipe_ids                                                # noqa: E402
from catalog.datasets import load_dataset              # noqa: E402
from catalog.names import core_parts, weapon_matches  # noqa: E402
from catalog.pools import Pools, finish_key           # noqa: E402
from domain.enums import parse_rarity                 # noqa: E402
from domain.wear import (contract_avg_norm, bins_to_uniforms,  # noqa: E402
                                   forecast_output_wear)
from tools._impl.verify_pool_index import (Cache, CACHE_PATH,  # noqa: E402
                                                resolve_collections)
from adapters.csqaq import CsqaqClient                # noqa: E402


@dataclass
class Pair:
    """一款皮肤的本地概率 vs 第三方概率。"""

    skin: str
    local: float | None
    theirs: float | None
    key: tuple | None = None          # 归一后的身份（诊断用）

    @property
    def delta(self) -> float | None:
        if self.local is None or self.theirs is None:
            return None
        return self.local - self.theirs


@dataclass
class Report:
    detail_id: int
    title: str
    mat_rarity: str
    target_rarity: str
    pairs: list[Pair] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    no_pool: list[str] = field(default_factory=list)
    wear: dict = field(default_factory=dict)
    error: str = ""

    @property
    def matched(self) -> int:
        return sum(1 for p in self.pairs if p.delta is not None and abs(p.delta) < 1e-9)

    @property
    def max_delta(self) -> float:
        ds = [abs(p.delta) for p in self.pairs if p.delta is not None]
        return max(ds, default=0.0)


def local_probabilities(recipe: dict, pools: Pools, resolved: dict[str, dict],
                        mat_rarity, *, contract_size: int = 10
                        ) -> dict[tuple, float]:
    """本地概率：按材料数量加权选收藏品，收藏品内**按皮肤**均匀。"""
    k_by_ext: Counter[str] = Counter()
    for it in recipe.get("inputs") or []:
        k_by_ext[str(it.get("collection") or "")] += int(it.get("count") or 0)
    out: dict[tuple, float] = defaultdict(float)
    for ext, k in k_by_ext.items():
        info = resolved.get(ext) or {}
        cid = info.get("container")
        if cid is None or not info.get("has_pool"):
            continue
        pool = pools.next_rarity_pool(cid, mat_rarity)
        share = (k / contract_size) / len(pool)
        for item in pool:
            out[core_parts(finish_key(item))] += share
    return dict(out)


def pair_probabilities(local: dict[tuple, float],
                       theirs: dict[tuple, float]) -> list[Pair]:
    """把两边的概率配对。

    **不能用字典键直接相等**：武器名跨源写法不同（我们 `CZ75`、清单 `CZ75自动型`），
    直接比会出现一堆"单边为空"的假差异。规则是"皮肤名与纪念品属性必须一致，
    武器名允许互为前缀"（见 `catalog/names.py` 里记的那三个坑）。
    """
    used: set[tuple] = set()
    pairs: list[Pair] = []

    def label(k: tuple) -> str:
        return " | ".join(x for x in k[:2] if x)

    for lk in sorted(local):
        match = None
        for tk in theirs:
            # 配对只看"武器 + 皮肤"，**不看纪念品标记**：
            # 地图收藏品的皮肤在我们这边写着「（纪念品）」，而第三方列产物时
            # 一律不带该标记（十合一的产物永远是普通品）。两边条目数一致、
            # 概率逐个相等，说明是同一批皮肤只是标注不同 —— 把标记当身份会
            # 造出一堆假的"单边为空"。
            if tk in used or tk[1] != lk[1]:
                continue
            if weapon_matches(lk[0], tk[0]):
                match = tk
                break
        if match is None:
            pairs.append(Pair(skin=label(lk), local=local[lk], theirs=None, key=lk))
        else:
            used.add(match)
            pairs.append(Pair(skin=label(lk), local=local[lk], theirs=theirs[match]))
    for tk in sorted(theirs):
        if tk not in used:
            pairs.append(Pair(skin=label(tk), local=None, theirs=theirs[tk], key=tk))
    return pairs


def analyse(recipe: dict, rarity_id: str, pools: Pools, cache: Cache,
            ds, *, verbose: bool = False) -> Report:
    mat_rarity = parse_rarity(rarity_id) or parse_rarity(str(recipe.get("rarity_id") or ""))
    rep = Report(detail_id=int(recipe.get("_id") or 0),
                 title=str(recipe.get("recipe") or ""),
                 mat_rarity=mat_rarity.value if mat_rarity else rarity_id,
                 target_rarity="")
    if mat_rarity is None:
        rep.error = f"认不出材料稀有度（{rarity_id}）"
        return rep
    from domain.enums import next_rarity

    nxt = next_rarity(mat_rarity)
    rep.target_rarity = nxt.value if nxt else "?"

    resolved, unresolved = resolve_collections(recipe, pools, cache, mat_rarity)
    rep.unresolved = unresolved
    rep.no_pool = [ext for ext, info in resolved.items() if not info.get("has_pool")]

    local = local_probabilities(recipe, pools, resolved, mat_rarity)
    theirs: dict[tuple, float] = defaultdict(float)
    for o in recipe.get("outputs") or []:
        key = core_parts(str(o.get("cn") or o.get("name") or ""))
        theirs[key] += float(o.get("probability") or 0.0)

    rep.pairs = pair_probabilities(local, theirs)

    # 磨损预测：产物皮肤的整款区间必须可信，否则跳过（不猜）
    if verbose:
        by_finish = {core_parts(i.cn_name): i for i in ds.items if i.range_trusted}
        mats = [(float(m.get("wear") or 0.0), float(m.get("min_float") or 0.0),
                 float(m.get("max_float") or 1.0))
                for m in recipe.get("inputs") or []]
        ok_mats = [t for t in mats if t[2] > t[1]]
        if len(ok_mats) == len(mats) and mats:
            a = contract_avg_norm(mats)      # (wear, minWear, maxWear) 三元组
            covered = [i for i in ds.items
                       if i.range_trusted and core_parts(i.cn_name) in theirs]
            if covered:
                i = covered[0]
                fc = forecast_output_wear(
                    bins_to_uniforms([(float(m.get("bin_lo") or 0.0),
                                       float(m.get("bin_hi") or 1.0),
                                       float(m.get("min_float") or 0.0),
                                       float(m.get("max_float") or 1.0))
                                      for m in recipe.get("inputs") or []]),
                    target_min=i.min_float, target_max=i.max_float)
                rep.wear = {"skin": i.cn_name, "avg_norm": a, "mean": fc.mean,
                            "p10": fc.p10, "p90": fc.p90,
                            "dominant": fc.dominant.value}
    cache.save()
    return rep


def main() -> int:
    ap = argparse.ArgumentParser(description="本地模型 vs 第三方：双算并行")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--top", type=int, metavar="N")
    src.add_argument("--recipe", type=int)
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--interval", type=float, default=2.5)
    ap.add_argument("--verbose", action="store_true", help="附带磨损预测（需产物区间可信）")
    args = ap.parse_args()

    ds = load_dataset()
    pools = Pools.from_items(ds.items)
    client = None if args.offline else CsqaqClient(interval=args.interval, log=print)
    cache = Cache(CACHE_PATH, client, args.offline)

    reps: list[Report] = []
    if args.recipe:
        rec = recipe_ids.fetch_recipe(args.recipe)
        rec["_id"] = args.recipe
        reps.append(analyse(rec, str(rec.get("rarity_id") or ""), pools, cache, ds,
                            verbose=args.verbose))
    else:
        rows, version = recipe_ids.list_recipes(args.top)
        for row in rows:
            rid = int(row["detail_id"])
            try:
                rec = recipe_ids.fetch_recipe(rid, version=version)
            except SystemExit as e:
                print(f"  跳过 {rid}：{str(e).splitlines()[0][:60]}")
                continue
            rec["_id"] = rid
            reps.append(analyse(rec, str(row.get("rarity_id") or ""), pools, cache, ds,
                                verbose=args.verbose))

    print()
    for rep in reps:
        if rep.error:
            print(f"id {rep.detail_id}：{rep.error}")
            continue
        n = len(rep.pairs)
        verdict = ("完全一致" if rep.max_delta < 1e-9
                   else ("接近" if rep.max_delta < 1e-4 else "不一致"))
        print(f"id {rep.detail_id}　{rep.mat_rarity} → {rep.target_rarity}　"
              f"{verdict}　逐项吻合 {rep.matched}/{n}　最大差 {rep.max_delta:.2e}")
        if rep.no_pool:
            print(f"    缺池（本地算不了）：{rep.no_pool}")
        if rep.unresolved:
            print(f"    材料查不到 CSQAQ 物品：{len(rep.unresolved)} 个")
        for p in rep.pairs:
            d = "—" if p.delta is None else f"{p.delta:+.2e}"
            note = ""
            if p.delta is None and p.key is not None:
                note = f"　键={p.key}"      # 未配对的把归一化身份打出来，便于定位
            print(f"    {p.skin[:34]:<34} 本地 {'—' if p.local is None else f'{p.local:.6f}'}"
                  f"　第三方 {'—' if p.theirs is None else f'{p.theirs:.6f}'}　差 {d}{note}")
        if rep.wear:
            w = rep.wear
            print(f"    磨损预测（{w['skin']}）：均值 {w['mean']:.6f}"
                  f"　p10 {w['p10']:.6f}　p90 {w['p90']:.6f}　最可能档位 {w['dominant']}")

    good = sum(1 for r in reps if not r.error and r.pairs and r.max_delta < 1e-9)
    print(f"\n合计 {len(reps)} 份：完全一致 {good} 份")
    return 0


if __name__ == "__main__":
    sys.exit(main())
