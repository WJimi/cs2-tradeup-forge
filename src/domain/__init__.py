"""领域层：纯函数，唯一真理。

这一层是实现《CS2 汰换系统底层定义》的地方。任何"概率是多少""磨损落在哪个档位"
"这笔钱占用了多久"的问题，答案都只在这里产生；外部数据只作为输入，不作为结论。
"""

from __future__ import annotations

from .enums import (
    ContractType,
    ItemKind,
    MaterialSource,
    PriceSource,
    Rarity,
    WearQuality,
)
from .wear import (
    EPS,
    WEAR_QUALITY_BOUNDS,
    contract_avg_norm,
    normalize,
    wear_quality,
)

__all__ = [
    "ContractType",
    "ItemKind",
    "MaterialSource",
    "PriceSource",
    "Rarity",
    "WearQuality",
    "EPS",
    "WEAR_QUALITY_BOUNDS",
    "contract_avg_norm",
    "normalize",
    "wear_quality",
]
