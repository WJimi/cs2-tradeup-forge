r"""按**磨损档位**切分的价格索引：把"同一款皮肤的 5 个档位"聚成一组。

为什么需要它（B 决策层接内核的第一块）：

配方站给的产物是**一行 = 一个档位 + 一个价**（例如 "M4A4 | 变频器 (略有磨损) ¥5.72"）。
而底层定义 §3.2 / §3.3 说得很清楚：产物磨损是**分布**——同一批材料、同一件皮肤，
它可能落在略有磨损，也可能落在久经沙场，而这两档的价格常常差好几倍。
要"按磨损分布取价"，就必须先知道**这件皮肤的每个档位各是什么价**。
`domain/pricing.value_outcome` 早就能按分布加权，缺的一直是这张分档价表。

三条取数纪律：

1. **键要带版本标记**。`StatTrak™` / `纪念品` / `★` 是**不同的商品**，
   价格与区间都可能不同。实测：`MAC-10 | 赭色大马士革` 普通版区间 [0, 0.6]，
   纪念品版 [0, 1.0]——混成一个键会把暗金/纪念品当普通版报价。
2. **档位窗口自己算，不问接口**。知道皮肤整款区间 `[lo, hi]` 与全局阈值，
   就能推出每个档位自己的窗口（P2000 | 豹纹迷彩 整款 [0, 0.5] → 它的
   「战痕累累」是 [0.45, 0.5]，不是全局的 [0.45, 1.0]）。接口里那一份
   `min_float/max_float` 只用来**交叉核对**，不作为唯一来源。
3. **查不到就空着**。某个档位没有价 → 那一档不进表，调用方必须显式处理"缺价"，
   不许拿别的档位的价冒充。

纯逻辑：不联网、不读文件，所以能直接测（文件加载在 `services/tier_prices.py`）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, NamedTuple

from domain.enums import WearQuality
from domain.wear import WEAR_QUALITY_BOUNDS, wear_quality
import re

from domain.text import split_wear_suffix
from .names import SPACE_RE, search_name

# `MP9（StatTrak™） | 中枢` 与 `StatTrak™ MP9 | 中枢` 是**同一个变体**的两种写法，
# 抹掉标记之后前者会剩下空括号 `MP9（） | 中枢`、后者是 `MP9 | 中枢`。
# 键里干脆把括号一起去掉，两种写法才会落到同一个键上。
BRACKET_RE = re.compile(r"[（()）]")
# 空格也不能参与身份：配方站写 `USP消音版 | 引擎故障灯`，CSQAQ 写
# `USP 消音版 | 引擎故障灯`——**实测就是这一处让整款皮肤的档位查不到**
# （搜出来了、比对时被当成两件东西丢掉）。键里把所有空白抹掉。
SPACE_ALL_RE = re.compile(r"\s+")
# 英文名的档位写在尾部括号里（`AWP | Snake Camo (Factory New)`）
TAIL_PAREN_RE = re.compile(r"\s*\(([^()]*)\)\s*$")

# 档位名的两种写法（配方站/CSQAQ 用中文，BUFF 的 market_hash_name 用英文）
TIER_ZH: dict[str, WearQuality] = {
    "崭新出厂": WearQuality.FN,
    "略有磨损": WearQuality.MW,
    "久经沙场": WearQuality.FT,
    "破损不堪": WearQuality.WW,
    "战痕累累": WearQuality.BS,
    "Factory New": WearQuality.FN,
    "Minimal Wear": WearQuality.MW,
    "Field-Tested": WearQuality.FT,
    "Well-Worn": WearQuality.WW,
    "Battle-Scarred": WearQuality.BS,
}

# 版本标记：有它就不是同一个商品，键里必须带上
MARK_TOKENS: tuple[str, ...] = ("★", "StatTrak™", "纪念品")


class VariantKey(NamedTuple):
    """一款皮肤的一个版本：`("MP9 | 中枢", "StatTrak™")`。"""

    skin: str      # 去掉档位、去掉标记、去掉空白的 `武器 | 皮肤`
    mark: str      # 标记组合（固定顺序拼接，无标记为空串）


def variant_key(text: str) -> VariantKey:
    """`"MP9（StatTrak™） | 中枢 (久经沙场)"` → `("MP9 | 中枢", "StatTrak™")`。

    注意 `catalog.names.core_parts` 会把标记**抹掉**（它服务于磨损区间比对，
    区间是皮肤级属性、普通/暗金/纪念品共享）。这里正相反：**标记必须留下**，
    因为价格是变体级的。
    """
    stem, _tier = split_wear_suffix(text or "")
    if not _tier:
        m = TAIL_PAREN_RE.search(stem)
        if m and m.group(1) in TIER_ZH:
            stem = stem[:m.start()]
    mark = "".join(t for t in MARK_TOKENS if t in stem)
    skin = SPACE_ALL_RE.sub("", BRACKET_RE.sub("", search_name(stem)))
    return VariantKey(skin, mark)


def tier_of(text: str) -> WearQuality | None:
    """从名字里读档位：中文（`(久经沙场)`）与英文（`(Field-Tested)`）都认。"""
    _stem, tier = split_wear_suffix(text or "")
    if tier:
        return TIER_ZH.get(tier)
    t = SPACE_RE.sub(" ", text or "")
    for label, q in TIER_ZH.items():
        if f"({label})" in t:
            return q
    return None


def tier_window(quality: WearQuality, lo: float, hi: float) -> tuple[float, float] | None:
    """某档位在**这款皮肤**上的实际窗口 = 全局阈值 ∩ 皮肤整款区间。

    交集为空 = 这款皮肤**根本出不了**这个档位（例如整款 [0, 0.5] 不可能战痕累累
    到 0.9）。返回 `None` 让调用方把它排除，而不是给它安上一个假的概率。
    """
    for q, a, b in WEAR_QUALITY_BOUNDS:
        if q is not quality:
            continue
        lo2, hi2 = max(float(lo), a), min(float(hi), b)
        return (lo2, hi2) if hi2 > lo2 else None
    return None


def quality_of_window(lo: float | None, hi: float | None) -> WearQuality | None:
    """用窗口反推档位（接口只给了 `min_float/max_float` 时的兜底）。"""
    if lo is None or hi is None:
        return None
    if float(hi) <= 0.5 and float(lo) >= 0.38:
        # 有些皮肤的"破损不堪"上界不是 0.45（实测 P2000 | 豹纹迷彩 是 [0.38, 0.5]）
        return WearQuality.WW
    return wear_quality((float(lo) + float(hi)) / 2.0)


def _num(value) -> float | None:
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def _int(value) -> int | None:
    try:
        return None if value in (None, "") else int(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class TierQuote:
    """一个档位的报价（含它自己的窗口与流动性）。"""

    key: VariantKey
    quality: WearQuality
    name: str                       # 带档位的中文名（配方站口径）
    market_hash_name: str           # 带档位的英文名（BUFF/CSQAQ 口径）
    sell: float | None = None       # 在售最低（卖出到手基准）
    buy: float | None = None        # 最高求购价（立刻脱手能拿到多少）
    buy_num: int | None = None      # 求购单数（"卖不卖得掉"的直接证据）
    sell_num: int | None = None     # 在售件数
    good_id: int | None = None      # CSQAQ 商品号
    window: tuple[float, float] | None = None   # 该档位在这款皮肤上的窗口
    observed_at: str = ""

    @property
    def has_price(self) -> bool:
        return self.sell is not None and self.sell > 0


@dataclass
class TierIndex:
    """`变体 → {档位: 报价}`。可以让多个来源往同一个索引里补数据。"""

    by_variant: dict[VariantKey, dict[WearQuality, TierQuote]] = field(default_factory=dict)
    # 皮肤整款区间（用于算档位窗口与"出得了哪些档位"）；来源标记随行
    ranges: dict[VariantKey, tuple[float, float, str]] = field(default_factory=dict)

    def add(self, quote: TierQuote) -> None:
        self.by_variant.setdefault(quote.key, {})[quote.quality] = quote

    def set_range(self, key: VariantKey, lo: float, hi: float, source: str) -> None:
        self.ranges[key] = (float(lo), float(hi), source)

    def tiers(self, key: VariantKey) -> dict[WearQuality, TierQuote]:
        return dict(self.by_variant.get(key) or {})

    def has(self, key: VariantKey) -> bool:
        return bool(self.by_variant.get(key))

    def variants(self) -> list[VariantKey]:
        return sorted(self.by_variant)

    def missing_tiers(self, key: VariantKey, qualities: Iterable[WearQuality]
                      ) -> list[WearQuality]:
        """这些档位里，哪些**在这款皮肤上出得了**却查不到价。"""
        have = self.by_variant.get(key) or {}
        return [q for q in qualities if q not in have or not have[q].has_price]

    @classmethod
    def from_records(cls, records: Iterable[dict]) -> TierIndex:
        """从 CSQAQ 商品记录建索引（`info/good` 的完整记录，或批量查价的精简记录）。"""
        idx = cls()
        for r in records:
            q = quote_from_record(r)
            if q is not None:
                idx.add(q)
        return idx

    def __len__(self) -> int:
        return sum(len(v) for v in self.by_variant.values())


def quote_from_record(record: dict) -> TierQuote | None:
    """一条 CSQAQ 记录 → 一个档位报价。认不出档位就返回 `None`（不猜）。"""
    name = str(record.get("name") or "")
    mhn = str(record.get("market_hash_name") or "")
    stem = name or mhn
    if not stem:
        return None
    quality = tier_of(name) or tier_of(mhn)
    lo, hi = _num(record.get("min_float")), _num(record.get("max_float"))
    if quality is None:
        quality = quality_of_window(lo, hi)
    if quality is None:
        return None
    # 字段名兼容两种口径：完整记录是 `buff_sell_price`，批量查价是 `buffSellPrice`
    sell = _num(record.get("buff_sell_price"))
    if sell is None:
        sell = _num(record.get("buffSellPrice"))
    buy = _num(record.get("buff_buy_price"))
    if buy is None:
        buy = _num(record.get("buy_price"))
    raw_buy_num = record.get("buff_buy_num")
    if raw_buy_num is None:
        raw_buy_num = record.get("buy_num")
    raw_id = record.get("goodId")
    if raw_id is None:
        raw_id = record.get("id")
    return TierQuote(
        key=variant_key(stem), quality=quality,
        name=name or mhn, market_hash_name=mhn,
        sell=sell, buy=buy,
        buy_num=_int(raw_buy_num), sell_num=_int(record.get("buff_sell_num")),
        good_id=_int(raw_id),
        window=(lo, hi) if (lo is not None and hi is not None and hi > lo) else None,
        observed_at=str(record.get("period_at") or record.get("updated_at") or "")[:16],
    )


__all__ = [
    "MARK_TOKENS",
    "TIER_ZH",
    "TierIndex",
    "TierQuote",
    "VariantKey",
    "quality_of_window",
    "quote_from_record",
    "tier_of",
    "tier_window",
    "variant_key",
]
