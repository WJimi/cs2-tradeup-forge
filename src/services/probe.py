#!/usr/bin/env python3
"""只读探针：在**不写文件、不开浏览器**的前提下，量一下"采样放大"到底值不值。

回答四个数字：

    ① 这组采样预算能看到多少份（去重后）
    ② 头号概率的分布（多少份 ≥20% / ≥30% / ≥40%）
    ③ 按"估算真实成本 + BUFF 现价"算，多少份能过 k 的第一道门槛（平均赚 ≥¥1 且不亏）
    ④ 每走一格花多少时间（列表调用 / 详情调用 / 批量查价）

它**不改 filters.json**、不开浏览器、不下单。跑法（Windows）：

    python src\\services\\probe.py                    # 用 filters.json 里的现金/条件
    python src\\services\\probe.py --rows 96 --bands 3
    python src\\services\\probe.py --no-color

看什么：

  · 如果"独特配方数"只有现在的 1~2 倍，说明采样放大没意义；
  · 如果 ≥3 倍、而且"过门槛数"从 0 变成 1~3，说明值得做采样器；
  · 如果独特配方多了但过门槛仍是 0，那是市场没货，不是筛子的问题。
"""

from __future__ import annotations

import argparse
import sys
import time

from pathlib import Path
_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
from adapters import recipe_ids
from app import shell
from services import smart
import ui


def main() -> int:
    ap = argparse.ArgumentParser(description="只读探针：量采样面与过筛率")
    ap.add_argument("--rows", type=int, default=smart.SAMPLE_ROWS,
                    help=f"每轮采样目标（默认 {smart.SAMPLE_ROWS}）")
    ap.add_argument("--bands", type=int, default=smart.SAMPLE_BANDS,
                    help=f"成本分几档（默认 {smart.SAMPLE_BANDS}）")
    ap.add_argument("--price-limit", type=int, default=16,
                    help="按预测分取前几份去核产物价（默认 16；每份约 10 秒）")
    ap.add_argument("--no-color", action="store_true")
    args = ap.parse_args()
    if args.no_color:
        ui.set_color(False)

    conf = shell.load_conf()
    try:
        bal = float(conf.get("balance") or 0)
    except ValueError:
        bal = 0.0
    try:
        per_item = float(conf.get("cost_max") or 0) or 20.0
    except ValueError:
        per_item = 20.0
    # 现金就是当前可用于购买的余额；不再折算成"平均每天额度"。
    pack_budget = bal if bal > 0 else per_item
    try:
        fee = float(conf.get("fee") or 0)
    except ValueError:
        fee = 0.0
    try:
        min_head = float(conf.get("head_prob_min") or 0) / 100
    except ValueError:
        min_head = 0.0

    # 和 k 用同一套"买得起"估算：现金 ÷ 成本偏差的 p75
    try:
        from services import cost_ratio

        ratio = cost_ratio()
        p75 = ratio.p75
        ratio_line = ratio.line()
    except Exception:                                   # noqa: BLE001
        p75, ratio_line = 1.26, "校准不可用，按 1.26 估"
    pool_max = pack_budget / p75 if p75 else pack_budget

    token = recipe_ids.resolve_token(None)
    print()
    print(ui.bold("采样探针") + ui.dim("　（只读：不写文件、不开浏览器）"))
    print(f"  现金 {ui.money(bal)}　单份目标 {ui.money(per_item)}"
          f"　可用 {ui.money(pack_budget)}　配方价上限 {ui.money(pool_max)}")
    print(ui.dim(f"  {ratio_line}　采样 {args.rows} 份 / {args.bands} 个成本档 / "
                 f"{len(smart.SAMPLE_SORTS)} 种排序"))

    t0 = time.time()
    _plans, scored, version = smart.discover(
        token, pack_budget, pool=args.rows, shortlist=1, pool_max=pool_max,
        bands=args.bands, sorts=smart.SAMPLE_SORTS, plan=False)
    t_discover = time.time() - t0
    if not scored:
        print(ui.yellow("\n一份都没采到——检查令牌/条件/网络。"))
        return 1

    # 用"配方价 × 校准系数"估真实成本，再把**预判分最高的前 N 份**的产物
    # 按 BUFF 现价重算一遍（全量核价太慢：每份约 8 个产物、每个 1.2 秒）。
    # 这是"乐观子样本"：如果连最能打的前 N 份都过不了，后面就没必要看。
    picked = sorted(scored, key=lambda s: -s["pre"])[:max(1, args.price_limit)]
    results, plans = [], []
    for s in picked:
        rid = int(s["row"]["detail_id"])
        est = float(s["recipe"].get("cost") or 0) * p75
        plans.append({"id": rid, "title": s["row"].get("display_title"),
                      "recipe": s["recipe"]})
        results.append({"id": rid, "title": s["row"].get("display_title"),
                        "complete": True, "error": None, "real_cost": est,
                        "theory_cost": float(s["recipe"].get("cost") or 0),
                        "materials": []})

    t1 = time.time()
    try:
        smart.attach_buff_prices(results, plans, token, fee)
    except SystemExit as e:
        print(ui.red(f"\n批量核价失败：{str(e).splitlines()[0][:80]}"))
        return 1
    t_price = time.time() - t1

    def head_of(r: dict) -> float | None:
        b = r.get("buff") or {}
        return b.get("head_prob")

    def profit_of(r: dict) -> float | None:
        b = r.get("buff") or {}
        ev = b.get("ev_net")
        return (ev - r["real_cost"]) if ev is not None else None

    heads = [h for r in results if (h := head_of(r)) is not None]
    passed = [r for r in results
              if (p := profit_of(r)) is not None and p >= smart.MIN_PROFIT
              and r["real_cost"] <= max(pack_budget, bal or pack_budget)]
    with_head = [r for r in passed if (head_of(r) or 0) >= (min_head or 0)]

    def pct(n: int) -> str:
        return f"{n} 份" if not results else f"{n} 份（{n / len(results) * 100:.0f}%）"

    print()
    print(ui.table(
        ["指标", "数值"],
        [["采到的独特配方", f"{len(scored)} 份　version {version or '—'}"],
         ["其中做了产物核价", f"{len(results)} 份（预判分最高的）"],
         ["头号概率 ≥20%", pct(sum(1 for h in heads if h >= 0.20))],
         ["头号概率 ≥30%", pct(sum(1 for h in heads if h >= 0.30))],
         ["头号概率 ≥40%", pct(sum(1 for h in heads if h >= 0.40))],
         ["过第一道门槛", pct(len(passed))],
         ["再过头号门槛", pct(len(with_head))],
         ["耗时", f"采样 {t_discover:.0f}s　核价 {t_price:.0f}s"]],
        ["<", "<"]))
    if heads:
        lo, hi = min(heads), max(heads)
        print(ui.dim(f"  头号概率范围 {lo * 100:.0f}%~{hi * 100:.0f}%"
                     f"（它一定 ≤ 保本率）"))
    print(ui.dim("  过门槛 = 按「配方价×校准系数」估的真实成本下，平均赚 ≥¥1 且不亏。"))
    print(ui.dim("  这只是探针：真正买不买，仍要 k 开浏览器核材料价。"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
