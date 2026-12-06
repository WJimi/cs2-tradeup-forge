#!/usr/bin/env python3
"""把"配方 + 采购条件"跑成一份清单：开浏览器核对磨损 → 关注 → 写清单。

只点关注，不付款；清单先写 tmp/pending/，用户买完确认才进 lists/。

命令行的列表/详情/直跑入口已经移除（候选统一由本地搜索给，见 shell 的 k/l）。

用到的两块：
    adapters/focus_buy.py   打开 URL → 逐行核对磨损 → 点关注
    services/lists.py       写清单 + 自检（TUI 与 Web 共用）
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
import ui
from adapters.recipe_ids import (SORT_ZH, batch_good_ids, buff_id_of, buff_url,
                                 fetch_recipe, resolve_token, say)
from services.lists import (  # 清单写出与自检
    default_note,
    realise_wear,
    validate_recipe,
    write_list,
)

# 品质：网页上显示的中文 ↔ 接口用的 id
RARITY = {
    "消费级": "rarity_common_weapon",
    "工业级": "rarity_uncommon_weapon",
    "军规级": "rarity_rare_weapon",
    "受限级": "rarity_mythical_weapon",
    "受限": "rarity_mythical_weapon",
    "保密级": "rarity_legendary_weapon",
    "保密": "rarity_legendary_weapon",
    "隐秘级": "rarity_ancient_weapon",
    "隐秘": "rarity_ancient_weapon",
    "违禁": "rarity_contraband_weapon",
}

RARITY_ZH = {v: k for k, v in RARITY.items() if len(k) > 2}  # id → 中文

# 产物名字里本来就带磨损档位（"AWP | 黑匣子 (久经沙场)"），既然单独给了一列，就把它摘掉。
# 只摘这五个档位名，避免误伤 "印花 | xx (Holo)" 这种。
_WEAR_WORDS = "崭新出厂|略有磨损|久经沙场|破损不堪|战痕累累"
_WEAR_SUFFIX = re.compile(rf"\s*[（(]({_WEAR_WORDS})[）)]\s*$")

# 实付超过配方声称成本的多少倍就提示（只提示，不阻断）。
# 账本实测真实成本/配方价：中位数 1.17、p75 1.26；1.35 能挡住异常行情又不误报正常波动。
COST_WARN_RATIO = 1.35




def profile(prices: list[float], cost: float) -> tuple[str, str]:
    """盈亏产物比（不亏件数 : 亏件数）和盈亏极值（最好赚 ~ 最惨亏，均已扣成本）。

    给谁家的价格，就是哪个口径：列表用 cs2up 报价、推荐用 BUFF 现价——
    同一份配方在两种口径下这两列可以不一样，所以表旁边必须写明口径。
    """
    win = sum(1 for p in prices if p >= cost)
    best, worst = (max(prices), min(prices)) if prices else (None, None)
    ratio = f"{win}:{len(prices) - win}" if prices else "-"
    if best is None or worst is None:
        extreme = "-"
    else:
        def signed(x: float) -> str:
            sign = "+" if x >= 0 else "-"
            return f"{sign}¥{abs(x):.2f}"

        extreme = f"{signed(best - cost)} ~ {signed(worst - cost)}"
    return ratio, extreme








def build_items(token: str, recipe: dict, max_price: float | None) -> list[dict]:
    """把配方里的材料补齐成可以直接交给浏览器执行的采购条件。"""
    inputs = recipe.get("inputs") or []
    names = [i["name"] for i in inputs]
    say(f"\n② 用 {len(names)} 个名字换 goodId（顺带拿 BUFF 参考价）...")
    priced = batch_good_ids(token, names)

    say("③ 逐个换 buff_id ...")
    items: list[dict] = []
    for it in inputs:
        p = priced.get(it["name"]) or {}
        good_id = p.get("goodId")
        buff_id = None
        if good_id:
            try:
                buff_id, _info = buff_id_of(token, good_id)
            except SystemExit as e:
                # 单件详情被限速/失败：记下来，这一项后面会按"缺 buff_id"跳过，
                # 但不让整份配方在解析阶段直接抛出去。
                say(f"   ! {it.get('cn') or it['name']}：换 buff_id 失败 "
                    f"{str(e).splitlines()[0][:60]}")
        row = dict(it)
        row["good_id"] = good_id
        row["buff_id"] = buff_id
        row["buff_sell_price"] = p.get("buffSellPrice")
        row["buff_sell_num"] = p.get("buffSellNum")
        row["buff_url"] = buff_url(buff_id, it, max_price) if buff_id else None
        items.append(row)
        flag = "" if buff_id else "   ← 没换到 buff_id，这一项跑不了"
        say(f"   {it.get('cn') or it['name']}：goodId {good_id}  buff_id {buff_id}"
            f"  （BUFF 最低价 {row['buff_sell_price']}，在售 {row['buff_sell_num']}）{flag}")
    return items












def print_list(rows: list[dict], args, footnote: bool = True) -> None:
    """列表视图：一行一份配方，保本率画成横条，一眼能比大小。

    盈亏产物比 / 盈亏极值要从产物表算，而列表接口不返回产物——所以这两列
    **按需**给每一行拉一次详情（结果挂在行上，重画不重复拉）。
    预期利润 / ROI 不再展示：它们容易被一件低概率高价产物抬成彩票，只留作程序内部筛选。
    """
    print()
    if not rows:
        print(ui.yellow("一条都没有。放宽条件，或加一个品类把候选集缩小再试。"))
        return

    table_rows = []
    for i, r in enumerate(rows, 1):
        be = float(r.get("break_even_rate") or 0)
        mult = float(r.get("max_output_multiple") or 0)
        cost = float(r.get("cost") or 0)
        rarity = RARITY_ZH.get(str(r.get("rarity_id") or ""), "")
        nxt = str(r.get("next_rarity_label") or "")
        prices = r.get("_prices")
        if prices is None:
            try:
                rec = fetch_recipe(int(r.get("detail_id") or 0), version=r.get("_version"))
                prices = [float(o.get("price") or 0) for o in (rec.get("outputs") or [])]
                # 命令行跑 --list 时也要有「头号概率」：这里已经拿到了详情，顺手算掉。
                # （函数内 import：run_pipeline 与 smart 互相引用，模块级会成环。）
                from services import smart
                try:
                    fee = float(getattr(args, "fee", 0) or 0)
                except (TypeError, ValueError):
                    fee = 0.0
                r["_head_prob"] = smart.metrics(rec, fee).get("head_prob")
            except SystemExit:
                prices = []
            r["_prices"] = prices
        ratio, extreme = profile(prices, cost)
        hp = r.get("_head_prob")
        head_cell = ui.green(f"{float(hp) * 100:.0f}%") if hp is not None else ui.dim("-")
        table_rows.append([
            str(i),
            str(r.get("detail_id") or ""),
            f"{rarity}→{nxt}" if rarity else "-",
            str(r.get("collection_matchup") or "-"),
            ui.bar(be) + " " + ui.pct_colored(be),
            head_cell,
            ratio,
            extreme,
            f"{mult:.2f}×",
            ui.money(cost),
            str(r.get("display_title") or ""),
        ])
    print(ui.table(
        ["#", "配方ID", "品质", "配对", "保本率", "头号概率",
         "盈亏产物比", "盈亏极值", "倍率", "成本", "配方"],
        table_rows,
        [">", ">", "<", "^", "<", ">", ">", ">", ">", ">", "<"],
        # 窗口窄的时候按这个顺序丢列：先丢次要的「配方」名，再丢品质、配对，
        # 最后才丢盈亏极值、盈亏产物比、倍率。配方 ID 始终保留。
        # 丢列比把每列都切一半好看，也比让终端硬折行强。
        optional=[10, 2, 3, 7, 6, 8],
    ))
    if footnote:
        print()
        print(ui.dim("下一步：在 shell 里按 v<序号> 看详情，r<序号> 采纳。"))




def run_items(recipe: dict, items: list[dict], *, limit: int | None,
              max_pages: int, channel: str | None, note: str = "",
              pending: bool = False, keep_open: bool = True) -> dict:
    """配方和采购条件都已经有了，直接开浏览器核对并关注 → 出清单。

    单独拆出来，是为了让"智能搜的推荐"也能用——
    推荐里的材料清单是扫描时就已经解析好的，**不必再回 cs2up 要一遍**
    （而那一趟正是版本失效的来源）。

    返回 {"path": 清单路径, "total": 这次真实花了多少}——上层拿 total 去扣现金。
    """
    detail_id = int(recipe.get("_id") or 0)
    try:
        from adapters.focus_buy import bookmark_items
    except ImportError as e:
        raise SystemExit(
            f"要打开浏览器需要有 playwright，但现在导入失败：{e}\n"
            "  装法：python -m pip install playwright\n"
            "        python -m playwright install chromium\n"
            "  （前面几步已经跑完了，只差打开页面这一步）"
        ) from None

    say("\n④ 打开浏览器，逐行核对磨损并关注 ...")
    # keep_open=False 给 Web/批处理用：不阻塞 stdin 等回车，也不用留窗口。
    summary = bookmark_items(items, dry=False, limit=limit,
                             max_pages=max_pages, channel=channel,
                             keep_open=keep_open)

    out = write_list(recipe, detail_id, summary, False, note, pending=pending)
    total = sum((x["price"] or 0) for r in summary for x in r["picked"])
    say(f"\n⑤ 清单已写入 {out}")
    quoted = float(recipe.get("cost") or 0)
    say(f"   本次已关注合计 ¥{total:.2f}（配方按 {quoted:.2f} 元算）")
    if quoted > 0 and total > quoted * COST_WARN_RATIO:
        say(ui.yellow(
            f"   ⚠ 实付 ¥{total:.2f} 是配方价 ¥{quoted:.2f} 的 {total / quoted:.1f} 倍"
            f"——配方价常只反映最低一两件，先核对清单再付款。"))
    if pending:
        say(ui.dim("   还没进账本：去 BUFF APP 买完，回程序确认购买才移进 lists/。"))
    return {"path": out, "total": total, "pending": pending}




