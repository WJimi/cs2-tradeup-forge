#!/usr/bin/env python3
"""离线自测：经济 KPI 的净盈亏、兑现率与停止线。

跑法：python tests\\test_kpi.py     不需要网络，不需要令牌
"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from services import kpi                                      # noqa: E402


def row(name: str, cost: float, sold: float | None, day: int, *, output="X | Y (久经沙场)") -> dict:
    bought = dt.datetime(2026, 10, day, 12, 0)
    return {
        "file": name, "detail_id": day, "cost": cost, "sold": sold,
        "output": output if sold is not None else "",
        "bought": bought, "unlock": bought + dt.timedelta(days=7),
    }


def main() -> int:
    failures = []
    rows = [
        row("a.md", 10.0, 15.0, 1),
        row("b.md", 10.0, 5.0, 2),
        row("c.md", 10.0, 8.0, 3),
        row("p.md", 4.0, None, 4),
    ]
    claims = {"a.md": (8.0, 12.0), "b.md": (8.0, 12.0),
              "c.md": (8.0, 12.0), "p.md": (3.0, 4.0)}
    s = kpi.summarize(rows, claims, limit=3, now=dt.datetime(2026, 10, 10, 12, 0))
    a = s["settled"]
    print("  ① 已结算：", a["n"], "笔，净", round(a["net"], 2), "ROI", round(a["roi"] * 100, 1))
    if a["n"] != 3 or abs(a["net"] + 2.0) > 1e-9:
        failures.append("净盈亏应为 3 笔合计 -2.00")
    if abs(a["realization"] - 28 / 36) > 1e-9:
        failures.append("声称期望兑现率应为实际售出 28 / 声称期望 36")
    if s["verdict"][0] != "INSUFFICIENT":
        failures.append("少于 20 笔时应判样本不足，不能假装有结论")

    pause = {"n": 30, "roi": -0.18, "realization": 0.72,
             "hit_rate": 0.25, "required_hit": 0.42}
    go = {"n": 30, "roi": 0.10, "realization": 0.85,
          "hit_rate": 0.50, "required_hit": 0.42}
    observe = {"n": 30, "roi": 0.01, "realization": 0.85,
               "hit_rate": 0.50, "required_hit": 0.42}
    print("  ② 状态：", kpi.verdict(pause)[0], kpi.verdict(go)[0], kpi.verdict(observe)[0])
    if kpi.verdict(pause)[0] != "PAUSE":
        failures.append("低 ROI / 低兑现率 / 低胜率应触发暂停")
    if kpi.verdict(go)[0] != "GO":
        failures.append("达到样本、ROI 和兑现率门槛应允许小步继续")
    if kpi.verdict(observe)[0] != "OBSERVE":
        failures.append("优势不稳定时应观察，而不是放大")

    print("  ③ 成本档：", [(b["label"], b["n"], round(b["net"], 2)) for b in s["bands"]])
    if not s["bands"]:
        failures.append("成本档统计不能为空")

    if failures:
        print("\n失败：")
        for f in failures:
            print("  -", f)
        return 1
    print("\n全部通过（3 项）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
