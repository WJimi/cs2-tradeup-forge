#!/usr/bin/env python3
"""智能搜配方：不用你调参数，程序自己筛、自己排、自己说理由。

核心思路是**级联筛选**（真名叫 cascade ranking，推荐系统都这么干）：

    便宜的信息先砍掉大多数，贵的信息只用在最后几份上。

    ① 网格采样：3 种排序 × 2 个成本档，一次看几十份（不再是"页大小 = 候选数"）
    ② 拉它们的产物表——只花 API 调用——算出保本率、头号概率、倍数
    ③ 用这些免费指标排序，只留最值得实测的十份
    ④ 只有这几份才开浏览器去 BUFF 核对（真实成本、深度）
    ⑤ 产物换成 BUFF 现价重算，过硬门槛后按"稳 × 一锤定音 × 可信度"排序

为什么要这么设计：
    浏览器核对一份要一分多钟，几十份就是一小时。
    而保本率、头号概率这些指标从产物概率表就能算出来（api 一次几百毫秒）。
    所以**先用便宜的筛，再用贵的确认**——这就是"智能"的全部含义，
    没有玄学，只有"先花小钱排除不可能"。

分怎么来的（都能摊开给你看）：

    预判分（没开浏览器）= 期望利润^0.5 × 保本率^1.5 × 倍率^0.5
                         （只用配方价；真实成本开浏览器核，不拿系数估）
    最终分（实测之后）  = 真实保本率^1.5 × 头号覆盖^0.5 × 成本可信度
                         头号覆盖 = 到手最贵产物 ÷ 真实成本（至少按 1 算）

    读作："先看平均能赚多少，再看十次里几次不亏，最后看一次命中能覆盖几轮。"
    σ 已撤出评分与门槛：它和倍率是同一根轴，再罚一遍会把"大倍率"这一头抹掉。

采样与门槛分工：
    SAMPLE_* 决定"看多宽"，filters.json 只决定"留多严"。
    用户不改 filters.json 也能看到更大的候选面——视野和门槛是两件事。
"""

from __future__ import annotations

import math

import sys
from pathlib import Path
_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
from adapters import recipe_ids
from services.scoring import (  # 纯评分/门槛（不联网、不打印）
    GRAY,
    HARD_TAGS,
    HEAD_MULT,
    HEAD_PROFIT,
    MIN_PROFIT,
    TOP_EXCLUDE_TAGS,
    _probabilities,
    hard_ok,
    head_prob,
    honest_roi,
    is_hard,
    is_head,
    metrics,
    near_misses,
    net_profit,
    optimize_batch,
    outcome_metrics,
    pareto_front,
    prescore,
    rank,
    score,
    top_scored,
    trust,
)
from services import run_pipeline
import ui


# 采样预算：k 每轮看多少、从几个"窗口"看。
# 为什么不再用 page_size 当候选数：page_size 是**列表一屏显示几行**的界面参数，
# 它一改，k 的视野就跟着缩——实测 page_size=10 时每轮只有 5+5 两份排序各 5 份。
SAMPLE_ROWS = 48                 # 每轮目标候选数（实际按格数取整）
SAMPLE_BANDS = 2                 # 成本区间分几档
SAMPLE_SORTS = (("expected_profit", "desc"),
                ("break_even", "desc"),
                ("roi", "desc"))
SAMPLE_VERIFY = 10               # 进浏览器实测的上限（每份约一分半）


def recipe_key(row: dict) -> tuple:
    """一份配方的"身份"：收藏品组合 + 配对方式。

    不能用 detail_id 当身份——cs2up 每隔几分钟重算一次，同一个编号会指到别的配方，
    反过来同一份配方也会换个新编号。收藏品和配对没变，就还是同一份配方。
    """
    title = str(row.get("display_title") or row.get("recipe") or "").strip()
    matchup = str(row.get("collection_matchup") or "").strip()
    return (title, matchup)


def collections_of(title: str) -> frozenset[str]:
    """从"收藏品 A X 收藏品 B"里取出收藏品名，用于组合去相关。

    cs2up 的 display_title 中英文都有；"X" 两侧的空格是稳定的分隔符。
    """
    out = set()
    for part in str(title or "").split(" X "):
        name = part.strip()
        if not name:
            continue
        if name.startswith("The "):
            name = name[4:]
        if name.endswith(" Collection"):
            name = name[:-len(" Collection")]
        if name:
            out.add(name.strip())
    return frozenset(out)


def combo_overlap(recipes: list[dict]) -> int:
    """一组配方里，有多少对共享至少一个收藏品。

    共享收藏品意味着产物/材料价格同源，尾部风险不再独立；组合层用它做去相关。
    """
    colls = [collections_of(r.get("title") or "") for r in recipes]
    return sum(1 for i in range(len(colls)) for j in range(i + 1, len(colls))
               if colls[i] & colls[j])


def summarize(dropped: list, budget: float) -> list[str]:
    """把"为什么一份都没推荐"按类别讲清楚——这是用户最需要的结论。

    一条条 `真实成本 ¥7.06 超预算 6` 只说明程序很严格，说明不了"我该改什么"。
    按类别归并之后才能回答：是钱不够、还是不赚钱、还是货不够。
    """
    if not dropped:
        return []
    groups: dict[str, list] = {}
    for r, why in dropped:
        cat = why.split("]", 1)[0].lstrip("[") if why.startswith("[") else why[:8]
        groups.setdefault(cat, []).append((r, why))

    out = []
    for cat, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        n = len(items)
        if cat == "钱不够":
            costs = sorted(r["real_cost"] for r, _ in items)
            span = (f"¥{costs[0]:.2f}" if costs[0] == costs[-1]
                    else f"¥{costs[0]:.2f}~¥{costs[-1]:.2f}")
            out.append(f"  {cat}　{n} 份 —— 真实成本 {span}，"
                       f"账上现金 ¥{budget:.2f}")
        elif cat == "赚太少":
            profits = sorted((net_profit(r) or 0) for r, _ in items)
            span = (f"¥{profits[0]:.2f}" if profits[0] == profits[-1]
                    else f"¥{profits[0]:.2f} ~ ¥{profits[-1]:.2f}")
            out.append(f"  {cat}　{n} 份 —— 平均赚 {span}（底线 ¥{MIN_PROFIT:.0f}）")
        elif cat == "不赚钱":
            rois = sorted((honest_roi(r)[0] or 0) for r, _ in items)
            span = (f"{rois[0] * 100:+.0f}%" if rois[0] == rois[-1]
                    else f"{rois[0] * 100:+.0f}% ~ {rois[-1] * 100:+.0f}%")
            out.append(f"  {cat}　{n} 份 —— 按 BUFF 现价算，{span}")
        elif cat == "凑不齐":
            missing = sorted((r.get("need", 0) - r.get("got", 0)) for r, _ in items)
            span = (f"{missing[0]} 件" if missing[0] == missing[-1]
                    else f"{missing[0]}~{missing[-1]} 件")
            out.append(f"  {cat}　{n} 份 —— 每份差 {span}"
                       f"（目标磨损区间里货不够）")
        elif cat == "保本率低":
            out.append(f"  {cat}　{n} 份 —— 十次里不亏的次数不够你设的下限")
        elif cat == "太看运气":
            out.append(f"  {cat}　{n} 份 —— 收益靠少数大件撑，跑几次说明不了问题")
        else:
            detail = items[0][1]
            out.append(f"  {cat}　{n} 份 —— {detail.split(']')[-1].strip()[:34]}")
    return out


def reason(res: dict, m: dict) -> str:
    """表格里**没有**的那点信息——只在明细里说一次，不重复表格。

    表格已经写了：保本率、盈亏产物比、盈亏极值、倍率、真实成本、综合分。
    所以这里只留四样：成本可不可信、最高倍数、报价与现价的落差、求购价与现价的差。
    """
    bits = []
    t = trust(res)
    # 只给结论，倍数留给下面的「最大风险」说——同一件事不说两遍
    bits.append("成本估算可信" if t >= 0.999 else "成本估算不可信")
    if m and m.get("multiple"):
        bits.append(f"最高 {m['multiple']:.1f} 倍")
    # 「报价说能赚、现价说不能」的落差要写出来——它就是"看着好、买了亏"的源头
    b = res.get("buff") or {}
    if b.get("roi_net") is not None and res.get("real_roi_net") is not None:
        gap = res["real_roi_net"] - b["roi_net"]
        if abs(gap) >= 0.05:
            rel = "高" if gap > 0 else "低"
            bits.append(f"配方站报价 {res['real_roi_net'] * 100:+.0f}%，"
                        f"比现价口径{rel} {abs(gap) * 100:.0f} 个点")
    # 头号产物：立刻脱手能拿多少（表格只有单数，没有价格）
    bp, now = res.get("liquidity_buy_price"), res.get("liquidity_now")
    if res.get("liquidity_buy_num") and bp and now:
        bits.append(f"头号产物 {res.get('liquidity_name') or ''} 立刻卖 {ui.money(bp)}"
                    f"／挂单 {ui.money(now)}")
    if res.get("buff_reasons", {}).get("no_mapping"):
        bits.append(f"{res['buff_reasons']['no_mapping']} 个产物缺 buff_id（只能显示 —）")
    if res.get("buff_reasons", {}).get("no_listing"):
        bits.append(f"{res['buff_reasons']['no_listing']} 个产物该档无在售")
    if res.get("buff_degraded"):
        bits.append(f"{res['buff_degraded']} 个产物只有批量价（求购深度缺失）")
    if res.get("buff_missing"):
        bits.append(f"{res['buff_missing']} 个产物没查到现价，用了报价兜底")
    if res.get("_over_cap"):
        bits.append(f"比单份上限多 ¥{res['_over_cap']:.2f}（账上买得起，只是超出你设的单份上限）")
    return "，".join(bits)


def biggest_risk(res: dict) -> str:
    """这份配方最该担心什么——一句话。"""
    risks = []
    b = res.get("buff") or {}
    theory = res.get("theory_cost") or 0
    if theory and res["real_cost"] / theory > 1.15:
        risks.append(f"成本比配方价高 {res['real_cost'] / theory:.2f} 倍（配方那个价买不到）")
    if res.get("buff_missing"):
        risks.append(f"{res['buff_missing']} 个产物查不到 BUFF 现价，"
                     f"这份的产出收益还掺着 cs2up 的报价")
    be = b.get("p_break_even")
    if be is None:
        be = res.get("p_break_even") or 0
    if be < 0.4:
        risks.append(f"按 BUFF 现价算，只有 {be * 100:.0f}% 的情况不亏，多数时候是赔的")
    sr = b.get("sigma_ratio")
    if sr is None:
        sr = res.get("sigma_ratio") or 0
    if sr > 1.5:
        risks.append(f"收益靠极少数大件（σ {sr:.1f}），几次跑下来学不出结论")
    thin = [m for m in res.get("materials", []) if m["want"] and m["seen"] < m["want"] * 1.2]
    if thin:
        risks.append(f"{len(thin)} 项材料没什么余量，容易被抢光")
    # None = 这次没查求购（如直查模式），不能当成"没人要"（缺数据不许猜）
    if res.get("liquidity_buy_num") == 0:
        risks.append("头号产物在 BUFF 上没有求购单：抽到它只能挂着等买家")
    elif res.get("liquidity_buy_price") and res.get("liquidity_now") \
            and res["liquidity_buy_price"] < res["liquidity_now"] * 0.8:
        risks.append(f"头号产物想立刻卖只能卖 {ui.money(res['liquidity_buy_price'])}，"
                     f"比现价 {ui.money(res['liquidity_now'])} 低 "
                     f"{100 - res['liquidity_buy_price'] / res['liquidity_now'] * 100:.0f}%"
                     f"（不想让利就只能挂着等）")
    return risks[0] if risks else "没看出明显硬伤"


def discover(token: str, budget: float, *, pool: int = 40, shortlist: int = 6,
             sorts: tuple[tuple[str, str], ...] = (("expected_profit", "desc"),
                                                  ("break_even", "desc")),
             exclude: set[int] | None = None,
             exclude_keys: set[tuple] | None = None,
             pool_max: float | None = None,
             extra: dict | None = None,
             bands: int = 1,
             plan: bool = True) -> tuple[list[dict], list[dict], str]:
    """① ② ③：拉候选 → 算免费指标 → 挑出最值得实测的几份。

    返回 (计划, 全部候选的指标, 版本号)。版本号必须留着——
    推荐里的配方 id 只在那一版有效，后面按它去拉详情要用同一个版本。

    exclude / exclude_keys 里是**已经实测过**的配方：扩批时要把它们跳过，
    不然第二批又会把第一批原样拉回来，白开一次浏览器。

    为什么要两套：`exclude` 按 detail_id 去重，但 **cs2up 每几分钟重算一次，
    同一份配方会换一个新编号**——只按 id 去重的话，刷新之后它会以新面目再进一次实测。
    所以还要按"配方的身份"（收藏品组合 + 配对方式）去重，那才和编号无关。

    `extra` 是给调用方（比如命令行）**显式**指定的列表接口筛选参数。
    k 自己**不传**它：k 的性格就是"自己定条件、自己筛"，
    用户在 filters.json 里设的保本/倍数/品类那些是给主菜单列表用的，不塞给 k。
    """
    say = recipe_ids.say
    exclude = exclude or set()
    exclude_keys = exclude_keys or set()
    # pool_max 是"拉候选时先看到多少钱"，可以比 budget 宽：配方站的 cost 用的是它自己的
    # 最低价，真实成本通常还要高 25%~35%，卡着 budget 拉会把这些配方提前筛掉。
    # 真正的"买不买得起"由实测之后的硬约束决定。
    base = dict(extra or {})
    lo_all = float(base.pop("cost_min", 0) or 0)
    hi_all = float(base.pop("cost_max", 0) or 0) or float(pool_max or budget)
    if hi_all <= lo_all:                  # 防止调用方把区间写反 / 写成一个点
        hi_all = lo_all + 1.0
    bands = max(1, int(bands))
    width = (hi_all - lo_all) / bands
    # 网格：成本档 × 排序。每格都是一次很便宜的列表调用（一次 HTTP），
    # 换来的是"不同价位、不同排序下各自最靠前的那些"——比盯着一档反复看信息量大得多。
    cells = []
    for b in range(bands):
        blo = lo_all + width * b
        bhi = hi_all if b == bands - 1 else lo_all + width * (b + 1)
        for key, direction in sorts:
            cells.append((key, direction, blo, bhi))
    per = max(2, int(pool) // max(1, len(cells)))
    say(ui.bold(f"\n① 采样 {len(cells)} 格（{len(sorts)} 种排序 × {bands} 个成本档，"
                f"配方价 ¥{lo_all:.2f}~¥{hi_all:.2f}，每格 {per} 份）"))
    rows: list[dict] = []
    seen_ids: set[int] = set()
    versions: dict[str, int] = {}
    for key, direction, blo, bhi in cells:
        q = dict(base)
        # 成本区间用文档里的 cost_min / cost_max（docs/cs2up_api.md）。
        # 不再顺手发一套猜的参数名：多发的未知参数要么被忽略、要么整条请求 400，
        # 而"猜对了"没有任何额外收益。
        q.update({"cost_min": blo, "cost_max": bhi})
        with recipe_ids.quiet():
            part, v = recipe_ids.list_recipes(per, sort_by=key, sort_dir=direction, extra=q)
        versions[v] = versions.get(v, 0) + 1
        for r in part:
            rid = int(r["detail_id"])
            if rid in seen_ids:
                continue
            seen_ids.add(rid)
            r["_pulled_with"] = v
            rows.append(r)
    # 编号只在自己那一版里有效：采样跨了版本就只留最新那一版的行
    if versions:
        try:                              # 真实版本是数字时间戳；测试里可能是 v1/v2
            version = max(versions, key=lambda x: int(x or 0))
        except (TypeError, ValueError):
            version = max(versions)
    else:
        version = ""
    if len(versions) > 1:
        say(ui.dim(f"   采样跨了 {len(versions)} 个版本，只保留最新的 {version}"))
    rows = [r for r in rows if r.get("_pulled_with") == version]
    say(f"   合起来 {len(rows)} 份候选（{len(seen_ids)} 个编号，去重后）")
    fresh, again = [], 0
    for r in rows:
        if int(r["detail_id"]) in exclude or recipe_key(r) in exclude_keys:
            again += 1
            continue
        fresh.append(r)
    rows = fresh
    say(f"   拿到 {len(rows)} 份没实测过的"
        + (ui.dim(f"（另有 {again} 份是同一份配方的新编号/已看过，跳过）") if again else ""))

    say(ui.bold("② 拉每份的产物表，算 σ / 保本率 / 倍数（只用 API，不开浏览器）"))
    scored = []
    prob_sources: dict[str, int] = {}
    for i, r in enumerate(rows, 1):
        rid = int(r["detail_id"])
        try:
            with recipe_ids.quiet():
                rec = recipe_ids.fetch_recipe(rid, version=version)
        except SystemExit:
            continue
        m = metrics(rec)
        if not m:
            continue
        prob_sources[m.get("prob_source", "?")] = prob_sources.get(m.get("prob_source", "?"), 0) + 1
        scored.append({"row": r, "recipe": rec, "m": m, "pre": prescore(m)})
        if i % 10 == 0:
            say(ui.dim(f"   … {i}/{len(rows)}"))
    scored.sort(key=lambda x: -x["pre"])
    say(f"   算完 {len(scored)} 份，预判分前 {shortlist} 名进入实测")
    if not plan:
        # 只做体检（probe）：只要"看到了什么、指标长什么样"，不需要采购链接
        return [], scored, version
    # 概率口径要让人看得见：本地覆盖率低说明跨源映射还没铺开，不是模型有问题
    if prob_sources:
        detail = "、".join(f"{k} {v} 份" for k, v in sorted(prob_sources.items()))
        say(ui.dim(f"   概率口径：{detail}"))

    say(ui.bold(f"\n③ 预判前 {shortlist} 名（这部分免费，先看个大概）"))
    table = []
    for i, s in enumerate(scored[:shortlist], 1):
        m = s["m"]
        prices = [float(o.get("price") or 0)
                  for o in (s["recipe"].get("outputs") or [])]
        ratio, extreme = run_pipeline.profile(prices, m["cost"])
        table.append([str(i), str(s["row"]["detail_id"]),
                      f"{m['break_even'] * 100:.0f}%", ratio, extreme,
                      f"{m['multiple']:.1f}×", ui.money(m["cost"]),
                      f"{s['pre']:.3f}", str(s["row"].get("display_title") or "")[:26]])
    say(ui.table(["#", "配方ID", "保本率", "盈亏产物比", "盈亏极值", "倍率", "成本", "预判分", "配方"],
                 table, [">", ">", ">", ">", ">", ">", ">", ">", "<"],
                 optional=[8, 1, 7]))       # 窄窗口先丢次要的配方名，再丢 ID / 预判分
    say(ui.dim("  这一屏是免费信息：表里是配方站口径；预判分已按账本实测成本折算，"
               "只用来决定「哪几份值得实测」。真实成本要开浏览器，真实卖价要等第 ⑤ 步。"))

    short = scored[:shortlist]
    say(ui.bold("\n   正在把它们翻译成 BUFF 采购条件 ..."))
    plans = []
    order = {}
    for s in short:
        rid = int(s["row"]["detail_id"])
        try:
            with recipe_ids.quiet():
                items = run_pipeline.build_items(token, s["recipe"], None)
        except SystemExit:
            continue
        if any(not i.get("buff_url") for i in items):
            continue
        order[rid] = s
        s["recipe"]["_id"] = rid
        plans.append({"id": rid, "title": s["row"].get("display_title"),
                      "summary": s["row"], "recipe": s["recipe"], "items": items,
                      # 身份：跨版本去重要用（编号会变，收藏品组合+配对不会）
                      "_key": recipe_key(s["row"]),
                      # 记下"这份配方是谁"——版本一变，同一个 id 可能指到别的配方，
                      # 有了它才能事后核对"还是不是同一份"。
                      "_ident": s["recipe"].get("recipe")})
    return plans, scored, version


def select(results: list[dict], plans: list[dict], token: str, *, budget: float,
           fee: float = 0.0, min_profit: float = MIN_PROFIT,
           max_sigma: float | None = None,
           min_keep: float | None = None,
           soft_cap: float | None = None,
           min_head: float | None = None) -> tuple[list, list]:
    """核价 → 剔除 → 排序。三件事绑在一起，**顺序不能反**。

    踩过的坑：先排序再核价，于是分数和硬约束还在按 cs2up 的报价算，
    界面上显示的却是 BUFF 现价——结果出现了「ROI -1% 的那份排第一、
    还进了今天要买的清单」。顺序本身就是正确性的一部分，
    所以封在这个函数里，调用方没有写错顺序的机会。
    """
    attach_buff_prices(results, plans, token, fee)
    kept, dropped = rank(results, plans, budget, min_profit=min_profit,
                         max_sigma=max_sigma, min_keep=min_keep, soft_cap=soft_cap,
                         min_head=min_head)
    attach_wear_head(kept, plans, token, fee)
    return kept, dropped


def attach_wear_head(kept: list[dict], plans: list[dict], token: str,
                     fee: float = 0.0) -> None:
    """⑤b 头号产物按**磨损分布**重估一遍（决策层接内核 · 第 ② 块）。

    配方站把产物写成"一件皮肤 + 一个档位 + 一个价"，但产物磨损是**分布**：
    这批材料算下来它可能只有 60% 落在那一档、40% 落在相邻档，而相邻档的价
    常常差一倍。本地模型算各档位的概率质量，再用**分档的真实价**（BUFF 在售最低）
    加权，得到的才是卖出端真正的期望。

    为什么只做**头号产物**：按皮肤补档位价是每款 2 次调用，一份配方 8~10 件产物
    全补要二十来秒；头号产物通常占期望一大半，2 次调用几秒就回来。补到的档位表
    写进 `tmp/tier-index.json`，以后同一批皮肤不再联网。

    结果挂在 `r["wear_head"]` 上（详情页直接用，不再联网）。**任何一步失败都
    只是这一行没有**：排序与淘汰仍按原来那套口径，不因为这里出问题而变。
    """
    import ui

    from services import wear_price_head      # 只经门面访问新包

    by_id = {p["id"]: p for p in plans}
    todo = [r for r in kept if by_id.get(r["id"]) and not r.get("error")]
    if not todo:
        return
    print(ui.dim(f"⑤b 头号产物按磨损分布重估（{len(todo)} 份，"
                 f"每份 2 次调用；补过的档位价会缓存）"))
    done, best = 0, 0.0
    for i, r in enumerate(todo, 1):
        p = by_id[r["id"]]
        # 本地配方没给磨损窗口、或材料区间不可信时，磨损分布本身就不成立；
        # 再拿它去按档位重估等于凭空造一个分布。
        if (str(p["recipe"].get("source") or "") == "local"
                and p["recipe"].get("wear_status") in ("no_band", "untrusted_materials")):
            continue
        try:
            wp = wear_price_head(p["recipe"], token=token, fee=fee,
                                 cost=0.0, live=True)
        except Exception:                                # noqa: BLE001
            continue
        if wp is None or not wp.outcomes:
            continue
        r["wear_head"] = wp
        head = wp.outcomes[0]
        if not head.covered:
            continue
        done += 1
        best = max(best, abs(wp.ev_wear - wp.ev_single))
        print(ui.dim(f"    {i}/{len(todo)}　id {r['id']}　{head.mass_line()}"
                     f"　头号产物到手 ¥{wp.ev_single:.2f} → ¥{wp.ev_wear:.2f}"))
    if done:
        print(ui.dim(f"   ✓ {done}/{len(todo)} 份得到按分布重估的头号产物期望"
                     f"（最大差 ¥{best:.2f}）；详情页 kv 里会显示这一行"))


def keep_looking(dropped: list) -> tuple[bool, str]:
    """这一轮全不过关之后，**还值不值得再拉一批**？——由证据说，不由常数说。

    以前这里只有一个写死的批次数（最多 10 轮），于是不管失败原因是什么，
    都会继续拉、继续开浏览器。但失败分两类，性质完全不同：

    * **换一批可能不一样**：`凑不齐`（这个磨损区间里没货，换个收藏品就有）、
      `赚太少`（差一点点）、`保本率低`（差一点点）、`太看运气`（换个结构）
      → 值得再看一批；
    * **换一批也一样**：`钱不够`（这一类配方整体比现金贵）、`不赚钱`（这一类的价差
      在真实盘口上不存在）、`核价缺`（价源查不全）
      → 再拉十批也是同样结论。实测 47 份里 45 份是这两条，多跑的那些轮全是烧时间。

    判据就是"哪一类占多数"。返回 `(是否继续, 为什么)`。
    """
    if not dropped:
        return False, ""
    soft_names = ("凑不齐", "赚太少", "保本率低", "太看运气")
    counts: dict[str, int] = {}
    for _r, why in dropped:
        cat = why.split("]", 1)[0].lstrip("[") if why.startswith("[") else why[:8]
        counts[cat] = counts.get(cat, 0) + 1
    soft = sum(n for c, n in counts.items() if c in soft_names)
    hard = sum(counts.values()) - soft
    top = max(counts.items(), key=lambda kv: kv[1])[0] if counts else ""
    if soft > hard:
        got = "、".join(f"{c} {n}" for c, n in counts.items() if c in soft_names)
        return True, f"这批多是「换一批可能不一样」的原因（{got}），再看一批"
    return False, (f"失败集中在「{top}」——这是**这一类配方**的性质，"
                   f"再拉一批也是同样的结论")


def two_sided_screen(plans: list[dict], price_of: dict, ratio, *,
                     budget: float, fee: float = 0.0,
                     min_roi: float = 0.0,
                     min_profit: float = MIN_PROFIT,
                     keep_at_least: int = 0) -> tuple[list[dict], dict]:
    """**开浏览器之前**的双边粗筛：买卖两头都换成真实口径，先剔掉必然不过的。

    为什么要有这一关：开一次浏览器要一两分钟，而"买不起"和"真卖不值"这两件事
    用**便宜的调用**（批量按名查 BUFF 价，一次管 50 个名字）就能看出来。
    以前是把这两件事留到实测之后，于是出现"实测 47 份、0 份过关、白开十批浏览器"。

    判断只做在**两种必然**上（这样不会剔掉本来能过的东西）：

    * 连**乐观端**（配方价 × p25）都超现金 → 必然买不起；
    * 按**中位估计**（配方价 × 中位数）算下来在亏、且亏过 `GRAY` → 不值得开浏览器。

    中间那一带（估计值在盈亏线上下 `GRAY` 以内）**不判**，交给实测——
    这是"缺数据不许猜"在同一条链上的延续：校准系数只有一个数，
    而每份配方的真实成本各不相同，压线的东西必须让实测说了算。
    `price_of` 是 `{产物英文名: {buffSellPrice: …}}`，缺价的产物不计入期望（记数）。
    """
    keep: list[dict] = []
    dropped: list[tuple[dict, str]] = []
    counts: dict[str, int] = {}
    for plan in plans:
        recipe = plan.get("recipe") or {}
        claimed = float(recipe.get("cost") or 0.0)
        outs = recipe.get("outputs") or []
        if claimed <= 0 or not outs:
            keep.append(plan)
            continue
        est_lo = ratio.optimistic(claimed)
        est_mid = float(claimed) * float(getattr(ratio, "median", 1.2))
        est_hi = ratio.pessimistic(claimed)
        plan["_est"] = {"claimed": claimed, "est_lo": est_lo,
                        "est_mid": est_mid, "est_hi": est_hi}
        if est_lo > budget + 1e-9:
            dropped.append((plan, "买不起"))
            counts["买不起"] = counts.get("买不起", 0) + 1
            continue
        ev, missing = 0.0, 0.0
        for o in outs:
            p = float(o.get("probability") or 0.0)
            price = (price_of.get(str(o.get("name") or "")) or {}).get("buffSellPrice")
            price = float(price or 0.0)
            if price > 0:
                ev += p * price
            else:
                missing += p
        if missing > 0.5:                      # 一半以上的产物查不到现价 → 不判
            plan["_est"] = {"pending": True, "missing": missing}
            keep.append(plan)
            continue
        net = ev * (1.0 - float(fee))
        plan["_est"].update({"ev": ev, "net": net, "missing": missing})
        margin = net - est_mid              # 按中位成本估的赚头
        if net / est_mid - 1.0 < -GRAY:
            dropped.append((plan, "真卖不值"))
            counts["真卖不值"] = counts.get("真卖不值", 0) + 1
            continue
        if min_profit > 0 and margin < min_profit * 0.5:
            dropped.append((plan, "赚太少"))
            counts["赚太少"] = counts.get("赚太少", 0) + 1
            continue
        keep.append(plan)
    # 双边粗筛是“估算”，不是实测。剔得太狠时（比如只剩 1 份），
    # k 就只核了 1 份，看不到真实盘口里更好的那几份。
    # 这里保底放行“真卖不值/赚太少”里估收益最高的几份，标记为 relaxed；
    # “买不起”不放——开浏览器也过不了硬约束。
    relaxed = 0
    if keep_at_least and len(keep) < keep_at_least:
        extras = [(p, why) for p, why in dropped if why != "买不起"]
        extras.sort(key=lambda pw: float((pw[0].get("_est") or {}).get("net") or -1e9),
                    reverse=True)
        add = extras[:max(0, keep_at_least - len(keep))]
        add_ids = {id(p) for p, _ in add}
        for p, _ in add:
            keep.append(p)
        dropped = [(p, why) for p, why in dropped if id(p) not in add_ids]
        relaxed = len(add)
    stats = {"dropped": dropped, "counts": counts, "total": len(plans)}
    if relaxed:
        stats["relaxed"] = relaxed
    return keep, stats


def screen_line(stats: dict, ratio, *, examples: int = 3) -> list[str]:
    """粗筛结果的**两行**说明（用户看得到的部分要短）。"""
    n_all, n_keep = stats["total"], stats["total"] - len(stats["dropped"])
    detail = "　".join(f"{k} {v} 份" for k, v in sorted(stats["counts"].items(), key=lambda kv: -kv[1]))
    relaxed = stats.get("relaxed") or 0
    lines = [f"共 {n_all} 份，双边粗筛后剩 {n_keep} 份"
             + (f"（其中 {relaxed} 份是为凑够实测 5 份放行的）" if relaxed else "")
             + (f"（剔掉：{detail}）" if detail else "") + f"　{ratio.line()}"]
    for plan, why in stats["dropped"][:examples]:
        recipe = plan.get("recipe") or {}
        est = plan.get("_est") or {}
        cost = est.get("est_hi") or 0.0
        net = est.get("net") or 0.0
        lines.append(f"    id {plan.get('id')}　{why}：估成本 ¥{cost:.2f}"
                     f"（配方价 ¥{float(recipe.get('cost') or 0):.2f}）"
                     f"　估到手 ¥{net:.2f}")
    if len(stats["dropped"]) > examples:
        lines.append(f"    ……另有 {len(stats['dropped']) - examples} 份同理")
    return lines


def _realized_avg_u(plan: dict, result: dict) -> float | None:
    """用**实测买到的每一件磨损**算平均归一化磨损（dry-run 的 summary 里就有）。"""
    items = plan.get("items") or []
    mats = result.get("materials") or []
    if not items or len(items) != len(mats):
        return None
    us: list[float] = []
    for it, m in zip(items, mats):
        mn, mx = it.get("min_float"), it.get("max_float")
        if mn is None or mx is None or float(mx) <= float(mn):
            return None
        # 区间不可信（没校正过 / 从别处退回来的）就不拿它重写档位——
        # 否则会把 0.18 的货按 [0.10,0.14] 归一化成 2.0，产物跑到区间外。
        if it.get("range_trusted") is False:
            return None
        picked = m.get("picked") or []
        if not picked:
            return None
        for x in picked:
            w = x.get("wear")
            if w is None:
                return None
            u = (float(w) - float(mn)) / (float(mx) - float(mn))
            us.append(min(1.0, max(0.0, u)))
    return (sum(us) / len(us)) if us else None


def _apply_realized_tiers(recipe: dict, avg_u: float) -> list[tuple[str, str, str]]:
    """按实测 avg_u 重写每个产物的档位（cn/name/buff_id 一起换），返回变化清单。

    为什么必须在**定价之前**做：预测窗口（target_lo~target_hi）假设买得到窗口内的货，
    而实际最低价往往全在窗口外（2026-11 实例：预测 0.043~0.055，货全在 0.060~0.069）。
    不按实测重写，就会拿「崭新出厂」的价去给「久经沙场」的产物定价。
    """
    from domain.wear import wear_quality_zh
    from services.local_search import (
        buff_id_by_tier, market_hash_by_tier, price_by_tier, market_hash_map)
    from store.ledger_md import split_wear_suffix
    changed: list[tuple[str, str, str]] = []
    for o in recipe.get("outputs") or []:
        cn = str(o.get("cn") or o.get("name") or "")
        base, old = split_wear_suffix(cn)
        mn, mx = o.get("min_float"), o.get("max_float")
        if mn is None or mx is None or float(mx) <= float(mn):
            # cs2up 配方常常只给 expected_wear：用皮肤整款区间补上（拿不到就跳过）
            rng = market_hash_map().get(base)
            if rng is None:
                continue
            mn, mx = rng
        w = min(1.0, max(0.0, avg_u * (float(mx) - float(mn)) + float(mn)))
        tier = wear_quality_zh(w)
        new_cn = f"{base} ({tier})"
        if old != tier:
            changed.append((base, old or "—", tier))
        o["cn"] = new_cn
        o["min_float"], o["max_float"] = float(mn), float(mx)
        mhn = market_hash_by_tier(new_cn)
        bid = buff_id_by_tier(new_cn)
        if mhn and bid is not None:
            o["name"] = mhn
            o["buff_id"] = bid
            o.pop("_mapping_missing", None)
            # 旧档的报价不能留给新档用：换成新档的快照价（没有就置空，让核价去查）
            o["price"] = price_by_tier(new_cn).get(tier)
        else:
            # 新档在静态字典里没有：不给旧 name/buff_id，否则会把旧档的价当新档的价
            o["name"] = ""
            o["buff_id"] = None
            o["price"] = None
            o["_mapping_missing"] = True
        o["_real_wear"] = w
    return changed


def attach_buff_prices(results: list[dict], plans: list[dict], token: str,
                       fee: float = 0.0) -> None:
    """⑤ 把每份推荐的**全部产物**换成 BUFF 现价，重算收益、顺带记下求购深度。

    这一条是整个智能搜里最容易被忽略、也最影响说服力的地方。

    买入端（材料）早就是 BUFF 上的真实成本，但卖出端原来一直用 cs2up 的报价。
    两边不是同一个市场，所以 `k` 给出的 ROI 天然比 `y` 验价好看：
    y 干的事就是"把产出换成 BUFF 现价"，于是每看一次 y 就泄一次气。
    现在把这个动作提前到推荐里做，两个地方口径终于一致。

    顺带把「头号产物」的求购（`buff_buy_num` / `buff_buy_price`）记在结果上：

    - 求购 = 别人挂着的**买单**。有人愿意收，你抽到它就能立刻脱手，不用挂着等。
    - 配方本身没有求购单，有单的是**产物**（具体到皮肤和磨损档），这里查的是
      期望贡献最大的那一件（头号产物）。
    - 求购价通常明显低于在售价——要"立刻成交"就得让利，所以这列只证明"有出口"，
      不证明"能按现价卖掉"。真正的卖价看 BUFF现价那一列。

    代价：每份要查它所有产物（约 8 件），6 份就是约 50 次调用、一分钟左右。
    属于级联筛选里"贵的那一步"，只用在最后几份上。

    查不到现价的个别产物，退回 cs2up 报价兜底，并记进 `buff_missing`——
    界面上会写明"这份还掺着报价"，不让它冒充全真实的数据。
    """
    from services import verify

    from collections import Counter
    by_id = {p["id"]: p for p in plans}
    todo = [r for r in results if by_id.get(r["id"])
            and not r.get("error") and r.get("complete")]
    total_calls = 0
    reasons: Counter = Counter()
    for i, r in enumerate(todo, 1):
        # 这一步是"最贵的一步"里最后一段：每份要查它所有产物（约 8 次调用，每次隔 1.2 秒），
        # 6 份就是一分多钟。**必须报进度**，否则这一步看起来像是卡死了。
        p = by_id[r["id"]]
        outs = p["recipe"].get("outputs") or []
        if not outs:
            continue
        # 用实测买到的磨损重写产物档位，再按真实档位核价
        avg_u = _realized_avg_u(p, r)
        if avg_u is not None:
            changes = _apply_realized_tiers(p["recipe"], avg_u)
            r["_realized_avg_u"] = avg_u
            if changes:
                shown = "、".join(f"{b} {old}→{new}" for b, old, new in changes[:2])
                print(ui.dim(f"   · 实测材料 avg_u={avg_u:.4f}，产物档位按实价重算：{shown}"
                             + ("…" if len(changes) > 2 else "")))
        cost = float(r.get("real_cost") or 0)
        names = [str(o.get("name") or "") for o in outs]
        print(ui.dim(f"   … 产物核价 {i}/{len(todo)}　id {r['id']}　"
                     f"{len(names)} 个产物（逐个查详情，约 {len(names) * 1.2:.0f} 秒）"))
        try:
            priced = verify.prices_of(token, names)
        except SystemExit as e:
            # 批量价（CSQAQ）失败不该让这份直接出局：BUFF 直查不需要令牌，
            # 先让它跑，CSQAQ 只作为兜底。
            print(ui.yellow(f"  批量价失败（{str(e).splitlines()[0][:60]}），"
                            f"继续用 BUFF 直查"))
            priced = {}
        total_calls += len(names)

        # 用 verify 里同一个函数取数：这样推荐详情（kv）能把这张表原样重画出来，
        # 不用再联网查第二遍，"推荐"和"详情"看到的永远是同一份数据。
        # collect_rows 内部对**单个产物**的 429 已降级为批量价；这里再兜一层，
        # 防止极端情况下整份配方炸掉 k 的整轮（2026-11 真实发生过）。
        try:
            rows = verify.collect_rows(outs, priced, token)
        except SystemExit as e:
            print(ui.yellow(f"  产物详情核价失败（{str(e).splitlines()[0][:60]}）"
                            f"，这份跳过"))
            continue
        degraded = sum(1 for row in rows if row.get("price_error"))
        if degraded:
            print(ui.dim(f"   · {degraded}/{len(rows)} 个产物只拿到批量价"
                         f"（详情接口被限速），求购深度按缺省处理"))
        r["buff_degraded"] = degraded
        reasons.update(row.get("price_reason") or "?" for row in rows)
        r["buff_reasons"] = dict(Counter(row.get("price_reason") or "?" for row in rows))
        r["buff_out"] = rows
        r["_fee"] = fee          # 详情页重画这张表时要按同一个费率算
        pairs = [(row["prob"], row["now"] or row["cs2up"]) for row in rows]
        r["buff"] = outcome_metrics(pairs, cost, fee)
        r["buff_missing"] = sum(1 for row in rows if not row["now"])

        # 头号产物 = 期望（概率×报价）最大的那件，它是"卖不卖得掉"的关键
        top = max(rows, key=lambda row: row["prob"] * row["cs2up"])
        r["liquidity_name"] = top["cn"]
        r["liquidity_buy_num"] = top["buy_num"]
        r["liquidity_buy_price"] = top["buy_price"]
        r["liquidity_sell_num"] = top["sell_num"]
        r["liquidity_now"] = top["now"]
        # 头号产物的现价查不到 = 这份的收益主要靠报价撑着，不许进推荐
        r["buff_head_missing"] = not top["now"]
    if total_calls:
        print(ui.dim(f"   ✓ 产物核价完成：{len(todo)} 份、{total_calls} 次调用"))
    if reasons:
        names = {"ok": "实时价", "no_listing": "无在售", "no_mapping": "缺映射",
                 "csqaq_fallback": "CSQAQ兜底", "429": "限速"}
        txt = "　".join(f"{names.get(k, k)} {v}" for k, v in reasons.most_common())
        print(ui.dim(f"   取价分布：{txt}"))


