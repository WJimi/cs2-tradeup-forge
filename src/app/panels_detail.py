#!/usr/bin/env python3
"""详情页：三张表里的两张（配方材料 + 配方产出）与磨损/分布说明。

从 `app/shell.py` 拆出（阶段 6 第 2 步），只搬函数，不改文案与计算。
依赖方向：本模块只收参数、只用 `services` / `ui`，**不 import shell**。
"""

from __future__ import annotations

import ui
from services import run_pipeline
from services import verify


def split_wear(cn: str) -> tuple[str, str]:
    """「M4A4 | 变频器 (略有磨损)」→（名字, 磨损档）；没有档位返回「—」。

    统一走 `domain.text.split_wear_suffix`：中文/英文档位都认、
    展示注解（⚠）先剥掉——不再每个入口各写一套。
    """
    from domain.text import split_wear_suffix

    name, tier = split_wear_suffix(cn)
    return name, (tier or "—")


def render_pick(r: dict, recipe: dict, plan: dict | None) -> None:
    """详情：**两表一结论**——全项目统一的三张表里的两张。

    一张是「配方材料」，一张是「配方产出」，上面一行是"值不值"的结论。
    列的含义都在详情页的 h 帮助里，这里不再重复解释。要看核价的原始列（cs2up、价差、在售），
    用命令行的 `python src\\services\\verify.py <id>`。
    """
    title = recipe.get("display_title") or recipe.get("recipe") or ""
    try:
        issues = run_pipeline.validate_recipe(recipe)
    except Exception:                                     # noqa: BLE001
        issues = []
    if issues:
        print(ui.yellow("  ⚠ 数据自检：" + "；".join(issues[:3])
                        + ("（其余从略）" if len(issues) > 3 else "")))
    rarity = run_pipeline.RARITY_ZH.get(str(recipe.get("rarity_id") or ""), "")
    nxt = str(recipe.get("next_rarity_label") or "")
    print(ui.bold(title))
    print(ui.dim(f"  {rarity}→{nxt}　{recipe.get('collection_matchup') or '-'}"
                 f"　版本 {recipe.get('_version')}"))

    real = float(r.get("real_cost") or 0)
    quote = float(recipe.get("cost") or 0)
    fee = float(r.get("_fee") or 0)
    # 扫过真实成本的（智能搜的推荐）就用真实成本当基准；没扫过的（列表里直接看配方）
    # 只能拿配方价，但那要明说，不然又是"两个基准各说一套"。
    scanned = real > 0
    base = real or quote
    base_label = "挂单核价" if scanned else "配方估价"
    info = verify.analyse(r.get("buff_out") or [], base, fee)
    if info:
        bits = [f"{base_label} {ui.money(base)}"]
        if scanned and quote:
            bits.append(f"（配方价 {ui.money(quote)}）")
        bits.append(f"期望产出 {ui.money(info['ev_now'])}")
        # ROI / 预期利润 不给用户看（需求 13）：容易被一件低概率高价产物抬成彩票，
        # 只留作程序内部筛选。值不值看安全垫 + 产出表里标绿的价。
        print("  " + "　".join(bits))
        second = []
        if info["cushion"] is not None:
            second.append(f"安全垫 {info['cushion'] * 100:.0f}%")
        if info["breakeven"] > 0 and info["top_now"]:
            second.append(f"最脆弱 {info['top']['cn']} 现价 {ui.money(info['top_now'])}"
                          f" → {ui.money(info['breakeven'])} 才归零")
        if second:
            print(ui.dim("  " + "　".join(second)))
    else:
        print(f"  {base_label} {ui.money(base)}" + ui.dim("（这次没取到产物现价）"))

    mats = r.get("materials") or []
    items = (plan or {}).get("items") or []
    if mats:
        print()
        rows = []
        for i, m in enumerate(mats, 1):
            it = items[i - 1] if i - 1 < len(items) else {}
            lo, hi = it.get("bin_lo"), it.get("bin_hi")
            wear = f"{lo}-{hi}" if lo is not None and hi is not None else "—"
            name = str(m.get("title") or it.get("cn") or "")[:34]
            # 两张口径进同一张表：配方单价/售价最低 在没扫过时来自配方+CSQAQ，
            # 扫过时来自缓存里的采购条件；小计在扫过后就是真实小计。
            unit = m.get("unit")
            if unit is None:
                unit = float(it.get("unit_price") or 0)
            low = m.get("buff")
            if low is None:
                low = it.get("buff_sell_price")
            rows.append([
                str(i), name, f"×{m.get('want')}", wear,
                ui.money(unit) if unit else ui.dim("—"),
                ui.money(low) if low else ui.dim("—"),
                ui.money(m.get("cost")),
            ])
        total = real or sum(float(m.get("cost") or 0) for m in mats)
        # 总计只把金额放在「小计」这一栏下（单价和总额不能混进同一列）
        rows.append(["", "", "", "", "", "", ui.bold(ui.money(total))])
        print(ui.table(["#", "配方材料", "数量", "磨损区间", "配方单价", "商品最低挂单", "小计"],
                       rows, [">", "<", ">", "^", ">", ">", ">"]))

    outs = r.get("buff_out") or []
    estimated = False
    if not outs:
        # 现价没取到 ≠ 没有产物表：磨损品质与概率分布是本地能算的，
        # 价格用配方/快照的估计并标 ≈，连估计都没有就标 —，绝不把整张表藏起来。
        outs = []
        for o in recipe.get("outputs") or []:
            outs.append({"cn": str(o.get("cn") or o.get("name") or ""),
                         "prob": float(o.get("probability") or 0),
                         "now": None, "cs2up": float(o.get("price") or 0),
                         "buy_num": None, "buy_price": None, "sell_num": None,
                         "_mass": o.get("quality_mass") or {}})
        estimated = bool(outs)
    if outs:
        print()
        if estimated:
            print(ui.dim("  产物现价没取到：下表价格是配方/快照估计（标 ≈；没有就 —），"
                         "磨损品质与概率仍按本地计算。"))
        rows = []
        for i, o in enumerate(sorted(outs, key=lambda x: -(x["now"] or x["cs2up"] or 0)), 1):
            name, wear = split_wear(o["cn"])
            if wear in ("", "—"):
                mass = o.get("_mass") or {}
                if mass:
                    q = max(mass.items(), key=lambda kv: kv[1])[0]
                    wear = {"FN": "崭新出厂", "MW": "略有磨损", "FT": "久经沙场",
                            "WW": "破损不堪", "BS": "战痕累累"}.get(str(q), "—")
            price = o["now"] or o["cs2up"]
            # 逐行区分口径：有 BUFF 现价 → 正常显示/标绿；
            # 只有配方/快照估计 → 前面加 ≈（不能冒充现价）；都没有 → —
            if o.get("now"):
                price_s = ui.price(price, over=base)
            elif price:
                price_s = f"≈{ui.money(price)}"
            else:
                price_s = ui.dim("—")
            # 头号产物（明显盈利：≥2×成本 或 单件赚 ≥¥5）的概率标绿，
            # 这样"头号概率"那一列是从哪几件加出来的，一眼能对上。
            from services import smart
            is_head = bool(price) and smart.is_head(float(price) * (1 - fee), base)
            prob_s = ui.green(f"{o['prob'] * 100:.1f}%") if is_head else f"{o['prob'] * 100:.1f}%"
            rows.append([str(i), name + (" ★" if is_head else ""), wear, prob_s, price_s])
        print(ui.table(["#", "可能产出", "磨损品质", "概率", "现价"],
                       rows, [">", "<", "^", ">", ">"]))
    _print_local_wear(recipe)
    _print_wear_pricing(recipe, base, fee, r.get("wear_head"), head_only=True)

    if info:
        for tag, f in info["flags"]:
            print(ui.red(f"  ← [{tag}] {f}"))


def _print_local_wear(recipe: dict) -> None:
    """详情页里补一行**本地算出来的**产物磨损预判（重构后你能直接看到的东西）。

    配方站只给一个"代表磨损"和档位；底层定义 §4.4 说产物磨损是**分布**
    （材料买在区间内哪一点、抽到哪件产物都影响它）。这一行给的是均值与
    p10~p90，以及最可能落在哪个档位。

    算不了就**不显示**（产物区间没校正过、或材料自身区间不全）——
    宁可这一行不出现，也不拿代表值冒充分布。
    """
    try:
        from services import wear_outlook      # 只经门面访问新包

        o = wear_outlook(recipe)
    except Exception:                                     # noqa: BLE001
        return
    if o is None:
        return
    print(ui.dim(f"  产物磨损（本地算）：{o.line()}"))


def _print_wear_pricing(recipe: dict, base: float, fee: float,
                        cached=None, head_only: bool = False) -> None:
    """详情页里再补一行：**按磨损分布**重估产物期望。

    为什么要这一行：配方站写的产物是"一件皮肤 + 一个档位 + 一个价"，
    而产物磨损是**分布**——同一件皮肤可能落在相邻两档，那两档的价常常差一倍。
    本地模型先算每种产物落在各档位的概率，再用**分档的真实价**加权，
    得到的才是这份配方卖出端真正的期望（算法见 `docs/使用手册.md` 与
    `services/tier_prices.py`）。

    数据来源分两种，**都不在这里联网**（详情页必须秒开）：

    * 智能搜（k）的第 ⑤b 步已经算过这一份 → 直接用它的结果（`cached`）；
    * 否则用**手上缓存**的档位价算一遍，覆盖不到就不显示这一行
      （要现查就用命令行 `wear_price.py` 或重跑 k）。
    """
    if base <= 0:
        return
    wp = cached
    if wp is None:
        try:
            from services import wear_price_recipe   # 只经门面访问新包

            wp = wear_price_recipe(recipe, fee=fee, cost=base, live=False)
        except Exception:                                 # noqa: BLE001
            return
    if wp is None or not wp.outcomes:
        return
    if cached is None and wp.covered_prob <= 0:
        return                      # 手上一档价都没有：不显示半截结论
    if head_only:
        # 这一份是"只对头号产物"算的：它的期望是整份配方期望里的一部分，
        # 所以不跟整份成本去比 ROI（那会算出一个没意义的数）。
        head = wp.outcomes[0]
        print(ui.dim(f"  头号产物（按磨损分布）：{head.mass_line()}"
                     f"　¥{wp.ev_single:.2f} → ¥{wp.ev_wear:.2f}"))
        return
    print(ui.dim("  " + wp.line()))


def _local_wear_cell(r: dict) -> str:
    """推荐表里的"最可能档位"一列：本地算的，算不了就显示 —。

    用**已经缓存**在推荐结果上的配方详情（`_plan.recipe`），不再联网、不再回 cs2up，
    所以这一列不影响 `k` 的速度。
    """
    try:
        from services import wear_outlook

        recipe = ((r.get("_plan") or {}).get("recipe")) or {}
        o = wear_outlook(recipe)
    except Exception:                                     # noqa: BLE001
        return ui.dim("—")
    if o is None:
        return ui.dim("—")
    mark = "" if o.covered_all else ui.dim("*")
    return f"{o.dominant}{mark}"
