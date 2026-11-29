r"""给界面用的"产物磨损预判"：本地算出来的均值 / 分位 / 最可能档位。

为什么做一个单独的门面函数：`shell.py` 里原来只能显示配方站给的
`expected_wear`（一个代表值 + 档位），而底层定义 §4.4 明确说产物磨损是**分布**。
这里把分布算出来给界面用 —— 这是重构到目前**用户能直接看到**的第一处变化。

覆盖不到就不给结论（返回 `None`），由界面写"未覆盖"，不拿代表值冒充。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from catalog.names import core_parts
from domain.wear import (bins_to_uniforms, contract_avg_norm,
                           forecast_output_wear, wear_quality_zh)
from domain.wear import Uniform

DATA = Path(__file__).resolve().parent.parent / "data"


@dataclass
class WearOutlook:
    """一份配方的产物磨损预判。"""

    skin: str                 # 概率最高的那件产物
    probability: float
    wear_mean: float
    wear_p10: float
    wear_p90: float
    dominant: str             # 最可能落在哪个磨损档位（中文）
    covered: int              # 有多少件产物用上了可信区间
    total: int                # 共有多少件产物
    avg_norm: float
    source: str = "本地"

    @property
    def covered_all(self) -> bool:
        return self.covered == self.total

    def line(self) -> str:
        """界面里那一行（短、可直接 print）。"""
        tail = "" if self.covered_all else f"（{self.covered}/{self.total} 件有可信区间）"
        return (f"{self.skin}　均值 {self.wear_mean:.4f}"
                f"（p10 {self.wear_p10:.4f} ~ p90 {self.wear_p90:.4f}）"
                f"　最可能档位 {self.dominant}{tail}")


def _trusted_ranges() -> dict[tuple, tuple[float, float]]:
    """可信的皮肤整款区间：`(武器, 皮肤) → (lo, hi)`。未校正的不进这里。"""
    ranges = json.loads((DATA / "float_ranges.json").read_text(encoding="utf-8")) \
        if (DATA / "float_ranges.json").is_file() else {}
    sources = json.loads((DATA / "range_sources.json").read_text(encoding="utf-8")) \
        if (DATA / "range_sources.json").is_file() else {}
    out: dict[tuple, tuple[float, float]] = {}
    for gid, rng in ranges.items():
        meta = sources.get(gid) or {}
        if not meta.get("trusted") or not meta.get("finish"):
            continue
        key = core_parts(str(meta["finish"]))
        out[(key[0], key[1])] = (float(rng[0]), float(rng[1]))
    return out


def trusted_ranges() -> dict[tuple, tuple[float, float]]:
    """`_trusted_ranges` 的公开别名：给别的服务层模块复用，避免两份实现。"""
    return _trusted_ranges()


def input_uniforms(recipe: dict, *,
                   band_span: tuple[float, float] | None = None
                   ) -> tuple[list[Uniform], float] | None:
    """配方的材料 → `(每个**单位**的归一化磨损区间, 代表磨损的平均归一化值)`。

    **必须按件展开，不能按行**：`inputs` 里一行带 `count`（`9 + 1` 很常见），
    平均磨损的分母是**10 件**，不是"几行"。这里踩过一次：
    9 件 0.165 + 1 件 0.283 应该是 0.177，按两行平均会算成 0.224 ——
    产物磨损直接跨到下一档，整个档位判定都跟着错。

    `band_span` 是"实际买到的货在买入窗口里的相对位置分位区间"（默认从账本逐档位量）。
    传 `None` 时用 `services/calibration.band_position()`：按最低价买到的货集中在
    窗口上沿，用窗口中点会把产物整批高估一档（2026-11-17 真实事故）。

    任一材料缺区间/缺区间端点 → 返回 `None`（不猜，见底层定义 §6.9）。
    """
    from catalog.candidates import forecast_band
    from services.calibration import band_position

    if band_span is None:
        band_span = band_position().span_of(_tier_of_recipe(recipe))
    entries: list[tuple[float, float, float, float]] = []
    pairs: list[tuple[float, float, float]] = []
    for m in recipe.get("inputs") or []:
        lo, hi = m.get("min_float"), m.get("max_float")
        if lo is None or hi is None or float(hi) <= float(lo):
            return None
        b_lo, b_hi = m.get("bin_lo"), m.get("bin_hi")
        if b_lo is None or b_hi is None:
            b_lo = b_hi = m.get("wear")
        if b_lo is None or b_hi is None:
            return None
        b_lo, b_hi = forecast_band(float(b_lo), float(b_hi), band_span)
        count = int(m.get("count") or 1)
        for _ in range(max(1, count)):
            entries.append((float(b_lo), float(b_hi), float(lo), float(hi)))
            pairs.append((float(m.get("wear") or b_lo), float(lo), float(hi)))
    if not entries:
        return None
    return bins_to_uniforms(entries), contract_avg_norm(pairs)


def wear_outlook(recipe: dict, *, probabilities: list[float] | None = None
                 ) -> WearOutlook | None:
    """算一份配方的产物磨损预判。材料区间不全或产物区间不可信 → `None`。"""
    inputs = recipe.get("inputs") or []
    outputs = recipe.get("outputs") or []
    if not inputs or not outputs:
        return None
    mats = input_uniforms(recipe)
    if mats is None:
        return None                      # 材料区间不全 → 算不了（不猜）
    uniforms, avg = mats
    probs = probabilities or [float(o.get("probability") or 0.0) for o in outputs]
    ranges = _trusted_ranges()
    best: WearOutlook | None = None
    covered = 0
    for o, p in zip(outputs, probs):
        key = core_parts(str(o.get("cn") or o.get("name") or ""))
        rng = ranges.get((key[0], key[1]))
        if rng is None:
            continue
        covered += 1
        if best is None or p > best.probability:
            fc = forecast_output_wear(uniforms, target_min=rng[0], target_max=rng[1])
            best = WearOutlook(skin=str(o.get("cn") or o.get("name") or ""),
                               probability=p, wear_mean=fc.mean, wear_p10=fc.p10,
                               wear_p90=fc.p90, dominant=wear_quality_zh(fc.mean),
                               covered=0, total=len(outputs), avg_norm=avg)
    if best is None:
        return None
    best.covered = covered
    return best


def _tier_of_recipe(recipe: dict):
    """这份配方的买入档位（取第一条材料的 bin 中点反推）。"""
    for m in recipe.get("inputs") or []:
        lo, hi = m.get("bin_lo"), m.get("bin_hi")
        if lo is not None and hi is not None and float(hi) > float(lo):
            from domain.wear import wear_quality
            return wear_quality((float(lo) + float(hi)) / 2)
    return None


__all__ = ["WearOutlook", "input_uniforms", "trusted_ranges", "wear_outlook"]
