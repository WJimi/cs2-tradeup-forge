#!/usr/bin/env python3
"""推荐与智能搜：k 主流程、评分前 5、采纳、守夜缓存验收。

从 `app/shell.py` 拆出（阶段 6 第 4 步）；只搬函数，不改文案与计算。
依赖方向：本模块只收参数、只用 services / adapters / ui / paths 和
`app.panels_detail` / `app.panels_fill`，**不 import shell**。
界面帮助与暂停由调用方以回调传入（`show_pick(..., help_fn=, pause_fn=)`）。
"""

from __future__ import annotations

import argparse
import os

import ui
from paths import ROOT
from adapters import recipe_ids
from services import run_pipeline, scan
from app.panels_detail import _local_wear_cell, render_pick
from app.panels_fill import confirm_pending_purchase


def _local_args(top: int, offset: int, *, budget: float = 0.0,
                exclude: set[tuple] | None = None) -> argparse.Namespace:
    """k 的本地候选参数。

    默认全稀有度、最多混 2 个收藏品、不加磨损窗口——和 k「不给用户加条件」的性格一致。
    需要更窄/更宽时用环境变量，不占列表那 9 项条件：

        CS2_LOCAL_RARITY=军规级,受限级
        CS2_LOCAL_COLLECTIONS=3      最多混几个收藏品（默认 2）
        CS2_LOCAL_CONTRACT=five      五合一（默认 ten）
        CS2_LOCAL_OFFLINE=1          只用缓存解析名字/价格
        CS2_LOCAL_RANKED=0           关掉正偏度排名，退回旧的按 id 顺序枚举
    """
    raw_band = (os.environ.get("CS2_LOCAL_BAND") or "").strip()
    band = None
    if raw_band:
        try:
            lo, hi = (float(x) for x in raw_band.split(","))
            band = (lo, hi)
        except ValueError:
            print(ui.yellow(f"  CS2_LOCAL_BAND 格式不对：{raw_band!r}（应为 0.15,0.18），忽略"))
    rarity = ([x.strip() for x in (os.environ.get("CS2_LOCAL_RARITY") or "").split(",")
               if x.strip()] or None)
    try:
        max_coll = max(1, int(os.environ.get("CS2_LOCAL_COLLECTIONS") or 2))
    except ValueError:
        max_coll = 2
    return argparse.Namespace(
        top=top, local_offset=offset,
        local_contract=(os.environ.get("CS2_LOCAL_CONTRACT") or "ten").strip(),
        local_rarity=rarity, local_max_collections=max_coll,
        local_band=band,
        local_offline=(os.environ.get("CS2_LOCAL_OFFLINE", "") == "1"),
        local_ranked=(os.environ.get("CS2_LOCAL_RANKED", "1") != "0"),
        local_budget=float(budget or 0),
        local_exclude=set(exclude or ()),
    )

def smart_search(conf: dict, *, economy: str = "",
                 price_refreshing: bool = False) -> dict | None:
    """k 的主逻辑：程序自己定条件、自己筛、自己排。

    只负责**跑**和**打印进度**，最后把结果交回去；
    "推荐长什么样"由 render_recommendation 画——因为推荐是一层界面，
    以后每次重画（回车、看完详情回来）都要用它，不能再写两遍。

    `economy` / `price_refreshing` 由调用方传入（经济 KPI 行、后台刷价状态），
    这样本模块不用反向 import shell。
    """
    from services import smart

    try:
        bal = float(conf.get("balance") or 0)
    except ValueError:
        bal = 0.0
    if bal <= 0:
        print()
        print(ui.red("账上现金没填或为 0。"))
        print(ui.dim("  先在今日面板按「9 现金」填一下——花费总价不能超过账上现金。"))
        return None
    # k 只认现金：列表的品类/成本/保本/头号/排序/拉取条数都不参与。
    # 真实成本一律开浏览器核，不做“配方价 × 系数”的估算。
    per_item = 0.0
    pack_budget = bal
    fee = scan.FEE_RATE

    print()
    print(ui.bold("智能搜配方"))
    if economy:
        print("  " + economy)
    print(f"  账上现金 {ui.money(bal)}"
          + ui.dim("　k 只看现金；列表条件不参与；真实成本全部开浏览器核"))
    if price_refreshing:
        print(ui.yellow("  注意：启动时触发的价格刷新仍在后台进行，"
                        "本轮产物核价可能遇到 CSQAQ 429（已自动退避，不会中断）"))
    print(ui.dim("  候选来源：本地正偏度搜索（无配方站 ¥20 锁）"))

    token = recipe_ids.resolve_token(None)
    max_sigma = None
    min_keep = None
    min_head = None
    # 每批数量还是 k 自己的偏好（不是列表条件），保留。
    try:
        batch_min = max(1, int(conf.get("batch_min") or 1))
        batch_max = max(1, int(conf.get("batch_max") or 3))
        if batch_min > batch_max:
            batch_min, batch_max = batch_max, batch_min
    except (ValueError, TypeError):
        batch_min, batch_max = 1, 3

    # —— ④⑤⑥ 一批一批地跑 ——
    # 目标是「候选池里总成本不超现金、期望收益最大的一批」，所以**不要**在第一批
    # 有货时就收工：一直拉候选、开浏览器实测，直到候选池见底或到批次上限，
    # 最后在**所有**过关的配方上求最优组合。Ctrl+C 随时停，停下来就按测过的给组合。
    # 硬上限只是防呆。真正决定"还拉不拉"的是证据（见下面的 keep_looking）：
    # 失败原因是"换一批可能不一样"的才继续，是"这一类整体如此"的就收工。
    MAX_ROUNDS = 3
    # 采样只看“配方价 ≤ 现金”：这是唯一不依赖估算的硬边界。
    # 配方价 ≤ 现金不代表真实成本也 ≤ 现金，所以真正买不买得起由浏览器实测决定。
    from services import local_search as LS
    _fresh = LS.freshness()
    _line = LS.freshness_line()
    print(ui.yellow("  " + _line) if _fresh.get("stale") else ui.dim("  " + _line))
    print(ui.dim(f"  本地正偏度搜索：按结构分取前 {smart.SAMPLE_VERIFY} 份 → 直接开浏览器实测；"
                 f"不用配方价估算"))
    print(ui.dim("  浏览器只打开一次；可手动最小化，后续配方/材料只换页面 URL"))
    seen: set[int] = set()
    seen_keys: set[tuple] = set()        # 配方的身份（收藏品+配对），跨版本去重要用
    aborted = ""                          # 非空 = 这一轮没跑完（不是"没货"）
    all_dropped: list = []
    all_measured: list = []               # 所有实测过的（不管过没过门槛），t 的前 5 从这里选
    kept_all: list = []                   # 每一批过关的配方都攒进来，最后一起求组合
    kept_keys: set[tuple] = set()
    # 留着**最后一轮真正实测过**的那批数据：一轮全不过关之后可能再拉不到候选，
    # 那时 `plans` 会被清空，而"放宽门槛再看一遍"必须用上一轮的价格（那是真金白银核过的）。
    last_plans: list = []
    last_results: list = []
    version = ""
    local_offset = 0
    seen_local: set[tuple] = set()
    for rnd in range(1, MAX_ROUNDS + 1):
        try:
            # 本地正偏度搜索：按结构分排名，每轮排除已经实测过的配方身份。
            batch, local_skipped, version = scan.local_plans(
                token, _local_args(top=smart.SAMPLE_VERIFY,
                                   offset=local_offset,
                                   budget=pack_budget,
                                   exclude=seen_local))
            local_offset += smart.SAMPLE_VERIFY
            seen_local |= {p["_search_key"] for p in batch
                           if p.get("_search_key")}
            if local_skipped:
                print(ui.dim(f"  本地跳过 {len(local_skipped)} 份"
                             f"（缺 buff_id/价；原因见上）"))
        except KeyboardInterrupt:
            print()
            break
        except ValueError as e:
            print(ui.red(f"  候选参数有问题：{e}"))
            return None
        if not batch:
            print(ui.yellow("本地候选已经枚举完（或都换不到 buff_id/价）。"))
            print(ui.dim("  放宽：CS2_LOCAL_RARITY / CS2_LOCAL_BAND / "
                         "CS2_LOCAL_COLLECTIONS"))
            break
        plans = batch
        seen |= {int(p["id"]) for p in plans}
        for plan in plans:
            plan_key = plan.get("_key")
            if isinstance(plan_key, tuple):
                seen_keys.add(plan_key)
        # k 不做“配方价 × 系数”的估算粗筛：估算会把真实能买到的候选误杀。
        # 宁可多开浏览器，也要用真实盘口说话。
        print()
        print(ui.bold(f"④ 第 {rnd} 批：开浏览器实测这 {len(plans)} 份"
                      f"（只看不买，约 {len(plans) * 1.5:.0f} 分钟）"))
        try:
            results = scan.scan_plans(plans, max_pages=3, channel=None, fee=fee)
        except KeyboardInterrupt:
            print()
            break
        last_plans, last_results = plans, results
        # 整批全都没扫成：那是浏览器/网络的问题，不是"这一档没货"。
        # 别让它继续下一批，也别在结尾说"没有值得买的"——那会把故障说成结论。
        errs = [r for r in results if r.get("error")]
        if errs and len(errs) == len(results):
            aborted = (f"这一批 {len(results)} 份全都没扫成："
                       f"{str(errs[0]['error']).splitlines()[0][:80]}")
            print(ui.red("   " + aborted))
            print(ui.dim("   最常见的原因：上一次的浏览器窗口还开着（占着 .browser-profile），"
                         "新的起不来。"))
            print(ui.dim("   去任务栏把那个浏览器图标关掉（或在缩略图里关），然后重跑。"))
            break
        ident = {p["id"]: p.get("_ident") for p in plans}
        by_id = {p["id"]: p for p in plans}
        for r in results:
            plan = by_id.get(r["id"])
            r["_ident"] = ident.get(r["id"])
            # 把"这份配方和它的材料清单"直接挂在结果上：后续看详情/关注**全部基于这份缓存**，
            # 不再回 cs2up 要数据——因为推荐光算就要十分钟，早就比版本活得久了。
            r["_plan"] = plan
            r["_key"] = (plan or {}).get("_key")

        print()
        print(ui.bold("⑤ 把产出换成 BUFF 现价，重算收益，并查头号产物的求购深度"))
        print(ui.bold(f"⑥ 用真实口径剔除（平均赚 ≥ ¥{smart.MIN_PROFIT:.0f}）"
                      f"→ 组合：总成本 ≤ 账上现金里期望收益最大的一批"))
        # 顺序不能反：必须先核价再排序，否则分数和剔除都还在按配方站的报价算。
        # 这个顺序封在 smart.select 里，这里只负责调用。
        kept, dropped = smart.select(results, plans, token, budget=pack_budget,
                                     soft_cap=None, fee=fee,
                                     max_sigma=None, min_keep=None,
                                     min_head=None)
        all_dropped += dropped
        all_measured.extend(results)
        for r in kept:
            if r.get("_key") and r["_key"] not in kept_keys:
                kept_keys.add(r["_key"])
                kept_all.append(r)
        print(ui.dim(f"   ⑥ 这一批实测 {len(results)} 份 → 过关 {len(kept)} 份"
                     f"（剔除 {len(dropped)} 份）"))
        print(ui.dim(f"      累计看过 {len(seen_keys)} 种配方、过关 {len(kept_all)} 种"
                     f"（版本刷新会让同一份配方换新编号，去重按「收藏品+配对」算）"))
        if dropped:
            print(ui.dim(f"   这一批 {len(results)} 份里，{len(dropped)} 份没过关："))
            for r, why in dropped:
                print(ui.dim(f"     id {r['id']}：{why}"))
        if kept_all:
            _ch, _sp, _pf = smart.optimize_batch(kept_all, pack_budget,
                                                 min_size=batch_min, max_size=batch_max)
            print(ui.dim(f"      目前最优组合：{len(_ch)} 份　合计成本 {ui.money(_sp)}　"
                         f"预计平均赚 {ui.money(_pf)}"))
            # **够用就停**：目标是"买到一批"，不是"看遍候选"。
            # 已经凑满你要的每批数量，再拉下去只是在改排序、不改结论。
            if len(_ch) >= batch_max:
                print(ui.dim(f"   已凑满每批 {batch_max} 份，收工"
                             f"（想多比几批：把「每批数量」调大，或直接重跑）"))
                break
        if rnd >= MAX_ROUNDS:
            break
        more, why = smart.keep_looking(dropped)
        if not more:
            print(ui.dim(f"   收工：{why}"))
            break
        print(ui.dim(f"   {why}"))

    if aborted:
        print()
        print(ui.red("这一轮没跑完——是程序/环境的问题，不是「没有值得买的」。"))
        print(ui.dim("  把上面那行错误处理掉（关掉残留的浏览器窗口）再跑一次。"))
        return None

    # —— t 的前 5：所有实测过的，按综合分排，**不管过没过门槛** ——
    # 这是用户明确要的：每次 k 都缓存前 5，供查验；没过门槛也照样能看。
    top5 = smart.top_scored(all_measured, n=5)
    passed_ids = {id(r) for r in kept_all}
    for r in top5:
        r["_passed"] = id(r) in passed_ids

    if not top5:
        print()
        print(ui.yellow("这一轮没有可用的实测数据。"))
        for line in smart.summarize(all_dropped, pack_budget):
            print(ui.dim(line))
        return None

    profits = [(r, smart.net_profit(r)) for r in top5]
    rich = [(r, p) for r, p in profits if p is not None and p >= 2]
    print()
    if rich:
        print(ui.green(f"  前 {len(top5)} 里有 {len(rich)} 份预计赚 ≥¥2。"))
    else:
        best_p = max((p for _r, p in profits if p is not None), default=None)
        print(ui.yellow("  前 5 里没有预计赚 ≥¥2 的"
                        + (f"；最高 {ui.money(best_p)}" if best_p is not None else "")
                        + "。"))
    print()
    if kept_all:
        print(ui.dim(f"评分前 {len(top5)} 已缓存到 t（其中 {len(kept_all)} 份过门槛）。"))
    else:
        best = top5[0]
        print(ui.yellow(f"没有过门槛的；评分前 {len(top5)} 已缓存到 t，按 t 查验。"))
        print(ui.dim(f"  最高综合分：id {best['id']}　"
                     f"预计平均赚 {ui.money(smart.net_profit(best) or 0)}"
                     f"　未过：{best.get('_why') or '—'}"))
        print(ui.dim("  想扩大候选：加现金、等货；k 不看列表里的成本/保本/头号条件。"))
        misses = smart.near_misses(all_dropped, pack_budget,
                                  max_sigma=max_sigma, min_keep=min_keep)
        if misses:
            print(ui.dim(f"  差一点就过关的 {len(misses)} 份也在 t 里，按 kv 看详情。"))

    try:
        from services import business_state
        business_state.record_search(source="k", conf=conf, rows=top5,
                                     version=version)
    except Exception as e:                   # noqa: BLE001 - 候选镜像不拖住推荐
        print(ui.dim(f"（业务库候选镜像失败：{type(e).__name__}）"))

    return {"picks": top5, "passed": kept_all, "dropped": all_dropped,
            "version": version, "pack_budget": pack_budget, "per_item": per_item,
            "batch_min": batch_min, "batch_max": batch_max}

def render_recommendation(picks: list[dict], dropped: list, pack_budget: float,
                          relaxed: bool = False, batch_min: int = 1,
                          batch_max: int = 3, passed: list[dict] | None = None) -> None:
    """画「评分前 5」这一层界面：含未过门槛的，供查验。

    k 跑完画一次，以后每次回车（或看完详情回来）重画同一份内容——
    因为它是一层**界面**，不是一次性的输出。
    """
    from services import smart

    passed = passed if passed is not None else [r for r in picks if r.get("_passed")]

    print("─" * max(40, ui.term_width() - 1))
    print()
    if not picks:
        print(ui.yellow("没有买得起的候选：超现金 / 页面中断 / 出错的已从列表剔除。"))
        print(ui.dim("  放宽现金或稍后重试；这不代表市场上没有配方。"))
        return
    if relaxed:
        print(ui.yellow("⚠ 这一屏是**放宽门槛后**的结果：只保证「凑得齐 + 买得起 + 平均赚 ≥ ¥1」，"
                        "低于你在 k 里设的门槛（波动 / 真保本率）。"))
        print()
    front = set(smart.pareto_front(picks))
    table = []
    for i, r in enumerate(picks, 1):
        b = r.get("buff") or {}
        be = b.get("p_break_even")
        if be is None:
            be = r.get("p_break_even") or 0
        cov = b.get("multiple_net")
        if cov is None:
            cov = r.get("multiple_net") or 0
        prices = [row.get("now") or row.get("cs2up") for row in (r.get("buff_out") or [])]
        prices = [p for p in prices if p is not None]
        ratio, extreme = run_pipeline.profile(prices, float(r.get("real_cost") or 0))
        hp = b.get("head_prob")
        head_cell = ui.green(f"{hp * 100:.0f}%") if hp is not None else ui.dim("-")
        # 超单份上限的标一下：它不是错误，是"要你决定"的那几份
        cost_cell = ui.money(r["real_cost"])
        if r.get("_over_cap"):
            cost_cell += ui.yellow("⚠")
        name_cell = str(r.get("title") or "")[:22]
        if r["id"] in front:
            name_cell += ui.dim(" 前沿")
        verdict = ui.green("推荐") if r.get("_passed") else ui.yellow("未过")
        profit = smart.net_profit(r)
        profit_cell = (ui.green(ui.money(profit)) if profit is not None and profit >= 2
                       else ui.money(profit) if profit is not None else ui.dim("—"))
        table.append([str(i), str(r["id"]), f"{be * 100:.0f}%", head_cell, ratio, extreme,
                      f"{cov:.1f}×", cost_cell, profit_cell, f"{r['_score']:.3f}", verdict,
                      _local_wear_cell(r), name_cell])
    print(ui.table(["#", "配方ID", "保本率", "头号概率", "盈亏产物比", "盈亏极值", "倍率",
                    "挂单核价", "预计赚", "综合分", "结论", "最可能档位", "配方"],
                   table, [">", ">", ">", ">", ">", ">", ">", ">", ">", ">", "^", "^", "<"],
                   # 窗口窄时先丢次要的「配方」名，再丢配方ID、盈亏产物比、盈亏极值、
                   # 真实成本、最可能档位。
                   optional=[12, 1, 4, 5, 7, 11]))
    # 表头口径、⚠/前沿/* 的含义都在 h 里；这里只留一条“最值得先看”的结论。
    if picks:
        r = picks[0]
        print()
        print(f"  首推 id {ui.cyan(str(r['id']))}　{r.get('title')}")
        if not r.get("_passed"):
            print(ui.para(f"  {ui.yellow('未过门槛：' + (r.get('_why') or '—'))}", indent="  "))
        print(ui.para(f"  {ui.dim(smart.reason(r, r.get('_m') or {}))}", indent="  "))
        print(ui.para(f"  {ui.yellow(f'最大风险：{smart.biggest_risk(r)}')}", indent="  "))

    # —— 组合：只用过门槛的；没过门槛的前 5 只供查验 ——
    print()
    if not passed:
        print(ui.yellow("没有过门槛的组合；下面是评分前 5，按 kv 看详情。"))
        return
    chosen, spent, exp_profit = smart.optimize_batch(passed, pack_budget,
                                                    min_size=batch_min, max_size=batch_max)
    if not chosen:
        print(ui.bold("账上现金装不下任何一份。"))
    else:
        print(ui.bold(f"最优组合：买这 {len(chosen)} 份（每批 {batch_min}~{batch_max}）"
                      f"（总成本 ≤ 账上现金 {ui.money(pack_budget)}）"))
        rows = []
        for i, r in enumerate(chosen, 1):
            b = r.get("buff") or {}
            prof = smart.net_profit(r) or 0
            be = b.get("p_break_even")
            if be is None:
                be = r.get("p_break_even") or 0
            rows.append([str(i), str(r["id"]), ui.money(r["real_cost"]),
                         ui.money(prof), f"{be * 100:.0f}%",
                         str(r.get("title") or "")])
        print(ui.table(["#", "配方ID", "挂单核价", "预计平均赚", "保本率", "配方"],
                       rows, ["<", ">", ">", ">", ">", "<"], optional=[5]))
        worst = sum((r.get("buff") or {}).get("max_loss")
                    or r.get("max_loss") or 0 for r in chosen)
        print(f"  合计成本 {ui.money(spent)} / 账上现金 {ui.money(pack_budget)}"
              f"　预计平均赚 {ui.bold(ui.money(exp_profit))}"
              f"　最坏合计亏 {ui.money(worst)}")
        if len(chosen) < batch_min:
            print(ui.dim(f"  只凑到 {len(chosen)} 份，没够你设的下限 {batch_min} 份"
                         f"（候选池里合格的就这么多了）。"))

def pick_note(rid: int, scores: dict) -> str:
    info = scores.get(rid) or {}
    if info.get("score") is None:
        return ""
    # 这一行是"程序当时怎么看这份配方"的唯一凭据（将来回头算评分准不准就靠它）。
    # 只写人看得懂的四样：保本率、平均赚、最差亏。波动（σ）是给算法用的内部指标，
    # 不写进清单——它在用户视野里只是噪声。
    cost = info.get("cost") or 0
    gain = (info.get("roi") or 0) * cost
    return (f"综合分 {info['score']:.3f} ｜ "
            f"保本率 {(info.get('be') or 0) * 100:.0f}% ｜ "
            f"平均赚 ¥{gain:.2f} ｜ 最差亏 ¥{info.get('loss') or 0:.2f}")

def _score_note(r: dict) -> dict:
    """把一份推荐压成一行字，写进采购清单——用 BUFF 口径，和详情页对得上。"""
    from services import smart

    b = r.get("buff") or {}
    roi, src = smart.honest_roi(r)
    be = b.get("p_break_even")
    if be is None:
        be = r.get("p_break_even") or 0
    sr = b.get("sigma_ratio")
    if sr is None:
        sr = r.get("sigma_ratio") or 0
    loss = b.get("max_loss")
    if loss is None:
        loss = r.get("max_loss") or 0
    return {"score": r.get("_score"), "be": be, "sigma": sr,
            "roi": roi, "src": src, "cost": r["real_cost"], "loss": loss}

def _stage_pick(idx: int, picks: list[dict], scores: dict) -> tuple[float, object]:
    """关注一份推荐，清单写进 tmp/pending/；返回 (合计, 清单路径)。"""
    r = picks[idx - 1]
    plan = r.get("_plan")
    if not plan:
        print(ui.yellow("这份推荐没有缓存到材料清单，只能重跑一次 k。"))
        return 0.0, None
    rid = int(r["id"])
    try:
        # 用扫描时缓存好的材料清单，不再回 cs2up —— 模板和版本都不会变
        info = run_pipeline.run_items(plan["recipe"], plan["items"], limit=None,
                                      max_pages=3, channel=None,
                                      note=pick_note(rid, scores), pending=True)
    except SystemExit as e:
        print(ui.red(str(e)))
        return 0.0, None
    return float(info.get("total") or 0), info.get("path")

def bookmark_pick(idx: int, picks: list[dict], scores: dict, conf: dict) -> str:
    """采纳一份推荐：关注 → 写 tmp/pending/ → 等用户买完确认。"""
    total, path = _stage_pick(idx, picks, scores)
    return confirm_pending_purchase([path], total, conf)

def show_pick(idx: int, picks: list[dict], scores: dict, smart_version: str,
              conf: dict, *, help_fn=None, pause_fn=None) -> None:
    """看一份推荐的详情。conf 必须传进来——关注成功要扣现金，

    而现金是**会话里那一份**配置说了算：曾经这里用新读出来的字典扣款，
    主循环手里的 conf 没动，于是下一次扣款按旧余额算、
    把这次扣的覆盖掉（21.4 买 5 → 文件 16.4，再买 3 → 文件 18.4，而正确是 13.4）。
    """
    r = picks[idx - 1]
    print()
    plan = r.get("_plan")
    if not plan:
        print(ui.yellow("这份推荐没有缓存配方（程序重启过），重跑一次 k 再看。"))
        return
    # 直接显示扫描时那份配方，**根本不联网**，也就不存在版本失效
    recipe = plan["recipe"]
    src = "扫描时缓存的那一份" if plan else "按 id 重新拉的"
    print(ui.dim(f"  （{src}，id {r['id']}）"))
    # 材料表 + 产物表 + 一行结论；核价用的是第 ⑤ 步那份数据，不联网、不重复
    render_pick(r, recipe, plan)
    # 看完要停一下：直接返回推荐界面会把上面这些顶掉，等于白看。
    while True:
        try:
            act = input(ui.bold("回车 回推荐 ｜ r 采纳 ｜ h 帮助 > ")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if act == "h":
            print()
            if help_fn:
                help_fn("detail")
            if pause_fn:
                pause_fn("按回车回详情 ...")
            continue
        break
    if act == "r":
        if not r.get("_passed"):
            print(ui.yellow(f"  注意：id {r['id']} 未过门槛（{r.get('_why') or '—'}），仍可按需采纳。"))
        msg = bookmark_pick(idx, picks, scores, conf)
        if msg:
            print(msg)

def accept_cached_picks(conf: dict) -> str:
    """验收守夜缓存：夜里找到的配方直接从缓存关注，不重扫、不回 cs2up。

    cs2up 的编号几分钟就换一批，早上按 id 已经指到别的配方了；能"验收/关注"的
    唯一凭据是守夜写下来的那份缓存（recipe + items，items 里带 BUFF 链接和磨损区间）。
    """
    import glob
    import json as _json
    from pathlib import Path
    from services import smart

    files = sorted(glob.glob(str(ROOT / "reports" / "watch_picks_*.json")), reverse=True)
    if not files:
        return ui.yellow("没有守夜缓存——先按 g 跑一夜，或用 `python src\\services\\watch.py`。")
    try:
        picks = _json.load(open(files[0], encoding="utf-8"))
    except (OSError, ValueError) as e:
        return ui.yellow(f"缓存读不出来：{type(e).__name__}")
    if not picks:
        return ui.yellow("缓存是空的。")

    print()
    print(ui.bold(f"守夜缓存 {len(picks)} 份（{Path(files[0]).name}，最新一批）："))
    rows = []
    for i, p in enumerate(picks, 1):
        b = p.get("buff") or {}
        be = (b.get("p_break_even") or 0) * 100
        rows.append([str(i), str(p["id"]), ui.money(p.get("real_cost") or 0),
                     f"{be:.0f}%", f"{p.get('score') or 0:.3f}",
                     str(p.get("title") or "")])
    print(ui.table(["#", "配方ID", "挂单核价", "保本率", "综合分", "配方"],
                   rows, ["<", ">", ">", ">", ">", "<"], optional=[5]))
    # 和 k 同源：按你设的「每批数量」在缓存里挑最优组合
    try:
        bal = float(conf.get("balance") or 0)
    except ValueError:
        bal = 0.0
    if bal <= 0:
        return ui.yellow("账上现金没填或为 0——先回今日按「9 现金」填一下。")
    bmin = max(1, int(conf.get("batch_min") or 1))
    bmax = max(1, int(conf.get("batch_max") or 3))
    combo, cspent, cprofit = smart.optimize_batch(picks, bal, min_size=bmin, max_size=bmax)
    if combo:
        ids = "、".join(str(p["id"]) for p in combo)
        print(ui.bold(f"最优组合（每批 {bmin}~{bmax} 份）：{ids}　"
                      f"合计成本 {ui.money(cspent)}　预计平均赚 {ui.money(cprofit)}"))
    try:
        raw = input(ui.bold("回车=买最优组合；输编号=只买那一份；q=算了：")).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return ""
    if raw == "q":
        return ""
    if raw.isdigit():
        idx = int(raw)
        chosen = [picks[idx - 1]] if 1 <= idx <= len(picks) else []
    else:
        chosen = combo
    if not chosen:
        return ui.yellow(f"没有第 {raw} 份")

    paths, spent_total = [], 0.0
    for i, p in enumerate(chosen, 1):
        plan = p.get("plan") or {}
        recipe = plan.get("recipe") or {}
        items = plan.get("items") or []
        if not recipe or not items:
            print(ui.red(f"  ! 第 {i} 份缓存里没有采购计划，跳过"))
            continue
        note = f"守夜缓存 综合分 {p.get('score') or 0:.3f}"
        try:
            info = run_pipeline.run_items(recipe, items, limit=None,
                                          max_pages=3, channel=None, note=note,
                                          pending=True)
        except SystemExit as e:
            print(ui.red(str(e)))
            continue
        spent_total += info.get("total") or 0
        if info.get("path"):
            paths.append(info["path"])
    if paths:
        return confirm_pending_purchase(paths, spent_total, conf)
    return ui.dim("没关注成。")

def bookmark_all_picks(picks: list[dict], scores: dict, conf: dict) -> str:
    """把所有推荐逐个关注掉（暂存），最后只确认一次购买。"""
    total = sum(r["real_cost"] for r in picks)
    print(ui.yellow(f"将对全部 {len(picks)} 份推荐逐个开浏览器关注，"
                    f"合计 ¥{total:.2f}（每份一分多钟，全程不付款）。"))
    print(ui.dim("  注意：这是「全部」推荐的钱，通常超过今日额度——"
                 "关注本身不花钱，但付款时按额度挑。"))
    try:
        if input("确认？输 y 继续：").strip().lower() != "y":
            print(ui.dim("取消。"))
            return ""
    except (EOFError, KeyboardInterrupt):
        print()
        return ""
    paths, spent = [], 0.0
    for i, _r in enumerate(picks, 1):
        t, p = _stage_pick(i, picks, scores)
        spent += t
        if p:
            paths.append(p)
    return confirm_pending_purchase(paths, spent, conf)
