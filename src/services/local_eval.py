r"""本地口径门面：给**自动流水线**用的本地概率/磨损评估。

设计约束（都是被真实成本逼出来的）：

* **零额外网络开销**：自动筛选一轮要看几十份候选，逐份去联网解析材料
  （每份 2~3 个材料 × 2 次调用）会多花十几分钟。所以这里只用**已经落盘的
  跨源映射**（`data/collection_map.json`）与池索引；映射没覆盖的收藏品
  就**退回第三方并标记**，不联网、不猜。
* **算不全就说算不全**：任意一个收藏品缺映射/缺池，对应产物的本地概率就是 `None`，
  并记进 `unmapped`。调用方据此决定是整份退回第三方，还是只对能算的部分用本地。
* **材料稀有度**：优先用调用方给的 `rarity_id`；没给就从候选档位里按 `n_c` 反推
  （用我们自己的池去匹配第三方报的概率结构），推不出来就算不了。
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from catalog.names import core_parts
from catalog.pools import Pools, finish_key
from domain.enums import Rarity, next_rarity, parse_rarity

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
MAP_PATH = DATA_DIR / "collection_map.json"

_POOLS: Pools | None = None
_MAPPING: dict[str, list[int]] | None = None
_DATASET = None


def _pools() -> Pools:
    global _POOLS
    if _POOLS is None:
        from catalog.datasets import load_dataset        # 延迟加载：没数据就不拖慢启动

        global _DATASET
        _DATASET = load_dataset()
        _POOLS = Pools.from_items(_DATASET.items)
    return _POOLS


def _mapping() -> dict[str, list[int]]:
    """cs2up 收藏品名 → 站内容器 id（由 `verify_pool_index.py` 累积）。"""
    global _MAPPING
    mapping = _MAPPING
    if mapping is None:
        mapping = (json.loads(MAP_PATH.read_text(encoding="utf-8"))
                   if MAP_PATH.is_file() else {})
        _MAPPING = mapping
    return mapping


def reload_mapping() -> None:
    """映射文件更新后（跑完验收脚本）调一次，让门面看到新数据。"""
    global _MAPPING
    _MAPPING = None


@dataclass
class LocalEval:
    """一份配方的本地评估结果。"""

    per_output: list[float | None] = field(default_factory=list)  # 与 outputs 对齐
    stated: list[float] = field(default_factory=list)
    source: str = "unknown"          # local | local_partial | unmapped | unknown_rarity
    unmapped: list[str] = field(default_factory=list)
    rarity: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        """所有产物都能用本地概率算出来。"""
        return bool(self.per_output) and all(p is not None for p in self.per_output)

    @property
    def comparable(self) -> list[tuple[float, float]]:
        return [(p, s) for p, s in zip(self.per_output, self.stated)
                if p is not None and s is not None]

    @property
    def max_delta(self) -> float | None:
        pairs = self.comparable
        return max((abs(p - s) for p, s in pairs), default=None) if pairs else None

    @property
    def agree(self) -> bool | None:
        d = self.max_delta
        return None if d is None else d < 1e-9


def _infer_rarity(recipe: dict, pools: Pools, mapping: dict[str, list[int]],
                  contract_size: int) -> Rarity | None:
    """没给 `rarity_id` 时，用"我们的池大小能对上第三方概率结构"来反推材料稀有度。

    只有一个档位能对上才认；一个都对不上或对上一个以上 → 算不出来（不猜）。
    """
    k_by_ext: Counter[str] = Counter()
    for it in recipe.get("inputs") or []:
        k_by_ext[str(it.get("collection") or "")] += int(it.get("count") or 0)
    p_typ: dict[str, float] = {}
    by_ext: dict[str, list[float]] = defaultdict(list)
    for o in recipe.get("outputs") or []:
        by_ext[str(o.get("collection") or "")].append(float(o.get("probability") or 0.0))
    for ext, ps in by_ext.items():
        if ps:
            p_typ[ext] = sum(ps) / len(ps)

    hits: list[Rarity] = []
    for r in Rarity:
        if next_rarity(r) is None:
            continue
        ok = True
        for ext, k in k_by_ext.items():
            cid = (mapping.get(ext) or [None])[0]
            n_ours = len(pools.next_rarity_pool(cid, r)) if cid is not None else 0
            if not n_ours or ext not in p_typ:
                ok = False
                break
            if abs((k / contract_size) / p_typ[ext] - n_ours) > 0.02:
                ok = False
                break
        if ok and k_by_ext:
            hits.append(r)
    return hits[0] if len(hits) == 1 else None


def evaluate_recipe(recipe: dict, *, rarity_id: str = "",
                    contract_size: int | None = None) -> LocalEval:
    """算一份配方的**本地**产物概率。不联网；算不全就如实标出来。"""
    pools, mapping = _pools(), _mapping()
    size = int(contract_size or recipe.get("contract_size") or 10)
    res = LocalEval()
    outputs = recipe.get("outputs") or []
    if not outputs:
        res.source = "no_outputs"
        return res

    mat_rarity = parse_rarity(rarity_id or str(recipe.get("rarity_id") or ""))
    if mat_rarity is None:
        mat_rarity = _infer_rarity(recipe, pools, mapping, size)
        if mat_rarity is not None:
            res.notes.append(f"稀有度由 n_c 反推：{mat_rarity.value}")
    if mat_rarity is None:
        res.source = "unknown_rarity"
        return res
    res.rarity = mat_rarity.value

    k_by_ext: Counter[str] = Counter()
    for it in recipe.get("inputs") or []:
        k_by_ext[str(it.get("collection") or "")] += int(it.get("count") or 0)

    p_by_key: dict[tuple, float] = defaultdict(float)
    for ext, k in k_by_ext.items():
        cid = (mapping.get(ext) or [None])[0]
        pool = pools.next_rarity_pool(cid, mat_rarity) if cid is not None else ()
        if not pool:
            res.unmapped.append(ext)
            continue
        share = (k / size) / len(pool)
        for item in pool:
            p_by_key[core_parts(finish_key(item))] += share

    for o in outputs:
        res.stated.append(float(o.get("probability") or 0.0))
        key = core_parts(str(o.get("cn") or o.get("name") or ""))
        # 产区皮肤在我们这边可能带「（纪念品）」标记，配对时不算身份（同 evaluate_recipe 工具）
        hit = p_by_key.get(key)
        if hit is None:
            hit = next((v for k2, v in p_by_key.items()
                        if k2[1] == key[1] and (k2[0] == key[0]
                                                or k2[0].startswith(key[0])
                                                or key[0].startswith(k2[0]))), None)
        res.per_output.append(hit)

    if res.complete:
        res.source = "local"
    elif any(p is not None for p in res.per_output):
        res.source = "local_partial"
        res.notes.append(f"{len(res.unmapped)} 个收藏品缺映射/缺池")
    else:
        res.source = "unmapped"
    return res


__all__ = ["LocalEval", "evaluate_recipe", "reload_mapping"]
