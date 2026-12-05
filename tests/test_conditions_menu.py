#!/usr/bin/env python3
"""离线自测：条件菜单（编号、区间问答、一次写清、k 的门槛）。

2026-10-09 重构：17 项扁平条件收成 8 项；2026-10-20 增加「头号概率」变成 9 项——
    1 品类（品质→收藏品→产物名）、2 保本区间、3 倍数区间、4 成本区间、
    5 ROI 区间、6 排序、7 拉取、8 现金、9 头号概率区间；
    σ/真保本移进 k 的界面；费率不再是条件。
这里锁住的行为：

    ① 编号和顺序；
    ② 区间问答：`2` → 下限 → 上限（回车=不限）；
    ③ 一次写清：`4 2-6`、`6 预期利润`、`8 50`；
    ④ 特定品类：品质 → 收藏品 → 产物名，依次输入；
    ⑤ 费率不再是条件；
    ⑥ k 的两道门槛显示成人话。

跑法：python tests\\test_conditions_menu.py     不需要网络，不需要令牌
"""

from __future__ import annotations

import io
import sys
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from app import panels_conditions                         # noqa: E402
from app import shell                                     # noqa: E402


def main() -> int:
    failures = []

    # ① 编号：1-9，名字和顺序都对
    names = [item["short"] for item in panels_conditions.CONDITIONS]
    print("  ① 条件编号：", " ｜ ".join(f"{i} {n}" for i, n in enumerate(names, 1)))
    if len(panels_conditions.CONDITIONS) != 9:
        failures.append(f"条件应该是 9 项，现在是 {len(panels_conditions.CONDITIONS)}")
    if names != ["品类", "保本", "倍数", "成本", "ROI", "排序", "拉取", "现金", "头号"]:
        failures.append(f"编号顺序不对：{names}")

    # ⑤ 费率不再是条件
    if "fee" in panels_conditions.DEFAULTS:
        failures.append("费率不该再是条件（DEFAULTS 里还有 fee）")

    conf = dict(panels_conditions.DEFAULTS)

    # ③ 一次写清
    msg = panels_conditions.apply_edit(conf, 4, "2-6")
    print("  ② `4 2-6` →", msg)
    if (conf["cost_min"], conf["cost_max"]) != (2.0, 6.0):
        failures.append("`4 2-6` 没有设成成本区间 2~6")
    panels_conditions.apply_edit(conf, 6, "预期利润")
    if conf["sort_by"] != "expected_profit":
        failures.append("`6 预期利润` 没换成英文键")
    if conf["sort_dir"] != "desc":
        failures.append("一次写清没写方向时，应该默认降序")
    panels_conditions.apply_edit(conf, 6, "成本 升")
    if conf["sort_by"] != "cost" or conf["sort_dir"] != "asc":
        failures.append("`6 成本 升` 应该同时设排序字段和升序")
    panels_conditions.apply_edit(conf, 8, "50")
    if float(conf["balance"]) != 50.0 or not conf["balance_at"]:
        failures.append("`8 50` 没写入现金 / 时间戳")

    # ② 区间问答：下限 60、上限留空 → ≥60
    answers = iter(["60", ""])
    panels_conditions.input = lambda *a, **k: next(answers)
    msg = panels_conditions.edit_condition(conf, 2)
    print("  ③ `2` → 60 / 回车 →", msg)
    if conf["break_even_min"] != 60.0 or conf["break_even_max"] != "":
        failures.append("区间问答没有按「下限→上限」写入")

    # ②b 头号概率：同样是区间问答（下限/上限），写进 head_prob_min/max
    answers = iter(["25", "60"])
    panels_conditions.input = lambda *a, **k: next(answers)
    msg = panels_conditions.edit_condition(conf, 9)
    print("  ③b `9` → 25 / 60 →", msg)
    if (conf["head_prob_min"], conf["head_prob_max"]) != (25.0, 60.0):
        failures.append("头号概率区间没有按「下限→上限」写入")

    # ④ 特定品类：依次问三项
    answers = iter(["受限级", "", "AK-47"])
    panels_conditions.input = lambda *a, **k: next(answers)
    msg = panels_conditions.edit_condition(conf, 1)
    print("  ④ `1` →", msg)
    if (conf["rarity"], conf["collection"], conf["output_name"]) != ("受限级", "", "AK-47"):
        failures.append("特定品类没有按「品质→收藏品→产物名」写入")

    # ⑦ 排序问答：字段 + 方向（回车默认降序）
    answers = iter(["倍数", ""])
    panels_conditions.input = lambda *a, **k: next(answers)
    msg = panels_conditions.edit_condition(conf, 6)
    print("  ⑥ `6` → 倍数 / 回车 →", msg)
    if conf["sort_by"] != "max_output_multiple" or conf["sort_dir"] != "desc":
        failures.append("排序问答没按「字段 → 方向（回车=降序）」写入")

    # ⑥ 波动（σ）不进用户视野、也不再当门槛
    conf["min_keep"] = 70.0
    conf["max_sigma"] = 1.5
    ns = panels_conditions.to_namespace(conf)
    print("  ⑤ 波动门槛：", ns.max_sigma, "｜真保本率仍生效：", ns.min_keep)
    if ns.max_sigma is not None:
        failures.append("σ 还在当门槛（应当恒为 None）")
    if "σ" in panels_conditions.conditions_text(conf):
        failures.append("σ 出现在了用户看得见的条件块里")
    if panels_conditions.to_namespace({**panels_conditions.DEFAULTS, "min_keep": 0.7}).min_keep != 0.7:
        failures.append("真保本率没有从 conf 带进 namespace")

    # 2026-12-06：常驻条件表（宽屏双列、窄屏单列）
    rows = panels_conditions.conditions_rows(conf)
    if len(rows) != 9 or [r["name"] for r in rows] != names:
        failures.append("条件表应有 9 行且顺序一致")
    if "50" not in next(r["value"] for r in rows if r["name"] == "现金"):
        failures.append("条件表的现金行没有显示 50")
    old_width = panels_conditions.ui.term_width
    try:
        panels_conditions.ui.term_width = lambda: 120
        wide = io.StringIO()
        with redirect_stdout(wide):
            panels_conditions.render_conditions_table(conf)
        panels_conditions.ui.term_width = lambda: 60
        narrow = io.StringIO()
        with redirect_stdout(narrow):
            panels_conditions.render_conditions_table(conf)
    finally:
        panels_conditions.ui.term_width = old_width
    if wide.getvalue().count("#  条件") < 2:
        failures.append("宽屏条件表应双列")
    if narrow.getvalue().count("#  条件") != 1:
        failures.append("窄屏条件表应回退单列")

    # 2026-10-23：编号表搬进 h 帮助；主屏条件块只留当前值。
    text = panels_conditions.conditions_text(conf)
    for i, name in enumerate(names, 1):
        if f"{i} {name}" in text:
            failures.append(f"条件编号不该再占主屏：「{i} {name}」应只在 h 里")
    buf = io.StringIO()
    with redirect_stdout(buf):
        shell.print_help("list")
    help_text = buf.getvalue()
    for i, name in enumerate(names, 1):
        if f"{i} {name}" not in help_text:
            failures.append(f"h 帮助里没找到「{i} {name}」")

    if failures:
        print("\n失败：")
        for f in failures:
            print("  -", f)
        return 1
    print("\n全部通过（条件 9 项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
