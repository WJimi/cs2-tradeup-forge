r"""本地候选生成器：只用手上的目录/池数据，不依赖任何配方站。

配方站以前提供的是"配料单"——哪些收藏品各出几件、产物概率表。它每几分钟整体重算
一次，编号还会重排；而**收藏品组合 + 配对方式**其实是我们自己数据集能确定性枚举的。
这个模块就做那件事：从 `Pools` 出发，枚举可行的合同结构，并用 `domain.contract` 的
同一个公式算出产物概率。

三条纪律（和仓库其它地方一致）：

* **概率本地算**：走 `probabilities_from_counts`，和按材料算的路径共用一份实现；
* **磨损算不了就标出来**：材料或产物缺可信区间时不算磨损，`wear_status` 写明原因，
  绝不用未校正的 `[0, 1]` 冒充；
* **不猜价格**：`to_recipe_dict()` 里 `cost` / `price` 一律留空，由下游核价层填。
  生成器只回答"结构上可能有哪些配方、概率分布是什么"。

这一版只枚举**普通/纪念品**材料（十合一可混用、五合一不接受纪念品）；暗金必须全暗金，
是另一组候选，暂不展开。

它只做枚举，不读文件、不联网；数据加载在 `services/local_candidates.py`。
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import combinations
from typing import Callable, Iterator, Mapping, Sequence

from domain.contract import probabilities_from_counts
from domain.enums import (
    RARITY_CS2UP_ID,
    TEN_TO_ONE_LADDER,
    ContractType,
    ItemKind,
    Rarity,
)
from domain.models import ItemDef, Outcome
from domain.wear import bins_to_uniforms, forecast_output_wear, wear_quality_zh
from .pools import Pools, finish_key

# 一个收藏品选中后，至少要出几件。0 件的来源没有意义，枚举时就排除。
MIN_SLOT_COUNT = 1

# 预测产物磨损时，假设"实际买到的材料落在买入窗口的哪个相对位置"。
# 0.5 = 窗口中点（旧行为，系统性偏乐观：BUFF 上按最低价买到的是窗口**上沿**那一批）。
# 真实分布由 `services/calibration.band_position()` 从账本**逐档位**量出来
# （实测：崭新出厂档 p25~p75 = 0.55~0.83，久经沙场档 0.35~0.86）。
DEFAULT_BAND_SPAN: tuple[float, float] = (0.35, 0.65)


# 默认每个收藏品只挑一个代表皮肤：概率只由收藏品计数决定，皮肤影响的是磨损与成本。
# 代表皮肤的选择规则见 `_pick`，**它不是采购建议**，只是让候选可复现。
Picker = Callable[[Sequence[ItemDef], "tuple[float, float] | None"], "ItemDef | None"]


# --------------------------------------------------------------- 结构枚举

def input_rarities(contract_type: ContractType) -> tuple[Rarity, ...]:
    """这种合同允许的材料稀有度（顺序固定，保证输出可复现）。"""
    if contract_type is ContractType.TEN_TO_ONE:
        return tuple(TEN_TO_ONE_LADDER[:-1])      # 消费级 ~ 保密级
    return (Rarity.COVERT,)                       # 五合一：隐秘级 → 刀/手套


def compositions(total: int, parts: int) -> Iterator[tuple[int, ...]]:
    """把 `total` 拆成 `parts` 个正整数（有序）。例如 10 拆 2 份：`(9,1)…(1,9)`。

    **有序**是必须的：`A 出 9 件 + B 出 1 件` 与 `A 出 1 件 + B 出 9 件` 是两份
    不同的配方，概率完全不同。用无序分拆会把其中一半漏掉。
    """
    if parts <= 0 or total < parts:
        return
    if parts == 1:
        yield (total,)
        return
    for first in range(total - parts + 1, 0, -1):
        for rest in compositions(total - first, parts - 1):
            yield (first,) + rest


@dataclass(frozen=True)
class Skeleton:
    """一份合同的结构：材料稀有度 + 每个收藏品出几件。

    概率只由这份结构决定；具体买哪几款皮肤、买在什么磨损区间，是后面的 `LocalRecipe`。
    """

    contract_type: ContractType
    rarity: Rarity
    collections: tuple[tuple[int, int], ...]      # (收藏品 id, 件数)

    @property
    def size(self) -> int:
        return self.contract_type.size

    @property
    def counts(self) -> dict[int, int]:
        return dict(self.collections)

    @property
    def key(self) -> tuple:
        """跨运行稳定的身份（配方站的编号会变，这个不会）。"""
        return (self.contract_type.value, self.rarity.value,
                tuple(sorted(self.collections)))


def _has_output_pool(pools: Pools, container_id: int, rarity: Rarity,
                     contract_type: ContractType) -> bool:
    """这个来源有没有"下一档"可抽（十合一）= 有没有刀/手套池（五合一）。"""
    if contract_type is ContractType.TEN_TO_ONE:
        return pools.has_next(container_id, rarity)
    return bool(pools.rare_pool(container_id))


def iter_skeletons(
    pools: Pools,
    *,
    contract_type: ContractType = ContractType.TEN_TO_ONE,
    rarities: Sequence[Rarity] | None = None,
    max_collections: int = 1,
) -> Iterator[Skeleton]:
    """按固定顺序枚举结构：先单收藏品，再多收藏品；收藏品 id 升序。

    默认只枚举单收藏品（`max_collections=1`）：多收藏品的组合数是 O(n^k)，
    实测数据集下两收藏品的结构就有十几万份。需要更宽时显式调大。
    """
    size = contract_type.size
    for rarity in (rarities or input_rarities(contract_type)):
        if rarity not in input_rarities(contract_type):
            continue
        containers = [cid for cid in pools.container_ids()
                      if _has_output_pool(pools, cid, rarity, contract_type)]
        for k in range(1, min(int(max_collections), len(containers)) + 1):
            for combo in combinations(containers, k):
                for counts in compositions(size, k):
                    yield Skeleton(contract_type, rarity, tuple(zip(combo, counts)))


# --------------------------------------------------------------- 材料填充

def material_options(
    pools: Pools,
    collection_id: int,
    rarity: Rarity,
    *,
    contract_type: ContractType = ContractType.TEN_TO_ONE,
) -> tuple[ItemDef, ...]:
    """该收藏品在该稀有度下、能当材料的**皮肤**（按皮肤去重、id 升序）。

    池里一件皮肤有多个档位变体；汰换按皮肤计数，所以先去重。刀/手套与违禁物
    不能当材料（`ItemDef.can_be_material`）。

    材料类型按底层定义 §3.2/§3.3 收窄：十合一允许普通与纪念品混用（产物是普通品），
    五合一不接受纪念品。**暗金这一版不枚举**——它必须全暗金，是另一组候选；
    混进来会让"普通 + 暗金"这种非法组合出现在结果里。
    """
    kinds = ({ItemKind.NORMAL, ItemKind.SOUVENIR}
             if contract_type is ContractType.TEN_TO_ONE
             else {ItemKind.NORMAL})
    seen: dict[str, ItemDef] = {}
    for item in pools.pool(collection_id, rarity):
        if not item.can_be_material or item.kind not in kinds:
            continue
        seen.setdefault(finish_key(item), item)
    return tuple(seen.values())


def _pick(options: Sequence[ItemDef], band: tuple[float, float] | None
          ) -> ItemDef | None:
    """默认代表皮肤：可信区间优先，其次区间最宽，最后 id 最小。

    * 给了 `band`（要买的具体磨损窗口）时，只接受**可信区间确实覆盖该窗口**的皮肤；
      一件都覆盖不了就返回 `None`，让整份结构被跳过——不拿未知区间去猜。
    * 没给 `band` 时优先有可信区间的皮肤，因为那种情况下磨损才可能算得出来。
    """
    if band is not None:
        lo, hi = band
        eligible = [i for i in options
                    if i.range_trusted and i.has_wear_range
                    and min(hi, i.max_float) > max(lo, i.min_float)]
        if not eligible:
            return None
        return max(eligible, key=lambda i: (min(hi, i.max_float) - max(lo, i.min_float),
                                            -i.item_id))
    trusted = [i for i in options if i.range_trusted and i.has_wear_range]
    if trusted:
        return max(trusted, key=lambda i: (i.max_float - i.min_float, -i.item_id))
    return options[0] if options else None


@dataclass(frozen=True)
class MaterialSlot:
    """一份配方里的一个材料槽：哪款皮肤、买几件、买在什么磨损窗口。"""

    item: ItemDef
    collection_id: int
    count: int
    bin_lo: float
    bin_hi: float
    range_trusted: bool


@dataclass(frozen=True)
class LocalRecipe:
    """一份本地枚举出来的配方。

    和配方站的定义不同，这里**没有成本与卖价**：价格是会变的盘口事实，
    必须由下游（BUFF 实测 / CSQAQ）填。把这些字段留空是刻意的（README.md 硬约束 3）。
    """

    contract_type: ContractType
    rarity: Rarity
    collections: tuple[tuple[int, int], ...]
    slots: tuple[MaterialSlot, ...]
    outcomes: tuple[Outcome, ...]
    wear_status: str                  # computed | partial | no_band | untrusted_materials | untrusted_outputs
    wear_notes: tuple[str, ...] = ()
    owner: tuple[tuple[int, int], ...] = ()   # 产物 item_id → 来源收藏品（显示用）
    # 预测产物磨损时假设的"买入窗口内相对位置"分位区间（来自账本实测）。
    # 它只用于预测与提示；浏览器按价格买料后用实买磨损重算档位，不逐件钉在这段。
    band_span: tuple[float, float] = DEFAULT_BAND_SPAN

    @property
    def size(self) -> int:
        return self.contract_type.size

    @property
    def counts(self) -> dict[int, int]:
        return dict(self.collections)

    @property
    def key(self) -> tuple:
        return (self.contract_type.value, self.rarity.value,
                tuple(sorted(self.collections)))

    @property
    def probability_total(self) -> float:
        return sum(o.probability for o in self.outcomes)

    @property
    def stable_id(self) -> str:
        """跨运行稳定的可读 id（配方站的编号会变，收藏品组合不会）。"""
        parts = "+".join(f"{cid}x{k}" for cid, k in self.collections)
        return f"{self.contract_type.value}:{self.rarity.value}:{parts}"

    def to_recipe_dict(self, collection_names: Mapping[int, str] | None = None) -> dict:
        """转成和 `recipe_ids.fetch_recipe()` 同形的字典，供下游核价链路复用。

        `cost` / `expected_value` / `roi` / 各 `price` 全部是 `None`：
        这是"结构 + 概率"，不是"报价"。下游填完价之前，`smart.metrics()` 会返回空。
        """
        names = dict(collection_names or {})
        title = " X ".join(names.get(cid, str(cid)) for cid, _ in self.collections)
        owner = dict(self.owner)
        inputs = []
        for s in self.slots:
            mid = (s.bin_lo + s.bin_hi) / 2 if s.range_trusted else None
            base_cn = finish_key(s.item)
            # 代表皮肤的 cn_name 可能挂着别的档位后缀（如 Pools 里排第一的变体是崭新出厂），
            # 有明确买入窗口时按窗口中点的真实档位写中文名，防止清单与详情张冠李戴。
            cn_display = (f"{base_cn} ({wear_quality_zh(mid)})"
                          if mid is not None and s.bin_hi - s.bin_lo < 0.99
                          else s.item.cn_name)
            t_lo, t_hi = forecast_band(s.bin_lo, s.bin_hi, self.band_span)
            inputs.append({
                "name": s.item.market_hash_name or cn_display,
                "cn": cn_display,
                "target_lo": t_lo,
                "target_hi": t_hi,
                "collection": names.get(s.collection_id, str(s.collection_id)),
                "count": s.count,
                "unit_price": None,
                "total_price": None,
                "wear": mid,
                "bin_lo": s.bin_lo,
                "bin_hi": s.bin_hi,
                "min_float": s.item.min_float,
                "max_float": s.item.max_float,
                "range_trusted": s.range_trusted,
            })
        outputs = []
        for o in self.outcomes:
            cid = owner.get(o.item.item_id)
            out_cn = o.item.cn_name
            if o.wear_mean is not None:
                out_cn = f"{finish_key(o.item)} ({wear_quality_zh(o.wear_mean)})"
            row = {
                "name": o.item.market_hash_name or out_cn,
                "cn": out_cn,
                "collection": names.get(cid, str(cid)) if cid is not None else "",
                "probability": o.probability,
                "price": None,
                "min_float": o.item.min_float,
                "max_float": o.item.max_float,
                "range_trusted": o.item.range_trusted,
            }
            if o.wear_mean is not None:
                row["wear_mean"] = o.wear_mean
                row["wear_p10"] = o.wear_p10
                row["wear_p90"] = o.wear_p90
                row["quality_mass"] = {q.value: m for q, m in o.quality_mass.items()}
            outputs.append(row)
        return {
            "recipe": title,
            "display_title": title,
            "mode": "local",
            "source": "local",
            "rarity_id": RARITY_CS2UP_ID.get(self.rarity, ""),
            "contract_size": self.size,
            "cost": None,
            "expected_value": None,
            "roi": None,
            "inputs": inputs,
            "outputs": outputs,
            "wear_status": self.wear_status,
            "wear_notes": list(self.wear_notes),
            "local_id": self.stable_id,
            "_local_key": [[cid, k] for cid, k in self.collections],
        }


def _output_owner(pools: Pools, skeleton: Skeleton) -> dict[int, int]:
    """产物 item_id → 第一个拥有它的来源收藏品（只用于显示）。"""
    owner: dict[int, int] = {}
    for cid, _k in skeleton.collections:
        if skeleton.contract_type is ContractType.TEN_TO_ONE:
            pool = pools.next_rarity_pool(cid, skeleton.rarity)
        else:
            pool = pools.rare_pool(cid)
        for item in pool:
            owner.setdefault(item.item_id, cid)
    return owner




def forecast_band(lo: float, hi: float,
                  pos_span: tuple[float, float] = DEFAULT_BAND_SPAN
                  ) -> tuple[float, float]:
    """把买入窗口按 `pos_span`（档内相对位置的分位区间）收窄成**预测用**区间。

    为什么不改真实买入窗口：窗口是给浏览器筛货用的，收窄会直接让配方凑不齐；
    这里只改**预测**，把"买到的货在窗口上沿"这一事实算进产物磨损。

    2026-11-17 真实事故：`[0.00, 0.07]` 上按均匀分布取均值 0.035 预测，
    得到"全部崭新出厂"；实买材料档内位置 0.60~1.00（均值 0.79），
    汰换出来只有 1 件崭新、其余全部略有磨损。用实测分位区间预测即可对上。
    """
    span = float(hi) - float(lo)
    if span <= 0:
        return float(lo), float(hi)
    p_lo = min(1.0, max(0.0, float(pos_span[0])))
    p_hi = min(1.0, max(p_lo, float(pos_span[1])))
    if p_hi - p_lo < 1e-9:                  # 退化成一个点：给 ±0.05 的宽度，别让分布塌掉
        p_lo, p_hi = max(0.0, p_lo - 0.05), min(1.0, p_hi + 0.05)
    return float(lo) + span * p_lo, float(lo) + span * p_hi


def build_recipe(
    skeleton: Skeleton,
    pools: Pools,
    *,
    band: tuple[float, float] | None = None,
    picker: Picker | None = None,
    band_span: tuple[float, float] = DEFAULT_BAND_SPAN,
) -> LocalRecipe | None:
    """把结构落成一份配方。材料填不出来（例如给定磨损窗口无人覆盖）时返回 `None`。

    `band` 是**真实买入窗口**（会写进清单、浏览器按它筛货）；
    `band_span` 只影响**磨损预测**（买到的货在窗口里的相对位置分位区间）。
    """
    if band is not None and float(band[1]) <= float(band[0]):
        raise ValueError(f"磨损窗口反了：{band}")
    pick = picker or _pick
    slots: list[MaterialSlot] = []
    for cid, count in skeleton.collections:
        options = material_options(pools, cid, skeleton.rarity,
                                   contract_type=skeleton.contract_type)
        item = pick(options, band)
        if item is None:
            return None
        if band is not None:
            lo = max(float(band[0]), item.min_float)
            hi = min(float(band[1]), item.max_float)
            if hi <= lo:                     # 可信区间与窗口不相交 → 这份结构落不了地
                return None
        else:
            lo, hi = item.min_float, item.max_float
        slots.append(MaterialSlot(item=item, collection_id=cid, count=count,
                                  bin_lo=lo, bin_hi=hi,
                                  range_trusted=bool(item.range_trusted)))

    try:
        probs = probabilities_from_counts(
            skeleton.counts, skeleton.rarity, pools, skeleton.contract_type)
    except ValueError as e:
        raise ValueError(f"{skeleton.key}：{e}") from e

    untrusted = [s for s in slots if not (s.range_trusted and s.item.has_wear_range)]
    notes: list[str] = []
    if untrusted:
        extra = "（bin 按不筛选处理）" if band is None else ""
        notes.append(f"{len(untrusted)}/{len(slots)} 个材料缺可信整款区间{extra}")
    uniforms = None
    if band is None:
        wear_status = "no_band"
    elif untrusted:
        wear_status = "untrusted_materials"
    else:
        wear_status = "computed"
        entries = []
        for s in slots:
            fc_lo, fc_hi = forecast_band(s.bin_lo, s.bin_hi, band_span)
            entries.extend([(fc_lo, fc_hi, s.item.min_float, s.item.max_float)]
                           * s.count)
        uniforms = bins_to_uniforms(entries)

    owner = _output_owner(pools, skeleton)
    outcomes: list[Outcome] = []
    computed = 0
    missing = 0
    for item_id, p in sorted(probs.items(), key=lambda kv: (-kv[1], kv[0])):
        item = pools.item(item_id)
        if item is None:
            continue
        outcome = Outcome(item=item, probability=p)
        if (uniforms is not None and item.range_trusted and item.has_wear_range):
            fc = forecast_output_wear(
                uniforms, target_min=item.min_float, target_max=item.max_float)
            outcome.wear_mean = fc.mean
            outcome.wear_p10 = fc.p10
            outcome.wear_p90 = fc.p90
            outcome.quality_mass = dict(fc.quality_mass)
            computed += 1
        elif uniforms is not None:
            missing += 1
        outcomes.append(outcome)

    if wear_status == "no_band":
        pass
    elif wear_status == "untrusted_materials":
        pass
    elif missing and computed:
        wear_status = "partial"
        notes.append(f"{missing}/{len(outcomes)} 件产物缺可信区间，未算磨损")
    elif missing:
        wear_status = "untrusted_outputs"
        notes.append("产物缺可信整款区间，未算磨损")
    else:
        wear_status = "computed"

    return LocalRecipe(
        contract_type=skeleton.contract_type,
        rarity=skeleton.rarity,
        collections=skeleton.collections,
        slots=tuple(slots),
        outcomes=tuple(outcomes),
        wear_status=wear_status,
        wear_notes=tuple(notes),
        owner=tuple(sorted(owner.items())),
        band_span=band_span,
    )


def iter_recipes(
    pools: Pools,
    *,
    contract_type: ContractType = ContractType.TEN_TO_ONE,
    rarities: Sequence[Rarity] | None = None,
    max_collections: int = 1,
    band: tuple[float, float] | None = None,
    limit: int | None = None,
    picker: Picker | None = None,
    band_span: tuple[float, float] = DEFAULT_BAND_SPAN,
) -> Iterator[LocalRecipe]:
    """枚举并落成配方；`limit` 按枚举顺序截断（先单收藏品）。"""
    emitted = 0
    for skeleton in iter_skeletons(pools, contract_type=contract_type,
                                   rarities=rarities,
                                   max_collections=max_collections):
        recipe = build_recipe(skeleton, pools, band=band, picker=picker,
                              band_span=band_span)
        if recipe is None:
            continue
        yield recipe
        emitted += 1
        if limit is not None and emitted >= int(limit):
            return


__all__ = [
    "DEFAULT_BAND_SPAN",
    "LocalRecipe",
    "MaterialSlot",
    "Picker",
    "Skeleton",
    "build_recipe",
    "compositions",
    "forecast_band",
    "input_rarities",
    "iter_recipes",
    "iter_skeletons",
    "material_options",
]
