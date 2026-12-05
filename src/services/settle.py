#!/usr/bin/env python3
"""结算：把 lists/ 里的采购清单汇总成一本结构化的账，并回过头检验评分。

**它不替你填任何数字。**采购清单里那两行是你在 shell 里按 `w` 填的（也可以直接改文件）：

    - 合计 ￥2.03，售出 ￥（待填）
    - 汰换产出：（待填）

    售出     = 你**实际到手**了多少钱——只有你知道，程序不猜
               （平台若扣费，就填扣费后的金额；项目当前按手续费 0 处理）
    汰换产出 = 汰换出来的**是哪一件**——在这之前根本不知道是哪个，所以只能等你填

这两条都不能自动填：产出是概率事件（一份配方有 11 种可能产物），
成交价是你的成交价。程序能做的只有"把已有的记下来、算清楚、告诉你还差什么"。

它做四件事：

    ① 扫 lists/，把每份清单读成一条结构化记录（写进 records.jsonl）
    ② 用清单里的「实际解锁」判断；没填时按"生成时间 + 7 天 6 小时"**估算**，
       只作提醒，告诉你哪些可能已经可以汰换
    ③ （可选）查一下产出的当前最低价作为**参考**——只显示，绝不写进"售出"
    ④ 算「当时的评分」和「实际收益」的相关性：这是评分的验收标准

用法（Windows PowerShell）：

    python settle.py              # 汇总 + 到期提醒
    python settle.py --reference  # 顺带查产出的当前最低价，只作对照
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
from paths import LEDGER, LISTS

def parse() -> list[dict]:
    return ledger.read_all()


def _settlement_amounts(row: dict) -> None:
    """兼容账面 net；只有具备本人实付和净回款才给已核实利润/ROI。"""
    sold, cost, paid = row.get("sold"), row.get("cost"), row.get("paid_cost")
    row["net"] = sold - cost if sold is not None and cost is not None else None
    row["ledger_roi"] = sold / cost - 1 if sold is not None and cost else None
    row["realized_net"] = sold - paid if sold is not None and paid is not None else None
    row["actual_roi"] = sold / paid - 1 if sold is not None and paid else None


def add_reference(rows: list[dict]) -> None:
    """查产出当前的最低在售价，**只作参考**，绝不写进 sold。"""
    from adapters import recipe_ids
    from services import verify

    todo = [r for r in rows if r["output"] and r["sold"] is None]
    if not todo:
        return
    token = recipe_ids.resolve_token(None)
    names = sorted({r["output"] for r in todo})
    print(ui.dim(f"   查 {len(names)} 个出产物的当前最低价（仅参考）..."))
    priced = verify.prices_of(token, names)
    for r in todo:
        p = priced.get(r["output"]) or {}
        price = p.get("buffSellPrice")
        if price is None:
            continue
        # 参考价 = 现在挂最低价卖，按当前费率你能拿多少（fee=0 时就是现价）
        r["ref_price"] = float(price)
        r["ref_net"] = float(price) * (1 - r["fee"])


def main() -> int:
    ap = argparse.ArgumentParser(description="把采购清单汇总成一本账")
    ap.add_argument("--reference", action="store_true",
                    help="顺带查产出的当前最低价，只作对照（不会写进售出）")
    ap.add_argument("--no-color", action="store_true")
    args = ap.parse_args()
    if args.no_color:
        ui.set_color(False)

    # 手改清单的人也该享受这条规则：填齐的，文件名用 x 把时间戳和配方 id 分开
    for old, new in ledger.normalize_names():
        print(ui.dim(f"  文件名对齐：{old} → {new}"))
    rows = parse()
    if not rows:
        print(ui.yellow(f"{LISTS} 里还没有采购清单。"))
        return 0
    print(ui.bold(f"① 读到 {len(rows)} 份采购清单"))

    if args.reference:
        try:
            add_reference(rows)
        except SystemExit as e:
            print(ui.yellow(f"   查参考价失败（不影响汇总）：{str(e).splitlines()[0][:70]}"))

    for r in rows:
        _settlement_amounts(r)

    with LEDGER.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(ledger.for_storage(r), ensure_ascii=False) + "\n")
    print(ui.dim(f"② 已写入 {LEDGER.name}（{len(rows)} 行，结构化）"))

    now = dt.datetime.now()
    print()
    table = []
    for r in rows:
        unlock = dt.datetime.strptime(r["unlock_at"], "%Y-%m-%d %H:%M")
        source = r.get("unlock_source", "预计")
        if r["sold"] is not None:
            state = ui.green("已结算")
        elif unlock <= now:
            state = ui.yellow("解锁已确认" if source == "实际" else "预计到点·待核")
        else:
            left = (unlock - now).total_seconds()
            days = max(1, int((left + 86399) // 86400))
            state = ui.dim(f"{source}解锁还有 {days} 天")
        table.append([
            r["file"].replace("buy_list_", "").replace(".md", ""),
            r["bought_at"][5:16],
            state,
            r["cost_source"] + ui.money(r["cost"]),
            (r["output"][:16] or ui.dim("待填")),
            (ui.money(r["sold"]) if r["sold"] is not None else ui.dim("等你填")),
            (f"{r['actual_roi'] * 100:+.0f}%" if r["actual_roi"] is not None else ""),
            (ui.dim(ui.money(r["ref_net"])) if r.get("ref_net") is not None else ""),
            (f"{r['score']:.3f}" if r["score"] is not None else ui.dim("—")),
        ])
    print(ui.table(["清单", "下单", "状态", "投入", "汰换产出", "售出", "实际ROI",
                    "现价参考", "当时评分"],
                   table, ["<", "<", "<", ">", "<", ">", ">", ">", ">"]))

    due = [r for r in rows if not ledger.is_filled(r)
           and dt.datetime.strptime(r["unlock_at"], "%Y-%m-%d %H:%M") <= now]
    if due:
        estimated = sum(1 for r in due if r.get("unlock_source") != "实际")
        print()
        print(ui.yellow(f"  有 {len(due)} 份到了解锁点"
                        + (f"（其中 {estimated} 份是预计时间）" if estimated else "")
                        + "："
                        f"{'、'.join(r['file'].replace('buy_list_','').replace('.md','') for r in due)}"))
        print(ui.dim("  汰换完把「产出哪一件」和「实际到手多少」写回对应的清单，"
                     "再跑一次本脚本。"))
    else:
        print()
        # 只看**还没到时间**的那些：把已经解锁的算进来会显示一个过去的时间，
        # 和"下次回款"看起来互相矛盾（这个坑在启动摘要那边踩过一次）。
        nxt = min((r["unlock_at"] for r in rows
                   if dt.datetime.strptime(r["unlock_at"], "%Y-%m-%d %H:%M") > dt.datetime.now()),
                  default="")
        if nxt:
            print(ui.dim(f"  首批还在冷却中——最近一份 {nxt[:16]} 解锁。"))
        else:
            print(ui.dim("  没有在冷却里的清单。"))

    done = [r for r in rows if r["sold"] is not None]
    if done:
        cost = sum(r["cost"] for r in done)
        back = sum(r["sold"] for r in done)
        print()
        roi = f"{(back / cost - 1) * 100:+.1f}%" if cost else "—"
        paid_count = sum(r["paid_cost"] is not None for r in done)
        print(f"  已有回款 {len(done)} 份（实付有据 {paid_count}）：账面成本 {ui.money(cost)}，"
              f"到手 {ui.money(back)}，账面净额 {(back - cost):+.2f}（{roi}）")

    print()
    scored = [(r["score"], r["actual_roi"]) for r in rows
              if r["score"] is not None and r["actual_roi"] is not None]
    corr = ledger.pearson(scored)
    if corr is None:
        print(ui.yellow(f"  评分 vs 实际收益：还差 {max(0, 3 - len(scored))} 份"
                        f"「既有评分、又已结算」的记录才能算。"))
    else:
        verdict = ("评分有效" if corr > 0.3
                   else "评分和结果没关系，得改" if abs(corr) <= 0.3 else "评分反了")
        print(f"  评分 vs 实际收益 相关系数 {ui.bold(f'{corr:+.2f}')}　→ {verdict}"
              f"（{len(scored)} 份样本，样本少时只看趋势）")
    return 0


def refresh() -> dict:
    """不打印任何东西地把账本刷新一遍，给 shell 启动时用。

    返回一个摘要（份数 / 已结算 / 最早解锁 / 多少份该汰换了），
    让 shell 打一行就够——启动时不需要把整张表铺出来。
    """
    # 先让文件名跟内容对齐：填齐的清单，时间戳和配方 id 之间是 x（没填齐是 _）。
    # 放在这里，是因为手改清单的人也该享受到这条规则，不只是走 w 回填的。
    renamed = ledger.normalize_names()
    rows = parse()
    if not rows:
        return {"count": 0}
    now = dt.datetime.now()
    for r in rows:
        _settlement_amounts(r)
    with LEDGER.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(ledger.for_storage(r), ensure_ascii=False) + "\n")
    # 「该汰换了」= 冷却已过、结果还没填。
    # 「下一份解锁」只看**还没到时间**的那些——之前这里取的是所有记录里最早的一条，
    # 里面混着早就解锁的，于是启动摘要会显示一个过去的时间（10-08 显示"最早 10-06 解锁"），
    # 和 budget 那边的"下次回款"对不上。
    due = [r for r in rows if r["sold"] is None
           and dt.datetime.strptime(r["unlock_at"], "%Y-%m-%d %H:%M") <= now]
    future = [r for r in rows if dt.datetime.strptime(r["unlock_at"], "%Y-%m-%d %H:%M") > now]
    nxt = min(future, key=lambda r: r["unlock_at"], default=None)
    days_to_next = None
    if nxt:
        delta = dt.datetime.strptime(nxt["unlock_at"], "%Y-%m-%d %H:%M") - now
        # 不足一天也要向上取整：12 小时不能显示成"今天"（.days 会截成 0）。
        days_to_next = max(0, int((delta.total_seconds() + 86399) // 86400))
    return {
        "count": len(rows),
        "settled": sum(r["sold"] is not None for r in rows),
        "due": len(due),
        "due_actual": sum(1 for r in due if r.get("unlock_source") == "实际"),
        "due_estimated": sum(1 for r in due if r.get("unlock_source", "预计") != "实际"),
        "due_files": [r["file"] for r in due],
        "next_unlock": nxt["unlock_at"] if nxt else "",
        "next_unlock_source": nxt.get("unlock_source", "预计") if nxt else "",
        "days_to_next": days_to_next,
        "held_cost": sum(r["cost"] for r in future),
        "renamed": renamed,
        "rows": rows,
    }


if __name__ == "__main__":
    sys.exit(main())
