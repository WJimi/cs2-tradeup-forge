#!/usr/bin/env python3
"""交互式入口：启动进「今日」，按日常最短路径走。

    今日：k 找配方 / w 回填 / y 确认购买 / 8 现金 / l 配方列表 / q 退出
    采纳：关注材料 → 写 tmp/pending/ → 用户去 BUFF APP 买 → 回程序 y 确认
    现金：会话里按计划扣预算，退出时只填一次实际余额

`lists/` 只收确认购买的清单；未确认的在 `tmp/pending/`，不进账本。
配方列表（`l`）才是原来的条件、列表、详情、守夜那一层。

用法：
    python shell.py
"""

from __future__ import annotations

import argparse
import re
import sys

from pathlib import Path
_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
import ui
from app import session as _session
from app.session import CONF, SESSION, finish, save_conf
from app.panels_conditions import (  # noqa: E402
    CONDITIONS,
    DEFAULTS,
    apply_edit,
    conditions_text,
    edit_condition,
)
from app.panels_inventory import inventory_panel
from app.panels_fill import confirm_pending_view, fill_lists  # noqa: E402
from app.panels_list import (  # noqa: E402
    EXIT as LIST_EXIT,
    fetch_rows,
    handle_list_key,
    render_list_screen,
)
from app.panels_picks import (  # noqa: E402
    _local_args,
    _score_note,
    accept_cached_picks,
    bookmark_all_picks,
    bookmark_pick,
    render_recommendation,
    show_pick,
    smart_search,
)
from app.panels_today import (  # noqa: E402
    _PRICE_REFRESHING,
    cash_line,
    economy_line,
    maybe_auto_refresh_prices,
    purchase_rows,
    refresh_ledger,
    render_today,
)


def load_conf() -> dict:
    """按条件菜单的默认值过滤后读回 `filters.json`（实现见 `app.session`）。"""
    return _session.load_conf(DEFAULTS)


def pause(msg: str = "按回车继续 ...") -> None:
    """让一屏输出停下来等你看完。

    主循环每次输入完都会 scroll_off + 重画，所以凡是"打完内容就走"的命令，
    输出都会被顶到视口上面（h、关注流程都踩过这个坑）。
    内容多的命令一律在结尾停一下。
    """
    try:
        input(ui.dim(msg))
    except (EOFError, KeyboardInterrupt):
        print()


def print_help(view: str = "list") -> None:
    """按 `h` 才打的说明书。

    屏幕上只留"这一屏要做的决定"用的信息，把这些解释搬到这里——
    否则每刷新一次都要多看四行同样的字，真正要看的表格反而被挤下去。
    """
    if view == "today":
        print(ui.bold("今日"))
        for k, v in [("k", "找今日配方（智能搜，约十分钟量级）"),
                     ("w / w<数字>", "回填：w 列出清单选一份，w1 直接填第 1 份"),
                     ("y", "确认购买：把已关注、已买齐的清单从 tmp/pending/ 移进账本"),
                     ("7", "改拉取条数（候选列表一屏拉几份）"),
                     ("8", "改当前现金（最后只需填这一次）"),
                     ("i", "库存列表：只读观察、比较完整快照、手工对单"),
                     ("l", "进配方列表"),
                     ("t", "回评分前 5（k 之后）"),
                     ("h", "看这一页"),
                     ("q", "退出")]:
            print(f"  {ui.pad(ui.cyan(k), 12)} {v}")
        print()
        print(ui.dim("  今日表 = 所有未填清单。产出列：预计到点 = 待核（非可汰换证明）；"
                     "未填未到冷却 = 待冷却；已填 = 具体饰品；待购买 = 已关注未确认。"))
        print(ui.dim("  售出列：未填 = 待填；已填 = 到手金额。解锁列：实际优先，"
                     "没有才用生成时间 + 7 天 6 小时估算。"))
        print(ui.dim("  y 不是“去关注”，是“确认购买”：采纳时已经关注过，清单躺在 tmp/pending/；"
                     "你在 BUFF APP 买齐后按 y，才进账本。整份买齐再确认。"))
        print(ui.dim("  现金按你最后填的那一次为准；本次确认购买会先按计划金额扣预算。"))
        return

    if view == "detail":
        print(ui.bold("详情"))
        for k, v in [("回车", "返回"),
                     ("r", "关注这一份（开浏览器核对并点关注，不付款）"),
                     ("h", "看这一页")]:
            print(f"  {ui.pad(ui.cyan(k), 8)} {v}")
        print()
        print(ui.dim("  安全垫 = 所有产物一起跌多少才归零；"
                     "最脆弱 = 单独一件跌到多少才归零。"))
        print(ui.dim("  产物磨损 = 本地按材料区间算的分布；头号产物 = 期望里最大的那件。"))
        print(ui.dim("  配方价 = 还没开浏览器核过的成本；真实成本 = BUFF 逐件读出来的成本。"))
        return

    if view == "picks":
        print(ui.bold("评分前 5（含未过门槛）"))
        for k, v in [("kv<序号>", "看这一份的详情（材料表 + 产物表）"),
                     ("k<序号>", "采纳这一份（未过门槛的会先提醒，仍可按需采纳）"),
                     ("ra", "采纳全部推荐（只有过门槛的）"),
                     ("b", "回今日"),
                     ("回车 / f", "重画本屏（推荐不再重算——重跑一次 k 要十分钟量级）"),
                     ("h", "看这一页"),
                     ("q", "退出")]:
            print(f"  {ui.pad(ui.cyan(k), 10)} {v}")
        print()
        print(ui.dim("  结论：推荐 = 过门槛；未过 = 程序不推荐，但你仍可 k<序号> 采纳。"))
        print(ui.dim("  预计赚 = 到手期望产出 − 真实成本；≥¥2 标绿，一眼看有没有到目标。"))
        print(ui.dim("  四列收益口径都是 BUFF 现价 + 真实成本；⚠ = 超单份上限；"
                     "前沿 = Pareto 前沿；* = 核价没查全。"))
        print(ui.dim("  「最可能档位」= 本地按磨损分布算；* = 部分产物有可信区间，"
                     "— = 算不了。"))
        print(ui.dim("  求购 = 「头号产物」上挂着的买单数：有人愿意收，抽到它就能立刻脱手。"))
        print(ui.dim("  组合 = 总成本 ≤ 账上现金下期望收益最大；同收益档优先回撤小、保本率高。"))
        print(ui.dim("  采纳 = 关注这份配方的全部材料，清单先放 tmp/pending/；"
                     "去 BUFF APP 买完按 y 确认，才进账本。"))
        return

    print(ui.bold("配方列表"))
    for k, v in [("b", "回今日面板"),
                 ("v<序号>", "看详情（材料 + 产物两张表，会先核一遍产价，约 10 秒）"),
                 ("r<序号>", "采纳这一份（关注全部材料，不付款；清单先写 tmp/pending/）"),
                 ("k", "智能搜：程序自己定条件、自己筛、最后给推荐"),
                 ("t", "进推荐界面（有推荐结果时才出现）"),
                 ("<数字>", "改第 N 项条件：输编号（回车=不限）；"
                            "也认 `2 50-80` 这种一次写清"),
                 ("f", "重新拉取列表（改完条件会自动拉，这个是手动重来）"),
                 ("回车", "重画本屏，不重新拉取——列表编号不会因为一次回车就换一批"),
                 ("c", "真清屏：等于 PowerShell 的 clear（连滚动历史一起丢），"
                       "然后把这一屏从头画一遍，条件/列表/推荐都还在"),
                 ("g", "守夜模式：反复搜配方（默认每 20 分钟一轮、跑 8 小时），"
                       "找到就记进 reports/watch_<日期>.md；浏览器最小化打开"),
                 ("p", "验收守夜缓存：把夜里找到的配方直接用缓存采纳掉（不重扫、不回 cs2up）"),
                 ("s / l", "s 告诉你条件文件在哪；l 从文件重新读一遍条件"),
                 ("q", "退出")]:
        print(f"  {ui.pad(ui.cyan(k), 18)} {v}")
    print()
    print(ui.dim("  条件编号：1 品类 ｜ 2 保本区间 ｜ 3 倍数区间 ｜ 4 成本区间 ｜ "
                 "5 ROI 区间 ｜ 6 排序 ｜ 7 拉取 ｜ 8 现金 ｜ 9 头号。"))
    print(ui.dim("  改条件：输编号（回车=不限），也可 `2 50-80` 一次写清；"
                 "排序输序号或名字，再选 升 / 降（回车=降序）。"))
    print(ui.dim("  真保本率门槛只在 k 智能搜里生效，存在 filters.json 的 min_keep（按 s 看位置）。"))
    print(ui.dim("  f 重新拉取；c 真清屏；回车只重画（列表编号不变）。"))
    print()
    print(ui.bold("三张表怎么读"))
    for k, v in [("保本率", "十次里几次不亏（横条越长越稳）"),
                 ("盈亏比", "产物里「价格 ≥ 成本」的件数 : 会亏的件数（本屏按配方站口径）"),
                 ("盈亏极值", "相对成本：最好赚 ~ 最惨亏（两个数都已扣成本）"),
                 ("倍率", "最好的产物能翻几倍"),
                 ("售价最低", "BUFF 全磨损区间的最低价，只是下限——真买通常更贵，"
                             "真实成本按 r 扫一遍才知道"),
                 ("小计 / 总计", "小计 = 本行所选挂单价格之和；总计只把金额放在小计这一栏下"),
                 ("现价（绿）", "产物现价，高于成本的标绿；详情里是 BUFF 现价，"
                               "列表里是配方站报价"),
                 ("预期利润 / ROI", "不再显示——容易被一件低概率高价产物抬高，"
                                   "只留作程序内部筛选"),
                 ("配方价 / 真实成本", "详情页结论行：写「配方价」= 还没扫过真实成本，"
                                     "按 r 之后才有 BUFF 实测成本")]:
        print(f"  {ui.pad(ui.cyan(k), 22)} {v}")


def main() -> int:
    ap = argparse.ArgumentParser(description="交互式配方浏览器")
    ap.add_argument("--no-clear", action="store_true",
                    help="每次刷新不抹屏（想保留上面的历史输出时用）")
    ap.add_argument("--no-color", action="store_true", help="关掉颜色")
    ap.add_argument("--background", action="store_true",
                    help="浏览器最小化打开（任务栏里，不挡在你正在做的事前面）")
    ap.add_argument("--inventory", action="store_true", help="直接开库存，不运行今日的刷价或账本刷新")
    args = ap.parse_args()
    if args.no_clear:
        ui.set_clear(False)
    if args.no_color:
        ui.set_color(False)
    if args.inventory:
        inventory_panel()
        return 0
    if args.background:
        # 只影响"窗口开在哪"：仍然是真浏览器（登录态、反爬都照旧），只是不抢焦点
        try:
            from adapters import focus_buy
            focus_buy.BACKGROUND = True
        except ImportError:                  # 没装 playwright 时不管它
            pass

    conf = load_conf()

    # 启动时静默刷新 records.jsonl 并让文件名对齐；状态由今日的采购清单表给。
    refresh_ledger()
    # 价格快照超时就在后台自动刷新（不阻塞启动）。
    maybe_auto_refresh_prices()

    picks: list[dict] = []            # t 里的评分前 5（含未过门槛）
    passed: list[dict] = []           # 其中真正过门槛、可进组合的
    scores: dict[int, dict] = {}      # 推荐的评分，键是配方 id
    smart_version = ""                # 推荐是在哪一版上算出来的
    dropped: list = []                # 被剔掉的，画推荐时一起说明
    pack_budget = 0.0                 # 今日总额度
    picks_relaxed = False             # 这一批推荐是不是"放宽门槛"之后的结果
    batch_min, batch_max = 1, 3       # 每批数量区间（k 的界面里改）
    view = "today"                    # today = 今日流程；list = 配方列表；picks = 推荐
    rows: list = []                   # 列表这一屏的数据；回车重画时不再重新拉
    rows_version = ""
    local_recipes_by_id: dict[int, dict] = {}   # 本地列表行的完整配方字典（供 v/r 直接用）
    ns = None
    need_fetch = False                # 只有"该重新拉"的时候才走网络（l、改条件、f）
    notice = ""                       # 上一次操作的反馈：重画时放在第一行，
                                      # 否则消息刚打完就被 scroll_off 顶到视口上面，等于没显示
    skip_scroll = False                # 刚按过 c（真清屏）时，这一屏不用再"顶"，直接从头画
    while True:
        # ——— 今日：启动后的第一屏，最短日常路径 ———
        if view == "today":
            if skip_scroll:
                skip_scroll = False
            else:
                ui.scroll_off(ui.terminal_rows() - 1)
            if notice:
                print(notice)
                notice = ""
            today_rows = render_today(conf)
            print()
            keys = ["k 找配方", "w 回填(w1)"]
            if any(r["_status"] == "待确认" for r in today_rows):
                keys.append("y 确认购买")
            keys += ["i 库存", "7 拉取", "8 现金", "l 配方列表", "h 帮助", "q 退出"]
            hint = " ｜ ".join(keys)
            if picks:
                hint = ui.cyan("t 推荐") + " ｜ " + hint
            print(ui.para(ui.dim(hint)))
            try:
                cmd = input(ui.bold("> ")).strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return finish(conf)
            if not cmd:
                continue
            low = cmd.lower()
            key = low.replace(" ", "")
            if key == "q":
                return finish(conf)
            if key == "h":
                print()
                print_help("today")
                pause("按回车回今日 ...")
                continue
            if key == "i":
                inventory_panel()
                continue
            if key == "w" or (key.startswith("w") and key[1:].isdigit()):
                sel = int(key[1:]) if key[1:] else None
                notice = fill_lists(purchase_rows(), sel)
                continue
            if key == "y":
                notice = confirm_pending_view(conf)
                continue
            if key == "l":
                view = "list"
                need_fetch = True
                continue
            if key == "t":
                if picks:
                    view = "picks"
                else:
                    notice = ui.yellow("还没有推荐——先按 k 找配方。")
                continue
            if key == "k":
                result = smart_search(conf, economy=economy_line(),
                                      price_refreshing=_PRICE_REFRESHING["on"])
                if result:
                    picks = result["picks"]
                    passed = result.get("passed", [])
                    dropped = result["dropped"]
                    smart_version = result["version"]
                    pack_budget = result["pack_budget"]
                    picks_relaxed = bool(result.get("relaxed"))
                    batch_min = result.get("batch_min", 1)
                    batch_max = result.get("batch_max", 3)
                    scores = {int(r["id"]): _score_note(r) for r in picks}
                    view = "picks"
                else:
                    pause("按回车回今日 ...")
                continue
            parts = cmd.split(None, 1)
            if parts and parts[0] == "7":
                if len(parts) == 1:
                    notice = edit_condition(conf, 7)
                else:
                    notice = apply_edit(conf, 7, parts[1])
                continue
            if parts and parts[0] == "8":
                if len(parts) == 1:
                    notice = edit_condition(conf, 8)
                else:
                    notice = apply_edit(conf, 8, parts[1])
                SESSION.mark_cash_clean()
                continue
            if key == "g":
                notice = ui.yellow("守夜在配方列表里按 g；先按 l 进列表。")
                continue
            notice = ui.yellow(f"今日只认 k / w / w<数字> / y / 7 / 8 / l / t / h / q（{cmd} 不认识）")
            continue

        # ——— 推荐界面：和主列表一样是"一屏"，回车就重画这一屏 ———
        if view == "picks":
            if skip_scroll:
                skip_scroll = False
            else:
                ui.scroll_off(ui.terminal_rows() - 1)
            if notice:
                print(notice)
                notice = ""
            print(conditions_text(conf, cash=cash_line(conf)))
            print()
            render_recommendation(picks, dropped, pack_budget, picks_relaxed,
                                  batch_min, batch_max, passed=passed)
            print()
            print(ui.dim("kv1 详情 ｜ k1 采纳 ｜ ra 全采纳(仅推荐) ｜ b 回今日 ｜ "
                         "回车 重画 ｜ h 帮助 ｜ q 退出"))
            try:
                cmd = input(ui.bold("> ")).strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return finish(conf)
            low = cmd.lower()
            key = low.replace(" ", "")
            if key in ("", "r", "f"):
                continue                      # 回车 = 重画推荐（推荐不再重新算，太贵）
            if key == "q":
                return finish(conf)
            if key == "b":
                view = "today"
                continue
            if key == "h":
                print()
                print_help("picks")
                pause("按回车回推荐 ...")
                continue
            if key == "ra":
                if not passed:
                    notice = ui.yellow("这 5 份都没过门槛；ra 只采纳过门槛的，单份可 k<序号> 采纳。")
                    continue
                msg = bookmark_all_picks(passed, scores, conf)
                if msg:
                    notice = msg
                    view = "today"          # 采纳/确认之后回今日，直接收尾
                continue
            if key.startswith("kv") and key[2:].isdigit():
                i = int(key[2:])
                if 1 <= i <= len(picks):
                    show_pick(i, picks, scores, smart_version, conf,
                              help_fn=print_help, pause_fn=pause)
                else:
                    notice = ui.yellow(f"推荐只有 {len(picks)} 份")
                continue
            if key.startswith("k") and key[1:].isdigit():
                i = int(key[1:])
                if 1 <= i <= len(picks):
                    r = picks[i - 1]
                    if not r.get("_passed"):
                        print(ui.yellow(f"  注意：id {r['id']} 未过门槛"
                                        f"（{r.get('_why') or '—'}），仍可按需采纳。"))
                    msg = bookmark_pick(i, picks, scores, conf)
                    if msg:
                        notice = msg
                        view = "today"      # 采纳/确认之后回今日，直接收尾
                else:
                    notice = ui.yellow(f"推荐只有 {len(picks)} 份")
                continue
            notice = ui.yellow(f"这层只认 kv<序号> / k<序号> / ra / b / h / 回车（{cmd} 不认识）")
            continue

        if need_fetch:
            rows, rows_version, local_recipes_by_id, ns = fetch_rows(conf)
            need_fetch = False

        # 拉取时那行"正在拉取…"打完了，这里把上面所有内容「顶」进滚动历史，
        # 让条件块落回屏幕第一行。注意是顶上去、不是擦掉——往上滚还能看到旧内容。
        if skip_scroll:
            skip_scroll = False
        else:
            ui.scroll_off(ui.terminal_rows() - 1)
        if notice:
            print(notice)
            notice = ""
        render_list_screen(conf, rows, ns, picks, cash=cash_line(conf))
        try:
            cmd = re.sub(r"\s+", " ", input(ui.bold("> ")).strip())
        except (EOFError, KeyboardInterrupt):
            print()
            return finish(conf)

        if not cmd:                     # 回车 = 重画这一屏，不重新拉取（拉一次要联网、还会重排编号）
            continue
        low = cmd.lower()
        key = low.replace(" ", "")      # `v 1` 和 `v1` 都认
        if key == "b":
            view = "today"
            continue
        if key == "q":
            return finish(conf)
        if key == "f":
            need_fetch = True
            continue
        if key == "h":
            print()
            print_help("list")
            pause("按回车回到列表 ...")
            continue
        if key == "c":
            # 单独一个键做"真清屏"：f（重新拉取）不该带这个副作用——
            # 它会把滚动历史一起丢掉，你往上滚就找不回上一批配方和抄下来的 id 了。
            ui.clear()
            skip_scroll = True          # 屏已经擦干净了，这一屏直接从第一行开始画，别再"顶"
            notice = ui.dim("已清屏（滚动历史一起丢了；f 只重画、不清屏）")
            continue
        if key == "g":
            # 守夜模式：同一套筛选逻辑反复跑，找到就记进 reports/watch_*.md。
            # 放在 shell 里，是为了不用再开第二个程序——但你也可以先按 q 出去，
            # 用 `python src\services\watch.py --hours 8` 在别的窗口跑。
            print()
            print(ui.bold("守夜模式") + ui.dim("　（反复搜，找到就记下来；Ctrl+C 随时收工）"))
            try:
                raw = input("跑多久？（小时，回车=8）：").strip()
                hours = float(raw) if raw else 8.0
                raw = input("每多少分钟一轮？（回车=20）：").strip()
                interval = float(raw) if raw else 20.0
            except (EOFError, KeyboardInterrupt):
                print()
                continue
            except ValueError:
                notice = ui.yellow("看不懂，没开始。")
                continue
            from services import watch
            try:
                got = watch.run(conf, interval_min=interval, hours=hours, background=True)
            except KeyboardInterrupt:
                print()
                got = {"rounds": 0, "found": [], "log": "", "why": "Ctrl+C"}
            if got.get("found"):
                notice = (ui.green(f"守夜里找到 {len(got['found'])} 份")
                          + ui.dim(f"　日志 {got['log']}　按 p 验收（用缓存直接关注）"))
            else:
                notice = ui.dim(f"守夜结束，没找到（{got.get('why')}）。日志 {got.get('log')}")
            continue
        if key == "p":
            notice = accept_cached_picks(conf)
            continue

        if key == "s":
            # 条件是改一次存一次，这里不用真去写，只告诉你文件在哪、好直接编辑
            notice = (ui.green(f"条件文件：{CONF}")
                      + ui.dim("（每次改动都会自动写入，不用手动存）"))
            continue
        if key == "l":
            conf = load_conf()
            notice = ui.green(f"已从 {CONF.name} 重新读回条件")
            need_fetch = True
            continue
        if key == "t":
            if picks:
                view = "picks"
            else:
                notice = ui.yellow("还没有推荐——先按 k 智能筛一次。")
            continue
        if key == "k":
            result = smart_search(conf, economy=economy_line(),
                                  price_refreshing=_PRICE_REFRESHING["on"])
            if result:
                picks = result["picks"]
                passed = result.get("passed", [])
                dropped = result["dropped"]
                smart_version = result["version"]
                pack_budget = result["pack_budget"]
                picks_relaxed = bool(result.get("relaxed"))
                batch_min = result.get("batch_min", 1)
                batch_max = result.get("batch_max", 3)
                scores = {int(r["id"]): _score_note(r) for r in picks}
                view = "picks"        # 切到推荐界面（下一轮循环画在屏幕最上面）
            else:
                # 智能搜刚打了一屏进度和"为什么没推荐"，别让下一次重画把它们顶走
                pause("按回车回到列表 ...")
            continue
        if key == "ra":
            if not picks:
                notice = ui.yellow("还没有推荐——先按 k 智能筛一次。")
                continue
            msg = bookmark_all_picks(picks, scores, conf)
            if msg:
                notice = msg
            continue

        # k<序号> / kv<序号>：直接作用于「推荐」那几份，用的是它当时的版本
        if (key.startswith("k") and key[1:].isdigit()) or \
           (key.startswith("kv") and key[2:].isdigit()):
            want_detail = key.startswith("kv")
            idx = int(key[2:] if want_detail else key[1:])
            if not picks:
                notice = ui.yellow("还没有推荐——先按 k 智能筛一次。")
                continue
            if not (1 <= idx <= len(picks)):
                notice = ui.yellow(f"推荐只有 {len(picks)} 份")
                continue
            rid = int(picks[idx - 1]["id"])
            if not want_detail:
                msg = bookmark_pick(idx, picks, scores, conf)
                if msg:
                    notice = msg
                continue
            show_pick(idx, picks, scores, smart_version, conf,
                      help_fn=print_help, pause_fn=pause)
            continue

        handled = handle_list_key(key, rows, local_recipes_by_id, conf,
                                  help_fn=print_help, pause_fn=pause)
        if handled is LIST_EXIT:
            return finish(conf)
        if handled is not None:
            if handled:
                notice = handled
            continue

        # 改条件：只输编号（`2`）→ 一项一项地问，像 w 回填那样；
        # 想一次写完也行：`2 50-80`（保本区间）、`6 预期利润`（排序）、`8 50`（现金）
        head = re.split(r"[ =]", cmd, maxsplit=1)
        if head[0].isdigit():
            n = int(head[0])
            if not (1 <= n <= len(CONDITIONS)):
                notice = ui.yellow(f"没有这一项（1-{len(CONDITIONS)}）")
                continue
            try:
                if len(head) > 1:
                    msg = apply_edit(conf, n, head[1])
                else:
                    print()
                    msg = edit_condition(conf, n)
            except (EOFError, KeyboardInterrupt):
                conf = load_conf()      # 问答半路退出：把可能改了一半的内存值丢回文件里的那份
                print()
                continue
            except ValueError as e:
                conf = load_conf()      # 同理：一次写清也可能只写进去一半
                notice = ui.red(f"没改：{e}" if str(e) else "这个值看不懂，没改。")
                continue
            if not msg:
                notice = ui.dim("没改。")
                continue
            # 改一次就存一次：不然按 q 退出时这一整轮改动全没了（之前就是这个坑）
            save_conf(conf)
            need_fetch = True          # 条件变了，下一屏按新条件重新拉
            notice = ui.green(msg) + ui.dim(f"　已记住（{CONF.name}）")
            continue

        notice = ui.yellow(f"不认识的命令：{cmd}　（按 h 看有哪些键）")


if __name__ == "__main__":
    if __package__ != "app":
        # 直跑（python src/app/shell.py）：以包模块身份重入一次，
        # 保证 watch/probe 的 `from app import shell` 拿到的是同一份实例。
        from app.shell import main as _pkg_main
        sys.exit(_pkg_main())
    sys.exit(main())
