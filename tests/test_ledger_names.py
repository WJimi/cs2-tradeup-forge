#!/usr/bin/env python3
"""离线自测：采购清单的两条读写规则。

规则：填齐「汰换产出」和「售出」之后，文件名里时间戳和配方 id 之间的 `_` 换成 `x`。
它是给眼睛看的标记——不用打开文件就知道哪几份还欠着结果。所以要锁三件事：

    ① 填齐 → 变成 x；只填一样 → 还算没填齐，保持 _
    ② 把内容清空 → 名字退回 _
    ③ 两个名字都存在时不许覆盖（宁可不动）
    ④ 5. 从清单里读得出「材料（名字+件数）」和「可能产出」——回填时要靠它俩

跑法：python tests\\test_ledger_names.py     不需要网络，不需要令牌
"""

from __future__ import annotations

import datetime as dt
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from store import ledger                                    # noqa: E402
from services import run_pipeline
from services import lists as list_io                              # noqa: E402

TEMPLATE = """# 采购清单（已关注）

- 生成时间：{when}
- 配方 id：{rid}　版本：v1
- 配方声称：成本 ￥12.00；期望产出 ￥15.00；ROI +25.0%
- 本次计划 10 件，实际 10 件，合计 ￥14.44，售出 ￥{sold}
- 汰换产出：{output}
"""


def write(tmp: Path, name: str, *, sold="（待填）", output="（待填）",
          when: dt.datetime | None = None, rid: int = 50282) -> Path:
    when = (when or (dt.datetime.now() - dt.timedelta(days=8))).strftime("%Y-%m-%d %H:%M")
    p = tmp / name
    p.write_text(TEMPLATE.format(when=when, sold=sold, output=output, rid=rid),
                 encoding="utf-8")
    return p


def main() -> int:
    failures = []
    tmp = Path(tempfile.mkdtemp())
    ledger.LISTS = tmp

    # ① 只填产出 → 还不算填齐
    write(tmp, "buy_list_20260928-1757_50282.md", output="AWP | 砷化污染 (略有磨损)")
    ledger.normalize_names()
    names = sorted(p.name for p in tmp.glob("*.md"))
    print("  ① 只填产出：", names[0])
    if names[0].endswith("_50282.md") is False:
        failures.append("只填了产出，还得算没填齐（名字应保持 _）")

    # ② 两样都填 → 变 x
    p = tmp / names[0]
    p.write_text(p.read_text(encoding="utf-8").replace("售出 ￥（待填）", "售出 ￥7.94"),
                 encoding="utf-8")
    changed = ledger.normalize_names()
    names = sorted(x.name for x in tmp.glob("*.md"))
    print("  ② 两样都填：", names[0], "｜改名记录:", changed)
    if names[0] != "buy_list_20260928-1757x50282.md":
        failures.append("填齐后名字应该是 buy_list_20260928-1757x50282.md")

    # ③ 清空售出 → 退回 _
    p = tmp / names[0]
    p.write_text(p.read_text(encoding="utf-8").replace("售出 ￥7.94", "售出 ￥（待填）"),
                 encoding="utf-8")
    ledger.normalize_names()
    names = sorted(x.name for x in tmp.glob("*.md"))
    print("  ③ 清空售出：", names[0])
    if not names[0].endswith("_50282.md"):
        failures.append("清空售出后名字应该退回 _")

    # ④ 两个名字都存在 → 不动，免得覆盖
    write(tmp, "buy_list_20260928-1757x50282.md", sold="1.00", output="X | Y (久经沙场)")
    dst = tmp / "buy_list_20260928-1757x50282.md"
    before = dst.read_text(encoding="utf-8")
    ledger.normalize_names()
    print("  ④ 名字冲突：", sorted(x.name for x in tmp.glob('*.md')),
          "｜x 版文件没被覆盖:", dst.read_text(encoding="utf-8") == before)
    if dst.read_text(encoding="utf-8") != before:
        failures.append("两个名字都在时不该覆盖已有文件")

    # ⑤ 读材料 / 读产物：回填时要把这两个表摆出来
    full = tmp / "buy_list_20261006-1200_999.md"
    full.write_text("""# 采购清单（已关注）

- 生成时间：2026-10-06 12:00
- 配方 id：999　版本：v1
- 配方声称：成本 ￥3.00；期望产出 ￥4.00；ROI +33.0%
- 本次计划 10 件，实际 10 件，合计 ￥3.20，售出 ￥（待填）
- 汰换产出：（待填）

## 可能产出（填「汰换产出」时照抄这里）

1. AWP | 砷化污染 (略有磨损)　15.0%　买时报价 ¥2.89
2. MP9 | 都市霸王 (久经沙场)　18.0%　买时报价 ¥4.90

## 1. CZ75 | 粉玑 (久经沙场)

需要 3 件，本单 3 件，小计 ¥0.06（区间内共见到 10 件）

## 2. MP9 | 沙漠虚线 (久经沙场)

需要 7 件，本单 7 件，小计 ¥3.14（区间内共见到 10 件）
""", encoding="utf-8")
    mats = ledger.read_materials(full)
    outs = ledger.read_outputs(full)
    print("  ⑤ 读到材料:", [(m["cn"], m["want"]) for m in mats],
          "｜产物:", [o["cn"] for o in outs])
    if [(m["cn"], m["want"]) for m in mats] != [("CZ75 | 粉玑 (久经沙场)", 3),
                                               ("MP9 | 沙漠虚线 (久经沙场)", 7)]:
        failures.append("read_materials 没读对（材料名 + 件数）")
    if [o["cn"] for o in outs] != ["AWP | 砷化污染 (略有磨损)", "MP9 | 都市霸王 (久经沙场)"]:
        failures.append("read_outputs 没读对")
    if any(o["cn"].startswith("##") for o in outs):
        failures.append("read_outputs 把材料小节的标题当成了产物")

    # ⑥ 新格式（2026-10-16 起）：材料在前、产物是表格；名字里的竖线必须被转义
    newfmt = tmp / "buy_list_20261016-1700_1000.md"
    newfmt.write_text("""# 采购清单（已关注）

- 生成时间：2026-10-16 17:00
- 配方 id：1000　版本：v1
- 合计 ￥3.20，售出 ￥（待填）
- 汰换产出：（待填）

## 1. CZ75 | 粉玑 (久经沙场)

需要 3 件，本单 3 件，小计 ¥0.06（磨损 0.15~0.18，区间内共见到 10 件）

| # | 磨损(0.15-0.18) | 价格 |
| --- | --- | --- |
| 1 | 0.1683387756 | ¥0.02 |

## 可能产出（填「汰换产出」时照抄这里）

| # | 产物 | 磨损品质 | 概率 | 买时报价 |
| --- | --- | --- | --- | --- |
| 1 | AWP \\| 砷化污染 | 略有磨损 | 5.0% | ¥2.89 |
| 2 | MP9 \\| 噬裂 | 久经沙场 | 15.0% | ¥1.78 |
""", encoding="utf-8")
    mats6 = ledger.read_materials(newfmt)
    outs6 = ledger.read_outputs(newfmt)
    print("  ⑥ 新格式：材料", [(m["cn"], m["want"]) for m in mats6],
          "｜产物", [(o["cn"], o["prob"], o["price"]) for o in outs6])
    # 读出来的 cn 和老格式保持一致：**带上磨损档位后缀**（调用方要拆的时候就拆）
    if [(o["cn"], o["prob"]) for o in outs6] != [("AWP | 砷化污染 (略有磨损)", 5.0),
                                                 ("MP9 | 噬裂 (久经沙场)", 15.0)]:
        failures.append("新表格格式没读对（\\| 转义的竖线要还原成 |，档位后缀要带上）")
    if len(mats6) != 1 or mats6[0]["want"] != 3:
        failures.append("新格式里材料表（3 列）不该被当成产物，材料也要读出来")
    if (mats6[0].get("lo"), mats6[0].get("hi")) != (0.15, 0.18):
        failures.append("材料磨损区间要从「磨损 lo~hi」读出来")

    # ⑦ pending(3)：不看冷却，按最早下单取 3 份；填齐的不算
    ptmp = tmp / "pending"
    ptmp.mkdir()
    ledger.LISTS = ptmp
    now = dt.datetime.now()
    cases = [
        (70001, now - dt.timedelta(days=10), "（待填）", "（待填）"),
        (70002, now - dt.timedelta(hours=1), "（待填）", "（待填）"),   # 还没冷却
        (70003, now - dt.timedelta(days=3), "（待填）", "（待填）"),
        (70004, now - dt.timedelta(days=2), "（待填）", "（待填）"),
        (70005, now - dt.timedelta(days=20), "1.00", "X | Y (久经沙场)"),  # 已填齐
    ]
    for rid, when, sold, output in cases:
        name = f"buy_list_{when:%Y%m%d-%H%M}_{rid}.md"
        write(ptmp, name, sold=sold, output=output, when=when, rid=rid)
    got7 = ledger.pending(3)
    print("  ⑦ 最早 3 份未填：", [r["detail_id"] for r in got7])
    if [r["detail_id"] for r in got7] != [70001, 70003, 70004]:
        failures.append("pending(3) 应该按最早下单取 3 份、不看冷却，并排除已填齐的")
    if len(ledger.pending()) != 4:
        failures.append("pending() 不应该漏掉未到冷却的那份，也不该算已填齐的")

    # ⑧ 有「实际解锁」就以实际为准；没有才用生成时间 + 7 天 6 小时估算
    p8 = write(ptmp, "buy_list_20261020-1200_80001.md", rid=80001,
               when=dt.datetime(2026, 10, 20, 12, 0))
    text8 = p8.read_text(encoding="utf-8").replace(
        "- 配方 id：", "- 实际解锁：2026-10-30 18:00\n- 配方 id：")
    p8.write_text(text8, encoding="utf-8")
    actual8 = ledger.read_one(p8)
    p8b = write(ptmp, "buy_list_20261020-1300_80002.md", rid=80002,
                when=dt.datetime(2026, 10, 20, 13, 0))
    estimate8 = ledger.read_one(p8b)
    print("  ⑧ 解锁来源：", actual8.get("unlock_source"), "｜",
          estimate8.get("unlock_source"))
    if actual8.get("unlock_at") != "2026-10-30 18:00" or actual8.get("unlock_source") != "实际":
        failures.append("填了实际解锁时应以实际时间为准")
    if estimate8.get("unlock_source") != "预计":
        failures.append("没有实际解锁时应明确标成预计")

    # ⑨ 新生成的清单必须带「实际解锁」提示行
    list_io.TMP = ptmp / "dry"
    dry = list_io.write_list(
        {"_version": "v1", "recipe": "A X B", "cost": 1.0,
         "expected_value": 2.0, "roi": 1.0, "outputs": []},
        99999,
        [{"title": "A", "want_total": 1, "want": 1, "seen_in_range": 1,
          "picked": [{"wear": 0.2, "price": 1.0}]}],
        dry=True,
    )
    print("  ⑨ 新清单实际解锁行：", "- 实际解锁：" in dry.read_text(encoding="utf-8"))
    if "- 实际解锁：" not in dry.read_text(encoding="utf-8"):
        failures.append("新采购清单必须提示填写实际解锁时间")

    if failures:
        print("\n失败：")
        for f in failures:
            print("  -", f)
        return 1
    print("\n全部通过（9 项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
