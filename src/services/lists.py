r"""采购清单的写出与自检：**纯数据变换**，不打印、不读 stdin。

从 `services/run_pipeline.py` 抽出（2026-11 结构收敛）：
TUI 负责问，Web 负责展示，这里只负责"把一份配方 + 浏览器实测结果
变成一份可复核的 Markdown 清单"，并回答"这份清单里的数字自洽吗"。

调用方：
  * `services/run_pipeline.run_items()` —— 关注完写清单
  * `docs/WEB接口.md`                 —— Web 写操作同一入口
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import uuid
from pathlib import Path

from domain.text import split_wear_suffix
from domain.wear import wear_quality_zh
from paths import LISTS, PENDING, TMP

def default_note(recipe: dict, *, cost: float | None = None,
                 fee: float = 0.0) -> str:
    """没传 note 时，用配方自己的产物表算一行「综合分 / 保本率 / 平均赚 / 最差亏」。

    为什么要有：`k` 采纳的清单带的是实测评价，而 `l` 采纳的清单以前**什么都没有**——
    两条采纳路径写出来的清单不一样。这里补一个同口径的默认值，
    两边格式统一；`k` 显式传入实测值时不覆盖。
    """
    outs = recipe.get("outputs") or []
    cost = float(cost if cost is not None else (recipe.get("cost") or 0))
    if not outs or cost <= 0:
        return ""
    pairs = [(float(o.get("probability") or 0),
              float(o.get("price") or 0) * (1 - fee)) for o in outs]
    ev = sum(p * v for p, v in pairs)
    be = sum(p for p, v in pairs if v >= cost)
    worst = min((v for _p, v in pairs), default=cost)
    cov = max((v for _p, v in pairs), default=0.0) / cost
    score = (be ** 1.5) * (max(cov, 1.0) ** 0.5) if be else 0.0
    return (f"综合分 {score:.3f} ｜ 保本率 {be * 100:.0f}% ｜ "
            f"平均赚 ¥{ev - cost:.2f} ｜ 最差亏 ¥{max(0.0, cost - worst):.2f}")

def validate_recipe(recipe: dict, *, size: int | None = None) -> list[str]:
    """配方在**进入界面 / 写出清单之前**的自检：返回问题列表（空 = 通过）。

    目的不是替用户判断值不值得买，而是挡住"字段缺失被当成 0 显示"这类失真：
      * 材料缺磨损区间 → 算不了产物磨损；
      * 产物缺价 → 界面会显示成 ¥0.00，看着像免费；
      * 件数不等于合同件数 → 这份配方根本不能汰换。
    """
    issues: list[str] = []
    inputs = recipe.get("inputs") or []
    outputs = recipe.get("outputs") or []
    if not inputs:
        issues.append("没有材料表")
    if not outputs:
        issues.append("没有产物表")
    total = 0
    for i, it in enumerate(inputs, 1):
        name = str(it.get("cn") or it.get("name") or f"第 {i} 项")
        cnt = int(it.get("count") or 0)
        total += cnt
        if cnt <= 0:
            issues.append(f"材料「{name}」件数为 0")
        if it.get("min_float") is None or it.get("max_float") is None:
            issues.append(f"材料「{name}」缺皮肤整款区间，算不了产物磨损")
        if it.get("bin_lo") is None or it.get("bin_hi") is None:
            issues.append(f"材料「{name}」缺买入磨损窗口")
    want = int(size or recipe.get("contract_size") or 10)
    if total and total != want:
        issues.append(f"材料合计 {total} 件 ≠ 合同 {want} 件")
    for i, o in enumerate(outputs, 1):
        name = str(o.get("cn") or o.get("name") or f"第 {i} 项")
        if float(o.get("probability") or 0) <= 0:
            issues.append(f"产物「{name}」概率为 0")
        if o.get("price") in (None, "", 0):
            issues.append(f"产物「{name}」缺价（界面会显示 —，不是免费）")
    if float(recipe.get("cost") or 0) <= 0:
        issues.append("配方成本为 0 或缺失")
    return issues

def realise_wear(recipe: dict, summary: list[dict]) -> dict | None:
    """用**实际买到的每一件的磨损**重算产物会落到哪一档。

    为什么必须有这一步：搜索时的磨损预测只能假设"材料落在买入窗口的某个位置"，
    而 BUFF 上按最低价买到的货集中在窗口**上沿**。2026-11-17 真实事故：
    一份 FN 档配方预估"全部崭新出厂"，实买材料平均档内位置 0.79，
    汰换出来只有 1 件崭新、其余全部略有磨损。买了之后手里躺着 10 个精确磨损，
    不算一遍就是把已知的答案藏起来。

    返回 `{"avg_u", "n", "outputs": [{"cn","wear","tier","prob"}]}`；
    材料或产物缺区间时返回 `None`（不猜）。
    """
    inputs = recipe.get("inputs") or []
    if not inputs or len(inputs) != len(summary):
        return None
    us: list[float] = []
    positions: list[float] = []
    for it, sm in zip(inputs, summary):
        mn, mx = it.get("min_float"), it.get("max_float")
        if mn is None or mx is None or float(mx) <= float(mn):
            return None
        b_lo, b_hi = it.get("bin_lo"), it.get("bin_hi")
        picked = sm.get("picked") or []
        if not picked:
            return None
        for p in picked:
            w = p.get("wear")
            if w is None:
                return None
            us.append(min(1.0, max(0.0, (float(w) - float(mn)) / (float(mx) - float(mn)))))
            if b_lo is not None and b_hi is not None and float(b_hi) > float(b_lo):
                positions.append(min(1.0, max(0.0, (float(w) - float(b_lo))
                                              / (float(b_hi) - float(b_lo)))))
    if not us:
        return None
    avg_u = sum(us) / len(us)
    avg_pos = (sum(positions) / len(positions)) if positions else None
    outs = []
    for o in recipe.get("outputs") or []:
        mn, mx = o.get("min_float"), o.get("max_float")
        if mn is None or mx is None or float(mx) <= float(mn):
            continue
        w = avg_u * (float(mx) - float(mn)) + float(mn)
        outs.append({"cn": str(o.get("cn") or o.get("name") or ""),
                     "wear": w, "tier": wear_quality_zh(w),
                     "prob": float(o.get("probability") or 0)})
    if not outs:
        return None
    return {"avg_u": avg_u, "avg_pos": avg_pos, "n": len(us), "outputs": outs}

def recipe_version_id(recipe: dict) -> str:
    """配方结构的内容指纹。排序、报价及由磨损预测决定的产物展示档位不参与。"""
    def pack(row):
        return json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    inputs = sorted(pack([m.get("cn") or m.get("name"), m.get("collection"), m.get("kind"),
                          m.get("count"), m.get("bin_lo"), m.get("bin_hi"), m.get("target_lo"),
                          m.get("target_hi"), m.get("min_float"), m.get("max_float")])
                    for m in recipe.get("inputs", []))
    outputs = sorted(pack([split_wear_suffix(o.get("cn") or o.get("name") or "")[0], o.get("collection"),
                           o.get("kind"), o.get("probability"), o.get("min_float"), o.get("max_float")])
                     for o in recipe.get("outputs", []))
    identity = ["forge-rules-1", recipe.get("contract_type"), recipe.get("contract_size", 10),
                recipe.get("rarity_id"), sorted(pack(x) for x in (recipe.get("_local_key") or [])), inputs, outputs]
    return hashlib.sha256(pack(identity).encode()).hexdigest()


def write_list(recipe: dict, detail_id: int, summary: list[dict], dry: bool,
               note: str = "", pending: bool = False) -> Path:
    """写出给人照着付款的采购清单（markdown）。"""

    def cell(text, limit: int = 80) -> str:
        """把任意文本塞进表格单元格前先洗一遍。

        踩过的坑：某次失败信息里带了 429 错误页的**原始 HTML**（多行），
        直接写进去就把整张 markdown 表格撕开了——清单看着还是清单，
        实际从那一行开始全乱。
        """
        t = re.sub(r"<[^>]*>", " ", str(text or ""))
        t = re.sub(r"\s+", " ", t).strip()
        return t[:limit] + ("…" if len(t) > limit else "")

    created = dt.datetime.now().astimezone()
    now = created.strftime("%Y-%m-%d %H:%M")
    total = sum((x["price"] or 0) for r in summary for x in r["picked"])
    wanted = sum(r["want"] for r in summary)
    got = sum(len(r["picked"]) for r in summary)
    # 评价按**所选挂单报价**算，不按配方估算价——否则清单上「合计 ¥5.60」
    # 而评价里的保本率是按 ¥4.84 算的，两个数对不上（2026-11 评审发现）。
    note = note or default_note(recipe, cost=total or None)
    issues = validate_recipe(recipe)
    # 演练（dry）允许残缺：它本来就是"看看会写成什么样"。
    # 真清单（会进 tmp/pending 或 lists）不允许没有材料表/产物表/成本——
    # 那种清单进了账本只会变成一笔算不清的支出。
    fatal = [x for x in issues if x in ("没有材料表", "没有产物表", "配方成本为 0 或缺失")]
    if fatal and not dry:
        raise SystemExit("这份配方不能写清单：" + "；".join(fatal))
    lines = [
        f"# 采购清单（{'演练' if dry else '已关注'}）",
        "",
        f"- 生成时间：{now}",
        f"- 采购单号：{uuid.uuid4().hex}",
        f"- 配方指纹：{recipe_version_id(recipe)}",
        f"- 报价记录：{created.isoformat(timespec='seconds')}（本地记录时间；材料为所选 BUFF 挂单，不是付款时间）",
        "- 实付：￥（待填，仅凭本人确认）",
        # 程序不知道卖家何时发货；这是唯一真正决定冷却的时刻。
        # 留空时按生成时间 + 7 天 6 小时估算，仅供提醒。
        "- 实际解锁：（待填；留空按生成时间 + 7 天 6 小时估算，仅提醒）",
        f"- 配方 id：{detail_id}　版本：{recipe.get('_version')}",
        f"- 配方：{recipe.get('recipe')}",
        f"- 配方声称：成本 ￥{float(recipe.get('cost') or 0):.2f}；"
        f"期望产出 ￥{float(recipe.get('expected_value') or 0):.2f}；"
        f"ROI {float(recipe.get('roi') or 0) * 100:+.1f}%",
    ]
    if note:
        # 下单当时"程序怎么评价这份配方"的记录，紧跟配方声称——一行放得下，不用铺开。
        # 留着它，是将来回头检验评分准不准的唯一凭据——没有这条，评分永远只是我拍的。
        lines.append(f"- 综合评价：{note}")
    lines += [
        # 待填项不用下划线：markdown 里 `______` 会被当成加粗语法，渲染出来是花的
        # 汰换永远要凑够件数才成立，所以"计划 10 件、实际 10 件"是废话——
        # 只有**没凑齐**才是信息（那说明有几件区间里没货），所以只在这种情况下多说一句。
        (f"- 合计 ￥{total:.2f}，售出 ￥（待填）"
         + (f"　（要 {wanted} 件，只凑到 {got} 件）" if got < wanted else "")),
        "- 汰换产出：（待填）",
        "",
    ]
    if issues:
        lines += ["> ⚠ 数据自检发现的问题（不影响已花的钱，只影响表里的估计）：", ]
        lines += [f"> - {issue}" for issue in issues]
        lines.append("")

    # 「可能产出」放在**材料之后**（先看买什么，再看会出什么；回填时也顺这个顺序读）。
    # 表格里的名字带 `|`（"MP9 | 噬裂"），必须转义成 `\|`，否则 markdown 表格会被撕开。
    def md_cell(name: str) -> str:
        return name.replace("|", "\\|")

    for i, r in enumerate(summary, 1):
        sub = sum((x["price"] or 0) for x in r["picked"])
        lo, hi = r.get("bin_lo"), r.get("bin_hi")
        wear_note = f"，磨损 {lo}~{hi}" if lo is not None and hi is not None else ""
        lines.append(f"## {i}. {r['title']}")
        lines.append("")
        lines.append(f"需要 {r['want_total']} 件，本单 {len(r['picked'])} 件，小计 ¥{sub:.2f}"
                     f"（区间内共见到 {r['seen_in_range']} 件{wear_note}）")
        lines.append("")
        # 表头带上磨损区间：这份材料买在哪个区间，一眼就知道。
        wear_hdr = f"磨损({lo}-{hi})" if lo is not None and hi is not None else "磨损"
        def order_ref(item):
            ref = str(item.get("orderid") or "")
            return ref if ref.isascii() and ref.isdigit() else None

        has_refs = any(order_ref(x) for x in r["picked"])
        lines.append(f"| # | {wear_hdr} | 价格 |" + (" 挂单号 |" if has_refs else ""))
        lines.append("| --- | --- | --- |" + (" --- |" if has_refs else ""))
        # 同款饰品按磨损升序（同磨损再按价格升序）：一眼看出这份料买在区间哪一段。
        for n, x in enumerate(sorted(r["picked"],
                                     key=lambda z: (float(z["wear"]),
                                                    float(z["price"] or 0))), 1):
            # 磨损按 BUFF 页面给的原始字符串写（页面是 ~17 位有效数字）；
            # 老数据/演练数据没有 wear_text 时退化成 17 位有效数字，
            # 绝不四舍五入到 10 位——清单是事后复算磨损的唯一凭据。
            wear_s = x.get("wear_text") or f"{float(x['wear']):.17g}"
            ref_cell = f" {order_ref(x) or '—'} |" if has_refs else ""
            lines.append(f"| {n} | {wear_s} | ¥{x['price']} |" + ref_cell)
        # 在售单号只供对照，不能当作库存单件编号。
        for f in (r.get("failed") or []):      # 没有失败项时也别把整份清单写崩
            lines.append(f"- ⚠ 失败：`{cell(f['orderid'], 40)}`　{cell(f['why'])}")
        avg = r.get("picked_avg_wear")
        if avg is not None and r.get("avg_in_target") is False:
            t_lo, t_hi = r.get("target_lo"), r.get("target_hi")
            where = (f"预测窗口 {float(t_lo):.4f}~{float(t_hi):.4f} 之外"
                     if t_lo is not None and t_hi is not None
                     else "预测窗口之外")
            lines.append(
                f"- ⚠ 实买 {len(r['picked'])} 件平均磨损 {float(avg):.4f}"
                f"（{where}）——产物档位已按实买磨损重算，可能和搜索时估计不同。")
        lines.append("")

    # 到实际解锁（或估算的 7 天 6 小时）后要填「汰换产出」，
    # 到时候不用回 cs2up 查。
    outs = recipe.get("outputs") or []
    realised = realise_wear(recipe, summary)

    def tier_mix(o: dict) -> list[tuple[str, float]]:
        """这件产物落到各磨损档的概率（来自本地磨损分布；没有分布时返回空）。"""
        mass = o.get("quality_mass") or {}
        if not mass:
            return []
        from domain.enums import WearQuality
        from domain.wear import wear_quality_zh
        # 档位代表值：用全局阈值中点换算成可读档位名
        mids = {WearQuality.FN: 0.035, WearQuality.MW: 0.11, WearQuality.FT: 0.265,
                WearQuality.WW: 0.415, WearQuality.BS: 0.725}
        out = [(wear_quality_zh(mids[WearQuality(k)]), float(v))
               for k, v in mass.items() if k in WearQuality.__members__]
        out.sort(key=lambda kv: -kv[1])
        return [(name, v) for name, v in out if v >= 0.1]
    if outs:
        lines += ["## 可能产出（填「汰换产出」时照抄这里）", "",
                  "| # | 产物 | 磨损品质 | 概率 | 参考价 |",
                  "| --- | --- | --- | --- | --- |"]
        real_tier = {str(o["cn"]): str(o["tier"]).replace("(", "").replace(")", "")
                     for o in (realised or {}).get("outputs", [])}
        degraded = repriced = 0
        entries = []
        for o in outs:
            full = str(o.get("cn") or o.get("name") or "")
            # 名字里本来就带磨损档位（"AWP | 砷化污染 (略有磨损)"），拆成两列更好抄
            wear = ""
            if full.endswith(")") and " (" in full:
                full, _, wear = full.rpartition(" (")
                wear = wear[:-1]
            # 买了之后用**真实材料的磨损**重算这一件会落到哪一档；
            # 和搜索时的估计不一致就标 ⚠（这正是"预估全崭新、实际全略磨"的坑）。
            real = real_tier.get(str(o.get("cn") or o.get("name") or ""))
            quoted = float(o.get("price") or 0)
            display_price = quoted
            if real:
                # 档位一旦变了，价格档位也跟着变：**必须按实际档位重新报价**，
                # 不能沿用搜索时那一档的价（2026-11-18：Tec-9|苏丹 实际久经沙场，
                # 表里却还挂着略有磨损的 ¥11.00，实际该档只有 ¥4.70）。
                price_now = None
                try:
                    from services.local_search import price_by_tier
                    price_now = price_by_tier(str(o.get("cn") or o.get("name") or "")).get(real)
                except Exception:                      # noqa: BLE001 —— 查不到就明说
                    price_now = None
                if wear and real != wear:
                    degraded += 1
                    wear_cell = f"{real} ⚠（原估 {wear}）"
                else:
                    wear_cell = real
                if price_now is not None:
                    display_price = price_now
                    if wear and real != wear:
                        repriced += 1
                        price_cell = (f"¥{price_now:.2f} ⚠（原估档 ¥{quoted:.2f}）"
                                      if quoted else f"¥{price_now:.2f}")
                    else:
                        price_cell = f"¥{price_now:.2f}"
                else:
                    display_price = 0.0
                    price_cell = ("—（该档无在售）" if quoted else "—")
            else:
                # 买之前也能看出"不是一定落那一档"：有本地磨损分布就写主档 + 份额。
                mix = tier_mix(o)
                wear_cell = wear
                if mix:
                    parts = " / ".join(f"{n} {v * 100:.0f}%" for n, v in mix[:2])
                    wear_cell = parts
                # 这一列是按磨损分布加权的估计价，不是某一档的挂单价。
                price_cell = f"≈¥{quoted:.2f}" if quoted else "—"
            entries.append((display_price, float(o.get("probability") or 0),
                            full, wear_cell, price_cell))
        # 产物表统一按**表里展示的价格**降序（同一价格再按概率）。
        entries.sort(key=lambda e: (-e[0], -e[1]))
        for i, (_price, prob, full, wear_cell, price_cell) in enumerate(entries, 1):
            lines.append(f"| {i} | {md_cell(full)} | {md_cell(wear_cell)} | "
                         f"{prob * 100:.1f}% | {price_cell} |")
        lines.append("")
        if realised:
            lines.append(
                f"- 实买材料归一化磨损 **{realised['avg_u']:.4f}**"
                f"（{realised['n']} 件，逐件按皮肤整款区间归一化）")
            if degraded:
                pos_txt = ""
                if realised.get("avg_pos") is not None:
                    pos_txt = f"本次档内平均位置 {realised['avg_pos']:.2f}　"
                tier_txt = ""
                try:
                    from services.calibration import band_position
                    from services.wear_view import _tier_of_recipe
                    t = _tier_of_recipe(recipe)
                    if t is not None:
                        tier_txt = f"本档实测 {band_position().mean_of(t):.2f}"
                except Exception:                      # noqa: BLE001
                    pass
                lines.append(
                    f"- ⚠ **{degraded}/{len(outs)} 件产物的磨损档位比搜索时估计的差一档**："
                    f"按最低价买到的材料集中在买入窗口上沿"
                    f"（{pos_txt}{('；' + tier_txt) if tier_txt else ''}）。"
                    f"表里的价格已按**重算后的档位**重新取值"
                    f"（{repriced} 件有该档在售价；查不到的写「该档无在售」，不拿旧档的价充数）。")
            lines.append("")
            lines.append("> 参考价口径：买之前是**按磨损分布加权的估计**（本地快照，标 ≈）；"
                         "买之后换成**实际档位的快照价**（标 ⚠ 的是和原估档不同）。"
                         "卖出时以 BUFF 当时挂单价为准。")
    # 演练的结果**不进 lists/**：那里是账本，账本只记真花掉的钱。
    # 以前演练也写进 lists/，于是它被当成一份"买了但还没卖"的记录，
    # 混进"该汰换了"、混进评分相关性——这是实打实的污染。
    # 已关注但还没确认购买的清单写 tmp/pending/：lists/ 只收“真花过钱”的单。
    out_dir = TMP if dry else (PENDING if pending else LISTS)
    out_dir.mkdir(parents=True, exist_ok=True)
    # 文件名必须带时间戳：`detail_id` 只对当时那一版有效，
    # 一周后同一个编号可能指到完全不同的配方——那时再买，就会把今天这份清单**覆盖掉**。
    # 格式是 `buy_list_<时间>_<配方id>.md`（演练则是 `dryrun_<时间>_<配方id>.md`），
    # 时间在前，一眼能按时间排。
    stamp = created.strftime("%Y%m%d-%H%M")
    prefix = "dryrun" if dry else "buy_list"
    out = out_dir / f"{prefix}_{stamp}_{detail_id}.md"
    n = 1
    while True:
        try:
            with out.open("x", encoding="utf-8") as f:
                f.write("\n".join(lines))
            return out
        except FileExistsError:
            n += 1
            out = out_dir / f"{prefix}_{stamp}_{detail_id}-{n}.md"

