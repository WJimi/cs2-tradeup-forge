#!/usr/bin/env python3
r"""守夜模式：长时间反复搜配方，找到值得买的就记下来。

为什么要有它：`k` 跑一轮要十分钟量级，而"有没有货"是随时在变的——好配方出现的时间
可能只有几十分钟（便宜那几件被买走就没了）。所以让程序一直盯着：

    每一轮都是**重新开始**：重新拉候选（拿到当时最新的 version）→ 开浏览器核真实成本
    → 换 BUFF 现价算收益 → 剔除、排序。找到能买的就写进 reports/watch_<日期>.md。

**版本问题是这个模式的核心约束**：cs2up 每隔几分钟整体重算一次，编号会重排，
材料清单也会变。所以：

  · 每一轮都重新拉列表，绝不复用上一轮的 version / detail_id；
  · 记录时必须写下当时的 version —— 早上你看到的每条，都知道它属于哪一版；
  · 一条记录超过十几分钟基本就作废了（编号可能已指向别的配方），
    所以早上要用它，在 shell 里按 p 用缓存验收（缓存的是采购计划，不靠编号）。

浏览器默认**最小化**打开（focus_buy.BACKGROUND）：任务栏里有图标、点一下能看，
但不会挡住你正在做的事。（试过「挪到屏幕外」，结果任务栏点不开、也关不掉，反而更麻烦。）

用法（Windows PowerShell）：

    python src\services\watch.py                  # 每 20 分钟一轮，跑 8 小时
    python src\services\watch.py --interval 10 --hours 10
    python src\services\watch.py --stop-on-found  # 一找到就停（默认是继续攒）

停止：Ctrl+C。夜里跑着的时候，前台随便干别的。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
from adapters import recipe_ids
from services import run_pipeline
from services import scan
from app import shell
from services import smart
import ui
from paths import LISTS, REPORTS


def one_round(conf: dict, *, shortlist: int) -> tuple[list, str, dict]:
    """跑一轮：拉候选 → 浏览器核材料 → 核产物 → 剔除排序。

    返回 (能买的, 这一轮的 version, 统计)。
    """
    token = recipe_ids.resolve_token(None)
    bal = float(conf.get("balance") or 0)
    if bal <= 0:
        return [], "", {"budget": 0.0, "planned": 0, "scanned": 0, "kept": 0}
    pack_budget = bal                   # 花费总价不可超过账上现金（和 k 一个口径）
    fee = scan.FEE_RATE          # 手续费按 0（和 k 一个口径）

    # 和 k 同口径：只走本地正偏度搜索（只认现金，真实成本开浏览器核）。
    plans, _skipped, version = scan.local_plans(
        token, shell._local_args(top=shortlist, offset=0, budget=pack_budget))
    stat = {"budget": pack_budget, "planned": len(plans), "scanned": 0, "kept": 0}
    if not plans:
        return [], version, stat

    results = scan.scan_plans(plans, max_pages=3, channel=None, fee=fee)
    stat["scanned"] = len(results)
    errs = [r for r in results if r.get("error")]
    stat["failed"] = len(errs)
    stat["first_error"] = str(errs[0]["error"]).splitlines()[0][:70] if errs else ""
    if errs and len(errs) == len(results):
        # 整批全废：不是"没货"，是环境出问题了（最常见：残留的浏览器占着登录配置）。
        # 直接把它当失败报上去，别让早上的日志写成"这一轮没有值得买的"。
        return [], version, stat
    kept, _dropped = smart.select(results, plans, token, budget=pack_budget,
                                  soft_cap=None, fee=fee,
                                  max_sigma=None, min_keep=None)
    # 把采购计划挂回结果：验收（第二天直接关注）全靠它，不再回头查 cs2up。
    by_id = {p["id"]: p for p in plans}
    for r in kept:
        r["_plan"] = by_id.get(r["id"])
    stat["kept"] = len(kept)
    if kept:
        stat["cache"] = str(cache_picks(kept, version))
    return kept, version, stat


def cache_picks(kept: list, version: str) -> Path:
    """把这一轮找到的配方连同采购计划落盘。

    cs2up 的编号几分钟就换一批，第二天按 id 已经指到别的配方了；能"验收/关注"的
    唯一凭据是这份缓存（recipe + items，items 里带着 BUFF 链接和磨损区间）。
    每轮覆盖成"最新一批"，因为旧的越久越失效。
    """
    out = REPORTS / f"watch_picks_{dt.datetime.now():%Y%m%d}.json"
    data = [{"id": r["id"], "version": version, "title": r.get("title"),
             "real_cost": r.get("real_cost"), "score": r.get("_score"),
             "buff": r.get("buff"), "plan": r.get("_plan")}
            for r in kept]
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def log_path(now: dt.datetime):
    return REPORTS / f"watch_{now:%Y%m%d}.md"


def append_log(text: str) -> None:
    """往当天的守夜日志里追加一行（文件不存在就先写表头）。"""
    REPORTS.mkdir(exist_ok=True)
    p = log_path(dt.datetime.now())
    if not p.exists():
        p.write_text(f"# 守夜日志 {dt.datetime.now():%Y-%m-%d}\n\n"
                     "> 每轮都重新拉候选（version 会变），所以这里的编号只在那一版有效。\n"
                     "> 要用某一条，早上在 shell 里按 `p` 验收（编号在版本变化后会失效）。\n\n",
                     encoding="utf-8")
    with p.open("a", encoding="utf-8") as f:
        f.write(text + "\n")


def run(conf: dict, *, interval_min: float = 20, hours: float = 8,
        shortlist: int = smart.SAMPLE_VERIFY,
        stop_on_found: bool = False,
        background: bool = True) -> dict:
    """守夜主循环。shell 的 `g` 和命令行的 `watch.py` 都调它。

    返回 {"rounds", "found", "log", "why"}：跑了几轮、找到哪些、日志在哪、为什么停。
    """
    from adapters import focus_buy                     # 它要 playwright，用到时再导入
    focus_buy.BACKGROUND = background

    end_at = dt.datetime.now() + dt.timedelta(hours=hours)
    econ = shell.economy_line()
    if econ:
        print(econ)
    print(ui.bold(f"守夜模式：每 {interval_min:g} 分钟一轮，跑到 "
                  f"{end_at:%m-%d %H:%M}（Ctrl+C 可以提前收工）"))
    print(ui.dim(f"  浏览器{'最小化打开' if background else '正常打开'}　"
                 f"日志 {log_path(dt.datetime.now())}"))
    append_log(f"\n## 启动　{dt.datetime.now():%H:%M}　"
               f"间隔 {interval_min:g} 分钟，跑到 {end_at:%m-%d %H:%M}")

    found: list = []
    round_no = 0
    why = "到点了"
    consecutive_fail = 0
    while dt.datetime.now() < end_at:
        round_no += 1
        started = dt.datetime.now()
        print()
        print(ui.bold(f"—— 第 {round_no} 轮　{started:%H:%M:%S} ——"))
        try:
            kept, version, stat = one_round(conf, shortlist=shortlist)
        except SystemExit as e:                       # 令牌失效、接口报错之类
            print(ui.red(f"   这一轮断了：{str(e).splitlines()[0][:80]}"))
            append_log(f"- {started:%H:%M}　本轮出错：{str(e).splitlines()[0][:80]}")
            kept, version, stat = [], "", {"planned": 0, "scanned": 0, "kept": 0}
        except KeyboardInterrupt:
            print("\n" + ui.dim("收到 Ctrl+C，收工。"))
            why = "Ctrl+C"
            break

        head = (f"- {started:%H:%M}　候选 {stat['planned']}　实测 {stat['scanned']}　"
                f"过关 {stat['kept']}　version {version or '—'}")
        if stat.get("failed") and stat["failed"] == stat.get("scanned"):
            print(ui.red(f"   这一轮全废：{stat.get('first_error')}"))
            print(ui.dim("   （多半是残留的浏览器窗口占着登录配置——去任务栏关掉它）"))
            append_log(head + f"　⚠ 整批失败：{stat.get('first_error')}")
            consecutive_fail += 1
            if consecutive_fail >= 2:
                print(ui.red("   连续两轮全废——停下来，别再把时间烧在开不了的浏览器上。"))
                why = "浏览器起不来"
                break
        elif kept:
            consecutive_fail = 0
            print(ui.green(f"   找到 {len(kept)} 份能买的："))
            cache = stat.get("cache")
            if isinstance(cache, (str, Path)):
                print(ui.dim(f"   已缓存采购计划 → {Path(cache).name}（第二天按 p 验收）"))
            lines = [head]
            for r in kept:
                b = r.get("buff") or {}
                be = b.get("p_break_even") or r.get("p_break_even") or 0
                cov = b.get("multiple_net") or r.get("multiple_net") or 0
                prices = [row.get("now") or row.get("cs2up")
                          for row in (r.get("buff_out") or [])]
                prices = [p for p in prices if p is not None]
                ratio, extreme = run_pipeline.profile(prices, float(r.get("real_cost") or 0))
                line = (f"  - **id {r['id']}**　真实成本 ¥{r['real_cost']:.2f}　"
                        f"保本率 {be * 100:.0f}%　盈亏产物比 {ratio}　"
                        f"盈亏极值 {extreme}　倍率 {cov:.1f}×　"
                        f"综合分 {r.get('_score', 0):.3f}　{r.get('title')}")
                print(ui.green("   " + line.strip()))
                lines.append(line)
            lines.append(f"    ↳ 验收：`python src\\shell.py` 里按 p（用缓存直接关注，"
                         f"version 变了也不受影响）")
            append_log("\n".join(lines))
            found += kept
            if stop_on_found:
                print(ui.bold("   --stop-on-found：停下等你。"))
                why = "找到就停"
                break
        else:
            consecutive_fail = 0
            print(ui.dim("   这一轮没有值得买的。"))
            append_log(head)
        print(ui.dim(f"   日志：{log_path(dt.datetime.now())}"))

        # 睡到下一轮；期间可以被 Ctrl+C 打断
        nap = interval_min * 60
        wake = dt.datetime.now() + dt.timedelta(seconds=nap)
        if wake > end_at:
            break
        print(ui.dim(f"   下一轮 {wake:%H:%M}（按 Ctrl+C 可以提前收工）"))
        try:
            time.sleep(max(1.0, (wake - dt.datetime.now()).total_seconds()))
        except KeyboardInterrupt:
            print("\n" + ui.dim("收到 Ctrl+C，收工。"))
            why = "Ctrl+C"
            break

    print()
    print(ui.bold(f"守夜结束（{round_no} 轮）。日志：{log_path(dt.datetime.now())}"))
    print(ui.dim("  早上在 shell 里按 p 验收（用缓存直接关注）——"
                 "cs2up 的版本变过之后，旧编号已经指向别的配方，别按 id 直接查。"))
    return {"rounds": round_no, "found": found, "log": log_path(dt.datetime.now()),
            "why": why}


def main() -> int:
    ap = argparse.ArgumentParser(description="长时间反复搜配方（找到就记下来）")
    ap.add_argument("--interval", type=float, default=20, help="每轮间隔多少分钟（默认 20）")
    ap.add_argument("--hours", type=float, default=8, help="总共跑多少小时（默认 8）")
    ap.add_argument("--shortlist", type=int, default=smart.SAMPLE_VERIFY,
                    help=f"每轮实测几份（默认 {smart.SAMPLE_VERIFY}）")
    ap.add_argument("--stop-on-found", action="store_true",
                    help="找到能买的就停下来（默认继续攒，早上一起看）")
    ap.add_argument("--foreground", action="store_true",
                    help="浏览器正常开（默认最小化，不挡你的事）")
    ap.add_argument("--no-color", action="store_true")
    args = ap.parse_args()
    if args.no_color:
        ui.set_color(False)
    run(shell.load_conf(), interval_min=args.interval, hours=args.hours,
        shortlist=args.shortlist,
        stop_on_found=args.stop_on_found, background=not args.foreground)
    return 0


if __name__ == "__main__":
    sys.exit(main())
