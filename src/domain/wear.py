"""磨损：档位判定、归一化、以及**配方的产物磨损分布**。

底层定义 §1.3 / §3.2 / §3.3 / §6.2 / §6.9 的实现。

两个必须说清的点：

1. **产物磨损不是随机的。** 给定 10 件具体材料，`avg_norm` 是确定的，
   产物磨损 = `targetMin + avg_norm × (targetMax − targetMin)`（目标物品自己的区间）。
   所以"分布"从哪来？两个真实的不确定源：
     a) **抽到哪件产物**——每件产物的 `[minWear, maxWear]` 不同，同一个
        `avg_norm` 会投影出不同的磨损值；
     b) **最终买到的材料磨损是多少**——规划时只知道配方给的 `bin_lo`/`bin_hi`，
        实际能买到的那 N 件在区间内落在哪里，要到买了才知道。
   把材料磨损视为各自区间上的均匀分布，再线性组合，就得到 `avg_norm` 的
   **精确分布**（n 个不同支撑上的均匀分布之和）。这不是近似。

2. **档位判定用全局阈值，与物品自身区间是两件独立的事**（§6.2）：
   先要求 `wear ∈ [minWear, maxWear]`，再用全局阈值判档位。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from .enums import WearQuality

# 精度（§6.1）：0.0699 是 FN、0.070001 是 MW，边界必须精确。
EPS = 1e-9

# 全局磨损品质阈值（§1.3）。半开区间 [lo, hi)，最后一档闭合。
WEAR_QUALITY_BOUNDS: tuple[tuple[WearQuality, float, float], ...] = (
    (WearQuality.FN, 0.00, 0.07),
    (WearQuality.MW, 0.07, 0.15),
    (WearQuality.FT, 0.15, 0.38),
    (WearQuality.WW, 0.38, 0.45),
    (WearQuality.BS, 0.45, 1.00),
)

# 展示用阈值（上界，闭区间），和判定用的半开区间分开，避免两处口径漂移。
WEAR_TIER_ZH: tuple[tuple[float, str], ...] = (
    (0.07, "崭新出厂"),
    (0.15, "略有磨损"),
    (0.38, "久经沙场"),
    (0.45, "破损不堪"),
    (1.01, "战痕累累"),
)


def wear_quality(wear: float) -> WearQuality:
    """按全局阈值判定磨损档位。`0.07` 精确等于属于 MW，不属于 FN（§1.3）。"""
    w = float(wear)
    for q, lo, hi in WEAR_QUALITY_BOUNDS[:-1]:
        if lo - EPS <= w < hi - EPS:
            return q
    return WearQuality.BS


def wear_quality_zh(wear: float) -> str:
    """给人看的档位名。"""
    for upper, name in WEAR_TIER_ZH:
        if float(wear) < upper:
            return name
    return "-"


def normalize(wear: float, min_wear: float, max_wear: float) -> float:
    """归一化磨损 `(wear − minWear) / (maxWear − minWear)`，夹到 [0, 1]。

    §6.9：`maxWear == minWear`（该饰品只有一个磨损值）必须特判，否则除零。
    """
    span = float(max_wear) - float(min_wear)
    if span <= EPS:
        return 0.0
    return min(1.0, max(0.0, (float(wear) - float(min_wear)) / span))


def contract_avg_norm(
    pairs: Sequence[tuple[float, float, float]],
) -> float:
    """一批材料的归一化磨损平均：`Σ (wear_i − min_i) / (max_i − min_i) / n`。

    §6 注意：**除以 n，不是乘以 n**（早期的图里"+10"是笔误）。
    """
    if not pairs:
        return 0.0
    return sum(normalize(w, lo, hi) for w, lo, hi in pairs) / len(pairs)


def project_wear(avg_norm: float, target_min: float, target_max: float) -> float:
    """把 `avg_norm` 投影到目标物品的磨损区间上（§3.2 / §3.3）。"""
    return (float(target_min)
            + float(avg_norm) * (float(target_max) - float(target_min)))


# ------------------------------------------------------- 产物磨损分布（精确卷积）

@dataclass(frozen=True)
class Uniform:
    """一个材料归一化磨损的支撑区间。材料磨损未知时按均匀分布建模。"""

    lo: float
    hi: float

    def __post_init__(self) -> None:
        if self.hi < self.lo:
            raise ValueError(f"区间反了：lo={self.lo} hi={self.hi}")

    @property
    def width(self) -> float:
        return self.hi - self.lo


def bins_to_uniforms(
    entries: Sequence[tuple[float, float, float, float]],
) -> list[Uniform]:
    """`(bin_lo, bin_hi, item_min_float, item_max_float)` → 归一化支撑区间。

    规划阶段能拿到的就是这些：配方说"买磨损落在 bin 区间里的"，
    而 `item_min/max_float` 是该皮肤自己的区间（归一化的分母）。
    """
    out: list[Uniform] = []
    for bin_lo, bin_hi, item_min, item_max in entries:
        lo = normalize(bin_lo, item_min, item_max)
        hi = normalize(bin_hi, item_min, item_max)
        if hi < lo:
            lo, hi = hi, lo
        out.append(Uniform(lo, hi))
    return out


def _convolve(a: Sequence[float], b: Sequence[float]) -> list[float]:
    """两个（等宽网格上的）离散分布的卷积。"""
    out = [0.0] * (len(a) + len(b) - 1)
    for i, ai in enumerate(a):
        if ai == 0.0:
            continue
        for j, bj in enumerate(b):
            if bj:
                out[i + j] += ai * bj
    return out


@dataclass(frozen=True)
class Density:
    """等宽网格上的离散分布：`mass[k]` 是格子 `k` 的概率，**格子中心**在
    `start + (k + ½)·cell`。

    为什么把语义定在"格心"：`start + k·cell`（左边界）会让每个材料少算半格，
    10 件材料累计偏 `(n−1)·cell/2`——格子细的时候看不出来，**格子粗、
    产物又正好压在档位分界上时**，档位概率就会偏几个百分点（实测：材料区间宽
    0.10、落在 0.15 分界上时，本应各 50%，用左边界会算成 56/44）。
    取价是按档位质量加权的，这几个百分点会直接进收益里，所以这里必须用格心。
    """

    mass: tuple[float, ...]
    start: float
    cell: float

    def mean(self) -> float:
        # 格心 = start + (k + ½)·cell
        return self.start + (sum(k * m for k, m in enumerate(self.mass)) + 0.5) * self.cell

    def quantile(self, q: float) -> float:
        """分位数（取该分位落在的格子的**格心**）。"""
        target = min(1.0, max(0.0, float(q)))
        acc = 0.0
        for k, m in enumerate(self.mass):
            acc += m
            if acc >= target:
                return self.start + (k + 0.5) * self.cell
        return self.start + (max(0, len(self.mass) - 1) + 0.5) * self.cell

    def total(self) -> float:
        return sum(self.mass)


def avg_norm_distribution(
    uniforms: Sequence[Uniform], *, bins_per_material: int = 32,
) -> Density:
    """`avg_norm = Σ X_i / n` 的分布，`X_i ~ U(lo_i, hi_i)` 互相独立。

    做法：把每个区间先缩小 `n` 倍（等价于最后除以 n），再逐项卷积。
    即 `Σ (lo_i + U(0, w_i)) / n = Σ lo_i / n + Σ U(0, w_i / n)`。

    这正是产物磨损不确定性的**精确来源**：不是"磨损随机"，而是"买到的材料
    具体落在区间内哪一点"未知（外加抽到哪件产物）。

    返回的 `Density.start` 已经**对齐到格心语义**：第 k 格代表的值是
    `start + (k + ½)·cell`。卷积出来的支撑比真实支撑窄 `(n−1)·cell`
    （离散化的固有代价），所以起点要补 `(n−1)·cell/2`，
    否则整条分布会整体左移、均价偏低（见 `Density` 的说明）。
    """
    n = len(uniforms)
    if n == 0:
        raise ValueError("没有材料，算不了平均磨损")
    scaled = [Uniform(u.lo / n, u.hi / n) for u in uniforms]
    shift = sum(u.lo for u in scaled)          # 各区间下界之和（含退化项）
    widths = [u.width for u in scaled if u.width > EPS]
    if not widths:
        return Density((1.0,), shift, 0.0)     # 全部退化成确定值
    cell = max(widths) / bins_per_material
    if cell <= EPS:
        return Density((1.0,), shift, 0.0)

    shape: list[float] | None = None
    used = 0                                    # 真正参与卷积的材料件数
    for u in scaled:
        if u.width <= EPS:
            continue                            # 退化项：贡献已计入 shift
        used += 1
        ncells = max(1, int(round(u.width / cell)))
        block = [1.0 / ncells] * ncells         # 均匀分布：每格等概率
        shape = block if shape is None else _convolve(shape, block)
    if shape is None:
        return Density((1.0,), shift, 0.0)
    return Density(tuple(shape), shift + max(0, used - 1) * cell / 2.0, cell)


@dataclass(frozen=True)
class WearForecast:
    """一件候选产物的磨损预测。"""

    mean: float
    p10: float
    p90: float
    quality_mass: dict[WearQuality, float]   # 各档位的概率质量，和为 1

    def mass_of(self, q: WearQuality) -> float:
        return self.quality_mass.get(q, 0.0)

    @property
    def dominant(self) -> WearQuality:
        return max(self.quality_mass.items(), key=lambda kv: kv[1])[0]


def forecast_output_wear(
    uniforms: Sequence[Uniform],
    *,
    target_min: float,
    target_max: float,
    bins_per_material: int = 32,
) -> WearForecast:
    """预测产物磨损的分布（§3.2 / §3.3 的产出端）。

    `target_min` / `target_max` 是**这件候选产物自己**的磨损区间 —— 同一批材料
    对不同的候选产物会投影出不同的磨损值，这就是"分布"的第一个来源。
    """
    d = avg_norm_distribution(uniforms, bins_per_material=bins_per_material)
    span = float(target_max) - float(target_min)

    def proj(x: float) -> float:
        return float(target_min) + x * span

    mean, p10, p90 = proj(d.mean()), proj(d.quantile(0.10)), proj(d.quantile(0.90))
    mass: dict[WearQuality, float] = {q: 0.0 for q in WearQuality}
    for k, m in enumerate(d.mass):
        if not m:
            continue
        # 用格心代表该格，判定它落在哪个磨损档位
        mass[wear_quality(proj(d.start + (k + 0.5) * d.cell))] += m
    total = sum(mass.values()) or 1.0
    return WearForecast(mean=mean, p10=p10, p90=p90,
                        quality_mass={q: m / total for q, m in mass.items()})
