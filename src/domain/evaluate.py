"""配方评估（底层定义 §4.5 / §5），含 §8 三条 TODO 的最终解。

补齐旧实现缺的三件事：**时间**（钱被占用多久）、**复用**（产物还能不能再投进去）、
以及**评分可校准**（权重不是拍的，是拟合出来的）。

* TODO 3「复用价值的精确定义」→ `reuse_value()`：可再投入的物品价值 = 作为材料省下的
  **买入成本**；刀/手套（终端产物）与违禁物恒为 0。
* TODO 4「配方评分权重的自适应策略」→ `fit_weights()`：用历史结算样本拟合权重，
  目标函数用**秩相关**（小样本下比线性相关稳），并带向默认值收缩的项。
* TODO 5「失败产物复用的精确马尔可夫模拟」→ `reuse_chain()`：直接实现
  `P(o_{t+1}) = Σ_o P(o_t)·P(o_{t+1} | o_t 被复用)` 的迭代。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Sequence

from . import contract as C
from .enums import ContractType
from .models import Contract, ItemDef, Material, Outcome
from .pricing import PriceBook, Valuation, cheapest_buy_cost, value_outcome

# 产物冷却（§4.3 / §4.4）
DIRTY_COOLDOWN_DAYS = 7.0
FIVE_TO_ONE_COOLDOWN_DAYS = 7.0


@dataclass(frozen=True)
class ScoreWeights:
    """综合评分权重（§5.6 的建议初值）。"""

    w1: float = 1.0    # 年化收益率
    w2: float = 0.5    # 复用回收率
    w3: float = 0.3    # 风险惩罚（σ）
    w4: float = 0.2    # 回撤惩罚

    def as_tuple(self) -> tuple[float, float, float, float]:
        return (self.w1, self.w2, self.w3, self.w4)

    @classmethod
    def from_tuple(cls, t: Sequence[float]) -> ScoreWeights:
        vals = (list(t) + [0.0] * 4)[:4]
        return cls(w1=max(0.0, vals[0]), w2=max(0.0, vals[1]),
                   w3=max(0.0, vals[2]), w4=max(0.0, vals[3]))


DEFAULT_WEIGHTS = ScoreWeights()


@dataclass(frozen=True)
class Horizon:
    """时间口径（§4.5）：`T_R = 执行时间 + 产物冷却 + 卖出时间`。"""

    exec_days: float = 0.0
    sell_days: float = 0.5


def output_cooldown_days(contract: Contract) -> float:
    """产物冷却（§4.3 / §4.4）。

    十合一：材料干净（全部来自库存/自造）→ 0 天；否则 7 天。
    五合一：产物恒 7 天。
    """
    if contract.contract_type is ContractType.FIVE_TO_ONE:
        return FIVE_TO_ONE_COOLDOWN_DAYS
    return DIRTY_COOLDOWN_DAYS if contract.is_dirty else 0.0


# ------------------------------------------------------------------ TODO 3

def reuse_value(outcome: Outcome, book: PriceBook, pools: C.PoolIndex) -> float:
    """产物的**复用价值**（§5.4 边界 + §8 TODO 3 的最终定义）。

    定义：一件产物能当材料用时，它的价值 ≥ "省下买这件材料要花的钱"。所以

        reuse_value = 该产物的最低买入成本（ask），**前提是它确实能再投入**；
        不能再投入的物品（刀/手套 = 终端产物；违禁物）复用价值恒为 0。

    "能不能再投入"用数据回答：它所属的收藏品存在下一档池（否则游戏不接受合同）。

    已知近似：这里用整件物品的最低价，没有再按"它实际落在哪个磨损区间"细分一层；
    产物磨损分布已经算在 `Outcome.quality_mass` 里，需要更细时可按档位取价。
    """
    item = outcome.item
    if not item.can_be_material:
        return 0.0                                        # §5.4 边界：恒 0
    if C._source_container(pools, item, item.rarity, need_next=True) is None:
        return 0.0                                        # 不能作为材料
    buy = cheapest_buy_cost(book, item.item_id)
    return max(0.0, buy or 0.0)


# ------------------------------------------------------------------ 评估

@dataclass
class Evaluation:
    """一份配方的完整评估结果。每个字段都有明确口径。"""

    cost: float
    effective_cost: float
    expected: float                 # E：扣费后的期望产出
    effective_expected: float       # E_eff = E − C_eff
    sigma: float
    reuse_rate: float               # ρ：复用回收率
    roi_eff: float
    total_days: float               # T_R
    roi_annual: float | None
    score: float
    break_even: float               # 扣费后不亏的概率之和
    drawdown: float
    outcomes: list[Outcome] = field(default_factory=list)
    valuations: dict[int, Valuation] = field(default_factory=dict)
    reuse_by_item: dict[int, float] = field(default_factory=dict)
    unpriced: list[str] = field(default_factory=list)   # 没查到价的产物（不许瞎猜）

    @property
    def is_complete(self) -> bool:
        return not self.unpriced


def drawdown_of(outcomes: Sequence[Outcome], valuations: dict[int, Valuation],
                cost: float) -> float:
    """回撤惩罚用的量：最坏情况下要亏掉成本的多大比例。"""
    if cost <= 0 or not outcomes:
        return 0.0
    worst = min((valuations[o.item.item_id].net or 0.0) for o in outcomes)
    return max(0.0, (cost - worst) / cost)


def evaluate(
    contract: Contract,
    pools: C.PoolIndex,
    book: PriceBook,
    *,
    horizon: Horizon | None = None,
    weights: ScoreWeights | None = None,
) -> Evaluation:
    """按 §5 评估一份配方。

    与旧实现的差别：① 概率与磨损来自本地（`contract.build_outcomes`）；
    ② 产物按**磨损分布**在各档位价上加权；③ 计入 `T_R` 与复用回收率。
    """
    horizon = horizon or Horizon()
    weights = weights or DEFAULT_WEIGHTS
    outcomes = C.build_outcomes(contract, pools)
    cost = contract.cost

    vals: dict[int, Valuation] = {}
    unpriced: list[str] = []
    for o in outcomes:
        v = value_outcome(o, book, fee_rate=contract.fee_rate,
                          open_fee_rate=contract.open_fee_rate)
        vals[o.item.item_id] = v
        if v.net is None:
            unpriced.append(o.item.cn_name or o.item.market_hash_name)

    e_net = sum(o.probability * (vals[o.item.item_id].net or 0.0) for o in outcomes)
    e2 = sum(o.probability * (vals[o.item.item_id].net or 0.0) ** 2 for o in outcomes)
    sigma = math.sqrt(max(0.0, e2 - e_net * e_net))

    reuse = {o.item.item_id: reuse_value(o, book, pools) for o in outcomes}
    # §5.4：U_o = max(0, 卖出净额, 复用价值)
    u_of = {iid: max(0.0, vals[iid].net or 0.0, reuse[iid]) for iid in reuse}
    reuse_mass = sum(o.probability * u_of[o.item.item_id] for o in outcomes)
    rho = (reuse_mass / cost) if cost else 0.0
    c_eff = cost - reuse_mass
    e_eff = e_net - c_eff
    roi_eff = (e_eff / cost) if cost else 0.0

    t_r = horizon.exec_days + output_cooldown_days(contract) + horizon.sell_days
    roi_annual = (roi_eff * (365.0 / t_r)) if t_r > 0 else None

    dd = drawdown_of(outcomes, vals, cost)
    score = (weights.w1 * (roi_annual or 0.0)
             + weights.w2 * rho
             - weights.w3 * sigma
             - weights.w4 * dd)
    break_even = sum(o.probability for o in outcomes
                     if (vals[o.item.item_id].net or 0.0) >= cost)

    return Evaluation(
        cost=cost, effective_cost=c_eff, expected=e_net, effective_expected=e_eff,
        sigma=sigma, reuse_rate=rho, roi_eff=roi_eff, total_days=t_r,
        roi_annual=roi_annual, score=score, break_even=break_even, drawdown=dd,
        outcomes=outcomes, valuations=vals, reuse_by_item=reuse, unpriced=unpriced)


# ------------------------------------------------------------------ §5.7 优选

def best_recipe(
    evaluated: Sequence[tuple[object, Evaluation]],
    *,
    min_roi_annual: float = 0.0,
    require_positive: bool = True,
) -> tuple[object, Evaluation] | None:
    """最优配方 `R*`（§5.7）。

    两道硬门：成本可调控、长期正收益（`E_eff > 0` 且年化 ROI 过阈值）。
    然后 `argmax Score`；**同分（1% 以内）时取复用回收率更高者** ——
    这条 tie-break 旧实现完全没有，而它正是 §5.7 第 3 条。
    """
    ok: list[tuple[object, Evaluation]] = []
    for item, ev in evaluated:
        if ev.unpriced:
            continue
        if require_positive and ev.effective_expected <= 0:
            continue
        if (ev.roi_annual or 0.0) < min_roi_annual:
            continue
        ok.append((item, ev))
    if not ok:
        return None
    top = max(ev.score for _i, ev in ok)
    tied = [(i, ev) for i, ev in ok if ev.score >= top * 0.99]
    return max(tied, key=lambda t: t[1].reuse_rate)


# ------------------------------------------------------------------ TODO 4

def _ranks(xs: Sequence[float]) -> list[float]:
    """平均秩（并列取平均），用于秩相关。"""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def pearson(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """皮尔逊相关系数。样本少于 3 个不算。"""
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs) / n)
    sy = math.sqrt(sum((y - my) ** 2 for y in ys) / n)
    return cov / (sx * sy) if sx and sy else None


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """秩相关。样本少、分布偏时比皮尔逊稳。"""
    return pearson(_ranks(xs), _ranks(ys))


@dataclass(frozen=True)
class WeightFit:
    """拟合结果。`objective` 是拟合目标（秩相关），越高越好。"""

    weights: ScoreWeights
    objective: float | None
    samples: int
    note: str = ""


def fit_weights(
    samples: Sequence[tuple[Sequence[float], float]],
    *,
    base: ScoreWeights = DEFAULT_WEIGHTS,
    shrink: float = 0.25,
    passes: int = 3,
) -> WeightFit:
    """TODO 4：用历史样本拟合评分权重。

    `samples` 每项 = `((roi_annual, rho, sigma, drawdown), 实际ROI)`。

    做法是**坐标上升 + 秩相关**：

    * 目标函数用 Spearman 秩相关 —— 评分只要"排序对"就有用，
      而样本少（现在只有个位数）时线性相关会被极端值带偏；
    * 权重逐维在网格上试，取目标最大的；跑几轮直到不再改善；
    * 最后按 `shrink` 向默认权重收缩：样本少的时候不要离先验太远，
      这是防止"用 5 个样本拟合出 4 个自由度"的过拟合。

    样本不足（< 5）时返回默认权重并说明原因 —— **不假装拟合出来了**。
    """
    xs = [list(s[0]) for s in samples]
    y = [float(s[1]) for s in samples]
    if len(y) < 5:
        return WeightFit(weights=base, objective=None, samples=len(y),
                         note="样本不足 5 个，保持默认权重（别用少量样本拟合 4 个自由度）")

    def objective(w: ScoreWeights) -> float:
        scores = [w.w1 * f[0] + w.w2 * f[1] - w.w3 * f[2] - w.w4 * f[3] for f in xs]
        r = spearman(scores, y)
        return -1.0 if r is None else r

    grid = (0.0, 0.1, 0.2, 0.3, 0.5, 0.75, 1.0, 1.5, 2.0)
    cur = list(base.as_tuple())
    best_obj = objective(ScoreWeights.from_tuple(cur))
    for _ in range(passes):
        improved = False
        for i in range(4):
            keep = cur[i]
            for cand in grid:
                trial = list(cur)
                trial[i] = cand
                obj = objective(ScoreWeights.from_tuple(trial))
                if obj > best_obj + 1e-9:
                    best_obj, cur, improved = obj, trial, True
            if not improved:
                cur[i] = keep
        if not improved:
            break
    fitted = ScoreWeights.from_tuple(cur)
    blended = ScoreWeights(*[
        (1.0 - shrink) * f + shrink * b
        for f, b in zip(fitted.as_tuple(), base.as_tuple())
    ])
    return WeightFit(weights=blended, objective=best_obj, samples=len(y),
                     note=f"秩相关目标 {best_obj:+.2f}，已按 {shrink:.0%} 向默认权重收缩")


# ------------------------------------------------------------------ TODO 5

@dataclass
class ReuseRound:
    """复用链里的一轮。"""

    t: int
    output_dist: dict[int, float]
    expected_cost: float
    expected_revenue: float
    reuse_mass: float


@dataclass
class ReuseChainResult:
    """长期收益模拟的结果（§5.8）。"""

    rounds: list[ReuseRound]
    total_cost: float
    total_revenue: float

    @property
    def net(self) -> float:
        return self.total_revenue - self.total_cost

    @property
    def roi(self) -> float | None:
        return (self.net / self.total_cost) if self.total_cost else None


def reuse_chain(
    start_item: ItemDef,
    make_contract: Callable[[ItemDef, float], Contract | None],
    pools: C.PoolIndex,
    book: PriceBook,
    *,
    rounds: int = 12,
    fee_rate: float = 0.0,
    open_fee_rate: float = 0.0,
    reuse_margin: float = 1.0,
) -> ReuseChainResult:
    """TODO 5：失败产物重新投入时的长期收益（马尔可夫迭代）。

    直接实现 §5.8 的递推：

        P(o_{t+1}) = Σ_o P(o_t) · P(o_{t+1} | o_t 被复用)

    状态就是"当前这一轮从复用得到的那件材料是哪个物品"的分布 `P(o_t)`：

    * 每轮用 `make_contract(item, wear)` 造一份合同（其余槽位是现买的新材料，
      这部分成本记在 `expected_cost` 里）；
    * 产物里**复用价值 > 卖出净额 × reuse_margin** 的会被留下当材料（不卖），
      其余的按卖出净额计入 `expected_revenue`；
    * 留下的那些构成下一轮的 `P(o_{t+1})`，如此往复。

    口径说明（诚实起见）：这是**单槽位**的精确递推 —— 即"一次只复用一件、
    其余槽位现买"。多槽位同时复用需要状态空间是物品多重集，规模爆炸；
    单槽位递推已经能回答 §5.8 真正关心的问题："失败产物复用到底会不会把
    长期收益拉起来"，而且每个数都能手算复核。
    """
    dist: dict[int, float] = {start_item.item_id: 1.0}
    items = {start_item.item_id: start_item}
    out_rounds: list[ReuseRound] = []
    total_cost = total_revenue = 0.0

    for t in range(rounds):
        next_dist: dict[int, float] = {}
        cost = revenue = reuse_mass = 0.0
        for item_id, p in dist.items():
            item = items.get(item_id)
            if item is None or p <= 0:
                continue
            c = make_contract(item, (item.min_float + item.max_float) / 2.0)
            if c is None:
                continue
            try:
                outs = C.build_outcomes(c, pools)
            except ValueError:
                continue        # 到顶了（该稀有度没有下一档池）→ 这条槽位走到尽头
            cost += p * c.cost
            for o in outs:
                iid = o.item.item_id
                items.setdefault(iid, o.item)
                w = p * o.probability
                v = value_outcome(o, book, fee_rate=fee_rate,
                                  open_fee_rate=open_fee_rate)
                if v.net is None:
                    continue
                rv = reuse_value(o, book, pools)
                if rv > v.net * reuse_margin:
                    reuse_mass += w
                    next_dist[iid] = next_dist.get(iid, 0.0) + w
                else:
                    revenue += w * v.net
        out_rounds.append(ReuseRound(t=t, output_dist=dict(next_dist),
                                     expected_cost=cost, expected_revenue=revenue,
                                     reuse_mass=reuse_mass))
        total_cost += cost
        total_revenue += revenue
        if not next_dist or sum(next_dist.values()) < 1e-12:
            break                       # 没有可复用的了，链自然终止
        s = sum(next_dist.values())
        dist = {k: v / s for k, v in next_dist.items()}

    return ReuseChainResult(rounds=out_rounds, total_cost=total_cost,
                            total_revenue=total_revenue)


__all__ = [
    "DEFAULT_WEIGHTS",
    "DIRTY_COOLDOWN_DAYS",
    "FIVE_TO_ONE_COOLDOWN_DAYS",
    "Evaluation",
    "Horizon",
    "ReuseChainResult",
    "ReuseRound",
    "ScoreWeights",
    "WeightFit",
    "best_recipe",
    "drawdown_of",
    "evaluate",
    "fit_weights",
    "output_cooldown_days",
    "pearson",
    "reuse_chain",
    "reuse_value",
    "spearman",
]
