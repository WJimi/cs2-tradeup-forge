r"""校准系数：**把配方站的"成本"换成真实盘口的成本**。

为什么要它：配方站按自己那个价源算成本，而你要按 BUFF 的真实价格买。
直接用账本里同时有的"配方声称成本"和"实际合计"来量。当前快照
（2026-10-23，n=43）：

    真实 / 配方价：中位数 1.17，p25 1.04，p75 1.26，最大 2.00

这一个数字解释了两件一直没想通的事：

* **成本区间按配方价设、现金按真实成本卡** → 池子里全是"买不起"的；
* **保本率按配方价算天生乐观** → 落在两者之间的产物，实际全是从赚变亏。

用法（`smart.two_sided_screen` 就是照这个做的）：

    乐观端 = 配方价 × p25   —— 连它都超预算，就是**必然**超预算，可以放心剔
    悲观端 = 配方价 × p75   —— 连它都不赚钱，就是**乐观口径下也不赚**，可以放心剔
    中间那一带交给开浏览器实测（数据少时不要替人下结论）

样本不足（少于 `MIN_SAMPLES` 份）就用内置默认值，并把 `source` 标出来 ——
**不许拿一个假装精确的数**。
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from pathlib import Path

from domain.wear import wear_quality
from store.ledger_md import read_all_lists
from paths import LISTS

# 少于这么多份清单，就别拿自己的账本当校准依据
MIN_SAMPLES = 5
# 没有样本时的默认值（保守方向：比配方价贵两成）
DEFAULT = (1.20, 1.05, 1.30)


@dataclass(frozen=True)
class CostRatio:
    """真实成本 / 配方价 的三个分位。"""

    median: float
    p25: float
    p75: float
    n: int
    source: str = "账本"

    def optimistic(self, claimed: float) -> float:
        """乐观端（下界）：真实成本不太可能比它更低。"""
        return float(claimed) * self.p25

    def pessimistic(self, claimed: float) -> float:
        """悲观端（上界）：按账本里较贵的那四分之一估。"""
        return float(claimed) * self.p75

    def line(self) -> str:
        tail = "（样本不够，用默认值）" if self.source == "默认值" else ""
        return (f"真实成本 ≈ 配方价 × {self.median:.2f}"
                f"（{self.source} {self.n} 份：{self.p25:.2f}~{self.p75:.2f}）{tail}")


def _samples(lists_dir: Path | str | None = None) -> list[tuple[float, float]]:
    """账本里的 (配方声称成本, 真实/配方) 对；明显异常的记录不进校准。"""
    root = Path(lists_dir) if lists_dir else Path(__file__).resolve().parents[2] / "lists"
    out: list[tuple[float, float]] = []
    try:
        for pl in read_all_lists(root):
            if pl.claimed_cost and pl.claimed_cost > 0 and pl.total and pl.total > 0:
                ratio = float(pl.total) / float(pl.claimed_cost)
                if 0.5 <= ratio <= 4.0:
                    out.append((float(pl.claimed_cost), ratio))
    except OSError:
        return []
    return out


def _ratio(values: list[float], *, source: str = "账本") -> CostRatio:
    if len(values) < MIN_SAMPLES:
        med, p25, p75 = DEFAULT
        return CostRatio(median=med, p25=p25, p75=p75, n=len(values), source="默认值")
    q = statistics.quantiles(values, n=4)
    return CostRatio(median=statistics.median(values), p25=q[0], p75=q[2],
                     n=len(values), source=source)


def cost_ratio(lists_dir: Path | str | None = None) -> CostRatio:
    """从自己的采购清单里量出这个系数（量不出来就用默认值）。"""
    return _ratio([r for _cost, r in _samples(lists_dir)])


# ---------------------------------------------------------------- 买入档位位置
# 「按最低价买」买到的是档位里**哪一段**？这是预测产物磨损的关键常数：
# 档位 [0, 0.07] 的中点 0.035 与真实买到的 0.055 会让产物差出整整一档。
# 所以它和成本倍率一样，从账本里量，不许拍。
BAND_POS_MIN_SAMPLES = 30
BAND_POS_DEFAULT = 0.65          # 样本不足时的保守默认值（便宜货偏向区间上沿）


@dataclass(frozen=True)
class BandPosition:
    """买入磨损在档位里的相对位置（0 = 贴着下界，1 = 贴着上界）。

    `span` 是**逐档位**的 (p25, p75)：不同档位的货架结构不一样（崭新出厂档
    实测均值 0.65，久经沙场档 0.60），混成一个数会把崭新出厂档算得太乐观。
    `mean` 是逐档位均值，用于快速评估里的点估计。
    """

    position: float                                  # 全档位均值（兼容旧调用）
    span: dict[str, tuple[float, float]] = field(default_factory=dict)
    mean: dict[str, float] = field(default_factory=dict)
    n: int = 0
    source: str = ""

    def span_of(self, tier) -> tuple[float, float]:
        key = getattr(tier, "value", str(tier))
        return self.span.get(key, (0.3, 0.85))

    def mean_of(self, tier) -> float:
        key = getattr(tier, "value", str(tier))
        return self.mean.get(key, self.position)

    def line(self) -> str:
        parts = "，".join(f"{k} {v:.2f}" for k, v in sorted(self.mean.items()))
        return (f"买入档位位置 {self.position:.2f}（{parts or '—'}；n={self.n}，{self.source}）")


def _positions(lists_dir: Path | str | None = None) -> dict[str, list[float]]:
    """逐件材料算它落在买入窗口里的相对位置，按**买入档位**分组。"""
    out: dict[str, list[float]] = {}
    for pl in read_all_lists(Path(lists_dir) if lists_dir else LISTS):
        for m in pl.materials:
            if m.bin_lo is None or m.bin_hi is None or m.bin_hi <= m.bin_lo:
                continue
            tier = wear_quality((m.bin_lo + m.bin_hi) / 2).value
            span = m.bin_hi - m.bin_lo
            for w in m.wears:
                out.setdefault(tier, []).append(
                    min(1.0, max(0.0, (w - m.bin_lo) / span)))
    return out


def band_position(lists_dir: Path | str | None = None) -> BandPosition:
    """量出「按最低价买」在档位里的实际位置分布（样本不足退回默认值并标明）。"""
    by_tier = _positions(lists_dir)
    everything = [x for v in by_tier.values() for x in v]
    if len(everything) < BAND_POS_MIN_SAMPLES:
        d = BAND_POS_DEFAULT
        return BandPosition(d, {}, {}, len(everything), "默认值（样本不足）")
    # 单档样本少时分位数会跳（5 件就能决定 p25），所以：
    # 某档 ≥10 件才用它自己的分位；否则退回全档位的分位（更稳）。
    overall_q = statistics.quantiles(everything, n=4)
    overall_span = (overall_q[0], overall_q[2])
    overall_mean = statistics.mean(everything)
    span: dict[str, tuple[float, float]] = {}
    mean: dict[str, float] = {}
    for tier, vals in by_tier.items():
        if len(vals) >= 10:
            q = statistics.quantiles(vals, n=4)
            span[tier] = (q[0], q[2])
            mean[tier] = statistics.mean(vals)
        else:
            span[tier] = overall_span
            mean[tier] = overall_mean
    return BandPosition(overall_mean, span, mean,
                        len(everything), "本账本实测")


__all__ = ["BAND_POS_DEFAULT", "BandPosition", "DEFAULT", "MIN_SAMPLES",
           "CostRatio", "band_position", "cost_ratio"]
