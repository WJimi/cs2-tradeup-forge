"""柱面坐标可视化（底层定义 §2.2 / §3.1），含 §8 两条 TODO 的最终解。

* 高度 `z`  = 稀有度层级
* 角度 `θ`  = 全局磨损值（不是归一化磨损）
* 半径 `r`  = 价格映射

**TODO 1「同角度同半径点的最终去重叠策略」→ 确定性抖动。**
随机抖动会让同一份数据每次画出不同的图，无法复核。这里改用黄金角
（`360° / φ² ≈ 137.5077°`）做**确定性**散开：同一批点永远得到同一张图，
而且相邻点不会重新聚成一条线。重合点按"第几个"决定偏移量，因此可复现。

**TODO 2「价格半径映射函数 f_price 的最终形式」→ 分位数映射（保留对数选项）。**
价格分布极偏（廉价皮肤几毛、刀几千元），线性映射会把所有点挤在圆心。
分位数映射对异常值稳健，且保证视觉上"点占的面积"正比于"物品数量"。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .enums import Rarity

# 稀有度 → 高度。刀/手套与违禁物放在最高两层（§1.1）
Z_BY_RARITY: dict[Rarity, float] = {
    Rarity.CONSUMER: 0.0,
    Rarity.INDUSTRIAL: 1.0,
    Rarity.MIL_SPEC: 2.0,
    Rarity.RESTRICTED: 3.0,
    Rarity.CLASSIFIED: 4.0,
    Rarity.COVERT: 5.0,
    Rarity.EXCEEDINGLY_RARE: 6.0,
    Rarity.CONTRABAND: 6.5,
}

# 留一个缺口，避免 wear=0 与 wear=1 在视觉上重合（§2.2）
THETA_GAP = 0.02
# 黄金角 ≈ 137.5077°，即 2π(1 − 1/φ)；确定性散开用（同一输入永远同一张图）
GOLDEN_ANGLE = math.pi * (3.0 - math.sqrt(5.0))


def theta_of(wear: float, *, gap: float = THETA_GAP) -> float:
    """`θ = 2π·(1 − gap)·wear`。角度用**全局** wear，不是归一化磨损（§2.2）。"""
    w = min(1.0, max(0.0, float(wear)))
    return (2.0 * math.pi - gap) * w


@dataclass
class PriceRadius:
    """价格 → 半径的分位数映射（TODO 2 的最终形式）。"""

    r_min: float = 1.0
    r_max: float = 6.0
    log_scale: bool = False
    _sorted: tuple[float, ...] = ()

    def fit(self, prices) -> PriceRadius:
        vals = sorted(float(p) for p in prices if float(p) > 0)
        if self.log_scale:
            vals = [math.log(v) for v in vals]
        self._sorted = tuple(vals)
        return self

    def map(self, price: float) -> float:
        """分位数 → 半径：`r = r_min + (r_max − r_min)·Q(price)`。"""
        if not self._sorted:
            return self.r_min
        v = float(price)
        if self.log_scale and v > 0:
            v = math.log(v)
        n = len(self._sorted)
        # 二分找排名（等价于经验分布函数）
        lo, hi = 0, n
        while lo < hi:
            mid = (lo + hi) // 2
            if self._sorted[mid] <= v:
                lo = mid + 1
            else:
                hi = mid
        q = lo / n
        return self.r_min + (self.r_max - self.r_min) * q


@dataclass(frozen=True)
class Point3D:
    """柱面坐标下的一个饰品变体（或一个合同节点）。"""

    key: str
    z: float
    theta: float
    r: float
    price: float = 0.0
    label: str = ""
    special: bool = False


def deoverlap(
    points: list[Point3D],
    *,
    theta_tol: float = 1e-6,
    r_tol: float = 1e-6,
) -> list[Point3D]:
    """TODO 1 的最终解：**确定性**黄金角抖动。

    同一 `(θ, r)` 桶里的第 k 个点偏移 `k·黄金角`（角度）与 `k·小步长`（半径）。
    顺序由输入顺序决定，所以同一份数据每次得到完全相同的图 —— 可视化要能复核。
    """
    buckets: dict[tuple[int, int], int] = {}
    out: list[Point3D] = []
    r_step = max(0.02, (max((p.r for p in points), default=1.0)) * 0.02)
    for p in points:
        bkey = (int(round(p.theta / theta_tol)) if theta_tol else 0,
                int(round(p.r / max(r_tol, 1e-9))))
        k = buckets.get(bkey, 0)
        buckets[bkey] = k + 1
        if k == 0:
            out.append(p)
            continue
        out.append(Point3D(
            key=p.key, z=p.z,
            theta=p.theta + k * GOLDEN_ANGLE,
            r=p.r + k * r_step,
            price=p.price, label=p.label, special=p.special))
    return out


def cartesian(p: Point3D) -> tuple[float, float, float]:
    """柱面 → 直角坐标，直接喂给画图库。"""
    return (p.r * math.cos(p.theta), p.r * math.sin(p.theta), p.z)


__all__ = [
    "GOLDEN_ANGLE",
    "THETA_GAP",
    "Z_BY_RARITY",
    "Point3D",
    "PriceRadius",
    "cartesian",
    "deoverlap",
    "theta_of",
]
