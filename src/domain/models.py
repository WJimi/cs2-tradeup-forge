"""领域层的纯数据模型。

这一层不联网、不读文件：`catalog/` 把数据集变成这些对象，`adapters/` 把接口响应
变成这些对象。字段口径以《CS2 汰换系统底层定义》的 `Skin` / `PriceInfo` /
`MaterialState` 为准。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .enums import (
    ContractType,
    ItemKind,
    MaterialSource,
    PriceSource,
    Rarity,
    WearQuality,
    parse_kind,
    parse_rarity,
)
from .wear import Uniform, normalize

# 刀的类别名（CSQAQ 的 type_localized_name）。手套是"手套"，其余特殊物品都是刀。
GLOVE_TYPE = "手套"


@dataclass(frozen=True)
class ItemDef:
    """一件饰品变体：`(皮肤, 磨损档, 类型)` 一行。"""

    item_id: int
    market_hash_name: str
    cn_name: str
    rarity: Rarity
    kind: ItemKind
    min_float: float
    max_float: float
    range_trusted: bool = True       # 这个区间是否经过校正/验证（见 tools/_impl/fix_ranges.py）
    collection_id: int | None = None
    container_ids: tuple[int, ...] = ()
    item_type: str | None = None
    special_marked: bool = False     # 来源里带 `★` 标记（刀/手套），来自 qln
    def_index: int | None = None
    paint_index: int | None = None
    phase: str | None = None
    price_hint: float | None = None

    @property
    def is_special(self) -> bool:
        """刀/手套：终端产物，不可再汰换（§0 原则 8、§1.4）。"""
        return self.rarity is Rarity.EXCEEDINGLY_RARE

    @property
    def is_glove(self) -> bool:
        return (self.item_type == GLOVE_TYPE) or (GLOVE_TYPE in (self.cn_name or ""))

    @property
    def is_knife_like(self) -> bool:
        """是刀（CS2 不存在 StatTrak 手套，所以五合一的 StatTrak 只能出刀）。

        判据是来源里的 `★` 标记，**不是**稀有度：金色印花的稀有度也是「非凡」，
        但它不是刀 —— 用稀有度判断会把印花当成刀。
        """
        return self.special_marked and not self.is_glove

    @property
    def can_be_material(self) -> bool:
        """能否作为汰换材料（§1.4）：违禁物与刀/手套都不行。"""
        return (self.rarity is not Rarity.CONTRABAND
                and self.rarity is not Rarity.EXCEEDINGLY_RARE)

    @property
    def has_wear_range(self) -> bool:
        """数据集是否给出了磨损区间（缺数据的物品不能用于磨损计算）。"""
        return self.max_float > self.min_float

    def normalized(self, wear: float) -> float:
        return normalize(wear, self.min_float, self.max_float)

    @classmethod
    def from_catalog_row(cls, row: dict) -> ItemDef | None:
        """从 `data/catalog.json` 的一行建对象。认不出稀有度就返回 None（不猜）。"""
        quality_raw = str(row.get("quality") or "").strip()
        if quality_raw.startswith("★"):
            # 刀/手套的权威判据是类别里的 `★`，**不是**稀有度：
            # CSQAQ 把刀记成「隐秘」、手套记成「非凡」，两者都是终端产物。
            # 若按稀有度判断，刀会被当成普通隐秘级武器（于是被允许当材料）。
            rarity = Rarity.EXCEEDINGLY_RARE
        else:
            rarity = parse_rarity(str(row.get("rarity") or ""))
        if rarity is None:
            return None
        kind = parse_kind(quality_raw) or ItemKind.NORMAL
        mn, mx = row.get("min_float"), row.get("max_float")
        if mn is None or mx is None:
            mn, mx = 0.0, 1.0
        containers = row.get("containers") or []
        return cls(
            item_id=int(row["item_id"]),
            market_hash_name=str(row.get("market_hash_name") or row.get("cn_name") or ""),
            cn_name=str(row.get("cn_name") or row.get("short_name") or ""),
            rarity=rarity,
            kind=kind,
            min_float=float(mn),
            max_float=float(mx),
            collection_id=int(containers[0]) if containers else None,
            container_ids=tuple(int(c) for c in containers),
            item_type=(str(row["type"]) if row.get("type") else None),
            special_marked=quality_raw.startswith("★"),
            def_index=row.get("def_index"),
            paint_index=row.get("paint_index"),
        )


@dataclass(frozen=True)
class PricePoint:
    """一个价格观测。**口径必须随行携带**（来源 + 档位 + 类型 + 区间）。

    这是修"整档价当区间价用"的关键：`wear_lo`/`wear_hi` 都是空，
    就说明这是**整档聚合价**（CSQAQ 的 `buff_sell_price` 正是如此），
    下游不许拿它当某个窄区间的价。
    """

    source: PriceSource
    amount: float
    currency: str = "CNY"
    kind: ItemKind | None = None
    wear_quality: WearQuality | None = None
    wear_lo: float | None = None
    wear_hi: float | None = None
    sell_num: int | None = None
    buy_num: int | None = None
    buy_price: float | None = None
    observed_at: datetime | None = None

    @property
    def precision(self) -> str:
        """价格口径的精细度：`bin`（具体磨损区间）> `quality`（某个档位）> `item`（整件）。

        分清这三层很重要：**"整档聚合价"指的是 `item` 那一层** —— 它覆盖该物品的
        全部磨损。带 `wear_quality` 的价虽然也不是某个窄区间，但至少分开了档位，
        可以参与"按磨损分布分层取价"。
        """
        if self.wear_lo is not None or self.wear_hi is not None:
            return "bin"
        if self.wear_quality is not None:
            return "quality"
        return "item"

    @property
    def is_tier_aggregate(self) -> bool:
        """整件物品的聚合价（没有档位也没有区间）。下游不许拿它当区间价用。"""
        return self.precision == "item"


@dataclass
class Material:
    """一件要投入汰换的材料。规划时只知道区间，买到之后才知道具体磨损。"""

    item: ItemDef
    wear: float | None = None
    bin_lo: float = 0.0
    bin_hi: float = 1.0
    cost: float = 0.0
    source: MaterialSource = MaterialSource.MARKET
    trade_lock_until: datetime | None = None
    trade_protected: bool = False
    count: int = 1

    def uniform(self) -> Uniform:
        """买到的磨损落在 `[bin_lo, bin_hi]` 内 → 归一化后的支撑区间。

        买到之后（`wear` 已知）区间退化为一个点，分布也就收敛成确定值。
        """
        if self.wear is not None:
            v = self.item.normalized(self.wear)
            return Uniform(v, v)
        lo = self.item.normalized(self.bin_lo)
        hi = self.item.normalized(self.bin_hi)
        if hi < lo:
            lo, hi = hi, lo
        return Uniform(lo, hi)

    def is_locked(self, now: datetime) -> bool:
        """冷却期或交易保护期内不可用于汰换（§4.2、§4.4）。"""
        if self.trade_protected:
            return True
        return bool(self.trade_lock_until and self.trade_lock_until > now)


@dataclass
class Outcome:
    """一件候选产物：概率 + 磨损预测（磨损由 `contract` 填充）。"""

    item: ItemDef
    probability: float
    wear_mean: float | None = None
    wear_p10: float | None = None
    wear_p90: float | None = None
    quality_mass: dict[WearQuality, float] = field(default_factory=dict)

    @property
    def wear_quality(self) -> WearQuality | None:
        """最可能落在哪个档位。"""
        if not self.quality_mass:
            return None
        return max(self.quality_mass.items(), key=lambda kv: kv[1])[0]


@dataclass
class Contract:
    """一次待评估的汰换（十合一或五合一）。"""

    contract_type: ContractType
    materials: list[Material]
    fee_rate: float = 0.0          # 卖出费率（项目口径按 0；调用方可显式传入）
    open_fee_rate: float = 0.0     # 开炉费（部分平台按比例收，0-10%；BUFF 为 0）

    @property
    def size(self) -> int:
        return self.contract_type.size

    @property
    def cost(self) -> float:
        return sum(m.cost * m.count for m in self.materials)

    @property
    def rarity(self) -> Rarity | None:
        rs = {m.item.rarity for m in self.materials}
        return next(iter(rs)) if len(rs) == 1 else None

    @property
    def is_dirty(self) -> bool:
        """材料来自市场/交易 → 产物带 7 天冷却（§4.3）。"""
        return any(m.source.dirty for m in self.materials)


__all__ = [
    "GLOVE_TYPE",
    "Contract",
    "ItemDef",
    "Material",
    "Outcome",
    "PricePoint",
]
