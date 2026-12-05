#!/usr/bin/env python3
"""离线自测：智能搜的「产出核价」这条链路。

为什么要有它：这条链路只在联网 + 有令牌时才走得通，改错了平时看不出来，
等真跑一次 k（十几分钟）才发现就太贵了。这里把 CSQAQ 的接口换成本地假数据，
几毫秒跑完，专门验三件事：

    ① BUFF 现价能覆盖 cs2up 报价，重算出的 ROI 跟着变
    ② 按 BUFF 现价算是亏的配方，会被硬约束剔掉，不能靠报价混进推荐
    ③ 接口失败时退回报价口径，而不是崩掉
    ④ 平均赚不到 ¥1 的配方要被质量底线拦下
    ⑤ 推荐详情 kv 直接画第 ⑤ 步那张核价表，**不再联网查第二遍**
    ⑥ 主菜单的 v<序号> 也是两张表，且基准（配方价/真实成本）要标清楚
    ⑦ 单份上限是**软**约束：超一点但今天买得起 → 留下并标记；今天都买不起 → 才剔
    ⑧ 盈亏极值展示的是**扣掉成本后的净额**，不是产物原价

跑法：python tests\\test_smart_reprice.py     不需要网络，不需要令牌
"""

from __future__ import annotations

import contextlib
import io
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
time.sleep = lambda _s: None                    # 别等接口的 1.2 秒限速

from services import smart                                    # noqa: E402
from services import verify                                   # noqa: E402
from app import panels_detail                            # noqa: E402
from app import panels_picks                             # noqa: E402
from app import shell                                    # noqa: E402
from adapters import recipe_ids                               # noqa: E402
from services import run_pipeline                             # noqa: E402
import ui                                       # noqa: E402

ORIG_COLLECT_ROWS = verify.collect_rows        # ⑤ 里会被换掉，⑥ 要用回真的

FEE = 0.025
COST = 5.60          # BUFF 上真凑齐要花的钱（实测）
THEORY = 4.84        # 配方自己声称的成本

# 一份典型配方：一堆 4~6 元的产物，加上三件低概率高价货撑着期望
OUTS = [
    {"name": "m4", "cn": "M4A1消音版 | 翠珀金", "probability": 0.18, "price": 6.09},
    {"name": "de", "cn": "沙漠之鹰 | 霜寒之焰", "probability": 0.18, "price": 5.27},
    {"name": "mp7", "cn": "MP7 | 琥珀流光", "probability": 0.18, "price": 5.00},
    {"name": "mp9", "cn": "MP9 | 都市霸王", "probability": 0.18, "price": 4.90},
    {"name": "gal", "cn": "加利尔AR | 加利鳄", "probability": 0.18, "price": 4.89},
    {"name": "gl", "cn": "格洛克18型 | 核子花园", "probability": 0.033, "price": 11.21},
    {"name": "mag", "cn": "MAG-7 | 核芯破裂", "probability": 0.033, "price": 10.69},
    {"name": "aug", "cn": "AUG | 随机存取", "probability": 0.034, "price": 9.65},
]


def make_result(factor: float) -> tuple[dict, dict]:
    """造一份「已实测」的结果；factor = BUFF 现价相对 cs2up 报价的比例。"""
    recipe = {"recipe": "假配方 A X B", "cost": THEORY,
              "expected_value": 5.76, "outputs": OUTS}
    plan = {"id": 777, "title": recipe["recipe"], "recipe": recipe, "items": []}
    res = {"id": 777, "title": recipe["recipe"], "complete": True, "error": None,
           "real_cost": COST, "theory_cost": THEORY, "materials": [{"want": 8, "seen": 9}]}
    quoted = [(o["probability"], o["price"]) for o in OUTS]
    m = smart.outcome_metrics(quoted, COST, FEE)          # 先按 cs2up 报价算一套
    res.update({"real_roi_net": m["roi_net"], "p_break_even": m["p_break_even"],
                "sigma_ratio": m["sigma_ratio"], "max_loss": m["max_loss"]})

    def fake_prices_of(_token, names):
        return {n: {"goodId": 1000 + i} for i, n in enumerate(names)}

    def fake_call_retry(url, _payload, _token, tries=3):
        i = int(url.split("id=")[1]) - 1000
        q = OUTS[i]["price"]
        return {"data": {"goods_info": {
            "buff_sell_price": round(q * factor, 2),
            "buff_buy_num": 42, "buff_buy_price": round(q * 0.55, 2),
            "buff_sell_num": 300}}}

    verify.prices_of, verify.call_retry = fake_prices_of, fake_call_retry
    return res, plan


def main() -> int:
    failures = []

    # ① 现价比报价高 → 用真实口径重算，且头号产物的求购落到了结果上
    res, plan = make_result(1.06)
    quoted_roi = res["real_roi_net"]
    kept, dropped = smart.select([res], [plan], "token", budget=12.0, fee=FEE,
                                 min_profit=0.0)
    b = res["buff"]
    print(f"  ① 报价口径 ROI {quoted_roi * 100:+.0f}% → BUFF 口径 {b['roi_net'] * 100:+.0f}%")
    if not b["roi_net"] > quoted_roi:
        failures.append("现价更高时 ROI 应该跟着变高")
    if res["buff_missing"] != 0:
        failures.append("假数据里每个产物都有现价，不该有 missing")
    if res["liquidity_buy_num"] != 42 or not res["liquidity_now"]:
        failures.append("头号产物的求购信息没落到结果上")
    if not kept or dropped:
        failures.append("赚钱的那份应该进推荐")
    else:
        # 综合分必须按 BUFF 口径算出来——这正是"先排序后核价"那个 bug 的照妖镜：
        # 顺序一反，分数就会用报价口径，跟表格里显示的 ROI 对不上。
        want = (b["p_break_even"] ** 1.5
                * max(b["multiple_net"], 1.0) ** 0.5 * smart.trust(res))
        got = kept[0]["_score"]
        if abs(got - want) > 1e-6:
            failures.append(f"综合分 {got:.3f} 不是按 BUFF 口径算的（应为 {want:.3f}）")
        print(f"     综合分 {got:.3f}（按现价口径应为 {want:.3f}）"
              f"　{smart.reason(kept[0], kept[0]['_m'])}")

    # ② 现价比报价低 10% → 按真实口径是亏的，必须被剔掉，不能靠报价混进来
    res2, plan2 = make_result(0.90)
    quoted_roi2 = res2["real_roi_net"]
    kept2, dropped2 = smart.select([res2], [plan2], "token", budget=12.0, fee=FEE)
    print(f"  ② 报价口径 ROI {quoted_roi2 * 100:+.0f}% → BUFF 口径 "
          f"{res2['buff']['roi_net'] * 100:+.0f}%　"
          f"剔除原因：{dropped2[0][1] if dropped2 else '（没剔掉）'}")
    if quoted_roi2 > 0 > res2["buff"]["roi_net"]:
        if kept2:
            failures.append("按 BUFF 现价是亏的配方不该进推荐")
        if not dropped2 or "BUFF" not in dropped2[0][1]:
            failures.append("剔除原因应该写清是按哪个口径算的")
    else:
        failures.append("这个假数据的构造前提变了，检查 factor 和成本")

    # ③ 核价失败（接口挂了）时退回报价口径，而不是崩掉
    res3, plan3 = make_result(1.0)

    def boom(*_a, **_k):
        raise SystemExit("[网络错误] 假装接口挂了")

    verify.prices_of = boom
    smart.attach_buff_prices([res3], [plan3], "token", FEE)
    # 批量价失败不再直接出局：BUFF 直查/CSQAQ 详情仍可跑。
    # 允许标出 buff，但必须**如实记账**：查不到现价的产物算进 buff_missing，
    # 头号产物缺现价时 buff_head_missing 必须为真（硬门槛据此剔除）。
    if res3.get("buff"):
        rows3 = res3.get("buff_out") or []
        missing3 = sum(1 for row in rows3 if not row.get("now"))
        if missing3 != (res3.get("buff_missing") or 0):
            failures.append("buff_missing 与实际缺价产物数对不上")
        if res3.get("buff_head_missing") is False and any(not r.get("now") for r in rows3):
            failures.append("头号产物缺价时 buff_head_missing 必须为真")
    print(f"  ③ 批量价失败后：buff={'有' if res3.get('buff') else '无'}　"
          f"缺价 {res3.get('buff_missing')}　头号缺价 {res3.get('buff_head_missing')}")
    if res3.get("real_roi_net") is None:
        failures.append("核价失败时要保留报价口径的结果，不能把数据清空")
    print("  ③ 接口挂掉 → 保留报价口径，没崩")

    # ④ 微利（扣费后 +2% 左右）也要被拦：7 天冷却里价格漂一点就没了
    res4, plan4 = make_result(1.02)
    kept4, dropped4 = smart.select([res4], [plan4], "token", budget=12.0, fee=FEE)
    roi4 = res4["buff"]["roi_net"]
    profit4 = smart.net_profit(res4)
    print(f"  ④ 平均赚 ¥{profit4:.2f}（底线 ¥{smart.MIN_PROFIT:.0f}）　"
          f"{'剔除：' + dropped4[0][1] if dropped4 else '（没拦下来）'}")
    if not profit4 or profit4 >= smart.MIN_PROFIT:
        failures.append("这个假数据的构造前提变了（平均赚应该 < ¥1），检查 factor")
    else:
        if kept4 or not dropped4 or "底线" not in dropped4[0][1]:
            failures.append("平均赚不到 ¥1 的配方应该被拦下，并写明是底线问题")

    # ⑤ kv 详情必须用缓存，不许再联网查一遍
    res5, plan5 = make_result(1.06)
    picked5, _ = smart.select([res5], [plan5], "token", budget=12.0, fee=FEE,
                              min_profit=0.0)
    res5.update({"_plan": plan5, "_ident": plan5["recipe"]["recipe"],
                 "_score": picked5[0]["_score"], "_m": picked5[0]["_m"]})

    def no_network(*_a, **_k):
        raise AssertionError("kv 详情不该联网查价")

    verify.prices_of = no_network
    verify.csqaq = no_network
    panels_picks.input = lambda *_a, **_k: ""     # 详情页看完直接回车
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        panels_picks.show_pick(1, [res5], {}, "v-test", dict(shell.DEFAULTS))
    view = buf.getvalue()
    print(f"  ⑤ kv 详情不联网也能画："
          f"{'期望产出' in view and '扣费后 ROI' not in view}")
    if "扣费后 ROI" in view:
        failures.append("ROI 不该再展示给用户（需求 13）")
    if "期望产出" not in view:
        failures.append("详情结论里应该有期望产出")
    if "挂单核价" not in view:
        failures.append("kv 详情应以所选挂单核价为基准，而不称作实付")
    if "配方材料" not in view or "可能产出" not in view:
        failures.append("详情应该就是统一的两张表：配方材料 + 配方产出")

    # ⑥ 主菜单的 v<序号> 也走同一套：两张表、配方价基准、求购分两栏
    make_result(1.0)                            # 把伪造的取价函数装回去
    verify.collect_rows = ORIG_COLLECT_ROWS
    recipe_ids.batch_good_ids = lambda _t, names: {
        n: {"goodId": 1000 + i, "buffSellPrice": round(OUTS[i]["price"] * 0.02, 2),
            "buffSellNum": 120}
        for i, n in enumerate(names)}
    recipe6 = {"display_title": "假配方 X 假收藏品", "rarity_id": 1,
               "next_rarity_label": "军规级", "collection_matchup": "2打8",
               "_version": "v-test", "cost": 3.16,
               "inputs": [{"cn": o["cn"], "count": 1, "unit_price": 0.39,
                           "bin_lo": 0.15, "bin_hi": 0.18} for o in OUTS],
               "outputs": OUTS}
    # 交互界面现在只处理本地配方：详情直接用本地快照口径构造（不再联网核价）
    live = {
        "buff_out": [{"cn": o["cn"], "prob": o["probability"],
                      "cs2up": o["price"], "price_source": "local", "now": o["price"]}
                     for o in OUTS],
        "_fee": FEE,
        "materials": [{"title": i["cn"], "want": i["count"],
                       "unit": i["unit_price"], "cost": i["unit_price"],
                       "buff": None} for i in recipe6["inputs"]],
    }
    buf6 = io.StringIO()
    with contextlib.redirect_stdout(buf6):
        panels_detail.render_pick(live, recipe6, {"items": recipe6["inputs"]})
    view6 = buf6.getvalue()
    print("  ⑥ 主菜单 v 详情："
          f"统一材料表 "
          f"{'✓' if ('配方材料' in view6 and '售价最低' in view6 and '小记' in view6) else '✗'}　"
          f"统一产出表 {'✓' if '可能产出' in view6 else '✗'}　"
          f"无ROI {'✓' if 'ROI' not in view6 else '✗'}　"
          f"基准标注 {'✓' if '配方估价' in view6 else '✗'}")
    if "配方材料" not in view6 or "商品最低挂单" not in view6 or "小计" not in view6:
        failures.append("材料表应是统一格式：# 配方材料 数量 磨损区间 配方单价 商品最低挂单 小计")
    if "可能产出" not in view6:
        failures.append("产物表应是统一格式：# 可能产出 磨损品质 概率 现价")
    if "30天涨跌" in view6:
        failures.append("产物表的「30天涨跌/求购」等额外列已按需求 13 撤掉")
    if "ROI" in view6:
        failures.append("ROI 不该再展示给用户")
    if "配方估价" not in view6:
        failures.append("没核过挂单时，结论行要写明基准是配方估价")
    if "期望产出" not in view6 or "可能产出" not in view6:
        failures.append("v 详情应该是两张表：配方材料 + 配方产出")

    # ⑦ 单份上限是软的：真实成本 ¥5.60 > 单份上限 ¥5，但今天有 ¥12 → 留下并标记
    res7, plan7 = make_result(1.06)
    kept7, dropped7 = smart.select([res7], [plan7], "token", budget=12.0,
                                   soft_cap=5.0, fee=FEE, min_profit=0.0)
    print(f"  ⑦ 成本 {res7['real_cost']:.2f} / 单份上限 5.00 / 今日 12.00 → "
          f"{'留下' if kept7 else '被剔'}，超上限标记 "
          f"{res7.get('_over_cap')}")
    if not kept7:
        failures.append("超单份上限但今天买得起，应该留下（单份上限是偏好不是硬约束）")
    if abs((res7.get("_over_cap") or 0) - 0.6) > 1e-6:
        failures.append("应该记下超出单份上限的金额（5.60 - 5.00 = 0.60）")

    # 超过**今天能花的钱**才剔，理由要带类别
    res8, plan8 = make_result(1.06)
    kept8, dropped8 = smart.select([res8], [plan8], "token", budget=4.0,
                                   soft_cap=5.0, fee=FEE)
    why8 = dropped8[0][1] if dropped8 else ""
    print(f"  ⑧ 成本 {res8['real_cost']:.2f} / 今日 4.00 → "
          f"{'留下' if kept8 else '被剔'}：{why8}")
    if kept8 or not why8.startswith("[钱不够]"):
        failures.append("超过今天能花的钱才该剔，理由要以 [钱不够] 开头")

    # ⑨ 汇总要按类别归并，说清"为什么一份都没过"
    lines = smart.summarize(dropped8, 4.0)
    print("  ⑨ 汇总：", lines[0] if lines else "（空）")
    if not lines or "钱不够" not in lines[0] or "¥4.00" not in lines[0]:
        failures.append("summarize 要按类别给出结论，并带上「今天能花多少」这个数")

    # ⑩ "差一点"清单：软门槛要给差额，硬失败（凑不齐/赚太少）别凑数
    res10, plan10 = make_result(1.06)
    smart.select([res10], [plan10], "token", budget=12.0, fee=FEE,
                 min_profit=0.0)                        # 先挂上 BUFF 核价数据
    res10["buff"]["p_break_even"] = 0.3
    broken = dict(res10, id=999, complete=False, got=8, need=10)
    misses = smart.near_misses([(res10, "[保本率低] 十次里只有 3 次不亏"),
                                (broken, "[凑不齐] 只凑到 8/10 件")], 12.0,
                               min_keep=0.4)
    print("  ⑩ 差一点清单：", [txt for _r, txt in misses])
    if not misses or "差 1 次" not in misses[0][1]:
        failures.append("near_misses 要算出差额（保本率 30% 距 40% 差 1 次）")
    if any("凑不齐" in txt for _r, txt in misses):
        failures.append("凑不齐这种放宽门槛也救不回来，不该进「差一点」清单")

    # ⑩b 一次把话说全 + "硬失败"不进差一点清单
    res10b, plan10b = make_result(1.06)
    res10b["real_cost"] = 9.99                       # 超过今天能花的钱 → 硬失败
    smart.select([res10b], [plan10b], "token", budget=12.0, fee=FEE,
                 min_profit=0.0)
    why10b = smart.hard_ok(res10b, 6.0, soft_cap=6.0)
    print("  ⑩b 一次报全：", why10b)
    if not (why10b.startswith("[钱不够]") and "；" in why10b):
        failures.append("同时踩中硬门槛和软门槛时，应该两条都报出来（硬失败在前）")
    if not smart.is_hard(why10b):
        failures.append("is_hard 应该认出 [钱不够]")
    if smart.near_misses([(res10b, why10b)], 6.0):
        failures.append("硬失败（钱不够）不该进「差一点」清单——放宽门槛救不回来")

    # ⑪ 跨版本去重：同一份配方换个新编号（cs2up 每几分钟重算一次），不该再实测一遍
    rows_v2 = [{"detail_id": 99001, "display_title": "A 收藏品 X B 收藏品",
                "collection_matchup": "9打1"},
               {"detail_id": 99002, "display_title": "C 收藏品 X D 收藏品",
                "collection_matchup": "1打9"}]
    recipe_ids.list_recipes = lambda *a, **k: (rows_v2, "v2")

    def no_fetch(*_a, **_k):
        raise SystemExit("测试里不真的拉详情")

    recipe_ids.fetch_recipe = no_fetch
    buf11 = io.StringIO()
    with contextlib.redirect_stdout(buf11):
        smart.discover("token", 6.0, exclude_keys={("A 收藏品 X B 收藏品", "9打1")})
    out11 = ui.strip_ansi(buf11.getvalue())
    print("  ⑪ 跨版本去重：", [l.strip() for l in out11.splitlines() if "拿到" in l])
    if "拿到 1 份" not in out11 or "同一份配方的新编号" not in out11:
        failures.append("同一份配方换了新编号之后，应该按「收藏品+配对」认出来并跳过")

    # ⑫ 组合优化：在"总成本 ≤ 现金"里挑期望收益最大的那一批（不是按分数贪心装填）
    def mk(rid: int, cost: float, profit: float, be: float = 0.6) -> dict:
        return {"id": rid, "real_cost": cost, "complete": True, "error": None,
                "title": f"假配方 {rid}",
                "buff": {"ev_net": cost + profit, "p_break_even": be, "multiple_net": 1.5}}

    pool = [mk(1, 4.9, 1.2), mk(2, 2.4, 1.0, 0.85), mk(3, 2.3, 0.95, 0.8)]
    chosen, spent, prof = smart.optimize_batch(pool, 5.0)
    ids = sorted(r["id"] for r in chosen)
    print(f"  ⑫ 组合（现金 ¥5.00）→ 买 {ids}　合计 ¥{spent:.2f}　预计平均赚 ¥{prof:.2f}")
    if ids != [2, 3]:
        failures.append("组合优化应选 2+3（合计 ¥4.70、赚 ¥1.95），而不是单买 ¥4.9 的那一份")
    if abs(spent - 4.7) > 1e-6 or abs(prof - 1.95) > 1e-6:
        failures.append("组合的合计成本 / 预计收益算错了")
    one, _s, _p = smart.optimize_batch([mk(9, 4.9, 3.0), mk(8, 2.4, 1.0)], 5.0)
    if [r["id"] for r in one] != [9]:
        failures.append("当一份的收益就超过两份之和时，应该只买那一份")
    capped, _s2, _p2 = smart.optimize_batch(pool, 5.0, min_size=1, max_size=1)
    if [r["id"] for r in capped] != [1]:
        failures.append("max_size=1 时应该只买一份（哪怕两份合计更赚）")
    floor, _s3, _p3 = smart.optimize_batch([mk(4, 4.9, 1.2)], 5.0, min_size=2, max_size=3)
    if [r["id"] for r in floor] != [4]:
        failures.append("候选不够 min_size 时，能买几份算几份，不该空手")

    # ⑫b 同收益档：优先回撤小的组合（长期活着比多赚一毛钱重要）
    def mkw(rid: int, worst: float) -> dict:
        d = mk(rid, 2.0, 1.0, 0.6)
        d["buff"]["max_loss"] = worst
        return d

    risk_pool = [mkw(1, 5.0), mkw(2, 0.5), mkw(3, 0.1), mkw(4, 0.1)]
    risk_pick, _rs, _rp = smart.optimize_batch(risk_pool, 4.0, min_size=2, max_size=2)
    print(f"  ⑫b 同收益组合 → 买 {sorted(r['id'] for r in risk_pick)}（回撤小的）")
    if sorted(r["id"] for r in risk_pick) != [3, 4]:
        failures.append("同收益档应优先回撤小的组合（3+4）")

    # ⑬ 头号概率：扣费后 ≥2×成本，或单件赚 ≥¥5；它一定 ≤ 保本率
    rec13 = {"cost": 5.0, "outputs": [
        {"probability": 0.3, "price": 12.0},     # 2.4×成本 → 头号
        {"probability": 0.5, "price": 6.5},      # 只赚 1.5，只够保本
        {"probability": 0.2, "price": 4.0},      # 亏
    ]}
    m13 = smart.metrics(rec13, 0.0)
    print(f"  ⑬ 保本率 {m13['break_even'] * 100:.0f}%　"
          f"头号概率 {m13['head_prob'] * 100:.0f}%（{m13['head_n']} 件）")
    if abs(m13["head_prob"] - 0.3) > 1e-9:
        failures.append("头号概率只该算 ≥2×成本 或 单件赚 ≥¥5 的产物（本例应为 30%）")
    if m13["head_prob"] > m13["break_even"] + 1e-9:
        failures.append("头号产物是保本产物的子集，头号概率不可能大于保本率")
    # 成本取 8：2 倍线是 16，所以这两件都只能走"赚 ≥¥5"这条规则
    rec13b = {"cost": 8.0, "outputs": [
        {"probability": 0.2, "price": 13.0},     # 赚 5.00 → 恰好算头号
        {"probability": 0.3, "price": 12.99},    # 赚 4.99 → 不算
    ]}
    m13b = smart.metrics(rec13b, 0.0)
    print(f"  ⑬b 边界（赚 ¥5 vs ¥4.99）：头号概率 {m13b['head_prob'] * 100:.0f}%")
    if abs(m13b["head_prob"] - 0.2) > 1e-9:
        failures.append("「单件赚 ≥¥5」的边界：5.00 算，4.99 不算")

    # ⑭ 采样网格：3 种排序 × 2 个成本档 = 6 次列表调用；同一编号要去重
    calls14 = []

    def fake_list14(limit, sort_by="roi", sort_dir="desc", extra=None):
        calls14.append((sort_by, extra.get("cost_min"), extra.get("cost_max"),
                        tuple(sorted(extra))))
        return ([{"detail_id": 1, "display_title": "A 箱 X B 箱",
                  "collection_matchup": "9打1", "rarity_id": 1,
                  "next_rarity_label": "受限级", "break_even_rate": 0.9,
                  "max_output_multiple": 2.0, "cost": 5.0, "expected_value": 6.0,
                  "roi": 0.2}], "v1")

    recipe_ids.list_recipes = fake_list14
    recipe_ids.fetch_recipe = lambda rid, **k: {
        "recipe": "A 箱 X B 箱", "_id": rid, "cost": 5.0, "expected_value": 6.0,
        "roi": 0.2, "rarity_id": 1,
        "outputs": [{"name": "o", "cn": "产物", "probability": 0.5, "price": 8.0}]}
    with contextlib.redirect_stdout(io.StringIO()):
        _p14, scored14, _v14 = smart.discover(
            "t", 10.0, pool=12, bands=2,
            sorts=(("expected_profit", "desc"), ("break_even", "desc"), ("roi", "desc")),
            plan=False)
    print(f"  ⑭ 采样网格：{len(calls14)} 次列表调用；去重后 {len(scored14)} 份")
    if len(calls14) != 6:
        failures.append("3 种排序 × 2 个成本档应该正好 6 次列表调用")
    if len(scored14) != 1:
        failures.append("同一个 detail_id 在 6 个格里都出现，应该去重成 1 份")
    if any(c[1] is None or c[2] is None for c in calls14):
        failures.append("每一格都要带 cost_min / cost_max，否则等于没分档")
    if len({(c[1], c[2]) for c in calls14}) != 2:
        failures.append("两个成本档要落在两个不同的区间上")
    if any("sort_cost_min" in c[3] for c in calls14):
        failures.append("不要发没在文档里的 sort_cost_min 猜名")

    # ⑮ 盈亏极值：两个金额都减去成本，带正负号
    ratio15, extreme15 = run_pipeline.profile([5.55, 0.16], 1.97)
    print(f"  ⑮ 盈亏极值（成本 ¥1.97）：{ratio15}　{extreme15}")
    if ratio15 != "1:1" or extreme15 != "+¥3.58 ~ -¥1.81":
        failures.append("盈亏极值应该显示「最好赚 ~ 最惨亏」，两个数都已扣成本")

    # ⑯ 没过门槛的也要有综合分（t 的前 5 靠它排序）
    res16 = {"id": 1, "real_cost": 5.0, "complete": True, "error": None,
             "title": "x", "buff": {"ev_net": 4.0, "roi_net": -0.2,
                                    "p_break_even": 0.3, "multiple_net": 1.2,
                                    "max_loss": 4.0},
             "buff_out": [], "max_loss": 4.0}
    plan16 = {"id": 1, "recipe": {"cost": 5.0, "outputs": [
        {"probability": 1.0, "price": 4.0}]}}
    kept16, dropped16 = smart.rank([res16], [plan16], budget=10.0, min_profit=1.0)
    print(f"  ⑯ 未过门槛也有分：kept={len(kept16)} score={res16.get('_score')}"
          f" why={res16.get('_why')}")
    if kept16 or res16.get("_score") is None or not (res16.get("_why") or "").startswith("[不赚钱]"):
        failures.append("没过门槛的结果也应带 _score/_why，t 才能按分查验")

    # ⑯b 前 5：按综合分、去重、跳过核价失败/不完整
    rows16 = [{"id": 1, "complete": True, "error": None, "_score": 0.9, "_key": "a"},
              {"id": 2, "complete": True, "error": None, "_score": 0.8, "_key": "b"},
              {"id": 3, "complete": True, "error": None, "_score": 0.7, "_key": "a"},
              {"id": 4, "complete": False, "error": None, "_score": 9.0},
              {"id": 5, "complete": True, "error": "x", "_score": 9.0}]
    top16 = smart.top_scored(rows16, n=5)
    print(f"  ⑯b top5：{[r['id'] for r in top16]}")
    if [r["id"] for r in top16] != [1, 2]:
        failures.append("top_scored 应按分去重，且跳过不完整/出错的实测结果")

    # ⑯c 预判分：成本按账本倍率放大后应下降
    rec16 = {"cost": 5.0, "outputs": [
        {"probability": 0.5, "price": 10.0},
        {"probability": 0.5, "price": 3.0},
    ]}
    m16 = smart.metrics(rec16, 0.0)
    base16 = smart.prescore(m16, cost_scale=1.0)
    stressed16 = smart.prescore(m16, cost_scale=1.2)
    print(f"  ⑯c 预判分（成本 ×1.0 / ×1.2）：{base16:.3f} / {stressed16:.3f}")
    if not (base16 > stressed16 > 0):
        failures.append("预判分应随估算真实成本上升而下降")

    if failures:
        print("\n失败：")
        for f in failures:
            print("  -", f)
        return 1
    print("\n全部通过（20 项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
