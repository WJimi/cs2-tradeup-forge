"""汰换合同的规则本体（底层定义 §1.4 / §3.2 / §3.3 / §6）。

只有两件事在这里发生：**概率**和**可汰换性**。
概率不来自任何第三方 —— 外部的 `probability` 只用于交叉校验（见 `crosscheck_probabilities`）。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Mapping, Protocol, Sequence

from .enums import (
    TEN_TO_ONE_INPUT_RARITIES,
    ContractType,
    ItemKind,
    Rarity,
    next_rarity,
)
from .models import Contract, ItemDef, Material, Outcome
from .wear import forecast_output_wear, wear_quality


class PoolIndex(Protocol):
    """池索引。`catalog.pools.Pools` 实现它；测试里可用假实现。"""

    def next_rarity_pool(self, collection_id: int, rarity: Rarity) -> Sequence[ItemDef]: ...

    def has_next(self, collection_id: int, rarity: Rarity) -> bool: ...

    def rare_pool(self, container_id: int) -> Sequence[ItemDef]: ...

    def has_rare_pool(self, container_id: int) -> bool: ...


class EmptyPools:
    """空池：没有数据集时的默认实现。会**明确报错**，不会静默沿用别人的概率。"""

    def next_rarity_pool(self, collection_id: int, rarity: Rarity) -> Sequence[ItemDef]:
        return ()

    def has_next(self, collection_id: int, rarity: Rarity) -> bool:
        return False

    def rare_pool(self, container_id: int) -> Sequence[ItemDef]:
        return ()

    def has_rare_pool(self, container_id: int) -> bool:
        return False


def _source_container(pools: PoolIndex, item: ItemDef, rarity: Rarity,
                      *, need_next: bool) -> int | None:
    """材料"来自哪个收藏品/箱子"。

    一件物品在 CSQAQ 的数据里可能挂在多个收藏品/武器箱下（刀、手套尤其如此），
    但作为**材料**时它的来源必须是"有下一档池"（十合一）或"有刀手套池"（五合一）
    的那一个。这里用数据自己回答这个问题，而不是取第一个 id 硬猜。
    """
    ids = list(item.container_ids) or ([item.collection_id]
                                      if item.collection_id is not None else [])
    for cid in ids:
        ok = pools.has_next(cid, rarity) if need_next else pools.has_rare_pool(cid)
        if ok:
            return cid
    return ids[0] if ids else None


# ------------------------------------------------------------------ 可汰换性

@dataclass(frozen=True)
class EligibilityResult:
    ok: bool
    reasons: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return self.ok


def eligibility(
    contract_type: ContractType,
    materials: Sequence[Material],
    pools: PoolIndex,
    *,
    now: datetime | None = None,
) -> EligibilityResult:
    """§1.4 的全部条件，一次把话说全（不是遇到第一条就返回）。"""
    now = now or datetime.now()
    reasons: list[str] = []
    need = contract_type.size
    if len(materials) != need:
        reasons.append(f"需要 {need} 件材料，现在 {len(materials)} 件")
    if not materials:
        return EligibilityResult(ok=False, reasons=tuple(reasons))

    rarities = {m.item.rarity for m in materials}
    kinds = {m.item.kind for m in materials}
    need_next = contract_type is ContractType.TEN_TO_ONE

    if any(m.item.rarity is Rarity.CONTRABAND for m in materials):
        reasons.append("违禁物不可参与汰换")
    if ItemKind.STATTRAK in kinds and len(kinds) > 1:
        reasons.append("暗金不可与普通或纪念品混用")

    if contract_type is ContractType.TEN_TO_ONE:
        if len(rarities) != 1:
            reasons.append("十合一要求 10 件同稀有度")
        elif not rarities <= TEN_TO_ONE_INPUT_RARITIES:
            bad = "、".join(sorted(r.value for r in rarities))
            reasons.append(f"十合一的输入稀有度必须是 消费级~保密级，现在是 {bad}")
        if any(m.item.is_special for m in materials):
            reasons.append("刀/手套不可作为输入（它们是终端产物）")
        for m in materials:
            if _source_container(pools, m.item, m.item.rarity, need_next=True) is None:
                reasons.append(f"{m.item.cn_name} 不知道该从哪个收藏品取下一档池")
    else:
        if not all(m.item.rarity is Rarity.COVERT for m in materials):
            reasons.append("五合一必须全部为隐秘级（Covert）")
        if any(m.item.kind is ItemKind.SOUVENIR for m in materials):
            reasons.append("纪念品不可用于五合一")
        for m in materials:
            cid = _source_container(pools, m.item, m.item.rarity, need_next=False)
            if cid is None:
                reasons.append(f"{m.item.cn_name} 不知道来自哪个武器箱")
        if kinds == {ItemKind.STATTRAK}:
            # 仅含手套池的箱子产不出 StatTrak 产物（§3.3 / §6.7）
            for m in materials:
                cid = _source_container(pools, m.item, m.item.rarity, need_next=False)
                if cid is not None and not any(
                    i.is_knife_like for i in pools.rare_pool(cid)
                ):
                    reasons.append(f"{m.item.cn_name} 所在箱子只有手套池，产不出 StatTrak")

    for m in materials:                                    # §4.2 材料状态
        if m.trade_protected:
            reasons.append(f"{m.item.cn_name} 在交易保护期内（自收到起 7 天）")
        elif m.trade_lock_until and m.trade_lock_until > now:
            reasons.append(f"{m.item.cn_name} 在冷却期内")
    return EligibilityResult(ok=not reasons, reasons=tuple(reasons))


# ------------------------------------------------------------------ 概率

def probabilities_from_counts(
    counts: Mapping[int, int],
    rarity: Rarity,
    pools: PoolIndex,
    contract_type: ContractType = ContractType.TEN_TO_ONE,
    *,
    stattrak: bool = False,
) -> dict[int, float]:
    """按**收藏品计数**直接算产物概率（§3.2 / §3.3 的唯一实现）。

    为什么要有这个入口：现有路径是"先有 10 件具体材料，再按材料反推来源收藏品"，
    而本地候选生成器正好相反——先定"哪些收藏品各出几件"，再算概率。两条路的
    公式必须是同一份代码，否则"本地算出来的概率"会分成两个口径。

    `counts` 的键是收藏品/武器箱 id，值是该来源出的件数，合计必须等于合同件数。
    某个来源的池为空时**报错**，不静默跳过（没有池 ≠ 池是空的）。
    """
    size = contract_type.size
    total = sum(int(k) for k in counts.values())
    if total != size:
        raise ValueError(
            f"{contract_type.value} 需要 {size} 件材料，收藏品计数合计 {total}")
    out: dict[int, float] = {}
    for cid, kc in counts.items():
        kc = int(kc)
        if kc <= 0:
            continue
        if contract_type is ContractType.TEN_TO_ONE:
            # 注意：`next_rarity_pool` 收的是**材料**稀有度，池是该档的下一级
            pool = list(pools.next_rarity_pool(int(cid), rarity))
        else:
            if rarity is not Rarity.COVERT:
                raise ValueError("五合一的材料必须是隐秘级（Covert）")
            pool = list(pools.rare_pool(int(cid)))
            if stattrak:
                pool = [i for i in pool if i.is_knife_like]   # §6.7：不存在 StatTrak 手套
        if not pool:
            raise ValueError(
                f"收藏品 {cid} 在 {rarity.value} 档没有池数据 —— "
                "先跑 tools/_impl/fetch_catalog.py 抓目录数据")
        share = (kc / size) / len(pool)
        for item in pool:
            out[item.item_id] = out.get(item.item_id, 0.0) + share
    return out


def ten_to_one_probabilities(
    materials: Sequence[Material], pools: PoolIndex,
) -> dict[int, float]:
    """§3.2：`P(o) = Σ_c (k_c / 10) · (1 / n_c)`。

    先按**材料数量**加权选收藏品（不是按收藏品个数），再在该收藏品的下一档池里**均匀**抽。
    """
    if len(materials) != 10:
        raise ValueError(f"十合一必须正好 10 件，收到 {len(materials)} 件")
    target = target_rarity(materials)          # 产出稀有度（仅用于报错说明）
    material_rarity = materials[0].item.rarity
    counters: Counter[int] = Counter()
    for m in materials:
        cid = _source_container(pools, m.item, m.item.rarity, need_next=True)
        if cid is None:
            raise ValueError(f"{m.item.cn_name} 没有可用的来源收藏品")
        counters[cid] += 1
    for coll in counters:
        if not pools.next_rarity_pool(coll, material_rarity):
            raise ValueError(
                f"收藏品 {coll} 在 {target.value} 档没有池数据 —— "
                "先跑 tools/_impl/fetch_catalog.py 抓目录数据")
    return probabilities_from_counts(counters, material_rarity, pools)


def five_to_one_probabilities(
    materials: Sequence[Material], pools: PoolIndex,
) -> dict[int, float]:
    """§3.3：`P(o) = Σ_b (k_b / 5) · (1 / n_b)`，`n_b` 是箱子的刀/手套池大小。"""
    if len(materials) != 5:
        raise ValueError(f"五合一必须正好 5 件，收到 {len(materials)} 件")
    stat = all(m.item.kind is ItemKind.STATTRAK for m in materials)
    counters: Counter[int] = Counter()
    for m in materials:
        cid = _source_container(pools, m.item, m.item.rarity, need_next=False)
        if cid is None:
            raise ValueError(f"{m.item.cn_name} 没有可用的来源武器箱")
        counters[cid] += 1
    for box in counters:
        pool = list(pools.rare_pool(box))
        if stat:
            pool = [i for i in pool if i.is_knife_like]
        if not pool:
            raise ValueError(f"箱子 {box} 的刀/手套池是空的（或只有手套池却要 StatTrak）")
    return probabilities_from_counts(
        counters, Rarity.COVERT, pools, ContractType.FIVE_TO_ONE, stattrak=stat)


def target_rarity(materials: Sequence[Material]) -> Rarity:
    """十合一的产出稀有度（材料稀有度 + 1）。"""
    rs = {m.item.rarity for m in materials}
    if len(rs) != 1:
        raise ValueError("十合一的材料必须同稀有度")
    r = next(iter(rs))
    nxt = next_rarity(r)
    if nxt is None:
        raise ValueError(f"{r.value} 没有十合一的下一档（隐秘级要走五合一）")
    return nxt


def probabilities(contract: Contract, pools: PoolIndex) -> dict[int, float]:
    if contract.contract_type is ContractType.TEN_TO_ONE:
        return ten_to_one_probabilities(contract.materials, pools)
    return five_to_one_probabilities(contract.materials, pools)


# ------------------------------------------------------------------ 产物组装

def candidate_items(contract: Contract, pools: PoolIndex) -> list[ItemDef]:
    """这批材料可能产出的**全部**物品（去重后）。"""
    seen: dict[int, ItemDef] = {}
    if contract.contract_type is ContractType.TEN_TO_ONE:
        for m in contract.materials:
            cid = _source_container(pools, m.item, m.item.rarity, need_next=True)
            if cid is None:
                continue
            for i in pools.next_rarity_pool(cid, m.item.rarity):
                seen[i.item_id] = i
        return list(seen.values())
    for m in contract.materials:
        cid = _source_container(pools, m.item, m.item.rarity, need_next=False)
        if cid is None:
            continue
        for i in pools.rare_pool(cid):
            seen[i.item_id] = i
    return list(seen.values())


def build_outcomes(
    contract: Contract, pools: PoolIndex, *, bins_per_material: int = 32,
) -> list[Outcome]:
    """把概率与**磨损分布**合成候选产物列表。

    磨损按每件候选产物**自己的** min/max float 投影：同一批材料对不同的候选产物
    会投影出不同结果（分布来源一）；材料实际买到哪一件（落在 bin 区间内哪一点）
    也未知（分布来源二）。两者都建模，而不是取一个代表值。
    """
    probs = probabilities(contract, pools)
    uniforms = [m.uniform() for m in contract.materials]
    items = {i.item_id: i for i in candidate_items(contract, pools)}
    outcomes: list[Outcome] = []
    for item_id, p in sorted(probs.items(), key=lambda kv: -kv[1]):
        item = items.get(item_id)
        if item is None:
            continue
        fc = forecast_output_wear(
            uniforms, target_min=item.min_float, target_max=item.max_float,
            bins_per_material=bins_per_material)
        outcomes.append(Outcome(
            item=item, probability=p,
            wear_mean=fc.mean, wear_p10=fc.p10, wear_p90=fc.p90,
            quality_mass=dict(fc.quality_mass)))
    return outcomes


def propagate_kind(contract: Contract) -> ItemKind:
    """产物类型（§6.4 / §6.5）。

    十合一：全暗金 → 暗金，否则**一律普通**（纪念品属性在汰换后消失）。
    五合一：全 StatTrak → StatTrak 刀具，否则普通刀/手套。
    """
    if all(m.item.kind is ItemKind.STATTRAK for m in contract.materials):
        return ItemKind.STATTRAK
    return ItemKind.NORMAL


# ------------------------------------------------------------------ 交叉校验

@dataclass
class CrossCheck:
    """本地概率 vs 第三方概率的比对结果（迁移期的安全网）。"""

    max_abs_diff: float = 0.0
    compared: int = 0
    only_remote: list[str] = field(default_factory=list)
    only_local: list[str] = field(default_factory=list)

    @property
    def agrees(self) -> bool:
        return (self.max_abs_diff < 1e-6 and self.compared > 0
                and not self.only_local)


def crosscheck_probabilities(
    local: dict[int, float],
    remote: dict[str, float],
    name_of: dict[int, str],
) -> CrossCheck:
    """把本地算出的概率与第三方（cs2up `outputs[].probability`）逐项比对。

    有分歧时**以本地为准并报出来**，不悄悄退回第三方的数（数据准确性优先）。
    """
    local_by_name = {name_of[i]: p for i, p in local.items() if i in name_of}
    diffs: list[float] = []
    only_remote: list[str] = []
    for name, p in remote.items():
        if name in local_by_name:
            diffs.append(abs(local_by_name[name] - p))
        else:
            only_remote.append(name)
    only_local = [n for n in local_by_name if n not in remote]
    return CrossCheck(
        max_abs_diff=max(diffs, default=0.0),
        compared=len(diffs),
        only_remote=only_remote,
        only_local=only_local,
    )


__all__ = [
    "CrossCheck",
    "EligibilityResult",
    "EmptyPools",
    "PoolIndex",
    "build_outcomes",
    "candidate_items",
    "crosscheck_probabilities",
    "eligibility",
    "five_to_one_probabilities",
    "probabilities",
    "probabilities_from_counts",
    "propagate_kind",
    "target_rarity",
    "ten_to_one_probabilities",
    "wear_quality",
]
