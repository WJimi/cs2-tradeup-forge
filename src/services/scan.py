#!/usr/bin/env python3
"""批量可行性扫描：把"理论 ROI 排行榜"换成"真实能不能执行"。

思路（这是这个项目唯一真正的优势所在）：
    任何"按最低价"的估算都假设每件材料都能按那个价买到，
    但那个价位往往只有一两件——要凑齐 10 件就得往上一档买。
    这个脚本就去 BUFF 上一件件核对：目标磨损区间里到底有几件、真正要花多少钱。

它**只看不买**：dry-run 模式，不会点任何关注。

用法（Windows PowerShell）：

    # 只做前半段（解析候选和材料），不开浏览器——用来先验证网络和 ID 映射
    python scan.py --top 10 --plan-only

    # 完整扫描（会开浏览器逐份核对，10 份大约十几分钟）
    python scan.py --top 10

输出：reports/scan_<日期>.md（表格 + 每份的明细）
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
from adapters import recipe_ids
from services import run_pipeline
import ui
from paths import REPORTS

# 本地候选源走内核门面（README.md 硬约束 6：分层单向）
from services import local_candidates as LC          # noqa: E402
from domain.enums import WearQuality                 # noqa: E402
from domain.wear import wear_quality                 # noqa: E402

# 卖出产物的手续费。当前按 **0** 处理（项目口径：程序不建模手续费，
# 清单里的「售出」就是实际到手金额）。如果以后要恢复扣费，只改这一个数。
FEE_RATE = 0.0

# 心仪条件的默认值。judge() 用 getattr 取值，所以调用方只给一部分也行
# （shell.py 会把自己的设置传进来，没传的就用这里的）。
# 心仪门槛的默认值。judge() 用 getattr 取值，调用方给一部分也行。
#
# 为什么只有这几条（用 25 份真实配方量过相关系数）：
#   头号占比 与 波动、倍数 的相关系数是 0.96 —— 三者基本是同一个东西。
#   保本率 与 倍数 是 −0.71 —— 同一根轴的两端（稳 ↔ 彩票），用一个就够。
#   所以真正独立的只有两条：① 收益结构（保本率 + 头号占比）② 可执行性（成本/深度/偏差）。
#   而保本率、倍数、ROI 这些 cs2up 自己就算得出来，留给列表筛选（免费且快），
#   judge 只补它算不出来的那几样。
LIKEABLE_DEFAULTS = {
    "cost_max": 20.0,        # 真实成本上限
    # 注意：这是**真实成本**口径的保本率下限，和列表筛选那个（cs2up 的理论成本口径）
    # 不是一回事。实测同一份配方：cs2up 说 94%，按真实成本重算只剩 26%——
    # 所以它必须是**两个数**，不能共用一个门槛。
    "min_keep": 0.35,
    # 波动（σ/期望）不再当门槛：它是内部指标，摆在用户面前只是噪声。
    # 要重新启用就把这条设成数字，judge() 照旧认它。
    "max_sigma": None,
    "max_cost_ratio": 1.15,  # 真实成本 / 配方成本 上限：偏差大说明配方价不可信
    "depth_margin": 1.2,     # 区间内件数相对需求的余量
}


def _stable_id(local_id: str) -> int:
    """本地配方的稳定 7 位整数 id。配方站的编号会变，这个只由收藏品组合决定。"""
    return 1000000 + (int(hashlib.sha1(local_id.encode("utf-8")).hexdigest()[:12], 16) % 9000000)


def local_plans(token: str, args) -> tuple[list[dict], list[dict], str]:
    """本地候选 → 和 cs2up 同形的计划（材料、BUFF 链接、产物价都补齐）。

    这一步把"本地枚举"接上两个外部事实：

    * 材料的中文名 → CSQAQ goodId → BUFF buff_id（`resolve_market_refs` 搜索 + 详情）；
    * 产物的各档位现价 → 有磨损分布就按质量加权，没有就取最低档位（保守下界）。

    有任何一项换不到，就**整份跳过**并写清原因——不拿缺价当 0，也不拿别的档位冒充。
    返回的计划结构、`scan_plans` / `smart.select` 都不用改一行。
    """
    band = tuple(args.local_band) if args.local_band else None
    # k 会一批一批往下跑：offset 让每一轮从上一轮后面继续，而不是把同一批重扫一遍。
    offset = max(0, int(getattr(args, "local_offset", 0) or 0))
    top = max(1, int(args.top))
    ranked = bool(getattr(args, "local_ranked", False))
    search_keys: list[tuple] = []
    if ranked:
        from services import local_search as LS
        budget = float(getattr(args, "local_budget", 0) or 0)
        if budget <= 0:
            return [], [{"id": 0, "why": "账上现金为 0，本地搜索无从谈起"}], "local"
        cands = LS.search(
            budget, contract_type=args.local_contract,
            rarity=args.local_rarity,
            max_collections=max(1, int(args.local_max_collections)),
            top=top + offset,
            exclude=set(getattr(args, "local_exclude", None) or ()),
            log=lambda m: print(ui.dim(m)))
        cands = cands[offset:offset + top]
        recipes = [c.recipe for c in cands if c.recipe is not None]
        search_keys = [c.key for c in cands if c.recipe is not None]
        if not recipes:
            why = ("价格快照覆盖不足或没有可行结构"
                   if offset == 0 else "本地排名候选已经看完了")
            why += "（先跑 python src\\tools\\refresh_prices.py）"
            return [], [{"id": 0, "why": why}], "local"
    else:
        recipes = LC.generate(contract_type=args.local_contract,
                              rarity=args.local_rarity,
                              max_collections=max(1, int(args.local_max_collections)),
                              band=band, limit=offset + top)
        recipes = recipes[offset:offset + top]
        if not recipes:
            why = "本地没有枚举出配方" if offset == 0 else "本地候选已经枚举完了"
            if band:
                why += "（给了 --local-band 时只接受可信整款区间覆盖该窗口的皮肤）"
            return [], [{"id": 0, "why": why}], "local"

    ctx = LC.load_context()
    dicts = LC.as_recipe_dicts(recipes, ctx)
    # 本地配方的稳定 id 写进 recipe：清单文件名、确认购买、推荐详情都靠它，
    # 缺了会写出 `buy_list_..._0.md`（2026-11-17 真实出现过）。
    for idx, (recipe, d) in enumerate(zip(recipes, dicts)):
        d["_id"] = _stable_id(recipe.stable_id)
    queries = ([s.item.cn_name for r in recipes for s in r.slots]
               + [str(o.get("cn") or o.get("name") or "")
                  for d in dicts for o in d["outputs"]])
    refs = LC.resolve_market_refs(queries, token=token,
                                  offline=bool(getattr(args, "local_offline", False)))

    plans: list[dict] = []
    skipped: list[dict] = []
    for idx, (recipe, d) in enumerate(zip(recipes, dicts)):
        rid = _stable_id(recipe.stable_id)
        items: list[dict] = []
        cost = 0.0
        missing: list[str] = []
        for slot, row in zip(recipe.slots, d["inputs"]):
            ref = refs.get(slot.item.cn_name)
            # 材料价要取**买入窗口所在档位**的价，不能拿全皮肤最低价
            # （最低价常常落在战痕累累那档，和你要买的 0.15~0.18 不是同一批货）。
            # 排名模式每份配方自带窗口（slot.bin_lo），普通模式才用全局 band。
            if ref is not None and (ranked or band is not None) \
                    and row.get("bin_lo") is not None:
                want_q = wear_quality(row["bin_lo"])
            else:
                want_q = None
            best = ref.tiers.get(want_q) if (ref is not None and want_q is not None) else None
            if best is None or not best.has_price:
                best = min((t for t in (ref.tiers.values() if ref else []) if t.has_price),
                           key=lambda t: t.sell_price or 0.0, default=None)
            tier_bid = best.buff_id if (best is not None and best.buff_id is not None) else (ref.buff_id if ref else None)
            if (ref is None or tier_bid is None or best is None
                    or best.sell_price is None):
                missing.append(f"{slot.item.cn_name} 缺 buff_id/价")
                continue
            row["name"] = best.market_hash_name or row["name"]
            row["good_id"] = best.good_id
            row["buff_id"] = tier_bid
            row["buff_sell_price"] = best.sell_price
            row["unit_price"] = best.sell_price
            row["total_price"] = best.sell_price * slot.count
            row["buff_url"] = recipe_ids.buff_url(tier_bid, row, None)
            cost += row["total_price"]
            items.append(row)
        if missing:
            why = "；".join(missing[:2])
            print(ui.yellow(f"  跳过 {recipe.stable_id}：{why}"))
            skipped.append({"id": rid, "local_id": recipe.stable_id, "why": why})
            continue

        ev = 0.0
        bad: list[str] = []
        for out in d["outputs"]:
            name = str(out.get("cn") or out.get("name") or "")
            ref = refs.get(name)
            mass = out.get("quality_mass") or None
            quality_mass = ({WearQuality(k): float(v) for k, v in mass.items()}
                            if mass else None)
            price, basis = ref.price(quality_mass) if ref else (None, "缺价")
            if price is None:
                bad.append(name)
                continue
            out["price"] = price
            out["price_basis"] = basis
            # 下游详情表把这一列画出来时，别把本地估价冒充成配方站报价
            out["price_source"] = f"本地生成器（{basis}）"
            if ref is not None:
                out["buff_id"] = ref.buff_id
                # 下游（smart.attach_buff_prices / kv 详情）按 market_hash_name 再核一次价，
                # 所以这里必须落一个**真实档位名**：有分布取质量最大的档，没有取最低档。
                if quality_mass:
                    rep_q = max(quality_mass.items(), key=lambda kv: kv[1])[0]
                    rep = ref.tiers.get(rep_q)
                else:
                    rep = None
                if rep is None or not rep.has_price:
                    rep = min((t for t in ref.tiers.values() if t.has_price),
                              key=lambda t: t.sell_price or 0.0, default=None)
                if rep is not None:
                    out["name"] = rep.market_hash_name or out.get("name")
                    out["good_id"] = rep.good_id
            ev += float(out.get("probability") or 0) * price
        if bad:
            why = f"{len(bad)} 个产物缺价：{bad[0]}"
            print(ui.yellow(f"  跳过 {recipe.stable_id}：{why}"))
            skipped.append({"id": rid, "local_id": recipe.stable_id, "why": why})
            continue

        d["cost"] = cost
        d["expected_value"] = ev
        d["roi"] = (ev / cost - 1) if cost else None
        d["_version"] = "local"
        d["wear_status"] = recipe.wear_status
        plans.append({
            "id": rid,
            "title": d["display_title"],
            "summary": {"detail_id": rid, "display_title": d["display_title"],
                        "recipe": d["recipe"], "rarity_id": d["rarity_id"],
                        "source": "local", "local_id": recipe.stable_id},
            "recipe": d, "items": items,
            "_key": ("local", recipe.stable_id),
            "_ident": d["recipe"],
            **({"_search_key": search_keys[idx]} if idx < len(search_keys) else {}),
        })
    return plans, skipped, "local"


def _item_cache_key(item: dict) -> tuple | None:
    bid = item.get("buff_id")
    lo, hi = item.get("bin_lo"), item.get("bin_hi")
    url = item.get("buff_url")
    if (bid is None and not url) or lo is None or hi is None:
        return None
    return (bid or url, round(float(lo), 6), round(float(hi), 6))


def measure(plan_item: dict, max_pages: int, channel: str | None,
            fee: float = FEE_RATE, *,
            item_cache: dict[tuple, dict] | None = None,
            max_wants: dict[tuple, int] | None = None,
            page=None) -> dict:
    """开浏览器核对一份配方：每项材料在目标磨损区间里能买到几件、多少钱。

    `item_cache` 是同一轮 `scan_plans` 内的 `(buff_id, bin_lo, bin_hi)` 内存缓存：
    当多份候选配方共用同一种填充材料时，第一次按 `max_wants`（本批最大需求件数）
    读取在售列表并缓存，后续配方直接切片取前 `want` 件——省掉重复开页，且少踩 429。
    """
    from adapters.focus_buy import bookmark_items        # 只有这一步需要 playwright

    recipe = plan_item["recipe"]
    items = plan_item["items"]
    to_fetch: list[dict] = []
    fetch_keys: list[tuple] = []
    if item_cache is not None:
        for it in items:
            ck = _item_cache_key(it)
            want = int(it.get("count") or 0)
            cached = item_cache.get(ck) if ck is not None else None
            if cached is not None and cached.get("_fetched_want", 0) >= want:
                continue
            fetch_want = max(want, (max_wants or {}).get(ck, want)) if ck is not None else want
            it_copy = dict(it)
            it_copy["count"] = fetch_want
            to_fetch.append(it_copy)
            fetch_keys.append((ck, fetch_want))
    else:
        to_fetch = items

    try:
        if to_fetch:
            fetched = bookmark_items(to_fetch, dry=True, max_pages=max_pages,
                                     channel=channel, keep_open=False, page=page)
            if item_cache is not None and len(fetched) == len(fetch_keys):
                for (ck, fw), r in zip(fetch_keys, fetched):
                    if ck is not None and not r.get("failed"):
                        r_copy = dict(r)
                        r_copy["_fetched_want"] = fw
                        item_cache[ck] = r_copy
        else:
            fetched = []
    except Exception as e:                      # noqa: BLE001 - 单份失败不该毁掉整轮
        print(ui.red(f"  这一份没扫成：{type(e).__name__}: {str(e).splitlines()[0][:100]}"))
        return {"id": plan_item["id"], "title": plan_item.get("title"),
                "error": f"{type(e).__name__}: {str(e).splitlines()[0][:150]}",
                "complete": False, "real_cost": 0.0, "need": 0, "got": 0,
                "theory_roi": float(recipe.get("roi") or 0),
                "theory_cost": float(recipe.get("cost") or 0),
                "expected_value": float(recipe.get("expected_value") or 0),
                "real_roi": None, "materials": []}

    if item_cache is not None:
        summary: list[dict] = []
        fetch_iter = iter(fetched)
        for it in items:
            ck = _item_cache_key(it)
            want = int(it.get("count") or 0)
            cached = item_cache.get(ck) if ck is not None else None
            if cached is not None and cached.get("_fetched_want", 0) >= want:
                picked = list(cached.get("picked") or [])[:want]
                if not to_fetch:
                    print(ui.dim(f"  ↺ 复用本批已测材料：{it.get('cn') or it.get('name')}"
                                 f"（取前 {len(picked)}/{want} 件）"))
                summary.append({
                    "title": it.get("cn") or it.get("name") or cached.get("title"),
                    "want": want,
                    "want_total": want,
                    "picked": picked,
                    "failed": list(cached.get("failed") or []),
                    "seen_in_range": cached.get("seen_in_range", len(picked)),
                    "url": it.get("buff_url") or cached.get("url"),
                    "bin_lo": it.get("bin_lo"),
                    "bin_hi": it.get("bin_hi"),
                })
            else:
                raw_r = next(fetch_iter, None)
                if raw_r is not None:
                    picked = list(raw_r.get("picked") or [])[:want]
                    summary.append({**raw_r, "want": want, "want_total": want, "picked": picked})
    else:
        summary = fetched
    real_cost = sum((x["price"] or 0) for r in summary for x in r["picked"])
    need = sum(r["want"] for r in summary)
    got = sum(len(r["picked"]) for r in summary)
    ev = float(recipe.get("expected_value") or 0)
    # 收益结构：这几个数比 ROI 更能说明问题
    outs = recipe.get("outputs") or []
    probs = [(float(o.get("probability") or 0), float(o.get("price") or 0)) for o in outs]
    # 产出要卖掉才有钱：按当前费率（fee=0）折算到手价，再算保本率
    net = [(p, price * (1 - fee)) for p, price in probs]
    p_break_even = sum(p for p, price in net if price >= real_cost)   # 到手价不亏的概率
    ev_net = sum(p * price for p, price in net)
    top_share = (max((p * price for p, price in probs), default=0.0) / ev) if ev else 0.0
    # σ/期望：偏度指标。太大说明收益靠极少数大件，跑几次学不出结论。
    e2 = sum(p * price * price for p, price in net)
    sigma = math.sqrt(max(0.0, e2 - ev_net * ev_net)) if net else 0.0
    sigma_ratio = (sigma / ev_net) if ev_net else 0.0
    from services import smart                      # 函数内导入：避免模块级互相依赖

    best_net = max((price for _p, price in net), default=0.0)
    worst_net = min((price for _p, price in net), default=0.0)
    return {
        "id": plan_item["id"],
        "title": plan_item.get("title") or recipe.get("recipe"),
        "theory_roi": float(recipe.get("roi") or 0),
        "theory_cost": float(recipe.get("cost") or 0),
        "expected_value": ev,
        "expected_net": ev_net,
        "fee": fee,
        "real_cost": real_cost,
        "real_roi": (ev / real_cost - 1) if real_cost else None,
        "real_roi_net": (ev_net / real_cost - 1) if real_cost else None,
        "worst_net": worst_net,
        "max_loss": max(0.0, real_cost - worst_net),   # 最差情况要亏多少
        "multiple_net": (best_net / real_cost) if real_cost else 0.0,
        "need": need,
        "got": got,
        "complete": got >= need,
        "p_break_even": p_break_even,
        # 头号概率：明显盈利的产物（≥2×真实成本 或 单件赚 ≥¥5）的概率之和
        "head_prob": smart.head_prob(net, real_cost),
        "top_share": top_share,
        "sigma_ratio": sigma_ratio,
        "aborted": next((r.get("aborted") for r in summary if r.get("aborted")), ""),
        "materials": [
            {"title": r["title"], "want": r["want"], "got": len(r["picked"]),
             "seen": r["seen_in_range"],
             "cost": sum((x["price"] or 0) for x in r["picked"]),
             "picked": [{"wear": x["wear"], "price": x["price"], "id": x["orderid"]}
                        for x in r["picked"]]}
            for r in summary
        ],
    }


def render(results: list[dict], meta: dict) -> str:
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    ok = [r for r in results if r["complete"]]
    lines = [
        "# 可行性扫描",
        "",
        f"- 时间：{now}",
        f"- 版本：{meta['version']}",
        f"- 候选：成本 {meta['cost_min']:g}~{meta['cost_max']:g} 元，"
        f"按 {meta['sort_by']} 降序取 {meta['top']} 份，实际扫到 {len(results)} 份",
        f"- 结果：**能凑齐 {len(ok)} 份，凑不齐 {len(results) - len(ok)} 份**",
        "",
        "> 真实成本 = 在目标磨损区间里按价格从低到高真的凑够件数的钱。",
        "> 「期望产出」仍来自 cs2up 的价源，未经 BUFF 盘口验证，所以真实 ROI 只是参考量级。",
        "> **不亏概率** = 产出价格 ≥ 真实成本的概率之和；**头号产物占比** = 期望产出里",
        "> 最大的那一个产物贡献了多少。占比高说明这个 ROI 押在单个产物的报价上。",
        "",
        "| # | 配方ID | 理论ROI | 配方成本 | 真实成本 | 真实ROI | 不亏概率 | 头号占比 | 凑齐 | 配方 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for i, r in enumerate(results, 1):
        roi = f"{r['real_roi'] * 100:+.1f}%" if r["real_roi"] is not None else "-"
        note = r.get("error") and f"（出错：{r['error'][:30]}…）" or ""
        pw = f"{r['p_break_even'] * 100:.0f}%" if r.get("p_break_even") is not None else "-"
        ts = f"{r['top_share'] * 100:.0f}%" if r.get("top_share") else "-"
        lines.append(
            f"| {i} | {r['id']} | {r['theory_roi'] * 100:.1f}% | ¥{r['theory_cost']:.2f} | "
            f"**¥{r['real_cost']:.2f}** | {roi} | {pw} | {ts} | "
            f"{r['got']}/{r['need']} | {r['title']}{note} |")
    lines.append("")
    missing = meta.get("skipped") or []
    if missing:
        lines.append(f"> 另有 {len(missing)} 份候选在「解析阶段」就被跳过（拉不到详情或换不到 ID）：")
        for s in missing:
            lines.append(f"> - id {s['id']}：{s['why']}")
        lines.append("")
    picks = meta.get("picks")
    if picks is not None:
        rejects = meta.get("rejects") or []
        lines.append("## 心仪清单")
        lines.append("")
        lines.append("> 筛选逻辑：头号占比与波动、倍数的相关系数 0.96（基本同一个东西）；")
        lines.append("> 保本率与倍数 −0.71（同一根轴两端），只留保本率。"
                     "真正独立的是「收益结构」和「能不能执行」两条。")
        lines.append("")
        if picks:
            lines.append(f"按当前条件过关 **{len(picks)} 份**：")
            lines.append("")
            for r in picks:
                lines.append(f"- `{r['id']}`　成本 ¥{r['real_cost']:.2f}　"
                             f"不亏 {(r.get('p_break_even') or 0) * 100:.0f}%　"
                             f"头号占比 {(r.get('top_share') or 0) * 100:.0f}%　{r['title']}")
            lines.append("")
            lines.append("> 下一步：对这些逐份 `python verify.py <配方ID>`，验产出报价。")
        else:
            lines.append("**一份都没过。**被淘汰的原因：")
            lines.append("")
            for r, why in rejects:
                lines.append(f"- `{r['id']}`：{'、'.join(why)}")
        lines.append("")
    for i, r in enumerate(results, 1):
        lines.append(f"## {i}. {r['title']}（id {r['id']}）")
        lines.append("")
        lines.append(f"理论 ROI {r['theory_roi']*100:.1f}%　配方成本 ¥{r['theory_cost']:.2f}　"
                     f"真实成本 ¥{r['real_cost']:.2f}　"
                     f"期望产出 ¥{r['expected_value']:.2f}　"
                     f"凑齐 {r['got']}/{r['need']}")
        lines.append("")
        lines.append("| 材料 | 需要 | 买到 | 区间内共见 | 小计 |")
        lines.append("| --- | --- | --- | --- | --- |")
        for m in r["materials"]:
            lines.append(f"| {m['title']} | {m['want']} | {m['got']} | {m['seen']} | ¥{m['cost']:.2f} |")
        lines.append("")
    return "\n".join(lines)


def checks(r: dict, args):
    """逐条检查，产出 (短标签, 详细原因)。空 = 心仪。

    短标签给 shell 的表格用（列要窄），详细原因给报告用（要能解释）。
    """
    def p(key):
        v = getattr(args, key, None)
        return LIKEABLE_DEFAULTS[key] if v is None else v

    if r.get("error"):
        yield "出错", r["error"][:60]
        return
    if not r["complete"]:
        yield "凑不齐", f"没凑齐（{r['got']}/{r['need']}）"
    if r["real_cost"] > p("cost_max"):
        yield "超预算", f"真实成本 ¥{r['real_cost']:.2f} 超上限 {p('cost_max'):g}"
    # 真实成本口径的保本率。界面/命令行习惯写百分数（35），这里算出来是 0~1 的小数。
    be_min = p("min_keep") or 0
    if be_min > 1:
        be_min = be_min / 100
    be = r.get("p_break_even")
    if be_min and be is not None and be < be_min:
        yield "保本率低", f"真实保本率 {be * 100:.0f}% < {be_min * 100:.0f}%"
    max_sigma = p("max_sigma")
    if max_sigma and (r.get("sigma_ratio") or 0) > max_sigma:
        yield "波动大", f"收益波动 {(r.get('sigma_ratio') or 0):.2f} > {max_sigma:g}"
    if r["theory_cost"] and r["real_cost"] / r["theory_cost"] > p("max_cost_ratio"):
        yield "成本偏差", f"真实成本是配方价的 {r['real_cost'] / r['theory_cost']:.2f} 倍"
    thin = [m for m in r.get("materials", [])
            if m["want"] and m["seen"] < m["want"] * p("depth_margin")]
    if thin:
        yield "深度不够", f"{len(thin)} 项材料深度不够"


def judge(r: dict, args) -> list[str]:
    """淘汰原因（详细版）。空列表 = 心仪。"""
    return [detail for _tag, detail in checks(r, args)]


def judge_tags(r: dict, args) -> list[str]:
    """淘汰原因（短标签版），给窄表格用。"""
    return [tag for tag, _detail in checks(r, args)]


def pick_likeable(results: list[dict], args) -> tuple[list[dict], list[tuple[dict, list[str]]]]:
    picks, rejects = [], []
    for r in results:
        why = judge(r, args)
        (picks if not why else rejects).append(r if not why else (r, why))
    return picks, rejects


def scan_plans(plans: list[dict], max_pages: int = 3,
               channel: str | None = None, fee: float = FEE_RATE,
               page=None) -> list[dict]:
    """把计划逐份拿去 BUFF 核对。**只看不买**（内部走 dry-run）。

    同一批 `plans` 共享 `item_cache`：若两份配方用到同一款皮肤与相同磨损窗口，
    第一次按本批最大需求件数读取，后面直接切片复用，避免重复打开同一商品页。
    """
    max_wants: dict[tuple, int] = {}
    for p in plans:
        for it in (p.get("items") or []):
            ck = _item_cache_key(it)
            if ck is not None:
                w = int(it.get("count") or 0)
                if w > max_wants.get(ck, 0):
                    max_wants[ck] = w
    item_cache: dict[tuple, dict] = {}
    results = []
    if plans and page is None:
        from adapters.focus_buy import session_page
        page = session_page(channel=channel)
    for i, p in enumerate(plans, 1):
        print(ui.bold(f"\n=== [{i}/{len(plans)}] id {p['id']} {p.get('title')}"))
        try:
            results.append(measure(p, max_pages, channel, fee,
                                   item_cache=item_cache, max_wants=max_wants,
                                   page=page))
        except Exception as e:                  # noqa: BLE001 - 单份失败不毁整轮
            print(ui.red(f"  这一份没扫成：{type(e).__name__}: {str(e).splitlines()[0][:100]}"))
            results.append({"id": p["id"], "title": p.get("title"),
                            "error": f"{type(e).__name__}: {str(e).splitlines()[0][:120]}",
                            "complete": False, "real_cost": 0.0, "need": 0, "got": 0,
                            "theory_roi": float(p["recipe"].get("roi") or 0),
                            "theory_cost": float(p["recipe"].get("cost") or 0),
                            "expected_value": float(p["recipe"].get("expected_value") or 0),
                            "real_roi": None, "materials": []})
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="批量可行性扫描（只看不买）")
    ap.add_argument("--top", type=int, default=10, help="扫多少份（默认 10）")
    ap.add_argument("--cost-min", type=float, default=0.0, help="成本下限（元）")
    ap.add_argument("--cost-max", type=float, default=20.0, help="成本上限（元，默认 20）")
    ap.add_argument("--sort-by", default="roi", help="按什么排序（默认 roi）")
    ap.add_argument("--max-pages", type=int, default=3, help="每项材料最多翻几页")
    ap.add_argument("--channel", default=None, help="用系统浏览器：msedge / chrome")
    ap.add_argument("--plan-only", action="store_true", help="只解析，不开浏览器")
    # 心仪条件（默认值就是分析师给这套预算定的那套，见 docs/使用手册.md）
    ap.add_argument("--min-keep", type=float, default=None,
                    help="真实保本率下限（同 --break-even 的口径，默认不额外卡）")
    ap.add_argument("--max-sigma", type=float, default=None,
                    help="收益波动上限（默认不卡；它是内部指标，不进用户界面）")
    ap.add_argument("--max-cost-ratio", type=float, default=1.15,
                    help="真实成本 / 配方成本 的上限（默认 1.15）")
    ap.add_argument("--depth-margin", type=float, default=1.2,
                    help="区间内件数相对需求要留多少余量（默认 1.2）")
    ap.add_argument("--plans", type=Path, default=None,
                    help="用之前存下来的 plans_*.json，跳过重新解析（省去 CSQAQ 调用）")
    ap.add_argument("--resume", type=Path, default=None,
                    help="接着上次的 scan_*.json 扫，已经扫过的配方会跳过")
    # —— 候选来源：默认还是 cs2up；local 走本地枚举，不需要配方站订阅 ——
    ap.add_argument("--local-contract", default="ten",
                    help="本地来源的合同类型：ten（十合一）或 five（五合一）")
    ap.add_argument("--local-rarity", action="append", default=None,
                    help="本地来源的材料稀有度（中文/英文，可重复或逗号分隔）；默认全部")
    ap.add_argument("--local-max-collections", type=int, default=1,
                    help="本地枚举最多混几个收藏品（默认 1）")
    ap.add_argument("--local-band", nargs=2, type=float, metavar=("LO", "HI"),
                    default=None, help="本地来源的材料磨损窗口，如 0.15 0.18")
    ap.add_argument("--local-offline", action="store_true",
                    help="本地来源只用磁盘缓存解析名字/价格，不联网")
    ap.add_argument("--no-color", action="store_true")
    args = ap.parse_args()
    if args.no_color:
        ui.set_color(False)

    token = recipe_ids.resolve_token(None)
    version = "local"
    extra = (f"，磨损窗口 {args.local_band[0]:g}~{args.local_band[1]:g}"
             if args.local_band else "")
    print(f"候选来源：本地搜索（{args.local_contract}，"
          f"最多 {max(1, int(args.local_max_collections))} 个收藏品{extra}）")

    out_dir = REPORTS
    out_dir.mkdir(exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M")

    if args.plans:
        saved = json.loads(args.plans.read_text(encoding="utf-8"))
        plans, skipped = saved["plans"], saved.get("skipped", [])
        version = saved.get("version", version)
        print(f"从 {args.plans.name} 读回 {len(plans)} 份计划")
    else:
        plans, skipped, version = local_plans(token, args)
        plans_file = out_dir / f"plans_{stamp}.json"
        plans_file.write_text(json.dumps(
            {"version": version, "plans": plans, "skipped": skipped},
            ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"展开完成：{len(plans)} 份可以扫（跳过 {len(skipped)} 份），"
              f"计划已存 {plans_file.name}")

    if args.plan_only:
        for p in plans:
            mats = "、".join(f"{i['cn']}×{i['count']}" for i in p["items"])
            print(f"  id {p['id']:<7} 成本 ¥{float(p['recipe'].get('cost') or 0):>6.2f}  "
                  f"{str(p.get('title'))[:22]:<24} {mats[:60]}")
        print("\n（--plan-only：到此为止，没开浏览器）")
        return 0

    if not plans:
        print(ui.yellow("没有可扫的配方。"))
        return 1

    done_ids: set[int] = set()
    results: list[dict] = []
    if args.resume and args.resume.is_file():
        results = json.loads(args.resume.read_text(encoding="utf-8"))
        done_ids = {r["id"] for r in results}
        print(f"接着 {args.resume.name} 扫：已完成 {len(done_ids)} 份，跳过它们")

    scan_json = out_dir / f"scan_{stamp}.json"
    for i, p in enumerate(plans, 1):
        if p["id"] in done_ids:
            continue
        results.extend(scan_plans([p], args.max_pages, args.channel))
        # 每扫完一份就落盘：中途挂掉也不会白跑
        scan_json.write_text(json.dumps(results, ensure_ascii=False, indent=2),
                             encoding="utf-8")

    md = out_dir / f"scan_{stamp}.md"
    # 保本率门槛：命令行给了 --min-keep 就用它，否则复用列表筛选那个 break_even_min
    if args.min_keep is not None:
        args.break_even_min = args.min_keep
    picks, rejects = pick_likeable(results, args)
    md.write_text(render(results, {
        "version": version, "top": args.top, "cost_min": args.cost_min,
        "cost_max": args.cost_max, "sort_by": args.sort_by, "skipped": skipped,
        "picks": picks, "rejects": rejects}),
        encoding="utf-8")

    print("\n" + "=" * 60)
    print(ui.table(
        ["#", "配方ID", "理论ROI", "真实成本", "真实ROI", "凑齐"],
        [[str(i), str(r["id"]), f"{r['theory_roi']*100:.0f}%", f"¥{r['real_cost']:.2f}",
          (f"{r['real_roi']*100:+.0f}%" if r["real_roi"] is not None else "-"),
          f"{r['got']}/{r['need']}"]
         for i, r in enumerate(results, 1)],
        [">", ">", ">", ">", ">", ">"]))
    print(f"\n报告已写入 {md}")

    # —— 心仪筛选：把"我觉得可以下手"写成条件，而不是靠眼睛 ——
    picks, rejects = pick_likeable(results, args)

    print()
    if picks:
        print(ui.bold(f"心仪清单（{len(picks)} 份）："))
        for r in picks:
            print(f"  id {ui.cyan(str(r['id']))}  成本 ¥{r['real_cost']:.2f}  "
                  f"不亏 {(r.get('p_break_even') or 0) * 100:.0f}%  "
                  f"头号占比 {(r.get('top_share') or 0) * 100:.0f}%  {r['title']}")
        print(ui.dim("  下一步：对这些逐份跑 python verify.py <配方ID>，验产出报价"))
    else:
        print(ui.yellow("按当前条件，没有一份过关。"))
        print(ui.dim("  被淘汰的原因："))
        for r, why in rejects:
            print(ui.dim(f"    id {r['id']}：{'、'.join(why)}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
