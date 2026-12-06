#!/usr/bin/env python3
"""回填与确认：w 回填、y 确认购买、材料直售、采购清单表模板。

从 `app/shell.py` 拆出（阶段 6 第 3 步）；只搬函数，不改文案与计算。
依赖方向：本模块只收参数、只用 services / store / ui / paths 和
`app.panels_detail` / `app.session`，**不 import shell**。
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

import ui
from paths import PENDING
from store import ledger
from app.session import SESSION
from app.panels_detail import split_wear


def _short_list(r: dict) -> str:
    """采购清单的短名：只留时间戳，配方 id 单独一列。"""
    name = str(r.get("file") or "").removeprefix("buy_list_").removesuffix(".md")
    return name.split("_", 1)[0]

def render_purchase_table(rows: list[dict]) -> None:
    """采购清单表：所有未填的都在这里。

    状态不单列：产出列自己说清楚——
      未填 + 预计到点 = 待核，已填实际解锁时间才标解锁已确认；未填 + 未到冷却 = 待冷却；
      已填 = 具体饰品。待购买的清单显示「待购买」。
    售出列：未填 = 待填；已填 = 到手金额。
    """
    if not rows:
        print(ui.dim("  今日没有未填清单。"))
        return
    now = dt.datetime.now()
    data = []
    for i, r in enumerate(rows, 1):
        pending = r["_kind"] == "pending"
        if pending:
            unlock = ui.dim("—")
            output_cell = ui.cyan("待购买")
            sold_cell = ui.dim("—")
        else:
            unlock = f"{r['unlock_source']} {r['unlock']:%m-%d %H:%M}"
            output = str(r.get("output") or "").strip()
            if output:
                output_cell = output
            elif r["unlock"] <= now:
                output_cell = ui.yellow('解锁已确认' if r.get('unlock_source') == '实际' else '预计到点·待核')
            else:
                output_cell = ui.dim("待冷却")
            sold = r.get("sold")
            sold_cell = ui.money(sold) if sold is not None else ui.yellow("待填")
        data.append([
            str(i), _short_list(r), str(r.get("detail_id") or "—"),
            (r.get("cost_source") or "报价") + ui.money(r.get("cost") or 0), unlock, output_cell, sold_cell,
        ])
    print(ui.table(["#", "清单", "配方ID", "投入", "解锁", "产出", "售出"],
                   data, ["<", "<", ">", ">", "<", "<", ">"],
                   optional=[1]))

def _sync_business() -> None:
    """确认购买/回填后把 lists 对齐进业务库；失败不拖住主流程。"""
    try:
        from services import business_state
        business_state.sync_lists()
    except Exception as e:                   # noqa: BLE001
        print(ui.dim(f"（业务库同步失败：{type(e).__name__}）"))


def _accept_pending(paths, total: float, conf: dict) -> str:
    """用户已买完：把暂存清单移进 lists/，并在内存里扣一次预算。

    不立刻写 filters.json：现金按用户口径“最后填一次”，
    这里只改会话里的 `conf`，退出时由 `finish()` 写回。
    """
    paths = [p for p in paths if p]
    if not paths:
        return ui.dim("没有可确认的清单。")
    from services import fill as FILL
    result = FILL.confirm_purchases(paths)
    if not result["moved"]:
        return ui.dim("没有新确认的清单；未扣预算。")
    total = result["total"]  # 只扣实际从暂存转入的单，不按调用方的旧合计扣两次。
    SESSION.mark_cash_dirty(len(result["moved"]))
    try:
        bal = float(conf.get("balance") or 0)
    except (TypeError, ValueError):
        bal = 0.0
    if bal > 0:
        conf["balance"] = round(max(0.0, bal - float(total)), 2)
    _sync_business()
    names = "、".join(result["moved"])
    return (ui.green(f"已确认购买 {len(result['moved'])} 份：{names} 进账本")
            + ui.dim(f"　本次扣预算 ¥{total:.2f}（现金最后再填一次）"))

def confirm_pending_purchase(paths, total: float, conf: dict) -> str:
    """采纳后：先提示去 BUFF APP 买，买完按 y 才进账本。"""
    if not isinstance(paths, (list, tuple)):
        paths = [paths]
    paths = [p for p in paths if p]
    if not paths:
        return ui.dim("清单没写出来，先别买。")
    print()
    print(ui.bold(f"已关注 {len(paths)} 份清单，合计 ¥{total:.2f}，还未进账本。"))
    print(ui.dim("  去 BUFF APP：我 → 收藏 → 饰品关注，逐一购买。"))
    print(ui.dim("  确认 = 这份清单整份买齐；只买一部分就先别确认。"))
    try:
        ans = input(ui.bold("买完按 y 确认；按 n 先不确认 > ")).strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return ui.dim(f"未确认：清单留在 {PENDING}，下次启动可再确认。")
    if ans == "y":
        return _accept_pending(paths, total, conf)
    return ui.dim(f"未确认：清单留在 {PENDING}，下次启动可再确认或放弃。")

def confirm_pending_view(conf: dict) -> str:
    """今日面板里的「待确认购买」：确认或放弃。"""
    pending = ledger.pending_lists()
    if not pending:
        return ui.dim("没有待确认购买。")
    total = sum(float(r.get("cost") or 0) for r in pending)
    print()
    print(ui.bold(f"待确认购买 {len(pending)} 份（合计 ¥{total:.2f}）"))
    rows = [[str(i), _short_list(r), str(r.get("detail_id") or "—"),
             ui.money(r.get("cost") or 0)]
            for i, r in enumerate(pending, 1)]
    print(ui.table(["#", "清单", "配方ID", "投入"],
                   rows, ["<", "<", ">", ">"]))
    # 确认前把每份的配方表摆出来：用户在 BUFF APP 买的时候照着核对，
    # 和 `w<数字>` 回填用的是同一个模板（材料表 + 产物表，编号与文件一致）。
    for i, r in enumerate(pending, 1):
        print()
        print(ui.bold(f"—— {i}/{len(pending)}　{r['file']}　投入 {ui.money(r.get('cost') or 0)}"))
        render_recipe_tables(r["path"], float(r.get("cost") or 0))
    print()
    print(ui.dim("  这些还没进账本；买完按 y 确认，没买按 x 放弃"
                 "（y<序号> / x<序号> 只动一份）。"))
    while True:
        try:
            ans = input(ui.bold(
                "y 全部确认 ｜ x 全部放弃 ｜ y<序号>/x<序号> 单选 ｜ 回车 返回 > "))
        except (EOFError, KeyboardInterrupt):
            print()
            return ""
        key = ans.strip().lower().replace(" ", "")
        if not key:
            return ""
        if key == "y":
            return _accept_pending([r["path"] for r in pending], total, conf)
        if key == "x":
            from services import fill as FILL
            n = FILL.discard_purchases([r["path"] for r in pending])
            return ui.yellow(f"已放弃 {n} 份暂存清单（没进过账本）。")
        one = re.fullmatch(r"([yx])(\d+)", key)
        if one:
            act, idx = one.group(1), int(one.group(2))
            if not 1 <= idx <= len(pending):
                print(ui.yellow(f"  序号超出范围（1-{len(pending)}）"))
                continue
            r = pending[idx - 1]
            if act == "y":
                return _accept_pending([r["path"]], float(r.get("cost") or 0), conf)
            from services import fill as FILL
            n = FILL.discard_purchases([r["path"]])
            return ui.yellow(
                f"已放弃 {n} 份暂存清单（{_short_list(r)}，没进过账本）。")
        print(ui.yellow(f"  看不懂：{ans}（y/x 全部，y<序号>/x<序号> 单选，回车返回）"))

def render_recipe_tables(path: Path, cost: float, *,
                         indent: str = "   ") -> tuple[list[dict], list[dict]]:
    """把一份清单的**材料表 + 产物表**画出来（`w` 回填与 `y` 确认共用同一个模板）。

    产物表**不重排**：编号必须和清单文件里的 `#` 一致，否则"看表输编号"会错位。
    返回 (materials, outputs)。
    """
    # 数据统一来自视图模型（Web 用的是同一份 JSON）；这里只负责画表。
    from services import viewmodels as VM

    vm = VM.recipe_tables_viewmodel(path)
    mats = vm["materials"]
    outs = vm["outputs"]
    if mats:
        print(ui.dim(f"{indent}配方材料（{len(mats)} 种，共 "
                     f"{sum(m['want'] for m in mats)} 件）："))
        print(ui.table(["#", "配方材料", "磨损区间", "数量"],
                       [[str(m["index"]), m["name"] or "",
                         (f"{m['wear_lo']}-{m['wear_hi']}"
                          if m.get("wear_lo") is not None
                          and m.get("wear_hi") is not None else "—"),
                         f"×{m.get('want') or 0}"]
                        for m in mats],
                       ["<", "<", "<", ">"]))

    if outs:
        print(ui.dim(f"{indent}可能产出（文件里的顺序；高于本单投入的标绿）："))
        rows = []
        for o in outs:
            cn, wear = split_wear(o.get("name") or "")
            pv = o.get("price")
            pv = float(pv) if isinstance(pv, (int, float)) and pv else None
            raw = str(o.get("price_text") or "")
            if pv is None:
                cell_s = ui.dim("—")
            elif "⚠" in raw:
                cell_s = ui.price(pv, over=cost) + ui.yellow(" ⚠")
            elif "≈" in raw:
                cell_s = f"≈{ui.money(pv)}"
            else:
                cell_s = ui.price(pv, over=cost)
            rows.append([str(o["index"]), cn, wear or "—",
                         f"{(o.get('probability') or 0):.1f}%", cell_s])
        print(ui.table(["#", "可能产出", "磨损品质", "概率", "买时报价"],
                       rows, ["<", "<", "<", ">", ">"], optional=[2]))
    else:
        print(ui.dim(f"{indent}（这份老清单里没存产物表，名字照游戏里看到的填）"))
    # 兼容调用方原有字段名（mats: cn/want/lo/hi；outs: cn/prob/price）
    mats_compat = [{"cn": m["name"], "want": m.get("want") or 0,
                    "got": m.get("got"), "lo": m.get("wear_lo"),
                    "hi": m.get("wear_hi")} for m in mats]
    outs_compat = [{"cn": o["name"], "prob": o.get("probability") or 0.0,
                    "price": o.get("price"), "price_text": o.get("price_text")}
                   for o in outs]
    return mats_compat, outs_compat

def resolve_output_choice(raw: str, outs: list[dict]) -> str | None:
    """回填输入 → 产物名。规则在 `services.viewmodels.resolve_output_choice`（Web 共用）。"""
    from services.viewmodels import resolve_output_choice as _impl

    return _impl(raw, outs)

def fill_lists(rows: list[dict], sel: int | None = None) -> str:
    """在控制台里回填「汰换产出 / 售出」——不用手动打开 md 文件。

    只做两件事：把该汰换的清单列出来、把清单里存的「可能产出」打印出来供复制粘贴。
    价格一定由你输入（只有你知道实际到手多少），程序不猜。
    `rows` 由调用方现读（今日面板与将来的 Web 共用同一份采购清单）。
    返回一句给屏幕的提示（调用方当 notice 用）。
    """
    if not rows:
        return ui.green("没有待填的清单：都已经填齐了。")

    if sel is not None:
        # w<数字> 直接进对应清单；没这个号就报错
        if not (1 <= sel <= len(rows)):
            return ui.yellow(f"没有第 {sel} 份")
        chosen = [rows[sel - 1]]
    else:
        print()
        print(ui.bold(f"今日采购清单（{len(rows)} 份）"))
        render_purchase_table(rows)
        print(ui.dim("  输编号填一份；回车=填第一份可填清单；q=算了。"
                     "（待确认购买用 y，不用 w）"))
        try:
            pick = input(ui.bold("填哪一份？")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return ""
        if pick == "q":
            return ""
        if not pick:
            first = next((r for r in rows if r["_kind"] == "list"), None)
            chosen = [first] if first else []
        elif pick.isdigit() and 1 <= int(pick) <= len(rows):
            chosen = [rows[int(pick) - 1]]
        else:
            chosen = []
        if not chosen:
            return ui.yellow(f"没有第 {pick} 份")
    if chosen[0]["_kind"] == "pending":
        return ui.yellow("这份是待确认购买：回今日按 y 确认，不要用 w。")

    filled = 0
    for i, r in enumerate(chosen, 1):
        path = ledger.LISTS / r["file"]
        print()
        print(ui.bold(f"—— {i}/{len(chosen)}　{r['file']}"))
        print(f"   投入 {ui.money(r['cost'])}　配方 id {r['detail_id']}")

        # 先摆材料：填产出的时候容易忘"这份是拿什么炼的"
        mats, outs = render_recipe_tables(path, float(r.get("cost") or 0))
        cur_out = str(r.get("output") or "").strip()
        if cur_out:
            print(ui.dim(f"   当前：{cur_out}"))
        # 提示压到一行：编号范围 / 名字 / 0=材料直售 / 回车跳过 / q 退回
        span = f"1-{len(outs)}" if outs else "名字"
        out_prompt = f"   汰换产出 [{span}/名字/0直售/回车跳过/q退出]："
        try:
            raw = input(out_prompt).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return ""
        if raw.lower() == "q":
            print(ui.dim("   已取消，没写这一份。"))
            return ""
        picked_out = resolve_output_choice(raw, outs)
        if picked_out is None:
            output = ""
        elif picked_out == "材料直售":
            # 材料没汰换、直接卖掉：记**本单实际买到**的件数（可能没凑齐）。
            from services import fill as FILL
            output = FILL.direct_sale_label(path)
            print(ui.dim(f"   记为：{output}——售出请填这些材料的**总回款**"))
        else:
            output = picked_out
            if raw.strip() and not raw.strip().isdigit():
                print(ui.dim(f"   按名字匹配：{output}"))

        try:
            sold_cur = r.get("sold")
            sold_prompt = "   售出（实际到手金额"
            if sold_cur is not None:
                sold_prompt += f"，当前：￥{float(sold_cur):.2f}"
            sold_prompt += "）：￥"
            sold_raw = input(sold_prompt).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return ""
        sold = None
        if sold_raw:
            try:
                sold = ledger.money_input(sold_raw)
            except ValueError:
                print(ui.red("   回款应为非负金额（元，最多两位小数）；本单未写。"))
                continue

        try:
            paid_raw = input("   本人确认整单实付（元，回车不改；不是挂单报价）：").strip()
            paid = ledger.money_input(paid_raw) if paid_raw else None
        except (KeyboardInterrupt, EOFError):
            return "已取消，没写这一份。"
        except ValueError as e:
            print(ui.red(str(e)))
            continue
        if not output and sold is None and paid is None:
            print(ui.dim("   未输入改动，跳过。"))
            continue
        from services import fill as FILL
        applied = FILL.apply_fill(path, output=output or None, sold=sold, paid_cost=paid)
        new_path = Path(applied["path"])
        filled += 1
        wrote = []
        if paid is not None:
            wrote.append(f"实付 {ui.money(paid)}")
        if output:
            wrote.append(f"产出 {output}")
        if sold is not None:
            wrote.append(f"售出 {ui.money(sold)}")
        print(ui.green("   ✓ 已写入清单：") + "、".join(wrote))
        if new_path.name != path.name:
            # 两样都填齐了，文件名跟着内容走：时间戳和配方 id 之间换成 x
            print(ui.dim(f"     已改名 → {new_path.name}"))

    try:
        from services import settle
        settle.refresh()                 # 填完顺手把账本刷新，免得两处数字不一致
    except Exception as e:               # noqa: BLE001 - 刷新失败不影响填过的内容
        print(ui.yellow(f"   （账本刷新失败，不影响清单：{type(e).__name__}）"))
    _sync_business()
    return (ui.green(f"回填完成 {filled} 份（账本已刷新）")
            + ui.dim("　回款到账后记得改 9 现金——现金以你填的为准"))
