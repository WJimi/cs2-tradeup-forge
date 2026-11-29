#!/usr/bin/env python3
"""离线自测：文本解析、BUFF 响应容错、视图模型（Web 前置）。

跑法：python tests\\test_parsing_and_viewmodels.py     不需要网络和令牌
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from domain.text import (clean_wear_cell, parse_price_cell,          # noqa: E402
                         split_wear_suffix)


def main() -> int:
    failures = []

    # ① 磨损档：中英混写、展示注解
    cases = [
        ("M4A4 | 变频器 (久经沙场)", ("M4A4 | 变频器", "久经沙场")),
        ("AWP | Snake Camo (Field-Tested)", ("AWP | Snake Camo", "久经沙场")),
        ("MAC-10 | 阿拉伯式马赛克 (久经沙场 ⚠（原估 略有磨损）)",
         ("MAC-10 | 阿拉伯式马赛克", "久经沙场")),
        ("没有档位的名字", ("没有档位的名字", "")),
    ]
    for text, want in cases:
        got = split_wear_suffix(text)
        if got != want:
            failures.append(f"split_wear_suffix({text!r}) = {got}，应为 {want}")
    if clean_wear_cell("久经沙场 ⚠（原估 略有磨损）") != "久经沙场":
        failures.append("clean_wear_cell 没剥掉展示注解")

    # ② 价格格：只取数值，读不出返回 None
    prices = {
        "¥4.70 ⚠（原估档 ¥11.00）": 4.7,
        "≈¥3.20": 3.2,
        "—（该档无在售）": None,
        "": None,
        "12.5": 12.5,
    }
    for text, want in prices.items():
        got = parse_price_cell(text)
        if got != want:
            failures.append(f"parse_price_cell({text!r}) = {got}，应为 {want}")

    # ③ 清单解析：带 ⚠ 的磨损/价格不再污染数据
    from store import ledger
    text = ("# 采购清单（已关注）\n\n- 生成时间：2026-11-26 10:00\n- 配方 id：1\n"
            "- 合计 ￥1.00，售出 ￥（待填）\n- 汰换产出：（待填）\n\n"
            "## 可能产出（填「汰换产出」时照抄这里）\n\n"
            "| # | 产物 | 磨损品质 | 概率 | 参考价 |\n| --- | --- | --- | --- | --- |\n"
            "| 1 | 格洛克 18 型 | 久经沙场 ⚠（原估 略有磨损） | 15.0% | ¥4.70 ⚠（原估档 ¥11.00） |\n"
            "| 2 | 新星 | 崭新出厂 | 15.0% | —（该档无在售） |\n")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "buy_list_20261126-1000_1.md"
        f.write_text(text, encoding="utf-8")
        outs = ledger.read_outputs(f)
    if len(outs) != 2:
        failures.append(f"read_outputs 应读到 2 行，读到 {len(outs)}")
    else:
        if outs[0]["cn"] != "格洛克 18 型 (久经沙场)":
            failures.append(f"带 ⚠ 的磨损污染了 cn：{outs[0]['cn']}")
        if outs[0]["price"] != 4.7:
            failures.append(f"带注解的价格没解析成数值：{outs[0]['price']}")
        if outs[1]["price"] is not None:
            failures.append("「该档无在售」应解析成 None")

    # ④ BUFF 直查：畸形 200 响应只返回原因，不抛异常
    from adapters import buff
    shapes = [None, [], {"data": None}, {"data": {"items": ["x"]}},
              {"data": {"items": [{"price": "abc"}]}}]
    for payload in shapes:
        body = io.BytesIO(json.dumps(payload).encode())
        with mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value = body
            got = buff.sell_order_lowest(1)
        if not (isinstance(got, dict) and got.get("reason")):
            failures.append(f"畸形响应 {payload!r} 应返回 reason，实得 {got!r}")
    ok_body = io.BytesIO(json.dumps(
        {"data": {"items": [{"price": "2.90", "asset_info": {"paintwear": "0.1"}}],
                  "total_count": 3}}).encode())
    with mock.patch("urllib.request.urlopen") as urlopen:
        urlopen.return_value.__enter__.return_value = ok_body
        got = buff.sell_order_lowest(1)
    if got.get("price") != 2.9 or got.get("reason") != "ok":
        failures.append(f"正常响应解析失败：{got!r}")

    # ⑤ 视图模型：head_prob 读对键、在途口径、清单表编号
    from services import viewmodels as VM
    vm = VM.list_viewmodel({"balance": 20.0, "page_size": 3})
    if vm["schema"] != 1 or len(vm["rows"]) > 3:
        failures.append("list_viewmodel 形状不对")
    if vm["rows"] and vm["rows"][0].get("head_prob") is None:
        failures.append("list_viewmodel.head_prob 没读到 _head_prob")

    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "buy_list_20261126-1000_1.md"
        f.write_text(text, encoding="utf-8")
        tv = VM.recipe_tables_viewmodel(f)
        if [o["index"] for o in tv["outputs"]] != [1, 2]:
            failures.append("recipe_tables_viewmodel 的序号必须与文件一致")
        if tv["outputs"][0]["price"] != 4.7:
            failures.append("recipe_tables_viewmodel 价格应已解析成数值")

    # ⑥ top_scored：买不起/中断的配方不进推荐表（2026-11 用户实报）
    from services.smart import top_scored
    results = [
        {"id": 1, "_score": 0.9, "complete": True, "_why": "", "user": "ok"},
        {"id": 2, "_score": 0.8, "complete": True, "_why": "[钱不够] 真实成本 ¥140 > 现金 ¥25"},
        {"id": 3, "_score": 0.7, "complete": True, "_why": "[中断] 页面浮层：请先登录"},
        {"id": 4, "_score": 0.6, "complete": True, "_why": "[保本率低] 30% < 35%"},
    ]
    kept = [r["id"] for r in top_scored(results, 5)]
    if kept != [1, 4]:
        failures.append(f"top_scored 应剔除买不起/中断，实得 {kept}")

    # ⑦ 回填服务：材料直售按实买件数、写回后可结算
    from services import fill as FILL
    text2 = ("# 采购清单（已关注）\n\n- 生成时间：2026-11-26 10:00\n- 配方 id：1\n"
             "- 合计 ￥5.00，售出 ￥（待填）\n- 汰换产出：（待填）\n\n"
             "## 1. A (久经沙场)\n\n需要 10 件，本单 6 件，小计 ¥3.00"
             "（区间内共见到 6 件，磨损 0.15~0.38）\n\n"
             "| # | 磨损(0.15-0.38) | 价格 |\n| --- | --- | --- |\n"
             + "".join(f"| {i} | 0.2 | ¥0.5 |\n" for i in range(1, 7)))
    if "材料直售（6 件）" != ("材料直售（%d 件）" % 6):
        failures.append("直售标签格式变了")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "buy_list_20261126-1000_1.md"
        f.write_text(text2, encoding="utf-8")
        if FILL.direct_sale_label(f) != "材料直售（6 件）":
            failures.append(f"直售件数应为本单实买 6：{FILL.direct_sale_label(f)}")
        out = FILL.apply_material_sale(f, proceeds=3.2)
        rec = out["record"]
        if rec.get("output") != "材料直售（6 件）" or abs((rec.get("sold") or 0) - 3.2) > 1e-9:
            failures.append(f"直售写回不正确：{rec.get('output')} / {rec.get('sold')}")

    # ⑧ 详情视图模型：材料/产物/结论齐备
    dv = VM.detail_viewmodel({"recipe": "甲", "cost": 2.0,
                              "inputs": [{"cn": "A", "count": 10}],
                              "outputs": [{"cn": "B", "probability": 1.0, "price": 3.0}]})
    if dv["title"] != "甲" or not dv["materials"] or not dv["outputs"]:
        failures.append("detail_viewmodel 内容不全")

    if failures:
        print("\n失败：")
        for f in failures:
            print("  -", f)
        return 1
    print("\n全部通过（解析 + BUFF 容错 + 视图模型）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
