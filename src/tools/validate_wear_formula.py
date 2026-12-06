r"""用**真实汰换结果**校验产物磨损公式（底层定义 §4.2 / §4.4）。

概率公式已经验过了（§10，25/25 一致）。剩下的关键规则是**磨损投影**：

    output_wear = target_min + avg × (target_max − target_min)
    avg = (1/N) Σ (wear_i − min_i) / (max_i − min_i)

这条要验，必须有"一批真实材料 + 它们的真实磨损 + 真正的产出"。
采购清单里已经记了每件材料的磨损（见 `ledger_md` 的说明），所以只差产出。

**这次要顺带判定一个还没证实的假设：公式里的 `min`/`max` 到底是"整款皮肤的区间"
还是"该磨损档位的区间"？** 两者差别很大。例如某款皮肤整体跨度 [0.00, 0.80]、
你买的是久经沙场档 [0.15, 0.38]：

* 按**整款区间**归一化：0.20 → (0.20−0.00)/0.80 = 0.25
* 按**档位区间**归一化：0.20 → (0.20−0.15)/0.23 = 0.2174

买入成本差一点，产物磨损就会差一截。所以工具把四种组合全算出来
（材料侧 × 目标侧，各自可选整款 / 档位），用实测产出判定哪一种是真规则。

CSQAQ 的 `info/good` 给的是**档位区间**（实测确认），所以"整款区间"要把同款
各档位取并集 —— 这也是跨源对齐时最容易搞错的一步。

用法：

    # 只算材料侧（不需要产出，先把两单的材料区间取回来）
    python src\tools\validate_wear_formula.py --list lists\buy_list_<时间>_<配方id>.md

    # 有产出之后：判定公式
    python src\tools\validate_wear_formula.py ^
           --list lists\buy_list_<时间>_<配方id>.md ^
           --observed "MP9 | 沙漠虚线 (久经沙场)" --observed-float 0.2478912

    # 不联网（只用缓存；缓存由上一次运行写在 tmp/csqaq_cache.json）
    python src\tools\validate_wear_formula.py --list ... --offline
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

_PKG = Path(__file__).resolve().parent.parent
_SRC = _PKG
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from adapters.csqaq import CsqaqClient, CsqaqError        # noqa: E402
# 名字匹配的纯逻辑统一放在 catalog/names.py（跨源的三个坑都记在那儿，且有测试）
from catalog.names import (                              # noqa: E402
    core_parts as _core_parts,
    is_souvenir as want_sv_of,
    num_or_none as _num,
    plain_name,
    weapon_matches as _weapon_ok,
)
from store.ledger_md import (ListedMaterial, PurchaseList,     # noqa: E402
                                  read_purchase_list, split_wear_suffix)

CACHE_PATH = _PKG.parent / "tmp" / "csqaq_cache.json"

# 档位 → 全局阈值（与 domain/wear.py 同一套，这里只用于按名字判档位）
TIER_BOUNDS = {
    "崭新出厂": (0.00, 0.07), "略有磨损": (0.07, 0.15), "久经沙场": (0.15, 0.38),
    "破损不堪": (0.38, 0.45), "战痕累累": (0.45, 1.00),
}

# ---------------------------------------------------------------------------
# 解析器**已合并**：`Variant` / `ResolvedSkin` / 匹配规则 / 磁盘缓存现在只有一份，
# 在 `catalog/resolve.py`。这三样原来在项目里各有一份实现（这里、catalog/resolve、
# 以及工具里零散的匹配），改匹配规则时必然漏改一处 —— 实测踩过：
# "磨损档位被当成同一件"就是因为两份匹配规则不一致。
# ---------------------------------------------------------------------------
from catalog.resolve import (                          # noqa: E402
    CachedResolver,
    ResolvedSkin,
    Variant,
)


class Resolver(CachedResolver):
    """本工具用的解析器：实现全在 `catalog.resolve.CachedResolver`。"""

    def __init__(self, client, *, offline: bool = False, log=print):
        super().__init__(client, cache_path=CACHE_PATH, offline=offline, log=log)


# ------------------------------------------------------------------ 纯计算

def normalize(wear: float, lo: float, hi: float) -> float:
    span = hi - lo
    if span <= 0:
        return 0.0
    return min(1.0, max(0.0, (wear - lo) / span))


def avg_norm(wears: list[float],
             ranges: list[tuple[float, float] | None]) -> float | None:
    """`avg = Σ norm_i / N`。任一材料缺区间 → 返回 None（不猜）。"""
    if not wears or len(wears) != len(ranges):
        return None
    total = 0.0
    for w, r in zip(wears, ranges):
        if r is None:
            return None
        total += normalize(w, r[0], r[1])
    return total / len(wears)


def predict_output_wear(avg: float | None,
                        target_range: tuple[float, float] | None
                        ) -> float | None:
    if avg is None or target_range is None:
        return None
    lo, hi = target_range
    return lo + avg * (hi - lo)


def analyze(materials: list[ListedMaterial],
            resolved: dict[str, ResolvedSkin]) -> dict:
    """先算**材料侧**的两种平均归一化值（目标侧由 `predictions` 逐个候选算）。"""
    wears: list[float] = []
    r_variant: list[tuple[float, float] | None] = []
    r_finish: list[tuple[float, float] | None] = []
    for m in materials:
        rs = resolved.get(m.cn)
        for w in m.wears:
            wears.append(w)
            r_variant.append(rs.variant_range if rs else None)
            r_finish.append(rs.finish_range if rs else None)
    out: dict = {"wears": wears, "count": len(wears)}
    for mat_name, mat_ranges in (("档位", r_variant), ("整款", r_finish)):
        out[f"avg_{mat_name}"] = avg_norm(wears, mat_ranges)
    return out


def predictions(avgs: dict, target: ResolvedSkin
                ) -> dict[tuple[str, str], float | None]:
    """四种组合（材料侧 档位/整款 × 目标侧 档位/整款）各自的预测产出磨损。"""
    out: dict[tuple[str, str], float | None] = {}
    for mat_name in ("档位", "整款"):
        a = avgs.get(f"avg_{mat_name}")
        for tgt_name, rng in (("档位", target.variant_range),
                              ("整款", target.finish_range)):
            out[(mat_name, tgt_name)] = predict_output_wear(a, rng)
    return out


def _fmt(v, digits: int = 10) -> str:
    return "—" if v is None else f"{v:.{digits}f}"


def main() -> int:
    ap = argparse.ArgumentParser(description="用真实汰换结果校验产物磨损公式")
    ap.add_argument("--list", action="append", required=True, type=Path,
                    help="采购清单路径（可多次）")
    ap.add_argument("--observed", action="append", default=None,
                    help="实际产出的中文名（可多次，与 --observed-float 一一对应）")
    ap.add_argument("--observed-float", action="append", type=float, default=None,
                    help="实际产出的磨损值（可多次）")
    ap.add_argument("--offline", action="store_true", help="不联网，只用缓存")
    ap.add_argument("--interval", type=float, default=2.5, help="接口间隔（秒）")
    args = ap.parse_args()

    client = None if args.offline else CsqaqClient(interval=args.interval, log=print)
    resolver = Resolver(client, offline=args.offline)

    lists: list[PurchaseList] = [read_purchase_list(p) for p in args.list]
    targets: list[tuple[str, float, ResolvedSkin]] = []
    for name, fl in zip(args.observed or [], args.observed_float or []):
        print(f"解析产出：{name}")
        t = resolver.resolve(name)
        print(f"  整款区间 {t.finish_range}　档位区间 {t.variant_range}　{t.note}")
        targets.append((name, fl, t))

    for pl in lists:
        print()
        print(f"—— {pl.path.name}　{pl.title}")
        print(f"   生成 {pl.generated_at}　配方 id {pl.detail_id}　"
              f"实付 ¥{pl.total if pl.total is not None else '—'}"
              f"　材料 {pl.material_count} 件")
        resolved: dict[str, ResolvedSkin] = {}
        for m in pl.materials:
            rs = resolver.resolve(m.cn)
            resolved[m.cn] = rs
            span = m.wear_span
            span_text = f"{_fmt(span[0])}~{_fmt(span[1])}" if span else "—"
            print(f"   · {m.cn}　×{len(m.rows)}　"
                  f"磨损 {span_text}")
            detail = "、".join(f"{v.wear_tier}:{v.lo}~{v.hi}" for v in rs.variants)
            print(f"       整款区间 {rs.finish_range}　档位区间 {rs.variant_range}"
                  f"　（{len(rs.variants)} 个变体：{detail}）"
                  f"{' ' + rs.note if rs.note else ''}")
        res = analyze(pl.materials, resolved)
        print(f"   合计 {res['count']} 件："
              f"avg(档位区间)={_fmt(res['avg_档位'], 8)}　"
              f"avg(整款区间)={_fmt(res['avg_整款'], 8)}")
        if not targets:
            print("   （还没给产出：加上 --observed \"产物名\" --observed-float 0.xxxx "
                  "就能判定公式）")
            continue
        for name, obs, tgt in targets:
            print(f"   候选产出「{name}」实测磨损 = {_fmt(obs)}")
            # 先反推：公式"要求"的材料平均归一化值是多少（与材料侧实算值直接对照）
            for tgt_name, rng in (("档位", tgt.variant_range), ("整款", tgt.finish_range)):
                if rng is None or rng[1] <= rng[0]:
                    continue
                need = (obs - rng[0]) / (rng[1] - rng[0])
                for mat_name in ("档位", "整款"):
                    a = res.get(f"avg_{mat_name}")
                    if a is None:
                        continue
                    gap = need - a
                    mark = "  ← 对上了" if abs(gap) < 1e-6 else ""
                    print(f"     目标{tgt_name}区间 {rng} → 公式要求 avg={need:.8f}；"
                          f"材料{mat_name}实算 avg={a:.8f}　差 {gap:+.8f}{mark}")
                # 反查：若只差在"某一件材料实际磨损与清单不符"，那件要差多少
                a_fin = res.get("avg_整款")
                if tgt_name == "整款" and a_fin is not None:
                    gap = need - a_fin
                    n = res.get("count") or 0
                    if abs(gap) > 1e-6 and n:
                        print("     反查（按整款区间口径）：若只有一件材料被换过，"
                              "它的实际磨损应比清单记录：")
                        for m in pl.materials:
                            rs = resolved.get(m.cn)
                            fr = rs.finish_range if rs else None
                            if not fr or fr[1] <= fr[0]:
                                continue
                            delta = gap * n * (fr[1] - fr[0])
                            print(f"       · {m.cn}　差 {delta:+.6f}（整款区间宽 "
                                  f"{fr[1] - fr[0]:.4f}）")
            for key, pred in predictions(res, tgt).items():
                if pred is None:
                    print(f"     材料{key[0]} / 目标{key[1]}：算不出（缺区间）")
                    continue
                err = pred - obs
                flag = "  ← 吻合" if abs(err) < 1e-6 else ""
                print(f"     材料{key[0]} / 目标{key[1]}：{_fmt(pred)}"
                      f"　误差 {err:+.10f}{flag}")
    print()
    print(f"缓存：{CACHE_PATH}（重跑会复用，不打重复接口）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
