#!/usr/bin/env python3
"""离线自测：购买确认与现金收尾。

2026-10-23 起，日常流程是：

    采纳 → 清单写 tmp/pending/ → 去 BUFF APP 买 → 回程序确认 → 才进 lists/

现金也改成“会话里先扣预算、退出前只填一次”。这里锁住三件事：

    ① 确认购买只改会话里的 conf，不立刻写 filters.json；
    ② 确认过的清单从 tmp/pending/ 移进 lists/，没确认的不进账本；
    ③ 退出时 finish() 才把现金写回文件；
    ④ y<序号>/x<序号> 只动一份，y/x 仍全部确认/放弃。

跑法：python tests\\test_shell_session.py     不需要网络，不需要令牌
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from store import ledger                                  # noqa: E402
from app import session as app_session                    # noqa: E402
from app import panels_fill                               # noqa: E402
from app import panels_conditions                         # noqa: E402
from app import panels_today                              # noqa: E402


def make_pending(folder: Path, name: str, cost: float) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(
        "# 采购清单（已关注）\n\n"
        "- 生成时间：2026-10-23 10:00\n"
        "- 配方 id：123\n"
        "- 配方声称：成本 ￥1.00；期望产出 ￥2.00；ROI +100%\n"
        f"- 合计 ￥{cost:.2f}，售出 ￥（待填）\n"
        "- 汰换产出：（待填）\n",
        encoding="utf-8",
    )
    return path


def main() -> int:
    failures = []
    tmp = Path(tempfile.mkdtemp())
    lists = tmp / "lists"
    pending = tmp / "pending"
    sess = app_session.SESSION
    sess.conf_path = tmp / "filters.json"
    sess.conf_path.write_text(json.dumps({"balance": 21.4, "cost_max": 6.0},
                                         ensure_ascii=False), encoding="utf-8")
    ledger.LISTS = lists
    ledger.PENDING = pending
    sess.cash_dirty = False

    conf = dict(panels_conditions.DEFAULTS)
    conf.update({"balance": 21.4, "cost_max": 6.0})

    p1 = make_pending(pending, "buy_list_20261023-1000_123.md", 5.0)
    msg = panels_fill._accept_pending([p1], 5.0, conf)
    disk = json.loads(sess.conf_path.read_text(encoding="utf-8"))["balance"]
    print(f"  ① 确认 ¥5：内存 ¥{conf['balance']:.2f}　文件 ¥{disk:.2f}")
    if abs(conf["balance"] - 16.4) > 1e-9:
        failures.append("确认购买应先在会话里扣预算（21.4 - 5 = 16.4）")
    if abs(disk - 21.4) > 1e-9:
        failures.append("确认购买不该立刻写 filters.json；现金应在退出时填一次")
    if p1.exists() or not (lists / p1.name).exists():
        failures.append("确认后的清单应从 tmp/pending/ 移进 lists/")
    if not msg:
        failures.append("确认购买应返回一句提示")

    p2 = make_pending(pending, "buy_list_20261023-1100_124.md", 3.0)
    panels_fill._accept_pending([p2], 3.0, conf)
    print(f"  ② 再确认 ¥3：内存 ¥{conf['balance']:.2f}")
    if abs(conf["balance"] - 13.4) > 1e-9:
        failures.append("第二次确认要在第一次的基础上继续扣（16.4 - 3 = 13.4）")

    p3 = make_pending(pending, "buy_list_20261023-1200_125.md", 9.0)
    ledger.discard_pending(p3)
    if p3.exists():
        failures.append("放弃购买应删除 tmp/pending/ 的清单")
    if abs(conf["balance"] - 13.4) > 1e-9:
        failures.append("放弃购买不该动现金")

    # 今日面板能看见待确认购买（现金/KPI 用假行，避免读真实账本）
    panels_today.cash_status = lambda *a, **k: ""
    panels_today.economy_line = lambda *a, **k: ""
    p4 = make_pending(pending, "buy_list_20261023-1300_126.md", 4.0)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        panels_today.render_today(conf)
    out = buf.getvalue()
    print("  ④ 今日面板：", [l.strip() for l in out.splitlines() if "待购买" in l])
    if "待购买" not in out or "20261023-1300" not in out:
        failures.append("今日的采购清单表应显示 tmp/pending/ 的待购买行")

    # ⑤ 精细确认：x<序号> 只放弃一份，y<序号> 只确认一份
    panels_fill.render_recipe_tables = lambda *a, **k: None  # 假清单没有两张表
    p5 = make_pending(pending, "buy_list_20261023-1400_127.md", 2.0)
    p6 = make_pending(pending, "buy_list_20261023-1500_128.md", 6.0)
    panels_fill.input = lambda *a, **k: "x1"
    with contextlib.redirect_stdout(io.StringIO()):
        panels_fill.confirm_pending_view(conf)
    if p4.exists() or not (p5.exists() and p6.exists()):
        failures.append("x1 只应放弃第 1 份（p4），其余 pending 不动")
    if abs(conf["balance"] - 13.4) > 1e-9:
        failures.append("放弃单份不该动现金")

    panels_fill.input = lambda *a, **k: "y1"
    with contextlib.redirect_stdout(io.StringIO()):
        panels_fill.confirm_pending_view(conf)
    if p5.exists() or not (lists / p5.name).exists():
        failures.append("y1 只应确认第 1 份（p5）并移进 lists/")
    if abs(conf["balance"] - 11.4) > 1e-9:
        failures.append("确认单份只扣这一份预算（13.4 - 2 = 11.4）")
    if not p6.exists():
        failures.append("y1 不该动第 2 份（p6）")

    app_session.input = lambda *a, **k: ""    # 回车 = 用程序估算值
    app_session.finish(conf)
    disk = json.loads(sess.conf_path.read_text(encoding="utf-8"))["balance"]
    print(f"  ③ 退出收尾：内存 ¥{conf['balance']:.2f}　文件 ¥{disk:.2f}")
    if abs(disk - 11.4) > 1e-9:
        failures.append("finish() 应把会话里的现金一次写回（11.40）")
    if sess.cash_dirty:
        failures.append("写回后应清掉 cash_dirty，避免重复提示")

    if failures:
        print("\n失败：")
        for f in failures:
            print("  -", f)
        return 1
    print("\n全部通过（暂存购买 + 现金收尾）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
