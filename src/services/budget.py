#!/usr/bin/env python3
"""看在途、看回款排期。

**先把余额说清楚（这里我一开始想错了）**：

    BUFF 余额 = 账上还能立刻花的钱。下单那一刻钱就被扣走了。
    在途     = 已经花掉、还压在 7 天 6 小时冷却里的钱（它是资产，不在余额里）。

所以 **不能用「余额 − 在途」算可用**——余额本身就已经是"花剩下的"，
再减一次等于把同一笔钱扣两遍。

真正该看的是**现金流的排期**：

    第 T 天买 → 余额减少（钱变成在途资产）
    实际解锁（或未填时的 T+7 天 6 小时估算）→ 汰换卖掉 → 余额增加（资产变回现金）

这个脚本把在途按解锁日期排出来，让你看得见"哪天会回血"；
现金仍以你填的数为准，不再折算成"平均每天能花多少"。

数据直接从 `lists/` 里的采购清单读——那些清单本来就是账本。

用法（Windows PowerShell）：

    python budget.py            # 看在途 + 回款排期
    python budget.py 60         # 带上当前余额，看还剩多少现金可用
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys

from pathlib import Path
_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
import ui
from store import ledger
from paths import FILTERS, LISTS

def parse_lists() -> list[dict]:
    """读 lists/ 里的采购清单。文件名可能带时间戳，也可能没有（老文件）。"""
    return ledger.read_all()


def snapshot(balance: float | None = None, now: dt.datetime | None = None,
             since: dt.datetime | None = None) -> dict:
    """算一次账：现金、在途、自上次填写后的买卖提示。

    shell.py 也用这个函数，保证两处数字一致。

    **现金以你填的那个数为准**，`cash_now` 就等于它。你可能提现、也可能在别处花钱，
    只有你知道账上还剩多少，程序不替你加减。

    since 是"你上次填写余额的时刻"，只用来算两个**提示**数字（`spent_since` /
    `back_since`：自那以后又买了多少、回款多少），提醒你该更新余额了。
    它不参与额度计算——曾经拿它去改现金，结果填 53 却显示 7.32，看着像程序算错了。
    """
    now = now or dt.datetime.now()
    rows = parse_lists()
    held = [r for r in rows if r["unlock"] > now]
    done = [r for r in rows if r["unlock"] <= now]
    held_cost = sum(r["cost"] for r in held)

    spent_since = back_since = 0.0        # 只是提示，不参与下面的额度
    if since is not None:
        spent_since = sum(r["cost"] for r in rows if r["bought"] > since)
        # 卖出发生在解锁之后，所以用 unlock 的时刻近似它
        back_since = sum(r["sold"] or 0 for r in rows
                         if r["unlock"] > since and r["sold"])
    cash_now = balance

    return {"rows": rows, "held": held, "done": done, "held_cost": held_cost,
            "balance_given": balance, "spent_since": spent_since,
            "back_since": back_since, "cash_now": cash_now}


def main() -> int:
    ap = argparse.ArgumentParser(description="看 7 天 6 小时的在途占用了多少")
    ap.add_argument("balance", type=float, nargs="?", default=None,
                    help="当前 BUFF 余额，给了就算还能用多少")
    ap.add_argument("--since", default=None,
                    help="余额是什么时候填的（YYYY-MM-DD HH:MM），之后的买卖自动加减")
    ap.add_argument("--no-color", action="store_true")
    args = ap.parse_args()
    if args.no_color:
        ui.set_color(False)

    since = dt.datetime.strptime(args.since, "%Y-%m-%d %H:%M") if args.since else None
    if since is None:
        # 没给 --since 就沿用 shell 里记下的填写时间，两边数字才一致
        try:
            conf = json.loads(FILTERS.read_text(encoding="utf-8"))
            if conf.get("balance_at"):
                since = dt.datetime.strptime(str(conf["balance_at"]), "%Y-%m-%d %H:%M")
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    snap = snapshot(args.balance, since=since)
    rows, held, done = snap["rows"], snap["held"], snap["done"]
    held_cost = snap["held_cost"]
    now = dt.datetime.now()
    if not rows:
        print(ui.yellow(f"{LISTS} 里还没有采购清单。"))
        return 0

    print(ui.bold("在途：已经花掉、还没到解锁/出售时间的"))
    if not held:
        print(ui.dim("  （没有）"))

    # 按"哪一天解锁"分组——这就是回款排期，比逐笔流水有用
    by_day: dict[str, list[dict]] = {}
    for r in sorted(held, key=lambda x: x["unlock"]):
        by_day.setdefault(f"{r['unlock']:%m-%d}", []).append(r)
    for day, group in by_day.items():
        amount = sum(x["cost"] for x in group)
        remain = min(x["unlock"] for x in group) - now
        sources = {x.get("unlock_source", "预计") for x in group}
        kind = "实际" if sources == {"实际"} else "预计" if sources == {"预计"} else "混合"
        remain_days = max(0, int((remain.total_seconds() + 86399) // 86400))
        print(f"  {day} {kind}解锁  {ui.money(amount):>9}  "
              f"（{len(group)} 份，还剩 {remain_days} 天）")
    print(f"  {ui.bold('合计在途')} {ui.bold(ui.money(held_cost))}（{len(held)} 份）")

    if done:
        sold_sum = sum(r["sold"] or 0 for r in done)
        cost_sum = sum(r["cost"] for r in done)
        print()
        print(ui.bold("已解锁（可以汰换 / 已经卖掉）"))
        tail = f"，净 {ui.money(sold_sum - cost_sum)}" if sold_sum else "（还没填「售出」）"
        print(f"  共 {len(done)} 份，投入 {ui.money(cost_sum)}，回款 {ui.money(sold_sum)}{tail}")

    if args.balance is not None:
        print()
        # 现金就是你填的那个数：你可能提现、也可能在别处花钱，程序不替你加减
        print(f"  {ui.dim('你填的现金')} {ui.bold(ui.money(args.balance))}"
              + (f"（记于 {since:%m-%d %H:%M}）" if since else ""))
        if snap["spent_since"] or snap["back_since"]:
            extra = f"之后又买了 {ui.money(snap['spent_since'])}"
            if snap["back_since"]:
                extra += f"、回款 {ui.money(snap['back_since'])}"
            print(ui.dim(f"  {extra}——现金仍按你填的算，要更新就重填一次"))
        print(f"  {ui.dim('已变成饰品、还在冷却')} {ui.money(held_cost)}"
              f"   （它是资产，不在余额里）")
        print(f"  {ui.dim('投进这套玩法的钱合计')} {ui.money(snap['cash_now'] + held_cost)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
