"""三套维度必须分开建模（底层定义 §0 总原则 1、§1）。

口语里的"品质"是两个不同的东西，这里强制拆开：

* `Rarity`      —— 柱面高度 z：消费级 … 隐秘级 / 特殊物品 / 违禁
* `ItemKind`    —— 普通 / 纪念品 / 暗金（StatTrak）
* `WearQuality` —— 磨损档位：FN / MW / FT / WW / BS

中文名映射同时接受**长写法**与**短写法**：CSQAQ 的 `rln` 字段返回的是
`非凡`、`受限`、`隐秘` 这类短写法（见 `/api/v1/info/good/container_detail`），
而底层定义与界面用的是 `受限级`、`隐秘级` 这类长写法。两边都要认，
否则跨源对齐时会把同一个稀有度当成两个。
"""

from __future__ import annotations

from enum import StrEnum


class Rarity(StrEnum):
    """稀有度层级（柱面高度 z）。"""

    CONSUMER = "Consumer"                  # 消费级
    INDUSTRIAL = "Industrial"              # 工业级
    MIL_SPEC = "Mil-Spec"                  # 军规级
    RESTRICTED = "Restricted"              # 受限级
    CLASSIFIED = "Classified"              # 保密级
    COVERT = "Covert"                      # 隐秘级
    EXCEEDINGLY_RARE = "ExceedinglyRare"   # 特殊物品：刀、手套（终端产物）
    CONTRABAND = "Contraband"              # 违禁：不可参与任何汰换


# 十合一阶梯：逐级上升一档（消费级 → 工业级 → … → 隐秘级）
TEN_TO_ONE_LADDER: tuple[Rarity, ...] = (
    Rarity.CONSUMER,
    Rarity.INDUSTRIAL,
    Rarity.MIL_SPEC,
    Rarity.RESTRICTED,
    Rarity.CLASSIFIED,
    Rarity.COVERT,
)

# 五合一：隐秘级 → 特殊物品
FIVE_TO_ONE_LADDER: tuple[Rarity, ...] = (Rarity.COVERT, Rarity.EXCEEDINGLY_RARE)

# 十合一允许的输入稀有度（含边界；消费级是最低输入档，可以参与）
TEN_TO_ONE_INPUT_RARITIES: frozenset[Rarity] = frozenset(TEN_TO_ONE_LADDER[:-1])


def next_rarity(rarity: Rarity) -> Rarity | None:
    """十合一的产出一档。到顶（隐秘级）返回 None —— 它只能走五合一。"""
    if rarity not in TEN_TO_ONE_LADDER:
        return None
    i = TEN_TO_ONE_LADDER.index(rarity)
    return TEN_TO_ONE_LADDER[i + 1] if i + 1 < len(TEN_TO_ONE_LADDER) else None


class ItemKind(StrEnum):
    """物品类型。暗金/纪念品影响可参与性与产物类型传播（§3.2、§3.3）。"""

    NORMAL = "Normal"
    SOUVENIR = "Souvenir"
    STATTRAK = "StatTrak"


class WearQuality(StrEnum):
    """磨损档位。阈值本身在 `wear.WEAR_QUALITY_BOUNDS`，这里只给身份与名字。"""

    FN = "FN"   # 崭新出厂
    MW = "MW"   # 略有磨损
    FT = "FT"   # 久经沙场
    WW = "WW"   # 破损不堪
    BS = "BS"   # 战痕累累


class ContractType(StrEnum):
    """汰换合同类型。"""

    TEN_TO_ONE = "ten_to_one"   # 十合一：10 件同稀有度 → 高一级
    FIVE_TO_ONE = "five_to_one"  # 五合一：5 件隐秘级 → 刀/手套

    @property
    def size(self) -> int:
        return 10 if self is ContractType.TEN_TO_ONE else 5


class MaterialSource(StrEnum):
    """材料来源。决定产物是否带冷却（§4.2、§4.3）。"""

    MARKET = "market"        # 市场购买 → 产物带 7 天冷却
    TRADE = "trade"          # 玩家交易 → 产物带 7 天冷却
    INVENTORY = "inventory"  # 库存中已冷却物品 → 产物通常无额外冷却
    CRAFTED = "crafted"      # 自己汰换出来的 → 无额外冷却

    @property
    def dirty(self) -> bool:
        """是否会把产物"弄脏"（§4.3）。"""
        return self in (MaterialSource.MARKET, MaterialSource.TRADE)


class PriceSource(StrEnum):
    """价格来源。优先级与仲裁见 `pricing`（底层定义 §2.1）。"""

    BUFF = "buff"
    STEAM = "steam"
    YYYP = "yyyp"
    C5 = "c5"
    ECOSTEAM = "eco"
    IGXE = "igxe"
    R8 = "r8"
    THIRD_PARTY = "third_party"   # 第三方提现价 → 现金价值口径


# --------------------------------------------------------------- 跨源中文名映射

# CSQAQ 的 rln / rarity_localized_name 同时出现过长写法和短写法，两种都要认。
RARITY_ZH: dict[str, Rarity] = {
    "消费级": Rarity.CONSUMER,
    "工业级": Rarity.INDUSTRIAL,
    "军规级": Rarity.MIL_SPEC,
    "受限": Rarity.RESTRICTED,
    "受限级": Rarity.RESTRICTED,
    "保密": Rarity.CLASSIFIED,
    "保密级": Rarity.CLASSIFIED,
    "隐秘": Rarity.COVERT,
    "隐秘级": Rarity.COVERT,
    # CS2 里刀/手套的稀有度中文就是「非凡」（见 container_detail 的 rln）
    "非凡": Rarity.EXCEEDINGLY_RARE,
    "特殊物品": Rarity.EXCEEDINGLY_RARE,
    "违禁": Rarity.CONTRABAND,
}

# cs2up 的 rarity_id（其列表/详情接口的字段）
RARITY_CS2UP_ID: dict[Rarity, str] = {
    Rarity.CONSUMER: "rarity_common_weapon",
    Rarity.INDUSTRIAL: "rarity_uncommon_weapon",
    Rarity.MIL_SPEC: "rarity_rare_weapon",
    Rarity.RESTRICTED: "rarity_mythical_weapon",
    Rarity.CLASSIFIED: "rarity_legendary_weapon",
    Rarity.COVERT: "rarity_ancient_weapon",
    Rarity.CONTRABAND: "rarity_contraband_weapon",
    # 特殊物品没有 weapon id —— cs2up 的配方列表里不出现它们（不可作为输入）
}

RARITY_ZH_NAME: dict[Rarity, str] = {
    Rarity.CONSUMER: "消费级",
    Rarity.INDUSTRIAL: "工业级",
    Rarity.MIL_SPEC: "军规级",
    Rarity.RESTRICTED: "受限级",
    Rarity.CLASSIFIED: "保密级",
    Rarity.COVERT: "隐秘级",
    Rarity.EXCEEDINGLY_RARE: "特殊物品",
    Rarity.CONTRABAND: "违禁",
}

# CSQAQ 的外饰/磨损档位中文名（exterior_localized_name）
WEAR_QUALITY_ZH: dict[str, WearQuality] = {
    "崭新出厂": WearQuality.FN,
    "略有磨损": WearQuality.MW,
    "久经沙场": WearQuality.FT,
    "破损不堪": WearQuality.WW,
    "战痕累累": WearQuality.BS,
}

WEAR_QUALITY_ZH_NAME: dict[WearQuality, str] = {
    WearQuality.FN: "崭新出厂",
    WearQuality.MW: "略有磨损",
    WearQuality.FT: "久经沙场",
    WearQuality.WW: "破损不堪",
    WearQuality.BS: "战痕累累",
}

# CSQAQ 的 qln / quality_localized_name：★ 是刀/手套，★ StatTrak™ 是暗金刀
KIND_ZH: dict[str, ItemKind] = {
    "普通": ItemKind.NORMAL,
    "纪念品": ItemKind.SOUVENIR,
    "★": ItemKind.NORMAL,             # 星号只表示"是刀/手套"，不是类型
    "★ StatTrak™": ItemKind.STATTRAK,
    "StatTrak™": ItemKind.STATTRAK,
    "暗金": ItemKind.STATTRAK,
}

KIND_ZH_NAME: dict[ItemKind, str] = {
    ItemKind.NORMAL: "普通",
    ItemKind.SOUVENIR: "纪念品",
    ItemKind.STATTRAK: "暗金",
}


def parse_rarity(text: str) -> Rarity | None:
    """把中文/英文/枚举/id 的稀有度写成 `Rarity`。认不出返回 None（**不猜**）。"""
    t = (text or "").strip()
    if not t:
        return None
    for r in Rarity:
        if t == r.value or t.lower() == r.value.lower():
            return r
    if t in RARITY_ZH:
        return RARITY_ZH[t]
    for r, rid in RARITY_CS2UP_ID.items():
        if t == rid:
            return r
    # 长写法里带"级"：先精确匹配过，再退化到包含匹配
    for zh, r in RARITY_ZH.items():
        if zh in t:
            return r
    return None


def parse_kind(text: str) -> ItemKind | None:
    """把 CSQAQ 的 `qln`、cs2up 的 `stattrak`、或名字里的标记写成 `ItemKind`。"""
    t = (text or "").strip()
    if not t:
        return None
    for k in ItemKind:
        if t == k.value or t.lower() == k.value.lower():
            return k
    if t in KIND_ZH:
        return KIND_ZH[t]
    low = t.lower()
    if "stattrak" in low or "暗金" in t:
        return ItemKind.STATTRAK
    if "纪念品" in t or "souvenir" in low:
        return ItemKind.SOUVENIR
    if "普通" in t or t == "★" or "normal" in low:
        return ItemKind.NORMAL
    return None


def parse_wear_quality(text: str) -> WearQuality | None:
    """把中文/缩写/枚举的档位写成 `WearQuality`。"""
    t = (text or "").strip()
    if not t:
        return None
    for w in WearQuality:
        if t == w.value or t.upper() == w.value:
            return w
    return WEAR_QUALITY_ZH.get(t)
