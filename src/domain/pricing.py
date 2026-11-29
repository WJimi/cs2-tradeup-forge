"""定价与价格仲裁（底层定义 §2.1）。

这一层解决两件在旧实现里错位的事：

1. **口径随行携带**：每个 `PricePoint` 都带 `source` / `kind` / `wear_quality` /
   `wear_lo`/`wear_hi`。`wear_lo`/`wear_hi` 都为空 = **整档聚合价**
   （CSQAQ 的 `buff_sell_price` 就是这种），下游不许拿它当某个窄区间的价。
2. **按磨损分布分层取价**：产物可能落在不同档位，就用各档位的价按概率质量加权，
   而不是拿一个代表磨损值去查一个价。这是"整档价当区间价用"的正面修复。

仲裁规则（§2.1 原文：BUFF163 最低售价为主估值基准；Steam 最低售价 × 0.85 作参考；
第三方提现价用于实际现金价值；**当 Steam 与 BUFF 价差超过 25% 时，以 BUFF 为准**）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .enums import ItemKind, PriceSource, WearQuality
from .models import Outcome, PricePoint

# Steam 参考价的折算系数（§2.1）
STEAM_DISCOUNT = 0.85
# 价差超过这个比例 → 以 BUFF 为准（§2.1）
CONFLICT_GAP = 0.25

# 来源优先级：越靠前越权威
SOURCE_PRIORITY: tuple[PriceSource, ...] = (
    PriceSource.BUFF,
    PriceSource.STEAM,
    PriceSource.ECOSTEAM,
    PriceSource.YYYP,
    PriceSource.C5,
    PriceSource.IGXE,
    PriceSource.R8,
    PriceSource.THIRD_PARTY,
)


def _rank(source: PriceSource) -> int:
    try:
        return SOURCE_PRIORITY.index(source)
    except ValueError:
        return len(SOURCE_PRIORITY)


def effective_amount(point: PricePoint) -> float:
    """按来源折算成"可比的到手/成本口径"。

    Steam 的挂牌价要先乘 0.85 才能跟 BUFF 的价放在一起比（§2.1）。
    """
    if point.source is PriceSource.STEAM:
        return point.amount * STEAM_DISCOUNT
    return point.amount


@dataclass(frozen=True)
class PriceChoice:
    """一次取价的结果：选了谁、折算后多少、以及必须带走的说明。"""

    point: PricePoint
    effective: float
    notes: tuple[str, ...] = ()

    @property
    def source(self) -> PriceSource:
        return self.point.source

    @property
    def is_tier_aggregate(self) -> bool:
        return self.point.is_tier_aggregate


def arbitrate(points: list[PricePoint]) -> PriceChoice | None:
    """在若干来源的报价里定一个（§2.1）。返回 None = 一个价都没有。"""
    if not points:
        return None
    by_source: dict[PriceSource, PricePoint] = {}
    for p in points:
        # 同一来源有多条时，取观测时间最新的
        cur = by_source.get(p.source)
        if cur is None or (p.observed_at and
                           (cur.observed_at is None or p.observed_at > cur.observed_at)):
            by_source[p.source] = p
    ordered = sorted(by_source.values(), key=lambda p: _rank(p.source))
    primary = ordered[0]
    notes: list[str] = []

    buff = by_source.get(PriceSource.BUFF)
    steam = by_source.get(PriceSource.STEAM)
    if buff is not None and steam is not None:
        buff_eff = effective_amount(buff)
        steam_eff = effective_amount(steam)
        if buff_eff > 0:
            gap = abs(steam_eff - buff_eff) / buff_eff
            if gap > CONFLICT_GAP:
                notes.append(
                    f"BUFF ¥{buff_eff:.2f} 与 Steam 折算 ¥{steam_eff:.2f} 差 "
                    f"{gap * 100:.0f}%（>25%），按规则以 BUFF 为准")
                primary = buff
    if primary.is_tier_aggregate:
        notes.append("这是整档聚合价（无磨损区间），不能当某个窄区间的价用")
    return PriceChoice(point=primary, effective=effective_amount(primary),
                       notes=tuple(notes))


@dataclass
class PriceBook:
    """价格簿：`item_id → 多条 PricePoint`（按来源、档位、类型分层）。"""

    _by_item: dict[int, list[PricePoint]] = field(default_factory=dict)

    def add(self, item_id: int, point: PricePoint) -> None:
        self._by_item.setdefault(int(item_id), []).append(point)

    def points(self, item_id: int) -> list[PricePoint]:
        return list(self._by_item.get(int(item_id), ()))

    def choose(
        self,
        item_id: int,
        *,
        kind: ItemKind | None = None,
        wear_quality: WearQuality | None = None,
    ) -> PriceChoice | None:
        """取一个价。优先"档位 + 类型都精确匹配"，其次允许整档聚合兜底。

        返回的 `PriceChoice` 会带说明，所以兜底用过整档价这件事在下游是**可见的**，
        不会悄悄混进收益里。
        """
        pts = self.points(item_id)
        if not pts:
            return None

        def kind_ok(p: PricePoint) -> bool:
            return kind is None or p.kind is None or p.kind == kind

        def q_ok(p: PricePoint) -> bool:
            return wear_quality is None or p.wear_quality == wear_quality

        exact = [p for p in pts if kind_ok(p) and q_ok(p)]
        if not exact:
            # 没有该档位的价 → 退回"同类型"的价格，并在说明里标出精度
            exact = [p for p in pts if kind_ok(p)]
        if not exact:
            return None
        # 同精度里选：能用有区间的就不退到档位价，能用档位价就不退到整件聚合价
        rank = {"bin": 0, "quality": 1, "item": 2}
        best = min(rank[p.precision] for p in exact)
        exact = [p for p in exact if rank[p.precision] == best]
        return arbitrate(exact)


@dataclass
class Valuation:
    """一件产物的估值结果。"""

    net: float | None              # 扣掉卖出费与开炉费之后的到手
    aggregate_share: float         # 有多少概率质量是靠整档价估出来的
    choices: list[PriceChoice] = field(default_factory=list)

    @property
    def is_precise(self) -> bool:
        return self.net is not None and self.aggregate_share <= 0.0

    @property
    def notes(self) -> list[str]:
        out: list[str] = []
        for c in self.choices:
            out.extend(c.notes)
        return out


def value_outcome(
    outcome: Outcome,
    book: PriceBook,
    *,
    fee_rate: float = 0.0,
    open_fee_rate: float = 0.0,
) -> Valuation:
    """按**磨损分布**给一件产物估值：`Σ_q 质量_q × 价(item, q)`，再扣费。

    没有磨损分布（或质量全为 0）时退回单点取价。
    完全查不到价时返回 `net=None` —— **不许瞎猜**（宁可标"核价缺"）。
    """
    net_factor = (1.0 - float(fee_rate)) * (1.0 - float(open_fee_rate))
    mass = {q: m for q, m in (outcome.quality_mass or {}).items() if m > 0}
    if not mass:
        c = book.choose(outcome.item.item_id, kind=outcome.item.kind)
        if c is None:
            return Valuation(net=None, aggregate_share=1.0, choices=[])
        return Valuation(net=c.effective * net_factor,
                         aggregate_share=1.0 if c.is_tier_aggregate else 0.0,
                         choices=[c])

    total = 0.0
    aggregate_share = 0.0
    used: list[PriceChoice] = []
    for q, m in mass.items():
        c = book.choose(outcome.item.item_id, kind=outcome.item.kind, wear_quality=q)
        if c is None:
            return Valuation(net=None, aggregate_share=1.0, choices=used)
        total += m * c.effective
        if c.point.precision == "item":
            aggregate_share += m
        used.append(c)
    return Valuation(net=total * net_factor, aggregate_share=aggregate_share,
                     choices=used)


def cheapest_buy_cost(book: PriceBook, item_id: int) -> float | None:
    """一件物品在市场上买进来要花多少（取所有来源里最便宜的那个）。

    复用价值（§5.4）要用它：把产物当材料用时，等价于省下这笔买入成本。
    """
    pts = book.points(item_id)
    if not pts:
        return None
    asks = [p for p in pts if p.amount > 0]
    if not asks:
        return None
    return min(effective_amount(p) for p in asks)


__all__ = [
    "CONFLICT_GAP",
    "SOURCE_PRIORITY",
    "STEAM_DISCOUNT",
    "PriceBook",
    "PriceChoice",
    "Valuation",
    "arbitrate",
    "cheapest_buy_cost",
    "effective_amount",
    "value_outcome",
]
