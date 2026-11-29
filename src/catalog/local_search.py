r"""本地正偏度配方搜索：不依赖配方站，直接在收藏品组合里找「浅亏高赔率」的结构。

为什么要有它（cs2up 的 ¥20 限制只是表面原因）：

* 配方站给的是**它自己筛过的结果**；我们自己的候选池一旦只做朴素枚举，
  会吐出大量「保本率 0、抽中哪件都亏」的垃圾。**问题不在枚举，在排序与取舍。**
* 真实盘口里，长期能做的不是「高保本率稳定赚」，而是**正偏度下注**：
  多数时候小亏（门票浅），少数时候大赚（赔率高），并且**地板不能塌**
  （不中大奖时也要能回血大半本金）。

所以这一层不设「保本率 ≥ X%」这种死门槛（那会频繁报「0 份」），而是把每份配方
的收益结构摊开：

    中奖率 win      = 到手价 ≥ 成本 的概率
    平均奖金 G      = 中奖时平均赚多少
    平均门票 L      = 没中时平均亏多少（越低越好）
    地板 floor      = 常见结果里最差能卖多少（回血率 = floor / 成本）
    天花板 ceiling  = 常见结果里最好能卖多少（有没有上涨空间）

排序分（正期望）= 期望净赚^0.6 × (期望净赚/成本)^0.4 × 地板系数 × 赔率系数 × 中奖率系数；
负期望候选不丢弃，但排在所有正期望候选之后（按亏损率最小与地板回血率排序）——
这样**既不会让高成本负期望配方靠毛产出额霸榜，也永远不会报「筛子太严，0 份」**。

这一层是纯逻辑：不读文件、不联网、不打印。数据加载与价格快照在
`services/local_search.py`，命令行入口在 `tools/candidates.py`。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from domain.contract import probabilities_from_counts
from domain.enums import ContractType, Rarity, WearQuality
from domain.models import ItemDef
from domain.wear import WEAR_QUALITY_BOUNDS, wear_quality
from .candidates import (
    DEFAULT_BAND_SPAN,
    LocalRecipe,
    Skeleton,
    build_recipe,
    input_rarities,
    material_options,
)
from .pools import Pools, finish_key

# 联合概率低于这个数的结果不参与「地板 / 天花板」判定：
# 罕见的 0.5% 产物不该定义一份配方的常见处境。
FLOOR_JOINT = 0.02
# 「缺价」判定：质量份额达到这个数的磨损档如果查不到价，整份配方不算（不猜）。
MIN_MASS = 0.02

DEFAULT_TIERS: tuple[WearQuality, ...] = (
    WearQuality.FN, WearQuality.MW, WearQuality.FT, WearQuality.WW, WearQuality.BS)


@dataclass(frozen=True)
class Offer:
    """一个收藏品在某档位下的最便宜且在售深度够用的材料。"""

    collection_id: int
    item: ItemDef
    tier: WearQuality
    bin_lo: float
    bin_hi: float
    price: float
    sell_num: int | None = None


@dataclass(frozen=True)
class Leg:
    """一个产物分支（用于展示）。"""

    item: ItemDef
    probability: float
    est_price: float


@dataclass
class Candidate:
    """一份候选配方 + 它的收益结构。"""

    rarity: Rarity
    tier: WearQuality
    collections: tuple[tuple[int, int], ...]
    cost: float
    ev: float
    win: float
    avg_win: float
    avg_loss: float
    floor: float
    ceiling: float
    score: float
    labels: tuple[str, ...] = ()
    legs: tuple[Leg, ...] = ()
    exact: bool = False
    recipe: LocalRecipe | None = None

    @property
    def key(self) -> tuple:
        return (self.rarity.value, self.tier.value,
                tuple(sorted(self.collections)))

    @property
    def main_collection(self) -> int:
        """件数占比最高的收藏品 id（件数相同时取 id 较小者），用于主池多样性去重。"""
        return max(self.collections, key=lambda kv: (kv[1], -kv[0]))[0]

    @property
    def net_profit(self) -> float:
        return self.ev - self.cost

    @property
    def roi(self) -> float:
        return (self.ev / self.cost - 1.0) if self.cost > 0 else 0.0

    @property
    def ticket_ratio(self) -> float:
        """不中奖时平均亏掉成本的比例（门票率）。没有亏损分支时为 0。"""
        return (self.avg_loss / self.cost) if self.cost > 0 else 0.0

    @property
    def odds(self) -> float:
        """赔率：中奖平均赚 ÷ 没中平均亏。"""
        return (self.avg_win / self.avg_loss) if self.avg_loss > 1e-9 else 99.0

    @property
    def floor_ratio(self) -> float:
        return (self.floor / self.cost) if self.cost > 0 else 0.0

    def to_row(self) -> dict:
        """给界面/扫描链路/未来 Web 视图模型用的标准化字典。"""
        return {
            "key": self.key,
            "rarity": self.rarity.value,
            "tier": self.tier.value,
            "collections": list(self.collections),
            "cost": self.cost,
            "ev": self.ev,
            "net_profit": self.net_profit,
            "roi": self.roi,
            "win": self.win,
            "avg_win": self.avg_win,
            "avg_loss": self.avg_loss,
            "floor": self.floor,
            "ceiling": self.ceiling,
            "score": self.score,
            "ticket_ratio": self.ticket_ratio,
            "odds": self.odds,
            "floor_ratio": self.floor_ratio,
            "labels": list(self.labels),
            "exact": self.exact,
            "recipe": self.recipe,
        }


def band_of(tier: WearQuality) -> tuple[float, float]:
    for q, lo, hi in WEAR_QUALITY_BOUNDS:
        if q is tier:
            return (float(lo), float(min(hi, 1.0)))
    raise ValueError(f"没有这个磨损档：{tier}")


def trusted_span(item: ItemDef) -> tuple[float, float] | None:
    if not (item.range_trusted and item.has_wear_range):
        return None
    return (float(item.min_float), float(item.max_float))


def price_at(prices_by_skin: Mapping[str, Mapping[WearQuality, float]],
             item: ItemDef, tier: WearQuality) -> float | None:
    return (prices_by_skin.get(finish_key(item)) or {}).get(tier)


def depth_at(depths_by_skin: Mapping[str, Mapping[WearQuality, int]] | None,
             item: ItemDef, tier: WearQuality) -> int | None:
    if not depths_by_skin:
        return None
    return (depths_by_skin.get(finish_key(item)) or {}).get(tier)


def build_offers(pools: Pools, rarity: Rarity, tier: WearQuality,
                 prices_by_skin: Mapping[str, Mapping[WearQuality, float]],
                 *, budget: float | None = None,
                 depths_by_skin: Mapping[str, Mapping[WearQuality, int]] | None = None,
                 min_sell_num: int = 10) -> dict[int, Offer]:
    """每个收藏品在这档位下最便宜、整款区间覆盖该档位、且在售深度充足的材料。

    若提供了 `depths_by_skin`（来自 `tmp/tier-index.json` 的 `buff_sell_num`），
    优先挑在售数量 `>= min_sell_num` 的最便宜皮肤；如果该收藏品没有满 `min_sell_num`
    的皮肤，则退回在售 `>= 2` 的最便宜皮肤（允许作为 1~2 件辅料参与配对，
    并在 `fast_eval` 里按实际件数 `k` 校验 `sell_num >= k`）。
    """
    band = band_of(tier)
    offers: dict[int, Offer] = {}
    for cid in pools.container_ids():
        deep_best: Offer | None = None
        thin_best: Offer | None = None
        for item in material_options(pools, cid, rarity):
            span = trusted_span(item)
            if span is None:
                continue
            lo, hi = max(span[0], band[0]), min(span[1], band[1])
            if hi <= lo:
                continue
            price = price_at(prices_by_skin, item, tier)
            if not price or price <= 0:
                continue
            if budget is not None and price > budget:
                continue
            snum = depth_at(depths_by_skin, item, tier)
            if snum is not None and snum < 1:
                continue
            cand = Offer(cid, item, tier, lo, hi, float(price), snum)
            if snum is None or snum >= min_sell_num:
                if deep_best is None or price < deep_best.price:
                    deep_best = cand
            elif snum >= 1:
                if thin_best is None or price < thin_best.price:
                    thin_best = cand
        chosen = deep_best or thin_best
        if chosen is not None:
            offers[cid] = chosen
    return offers


def _mean_pos(tier: WearQuality, band_mean: Mapping[str, float] | None) -> float:
    if band_mean:
        return float(band_mean.get(tier.value, 0.5))
    return 0.5


def _span_pos(tier: WearQuality, band_span: Mapping[str, tuple[float, float]] | None
              ) -> tuple[float, float]:
    if band_span:
        return tuple(band_span.get(tier.value, DEFAULT_BAND_SPAN))  # type: ignore[return-value]
    return DEFAULT_BAND_SPAN


def _avg_norm(offers: Sequence[tuple[Offer, int]],
              band_pos: float = 0.5) -> float:
    """材料的平均归一化磨损（按 `band_pos` 估计"实际买到的那一件"落在窗口哪里）。

    不能用窗口中点：按最低价买到的货集中在窗口**上沿**（账本实测 260 件材料，
    平均位置 0.58，崭新出厂档 0.65）。中点会把产物整批高估一档。
    """
    total = 0.0
    for off, count in offers:
        span = off.item.max_float - off.item.min_float
        est = off.bin_lo + (off.bin_hi - off.bin_lo) * band_pos
        total += ((est - off.item.min_float) / span if span > 0 else 0.0) * count
    return total / 10.0


def score_of(*, ev: float, win: float, avg_win: float, avg_loss: float,
             floor: float, cost: float) -> float:
    """结构分：以**期望净利与资金效率**为核心，乘上地板系数、赔率系数与中奖率系数。

    为什么必须用 `net = ev - cost` 而不是毛产出 `ev`：
    用毛产出 `ev` 会让「成本 ¥700、期望 ¥680（净亏 ¥20）」的配方拿到比
    「成本 ¥20、期望 ¥28（净赚 ¥8）」高二十倍的分数！

    * 正期望（`net > 0`）：`base = (net ** 0.6) * ((net / cost) ** 0.4) * 10`，
      既照顾绝对赚头（不偏爱几毛钱的蚊子肉），又照顾 ROI（不让高价微利单垄断）。
    * 负期望（`net <= 0`）：给 `0 ~ 0.05` 的保底正分（亏损比例越小、地板越高越靠前），
      保证行情极差时也能排出「亏得最浅、赔率最好」的前 N 名，绝不报 0 份。
    """
    if cost <= 0:
        return 0.0
    floor_ratio = max(0.0, min(1.0, floor / cost))
    odds = (avg_win / avg_loss) if avg_loss > 1e-9 else 10.0
    odds_f = min(odds, 5.0) / 5.0
    win_f = min(win, 0.35) / 0.35
    quality = (0.3 + 0.7 * floor_ratio) * (0.5 + 0.5 * odds_f) * (0.4 + 0.6 * win_f)
    net = ev - cost
    if net > 0:
        roi = net / cost
        base = (net ** 0.6) * (min(roi, 3.0) ** 0.4) * 10.0
        return max(0.06, base * quality)
    loss_ratio = min(1.0, (-net) / cost)
    return max(1e-4, 0.05 * (1.0 - 0.8 * loss_ratio) * quality)


def _labels(*, ev: float, win: float, floor: float, cost: float) -> tuple[str, ...]:
    out: list[str] = []
    if floor < cost * 0.5:
        out.append("地板低")
    if win < 0.15:
        out.append("彩票")
    if ev <= cost:
        out.append("负期望")
    return tuple(out)


def fast_eval(rarity: Rarity, tier: WearQuality, counts: Mapping[int, int],
              offers: Mapping[int, Offer], pools: Pools,
              prices_by_skin: Mapping[str, Mapping[WearQuality, float]],
              *, budget: float, band_pos: float = 0.5) -> Candidate | None:
    """不开浏览器、不算完整磨损分布的快速评估。

    产物磨损用**材料归一化磨损的均值**投影到产物整款区间，落到哪档就取哪档价。
    这只用于排序（挑出值得精算的几十份），最终展示的数字由 `exact_eval` 重算。
    """
    chosen = [(offers[cid], int(k)) for cid, k in counts.items() if int(k) > 0 and cid in offers]
    if len(chosen) != len(counts):
        return None
    # 在售深度硬检查：某收藏品要买 k 件，而 BUFF 整档在售总数连 k 件都不到 → 必然凑不齐
    for off, k in chosen:
        if off.sell_num is not None and off.sell_num < k:
            return None
    cost = sum(off.price * k for off, k in chosen)
    if cost <= 0 or cost > budget:
        return None
    avg_u = _avg_norm(chosen, band_pos)
    try:
        probs = probabilities_from_counts(
            {cid: int(k) for cid, k in counts.items()}, rarity, pools,
            ContractType.TEN_TO_ONE)
    except ValueError:
        return None
    legs: list[Leg] = []
    ev = win = 0.0
    for item_id, p in probs.items():
        item = pools.item(item_id)
        if item is None:
            return None
        span = trusted_span(item)
        if span is None:
            return None
        est_wear = avg_u * (span[1] - span[0]) + span[0]
        price = price_at(prices_by_skin, item, wear_quality(est_wear))
        if price is None:
            return None
        ev += p * price
        if price >= cost:
            win += p
        legs.append(Leg(item=item, probability=p, est_price=price))
    if not legs:
        return None
    ceiling = max(leg.est_price for leg in legs)
    if ceiling <= cost:                        # 连最好结果都不够本 → 没有正偏度
        return None
    common = [leg.est_price for leg in legs if leg.probability >= FLOOR_JOINT]
    floor = min(common) if common else min(leg.est_price for leg in legs)
    loss = 1.0 - win
    win_amt = sum(leg.probability * (leg.est_price - cost)
                  for leg in legs if leg.est_price >= cost)
    loss_amt = sum(leg.probability * (cost - leg.est_price)
                   for leg in legs if leg.est_price < cost)
    avg_win = (win_amt / win) if win > 1e-12 else 0.0
    avg_loss = (loss_amt / loss) if loss > 1e-12 else 0.0
    return Candidate(
        rarity=rarity, tier=tier,
        collections=tuple(sorted((int(cid), int(k)) for cid, k in counts.items())),
        cost=cost, ev=ev, win=win, avg_win=avg_win, avg_loss=avg_loss,
        floor=floor, ceiling=ceiling,
        score=score_of(ev=ev, win=win, avg_win=avg_win, avg_loss=avg_loss,
                       floor=floor, cost=cost),
        labels=_labels(ev=ev, win=win, floor=floor, cost=cost),
        legs=tuple(legs),
    )


def _exact_metrics(outcomes, prices_by_skin, cost: float) -> dict | None:
    """用完整磨损分布重算：中奖率、平均奖金/门票、地板、天花板。"""
    if not outcomes:
        return None
    ev = win = 0.0
    win_amt = loss_amt = 0.0
    joint: list[tuple[float, float]] = []
    for o in outcomes:
        mass = o.quality_mass
        if not mass:
            return None
        pmap = prices_by_skin.get(finish_key(o.item)) or {}
        if any(m >= MIN_MASS and q not in pmap for q, m in mass.items()):
            return None
        mix = sum(m * pmap[q] for q, m in mass.items() if q in pmap)
        ev += o.probability * mix
        for q, m in mass.items():
            price = pmap.get(q)
            if price is None:
                continue
            jp = o.probability * m
            joint.append((jp, price))
            if price >= cost:
                win += jp
                win_amt += jp * (price - cost)
            else:
                loss_amt += jp * (cost - price)
    if not joint:
        return None
    ceiling = max(price for _jp, price in joint)
    if ceiling <= cost:
        return None
    common = [price for jp, price in joint if jp >= FLOOR_JOINT]
    floor = min(common) if common else min(price for _jp, price in joint)
    loss = max(0.0, 1.0 - win)
    return {
        "ev": ev, "win": win, "ceiling": ceiling, "floor": floor,
        "avg_win": (win_amt / win) if win > 1e-12 else 0.0,
        "avg_loss": (loss_amt / loss) if loss > 1e-12 else 0.0,
    }


def exact_eval(candidate: Candidate, pools: Pools,
               prices_by_skin: Mapping[str, Mapping[WearQuality, float]],
               offers: Mapping[int, Offer] | None = None, *,
               band_span: tuple[float, float] = DEFAULT_BAND_SPAN) -> Candidate | None:
    """把快速评估的候选落成完整配方，并用磨损分布重算收益结构。

    `offers` 传进来就复用调用方已经算好的材料表（省掉重复枚举）。
    """
    if offers is None:
        offers = build_offers(pools, candidate.rarity, candidate.tier,
                              prices_by_skin)
    chosen = {cid: offers.get(cid) for cid, _k in candidate.collections}
    if any(o is None for o in chosen.values()):
        return None
    for cid, k in candidate.collections:
        off = chosen[cid]
        if off is not None and off.sell_num is not None and off.sell_num < k:
            return None
    finishes = {finish_key(o.item) for o in chosen.values() if o is not None}

    def picker(options, _band):
        for item in options:
            if finish_key(item) in finishes:
                return item
        return None

    skeleton = Skeleton(ContractType.TEN_TO_ONE, candidate.rarity,
                        candidate.collections)
    try:
        recipe = build_recipe(skeleton, pools, band=band_of(candidate.tier),
                              picker=picker, band_span=band_span)
    except ValueError:
        return None
    if recipe is None or recipe.wear_status != "computed":
        return None
    counts = dict(candidate.collections)
    cost = sum(off.price * counts[off.collection_id]
               for off in chosen.values() if off is not None)
    metrics = _exact_metrics(recipe.outcomes, prices_by_skin, cost)
    if metrics is None:
        return None
    return Candidate(
        rarity=candidate.rarity, tier=candidate.tier,
        collections=candidate.collections,
        cost=cost,
        ev=metrics["ev"], win=metrics["win"],
        avg_win=metrics["avg_win"], avg_loss=metrics["avg_loss"],
        floor=metrics["floor"], ceiling=metrics["ceiling"],
        score=score_of(ev=metrics["ev"], win=metrics["win"],
                       avg_win=metrics["avg_win"], avg_loss=metrics["avg_loss"],
                       floor=metrics["floor"], cost=cost),
        labels=_labels(ev=metrics["ev"], win=metrics["win"],
                       floor=metrics["floor"], cost=cost),
        legs=tuple(Leg(item=o.item, probability=o.probability,
                       est_price=sum(m * (prices_by_skin.get(finish_key(o.item)) or {}).get(q, 0.0)
                                     for q, m in (o.quality_mass or {}).items()))
                   for o in recipe.outcomes),
        exact=True, recipe=recipe,
    )


def diversify(candidates: Sequence[Candidate], *, top: int,
              max_per_main: int = 2,
              max_per_pair: int = 1) -> list[Candidate]:
    """主池与收藏品组合多样性控制：

    * 同一组收藏品集合（如 `幻彩3号 + 寒带` 的 3+7 / 6+4 / 7+3）默认只留最优的 `max_per_pair` 份；
    * 同一个 `(主收藏品, 稀有度, 磨损档)` 最多留前 `max_per_main` 份。
    * 若候选跨越多个稀有度（例如高预算 ¥1000 时同时有消费/工业/军规/受限/保密），
      每个稀有度最多占 `ceil(top / 2)` 个名额，防止保密级 ¥500~¥600 单份占满整张表，
      让用户既能看到高额大单，也能看到可多份组合的中低价高 ROI 单。
    """
    primary: list[Candidate] = []
    overflow: list[Candidate] = []
    main_counts: dict[tuple, int] = {}
    pair_counts: dict[tuple, int] = {}
    rarity_counts: dict[str, int] = {}
    distinct_rarities = {c.rarity.value for c in candidates}
    rarity_cap = max(3, (top + 1) // 2) if len(distinct_rarities) >= 3 else top

    for c in candidates:
        coll_set = tuple(sorted(cid for cid, _k in c.collections))
        pair_key = (c.rarity.value, c.tier.value, coll_set)
        main_key = (c.rarity.value, c.tier.value, c.main_collection)
        if (pair_counts.get(pair_key, 0) < max_per_pair
                and main_counts.get(main_key, 0) < max_per_main
                and rarity_counts.get(c.rarity.value, 0) < rarity_cap):
            pair_counts[pair_key] = pair_counts.get(pair_key, 0) + 1
            main_counts[main_key] = main_counts.get(main_key, 0) + 1
            rarity_counts[c.rarity.value] = rarity_counts.get(c.rarity.value, 0) + 1
            primary.append(c)
            if len(primary) >= top:
                return primary
        else:
            overflow.append(c)
    for c in overflow:
        if len(primary) >= top:
            break
        primary.append(c)
    return primary


def search(pools: Pools,
           prices_by_skin: Mapping[str, Mapping[WearQuality, float]],
           *, budget: float,
           depths_by_skin: Mapping[str, Mapping[WearQuality, int]] | None = None,
           rarities: Sequence[Rarity] | None = None,
           tiers: Sequence[WearQuality] | None = None,
           max_collections: int = 2,
           top: int = 10,
           detail: int = 80,
           fillers: int = 12,
           mains: int = 12,
           pair_seeds: int = 20,
           triple_fillers: int = 5,
           max_per_main: int = 2,
           band_mean: Mapping[str, float] | None = None,
           band_span: Mapping[str, tuple[float, float]] | None = None,
           exclude: set[tuple] | None = None,
           log: Callable[[str], None] | None = None) -> list[Candidate]:
    """枚举 → 快速评估 → 精算 → 主池去重后返回前 N。

    只做三种硬排除：买不起、在售件数不够、连最好结果都不够本。其余（地板低 / 彩票 / 负期望）
    只做标签，照常排序展示 —— 这就是「不报『筛子太严』」的实现方式。
    """
    log = log or (lambda _m: None)
    exclude = exclude or set()
    rarities = list(rarities or input_rarities(ContractType.TEN_TO_ONE))
    tiers = list(tiers or DEFAULT_TIERS)
    keep: list[Candidate] = []
    per_cell_cap = max(24, detail)
    offers_cache: dict[tuple, dict[int, Offer]] = {}

    for rarity in rarities:
        for tier in tiers:
            offers = build_offers(pools, rarity, tier, prices_by_skin,
                                  budget=budget, depths_by_skin=depths_by_skin)
            offers_cache[(rarity, tier)] = offers
            if not offers:
                continue
            cell: list[Candidate] = []
            singles: list[Candidate] = []
            for cid in offers:
                c = fast_eval(rarity, tier, {cid: 10}, offers, pools,
                              prices_by_skin, budget=budget,
                              band_pos=_mean_pos(tier, band_mean))
                if c is not None:
                    singles.append(c)
                    cell.append(c)
            cheapest = sorted(offers.values(), key=lambda o: o.price)
            filler_ids = [o.collection_id for o in cheapest[:fillers]]
            main_ids = [c.collections[0][0]
                        for c in sorted(singles, key=lambda x: -x.score)[:mains]]
            cand_ids = list(dict.fromkeys(filler_ids + main_ids))

            pairs: list[Candidate] = []
            for a in cand_ids:
                for b in cand_ids:
                    if a == b:
                        continue
                    for k in range(1, 10):
                        c = fast_eval(rarity, tier, {a: k, b: 10 - k},
                                      offers, pools, prices_by_skin,
                                      budget=budget,
                                      band_pos=_mean_pos(tier, band_mean))
                        if c is not None:
                            pairs.append(c)
                            cell.append(c)

            if max_collections >= 3 and pairs:
                seeds = sorted(pairs, key=lambda x: -x.score)[:pair_seeds]
                for seed in seeds:
                    a, b = seed.collections[0][0], seed.collections[1][0]
                    for f in [o.collection_id for o in cheapest[:triple_fillers]]:
                        if f in (a, b):
                            continue
                        for fc in (1, 2, 3):
                            rest = 10 - fc
                            for ka in range(1, rest):
                                c = fast_eval(rarity, tier,
                                              {a: ka, b: rest - ka, f: fc},
                                              offers, pools, prices_by_skin,
                                              budget=budget,
                                              band_pos=_mean_pos(tier, band_mean))
                                if c is not None:
                                    cell.append(c)

            cell = [c for c in cell if c.key not in exclude]
            cell.sort(key=lambda x: -x.score)
            # 每个 (稀有度, 档位) 先做一次主池去重再汇入总池，避免单一档位塞满 keep
            diversified_cell = diversify(cell, top=per_cell_cap,
                                         max_per_main=max(3, max_per_main))
            keep.extend(diversified_cell)
            if diversified_cell:
                log(f"  · {rarity.value} {tier.value}：{len(offers)} 个收藏品可选，"
                    f"评估 {len(cell)} 份，本档最高 {diversified_cell[0].score:.3f}")
            else:
                log(f"  · {rarity.value} {tier.value}：无候选")

    keep.sort(key=lambda x: -x.score)
    seen: set[tuple] = set()
    out: list[Candidate] = []
    for c in keep:
        if c.key in seen:
            continue
        seen.add(c.key)
        exact = exact_eval(c, pools, prices_by_skin,
                           offers_cache.get((c.rarity, c.tier)),
                           band_span=_span_pos(c.tier, band_span))
        if exact is not None and exact.key not in exclude:
            out.append(exact)
            if len(out) >= max(int(detail), top * 3):
                break
    out.sort(key=lambda x: -x.score)
    return diversify(out, top=top, max_per_main=max_per_main)


__all__ = [
    "Candidate",
    "DEFAULT_TIERS",
    "Offer",
    "DEFAULT_BAND_SPAN",
    "band_of",
    "build_offers",
    "depth_at",
    "diversify",
    "exact_eval",
    "fast_eval",
    "search",
    "trusted_span",
]
