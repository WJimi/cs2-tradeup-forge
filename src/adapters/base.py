"""平台无关的采购抽象。

用户最终的动作是固定的：**打开交易平台的收藏夹，手动支付清单里的具体材料**。
所以适配器的输出不是"订单"，而是"人要照着买的东西"：

    PurchaseTarget = 某平台上、某个磨损区间、要买几件、以及一个能打开筛选结果的链接

平台之间只差四件事，其余（怎么挑配方、怎么核价、怎么记账）全在别的层里：

    ① 拼筛选链接   search_url(target) -> str
    ② 读在售行     read_rows(target) -> [Listing]
    ③ 点关注/收藏  bookmark(listing) -> (成功?, 说明)
    ④ 取现价/求购  price_of(item, wear_lo, wear_hi) -> PricePoint

只提供公开行情、不实现 `read_rows` / `bookmark` 的平台仍然可用：
`supports_automation` 为 False，程序就只给出链接与清单，由人手动完成。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol, Sequence

from domain.models import Material, PricePoint


class TargetKind(StrEnum):
    """这个采购目标对应哪种动作。"""

    TEN_TO_ONE_MATERIAL = "ten_to_one_material"   # 十合一的材料
    FIVE_TO_ONE_MATERIAL = "five_to_one_material"  # 五合一的隐秘级材料


@dataclass
class PurchaseTarget:
    """**要买的东西**：平台无关。一张采购清单由若干条组成。"""

    platform: str                 # 目前只有 "buff"；字段留给以后接入的平台
    item_id: int                  # CSQAQ/规范物品 id
    market_hash_name: str
    cn_name: str
    wear_lo: float
    wear_hi: float
    count: int
    url: str | None = None        # 人能直接打开的筛选结果页
    kind: TargetKind | None = None
    note: str = ""
    external: dict = field(default_factory=dict)   # 平台自己的 id 等

    @property
    def key(self) -> tuple:
        """身份 = (平台, 物品, 磨损区间)。同一皮肤不同区间是**两条**目标。"""
        return (self.platform, self.item_id, round(self.wear_lo, 6),
                round(self.wear_hi, 6))


@dataclass
class Listing:
    """一条在售。字段刻意与 BUFF 页面上的行对齐。"""

    platform: str
    order_ref: str                # BUFF 的 orderid
    wear: float | None
    price: float
    currency: str = "CNY"
    cooldown: bool = False        # 带交易冷却（买了也不能马上汰换）
    bookmarked: bool = False
    asset_id: str | None = None   # 平台侧的库存凭据（BUFF 暂不用）
    extra: dict = field(default_factory=dict)


class MarketAdapter(Protocol):
    """一个采购平台要提供的能力。"""

    name: str
    supports_automation: bool

    def search_url(self, material: Material, *, max_price: float | None = None) -> str:
        """能直接打开的筛选结果链接（人在浏览器里照着买）。"""
        ...

    def targets(self, materials: Sequence[Material]) -> list[PurchaseTarget]:
        """把配方材料翻译成本平台的采购目标。"""
        ...

    def read_rows(self, target: PurchaseTarget, *, max_pages: int = 3) -> list[Listing]:
        """读在售行。不支持自动化的平台抛 `NotImplementedError`。"""
        ...

    def bookmark(self, listing: Listing) -> tuple[bool, str]:
        """关注/收藏一条在售。不支持则抛 `NotImplementedError`。"""
        ...

    def price_of(self, item_id: int, *, wear_lo: float | None = None,
                 wear_hi: float | None = None) -> PricePoint | None:
        """现价/求购。返回的 `PricePoint` 必须带上口径。"""
        ...


class UnsupportedOperation(NotImplementedError):
    """平台不支持这个动作（例如只有公开行情、没有下单/收藏接口）。"""


__all__ = [
    "Listing",
    "MarketAdapter",
    "PurchaseTarget",
    "TargetKind",
    "UnsupportedOperation",
]
