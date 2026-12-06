r"""评分与门槛：纯函数，不联网、不读文件、不打印。

从 `services/smart.py` 抽出（2026-11 结构收敛）：这里只回答
"这份配方值多少分 / 过不过硬门槛 / 组合怎么挑"，输入是已经核过价的
results 与 plans；采集、核价、展示仍在 `smart.py` 与用例层。

改这里只需要跑 `tests/test_smart_reprice.py`——没有网络依赖。
"""

from __future__ import annotations

import math

# 智能搜的**质量底线**：每份推荐至少平均赚这么多（按 BUFF 现价和真实成本）。
# 用绝对金额而不是百分比——便宜的配方 500% ROI 也就几毛钱，照样是噪声。
# 想放宽或收紧，只改这一个数。
MIN_PROFIT = 1.0

# 双边粗筛的"压线区"：估计出来的收益在盈亏线上下这么宽的带子里就不判，
# 交给实测（校准系数只有一个数，压线的东西必须让真数据说了算）
GRAY = 0.05

# 「头号产物」= 明显赚钱的那几件：到手价 ≥ 成本 × 2，或者单件利润 ≥ ¥5。
# 「头号概率」= 这些产物的概率之和。
#
# 它和保本率的关系（容易记反）：头号产物一定是保本产物（≥2×成本 或 +¥5 都必然 ≥ 成本），
# 所以 **头号概率 ≤ 保本率**，两者之差就是"只够保本、不够惊喜"的那部分概率。
# 头号概率回答的是"有多大机会抽到真正值钱的那件"，不是"有多大机会不亏"。
HEAD_MULT = 2.0

HEAD_PROFIT = 5.0

def is_head(price: float, cost: float) -> bool:
    """这件产物算不算"明显盈利"（price 是到手价）。"""
    return cost > 0 and (price >= cost * HEAD_MULT or price - cost >= HEAD_PROFIT)

def head_prob(pairs: list[tuple[float, float]], cost: float) -> float:
    """头号产物的概率之和。pairs 是 (概率, 到手价)。"""
    return sum(p for p, price in pairs if is_head(price, cost))

def _probabilities(recipe: dict) -> tuple[list[float], str]:
    """产物概率：**本地优先**，本地算不全就退回配方站的数并标明口径。

    本地能算的判据是 `services.local_eval` 给出的概率全非空 ——
    也就是它依赖的池与跨源映射都齐。缺任何一项都退回第三方
    （README.md 硬约束 1：不一致先补数据缺口，不静默采用），并把口径写进返回值。

    注意：这里**只在本地算得全时**才替换，不做"部分本地 + 部分第三方"的混合 ——
    概率是归一化的一组数，混着用会让期望与保本率都失去意义。
    """
    stated = [float(o.get("probability") or 0) for o in (recipe.get("outputs") or [])]
    # 本地生成器给出的概率本身就是本地算的，不需要再经 evaluate_recipe 反推；
    # 而且它的 inputs 用中文收藏品名，去对 cs2up 的收藏品映射只会得到"未覆盖"。
    if str(recipe.get("source") or "") == "local":
        return stated, "本地生成器"
    try:
        from services import evaluate_recipe      # 只经门面访问新包

        ev = evaluate_recipe(recipe, rarity_id=str(recipe.get("rarity_id") or ""))
        if ev.complete:
            return [float(p) for p in ev.per_output if p is not None], "本地"
    except Exception:                                        # noqa: BLE001
        return stated, "配方站（本地不可用）"
    return stated, "配方站"

def metrics(recipe: dict, fee: float = 0.0) -> dict:
    """只看产物概率表就能算出来的指标——不用开浏览器。

    fee 是卖出产物的手续费率（当前默认 0）：产出要卖掉才有钱，所以期望、
    ROI、保本率都按**到手价**算；恢复扣费时只改 `scan.FEE_RATE`。
    """
    cost = float(recipe.get("cost") or 0)
    probs, prob_source = _probabilities(recipe)
    outs = [(p, float(o.get("price") or 0) * (1 - fee))
            for p, o in zip(probs, recipe.get("outputs") or [])]
    if not outs or cost <= 0:
        return {}
    E = sum(p * price for p, price in outs)
    E2 = sum(p * price * price for p, price in outs)
    if E <= 0:
        return {}
    sigma = math.sqrt(max(0.0, E2 - E * E))
    return {
        "cost": cost,
        # 概率口径：本地算得全就是"本地"，否则"配方站"。**必须随数传递**（README.md 硬约束 2）
        "prob_source": prob_source,
        "expected": E,
        "roi": E / cost - 1,
        "sigma": sigma,
        "sigma_ratio": sigma / E,
        "break_even": sum(p for p, price in outs if price >= cost),
        "head_prob": head_prob(outs, cost),
        "head_n": sum(1 for _p, price in outs if is_head(price, cost)),
        "multiple": max(price for _p, price in outs) / cost,
        "worst": min(price for _p, price in outs),
        "max_loss": max(0.0, cost - min(price for _p, price in outs)),
        # 原始 (概率, 到手价) 对：prescore 要按"估算的真实成本"重算保本率/倍率。
        # 只加这一项，不改上面任何按配方价算的字段（列表/详情还在用它们）。
        "pairs": outs,
    }

def prescore(m: dict, cost_scale: float = 1.0) -> float:
    """没开浏览器时的预判分。

    目标是"总成本不超现金、组合收益最大"（k 的唯一目的），所以价值必须是**绝对金额**
    （期望产出 − 成本），不能只用比率——否则预判分永远偏向便宜货，实测出来的组合
    就是"一堆几毛钱的"。再乘上：

        稳（保本率^1.5）× 一锤定音（头号倍率^0.5）

    k 实际调用时 `cost_scale=1.0`：预判分**只用配方价**，不拿“配方价 × 系数”
    估真实成本。真实成本一律开浏览器核；预判分只决定“哪几份值得花一分半去看”。
    """
    if not m:
        return 0.0
    cost = float(m.get("cost") or 0) * float(cost_scale or 1.0)
    if cost <= 0:
        return 0.0
    pairs = m.get("pairs") or []
    if pairs:
        ev = sum(p * price for p, price in pairs)
        be = sum(p for p, price in pairs if price >= cost)
        mult = max(price for _p, price in pairs) / cost
        profit = max(0.0, ev - cost)
        return (profit ** 0.5) * (be ** 1.5) * (mult ** 0.5)
    # 兼容只给聚合值的调用方（测试/外部脚本）：没有原始价对，就只能按原口径算
    profit = max(0.0, m["expected"] - cost)
    return ((profit ** 0.5) * (m["break_even"] ** 1.5)
            * (m["multiple"] ** 0.5))

def outcome_metrics(pairs: list[tuple[float, float]], cost: float,
                    fee: float = 0.0) -> dict:
    """给一组 (概率, 产物价格) 和一个真实成本，算产出端的收益结构。

    同一套公式，喂 cs2up 的报价就是"理论口径"，喂 BUFF 的现价就是"真实口径"。
    """
    net = [(p, price * (1 - fee)) for p, price in pairs]
    ev_net = sum(p * price for p, price in net)
    e2 = sum(p * price * price for p, price in net)
    sigma = math.sqrt(max(0.0, e2 - ev_net * ev_net))
    worst = min((price for _p, price in net), default=0.0)
    return {
        "ev_net": ev_net,
        "roi_net": (ev_net / cost - 1) if cost else None,
        "p_break_even": sum(p for p, price in net if price >= cost),
        "head_prob": head_prob(net, cost),
        "head_n": sum(1 for _p, price in net if is_head(price, cost)),
        "sigma_ratio": (sigma / ev_net) if ev_net else 0.0,
        # 头号产物（最贵的一件，到手价）能覆盖几轮成本：一次命中抵多少轮
        "multiple_net": (max((price for _p, price in net), default=0.0) / cost) if cost else 0.0,
        "worst_net": worst,
        "max_loss": max(0.0, cost - worst),
    }

def trust(res: dict) -> float:
    """账可不可信：真实成本比配方价高太多，说明配方那个价买不到。"""
    theory = res.get("theory_cost") or 0
    if not theory:
        return 0.0
    ratio = res["real_cost"] / theory
    return 1.0 if ratio <= 1.15 else 1.15 / ratio

def score(res: dict) -> float:
    """实测之后的最终分：稳（真实保本率）× 一锤定音（头号产物覆盖几轮真实成本）× 可信度。

    和 prescore 同一个形状，只是全部换成真数：保本率按 BUFF 现价 + 真实成本算，
    倍率用 BUFF 现价里最贵的那件 ÷ 真实成本。核不到价才退回 cs2up 报价。
    不再除 σ（它和倍率是同一根轴，罚两遍等于抹掉"大倍率"这一头）。
    """
    if res.get("error") or not res.get("complete"):
        return -1.0
    b = res.get("buff") or {}
    be = b.get("p_break_even")              # 按 BUFF 现价 + 真实成本算的保本率
    cov = b.get("multiple_net")             # 头号产物覆盖几轮成本
    if be is None:
        be = res.get("p_break_even") or 0
        cov = res.get("multiple_net") or 0
    be = float(be or 0)
    cov = float(cov or 0)
    if not be and not cov:
        return -1.0
    raw = (be ** 1.5) * (max(cov, 1.0) ** 0.5) * trust(res)
    # 超过"单份上限"不是罪，是偏好：扣一点分，让它排在同样条件但更便宜的后面，
    # 而不是直接出局。扣多少：超出比例越大扣越多，最多扣一半。
    over = res.get("_over_cap") or 0.0
    if over > 0:
        cap = res.get("_cap") or res["real_cost"]
        raw /= 1 + (over / cap)
    return raw

def honest_roi(res: dict) -> tuple[float | None, str]:
    """这份配方"能赚多少"，以及这个数是按谁家的价算的。

    优先 BUFF 现价；没核到就退回 cs2up 报价，并把口径标出来。
    """
    b = res.get("buff") or {}
    if b.get("roi_net") is not None:
        return b["roi_net"], "BUFF现价"
    return res.get("real_roi_net"), "cs2up报价"

# 哪些失败是"硬"的：钱、货、核价、亏损、赚不够 ¥1。放宽门槛也救不回来，
# 只能去改现金/价位档/等货。分开的意义：不要把"能救的"和"救不了的"混在一起问用户。
HARD_TAGS = ("出错", "中断", "凑不齐", "钱不够", "核价缺", "算不出", "不赚钱", "赚太少")

def is_hard(why: str) -> bool:
    return why.startswith("[") and why.split("]", 1)[0].lstrip("[") in HARD_TAGS

def net_profit(res: dict) -> float | None:
    """平均能赚多少：到手的期望产出 − 真实成本。优先 BUFF 现价口径。"""
    b = res.get("buff") or {}
    ev = b.get("ev_net")
    if ev is None:
        ev = res.get("expected_net")
    if ev is None:
        return None
    return float(ev) - float(res.get("real_cost") or 0)

def hard_ok(res: dict, budget: float, min_profit: float = MIN_PROFIT,
            max_sigma: float | None = None, min_keep: float | None = None,
            soft_cap: float | None = None,
            min_head: float | None = None) -> str:
    """逐条检查，返回**所有**失败原因（空串 = 可以进排名）。

    每条原因以类别开头（`[钱不够] …`），硬失败排在软失败前面。**一次把话说全**：
    以前只报第一条就停了，于是"钱不够"的配方看起来只要加钱就行——其实它可能同时
    还在亏钱。分开报之后，"加钱有没有用"一眼就能看出来。

    budget 是**账上现金**（硬约束：花费总价不能超过它）；
    soft_cap 是「4 成本区间」的上限、"单份上限"（偏好）：超了不剔，只扣点分、标出来，
    让用户自己决定要不要为它多花那几块钱。

    硬失败：出错 / 凑不齐 / 钱不够 / 核价缺 / 算不出 / 亏钱 / 赚太少（< ¥1）。
    软失败（用户设的门槛）：太看运气 / 保本率低。
    """
    hard: list[str] = []
    soft: list[str] = []
    if res.get("error"):
        hard.append(f"[出错] {res['error'][:40]}")
    if res.get("aborted"):
        hard.append(f"[中断] {res['aborted'][:60]}")
    if not res.get("complete"):
        hard.append(f"[凑不齐] 只凑到 {res.get('got')}/{res.get('need')} 件（区间里没货）")
    if res["real_cost"] > budget:
        hard.append(f"[钱不够] 真实成本 ¥{res['real_cost']:.2f}"
                    f" > 账上现金 ¥{budget:.2f}")
    # 产出核价查不全时不许进推荐：头号产物没有 BUFF 现价，
    # 收益就只能拿 cs2up 报价兜底——那正是"看着赚、买回来亏"的老毛病。
    if res.get("buff_head_missing"):
        hard.append("[核价缺] 头号产物查不到 BUFF 现价，收益撑不住")
    roi, src = honest_roi(res)
    if roi is None:
        hard.append("[算不出] 缺产物数据，算不出收益")
    elif roi < 0:
        hard.append(f"[不赚钱] 按{src}算，ROI {roi * 100:+.1f}%，是亏的")
    elif min_profit > 0:
        profit = net_profit(res)
        if profit is not None and profit < min_profit:
            hard.append(f"[赚太少] 平均赚 ¥{profit:.2f} < ¥{min_profit:.0f} 的底线")
    # 界面上设的 σ 和真保本率门槛，在智能搜这边也照样生效——
    # 否则"我明明设了 σ≤1.5，它却推了个 σ=4 的"就成了另一套规则。
    b = res.get("buff") or {}
    if max_sigma:
        sr = b.get("sigma_ratio")
        if sr is None:
            sr = res.get("sigma_ratio") or 0
        if sr > max_sigma:
            soft.append(f"[太看运气] 波动 {sr:.2f} > 上限 {max_sigma:g}")
    if min_keep:
        be = b.get("p_break_even")
        if be is None:
            be = res.get("p_break_even") or 0
        if be < min_keep:
            soft.append(f"[保本率低] 十次里只有 {be * 10:.0f} 次不亏，"
                        f"低于你设的 {min_keep * 10:.0f} 次")
    # 「头号概率」：明显盈利的产物（≥2×成本 或 单件赚 ≥¥5）出现的概率之和。
    # 它一定 ≤ 保本率，所以不能拿保本率替代它。
    if min_head:
        hp = b.get("head_prob")
        if hp is None:
            hp = res.get("head_prob")
        if hp is None:
            soft.append("[头号概率缺] 这份没算出明显盈利产物的概率")
        elif hp < min_head:
            soft.append(f"[头号概率低] {hp * 100:.0f}% < 你设的 {min_head * 100:.0f}%")
    if hard or soft:
        return "；".join(hard + soft)
    # 超过单份上限：不剔，记下来（界面会标出来，打分也会扣一点）
    if soft_cap and res["real_cost"] > soft_cap:
        res["_over_cap"] = res["real_cost"] - soft_cap
        res["_cap"] = soft_cap
    return ""

def near_misses(dropped: list, budget: float, *,
                max_sigma: float | None = None,
                min_keep: float | None = None, top: int = 4) -> list[tuple[dict, str]]:
    """差一点就过关的那几份——按"差多少"排序，并直接说改哪个数能放它进来。

    为什么要有这个：一份都没过关时，只告诉用户"都不赚钱"等于让他自己从头猜。
    真实情况往往是"保本率差一点点"或"波动刚好超一点"——
    把差额写出来，用户动一个数字就能继续。
    """
    rows = []
    for r, why in dropped:
        # 硬失败（钱不够/凑不齐/亏钱/核价缺）放宽门槛也救不回来，不进"差一点"清单：
        # 把它们列出来会让人以为"动一个门槛就能买"，而实际要动的是钱或价位档。
        if is_hard(why):
            continue
        cat = why.split("]", 1)[0].lstrip("[") if why.startswith("[") else ""
        b = r.get("buff") or {}
        fix = ""
        gap = 9e9
        if cat == "保本率低" and min_keep:
            be = b.get("p_break_even") or 0
            gap = (min_keep - be)
            fix = (f"十次里 {be * 10:.0f} 次不亏（你设 {min_keep * 10:.0f} 次）"
                   f"→ 差 {gap * 10:.0f} 次")
        elif cat == "太看运气" and max_sigma:
            sr = b.get("sigma_ratio") or 0
            gap = (sr - max_sigma) / max(max_sigma, 0.01)
            fix = f"波动 {sr:.2f}（你设 ≤{max_sigma:g}）"
        else:
            continue
        rows.append((gap, r, f"{cat}：{fix}"))
    rows.sort(key=lambda x: x[0])
    return [(r, txt) for _g, r, txt in rows[:top]]

def rank(results: list[dict], plans: list[dict], budget: float,
         min_profit: float = MIN_PROFIT, max_sigma: float | None = None,
         min_keep: float | None = None,
         soft_cap: float | None = None,
         min_head: float | None = None) -> tuple[list, list]:
    """⑤ 实测之后排序。返回 (能排名的, 被硬约束剔掉的)。"""
    by_id = {p["id"]: p for p in plans}
    kept, dropped = [], []
    for r in results:
        # 先算分：没过门槛的也要有综合分，t 的前 5 才能按分排、供查验。
        r["_score"] = score(r)
        r["_m"] = metrics(by_id[r["id"]]["recipe"])
        why = hard_ok(r, budget, min_profit, max_sigma, min_keep, soft_cap, min_head)
        if why:
            r["_why"] = why
            dropped.append((r, why))
            continue
        r["_why"] = ""
        kept.append(r)
    kept.sort(key=lambda x: -x["_score"])
    return kept, dropped

# 「换一批也可能一样」的硬失败不该占推荐表：买不起、页面中断、出错。
# 它们不是"供你查验的差一点"，而是根本没法执行；以前会出现
# 「现金 ¥25，推荐表里排着 ¥140 的配方」这种误导（2026-11 用户实报）。
TOP_EXCLUDE_TAGS = ("钱不够", "中断", "出错", "算不出")

def top_scored(results: list[dict], n: int = 5) -> list[dict]:
    """按综合分取前 n 份——t 里给用户查验用。

    只看完整核到价的；**买不起 / 中断 / 出错**的不进表（它们不是候选）；
    同一份配方（收藏品组合+配对）跨批次只留一份。
    """
    seen, out = set(), []

    def score_of(r: dict) -> float:
        value = r.get("_score")
        return float(value) if value is not None else -1.0

    for r in sorted(results, key=score_of, reverse=True):
        if r.get("error") or not r.get("complete"):
            continue
        why = str(r.get("_why") or "")
        if any(tag in why for tag in TOP_EXCLUDE_TAGS):
            continue
        key = r.get("_key") or r.get("id")
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
        if len(out) >= n:
            break
    return out

def optimize_batch(kept: list[dict], budget: float, *,
                   min_size: int = 1, max_size: int = 3
                   ) -> tuple[list[dict], float, float]:
    """在「总成本 ≤ 账上现金」的前提下挑一个**组合**。

    这就是 k 的全部目的。用户会设「每批数量区间」[min_size, max_size]：
    优先把数量往 max_size 凑（分散风险、每份都过了质量底线），凑不到就退到 min_size，
    再往下能买几份算几份（至少 1 份）。

    同一数量下，主目标仍是「预计平均赚」总和最大；但只要两组收益在 5%（且至少
    ¥0.10）以内，就优先选**最坏合计亏更小**的那组，再看保本率。这是为了长期活着：
    多赚一毛钱不值得多冒几块钱的尾部风险。

    返回 (选中的几份, 合计成本, 预计平均赚多少)。候选很少（实测过关的通常个位数），
    直接枚举组合；组合数太大时才退回贪心。
    """
    if not kept or budget <= 0:
        return [], 0.0, 0.0
    cents = 100
    items = []
    for r in kept:
        cost_c = int(round(float(r.get("real_cost") or 0) * cents))
        prof = net_profit(r)
        if prof is None or cost_c <= 0:
            continue
        be = (r.get("buff") or {}).get("p_break_even")
        if be is None:
            be = r.get("p_break_even") or 0
        worst = (r.get("buff") or {}).get("max_loss")
        if worst is None:
            worst = r.get("max_loss") or 0
        items.append((r, cost_c, int(round(prof * cents)), float(be),
                      int(round(float(worst) * cents))))
    if not items:
        return [], 0.0, 0.0

    limit = int(budget * cents)
    max_size = max(1, min(int(max_size or 3), len(items)))
    if len(items) <= 40 and max_size <= 5:
        from itertools import combinations
        # 数量从大到小：先尽量凑够 max_size 份
        for size in range(max_size, 0, -1):
            # 两遍扫：第一遍找最高收益，第二遍在“同收益档”里挑回撤小的。
            # 不把组合存成列表——40 选 5 有 65 万组，存下来太占内存。
            best_profit = None
            for combo in combinations(range(len(items)), size):
                if sum(items[i][1] for i in combo) > limit:
                    continue
                profit = sum(items[i][2] for i in combo)
                if best_profit is None or profit > best_profit:
                    best_profit = profit
            if best_profit is None:
                continue
            tol = max(int(round(0.10 * cents)), int(round(best_profit * 0.05)))
            best_key = None
            best_combo = None
            for combo in combinations(range(len(items)), size):
                if sum(items[i][1] for i in combo) > limit:
                    continue
                profit = sum(items[i][2] for i in combo)
                if profit < best_profit - tol:
                    continue
                worst = sum(items[i][4] for i in combo)
                be = sum(items[i][3] for i in combo)
                key = (worst, -be, -profit)      # 回撤小 → 保本高 → 赚得多
                if best_key is None or key < best_key:
                    best_key, best_combo = key, combo
            if best_combo is not None:
                chosen = [items[i][0] for i in best_combo]
                return (chosen,
                        sum(float(r["real_cost"]) for r in chosen),
                        sum((net_profit(r) or 0.0) for r in chosen))
        return [], 0.0, 0.0

    # 组合数太大的退路：按利润从高到低，能装下的就往里放，最多 max_size 份
    order = sorted(items, key=lambda t: -t[2])
    chosen, spent = [], 0.0
    for r, cost_c, _p, _b in order:
        c = cost_c / cents
        if len(chosen) >= max_size:
            break
        if spent + c <= budget + 1e-9:
            chosen.append(r)
            spent += c
    return chosen, spent, sum((net_profit(r) or 0.0) for r in chosen)

def pareto_front(kept: list[dict]) -> list[int]:
    """在 4 个目标上都不被支配的配方 id（收益↑ 保本率↑ σ↓ 成本↓）。

    老实说：候选只有个位数时，Pareto 前沿往往等于"几乎全部"，
    区分度很低——所以它只用来**标注**，不用来排序。
    """
    def dom(a, b, ra, rb):
        # 用 honest_roi：有 BUFF 现价就按现价比，没有才退回报价口径，
        # 否则"按现价亏、按报价赚"的配方会被算成前沿上的一员。
        ra_roi, _ = honest_roi(ra)
        rb_roi, _ = honest_roi(rb)
        ra_be = (ra.get("buff") or {}).get("p_break_even")
        rb_be = (rb.get("buff") or {}).get("p_break_even")
        ra_sr = (ra.get("buff") or {}).get("sigma_ratio")
        rb_sr = (rb.get("buff") or {}).get("sigma_ratio")
        ra_be = ra.get("p_break_even") if ra_be is None else ra_be
        rb_be = rb.get("p_break_even") if rb_be is None else rb_be
        ra_sr = ra.get("sigma_ratio") if ra_sr is None else ra_sr
        rb_sr = rb.get("sigma_ratio") if rb_sr is None else rb_sr
        ra_roi = -9.0 if ra_roi is None else ra_roi
        rb_roi = -9.0 if rb_roi is None else rb_roi
        better = (ra_roi >= rb_roi
                  and (ra_be or 0) >= (rb_be or 0)
                  and (ra_sr or 9) <= (rb_sr or 9)
                  and ra["real_cost"] <= rb["real_cost"])
        strict = (ra_roi > rb_roi
                  or (ra_be or 0) > (rb_be or 0)
                  or (ra_sr or 9) < (rb_sr or 9)
                  or ra["real_cost"] < rb["real_cost"])
        return better and strict

    front = []
    for a in kept:
        if not any(dom(b, a, b, a) for b in kept if b is not a):
            front.append(a["id"])
    return front

