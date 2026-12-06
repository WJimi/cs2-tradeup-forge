#!/usr/bin/env python3
"""配方列表：拉取、渲染与 v/r 分枝。

从 `app/shell.py` 主循环拆出（阶段 6 第 7 步）；只搬行为，不改文案。
依赖方向：本模块只收参数、只用 services / adapters / ui 和
`app.panels_conditions` / `app.panels_detail` / `app.panels_fill`，**不 import shell**。
详情页的 h 帮助与暂停由调用方以回调传入。
"""

from __future__ import annotations

import ui
from adapters import recipe_ids
from services import run_pipeline, scan
from app.panels_conditions import render_conditions_table, to_namespace
from app.panels_detail import render_pick
from app.panels_fill import confirm_pending_purchase

# 详情页里按 Ctrl+C/EOF：调用方应当结束主循环（等价原来的 `return finish(conf)`）。
EXIT = object()


def fetch_rows(conf: dict) -> tuple[list, str, dict, object]:
    """按当前条件拉本地列表；返回 (rows, version, 配方缓存, namespace)。

    只做联网/读快照与打印价格快照年龄，不做任何键处理。
    """
    ns = to_namespace(conf)
    from services import local_search as LS

    rows, version, local_recipes_by_id = LS.list_local_rows(conf)
    _fresh = LS.freshness()
    _line = LS.freshness_line()
    print(ui.yellow(_line) if _fresh.get("stale") else ui.dim(_line))
    try:
        from services import business_state
        business_state.record_search(source="list", conf=conf, rows=rows,
                                     version=version,
                                     recipes_by_id=local_recipes_by_id)
    except Exception as e:                   # noqa: BLE001 - 候选镜像不拖住列表
        print(ui.dim(f"（业务库候选镜像失败：{type(e).__name__}）"))
    return rows, version, local_recipes_by_id, ns


def render_list_screen(conf: dict, rows: list, ns, picks: list[dict], *,
                       cash: str = "") -> None:
    """画配方列表这一屏：条件块 + 列表 + 重复提示 + 按键提示。"""
    keys = [("b", "今日"), ("v<序号>", "详情"), ("r<序号>", "采纳"),
            ("k", "智能筛")]
    if picks:
        keys.append(("t", "推荐"))
    keys += [("数字", "改条件"), ("f", "重新拉取"), ("回车", "重画"),
             ("c", "清屏"), ("g", "守夜"), ("p", "验收守夜"),
             ("s", "条件文件"), ("l", "重读条件"), ("h", "帮助"), ("q", "退出")]
    render_conditions_table(conf, scope="list", keys=keys, cash=cash)
    print()
    run_pipeline.print_list(rows, ns, footnote=False)
    # 只有真的出现重复时才提这一句——没有重复时它纯属噪音
    titles = [str(r.get("display_title") or "") for r in rows]
    if len(titles) != len(set(titles)):
        print(ui.dim("  同一组收藏品有多行（配对不同），挑一条就行"))



def adopt_recipe(local_rec: dict, conf: dict) -> str:
    """关注一份本地配方，清单写进 tmp/pending/；返回给屏幕的提示（可能空串）。"""
    try:
        token = recipe_ids.resolve_token(None)
        items = [
            {**it, "buff_url": recipe_ids.buff_url(it.get("buff_id"), it, None)}
            for it in (local_rec.get("inputs") or [])
        ]
        if any(not i.get("buff_url") for i in items):
            items = run_pipeline.build_items(token, local_rec, None)
        info = run_pipeline.run_items(local_rec, items, limit=None,
                                      max_pages=3, channel=None, pending=True)
    except SystemExit as e:
        print(ui.red(str(e)))
        return ""
    if info and info.get("path"):
        return confirm_pending_purchase([info["path"]],
                                        float(info.get("total") or 0), conf)
    return ""


def show_recipe_detail(local_rec: dict, conf: dict, *,
                       help_fn=None, pause_fn=None):
    """本地配方的详情页：两张表 + 一行结论；r 直接采纳。

    Ctrl+C/EOF 返回 `EXIT`，调用方应当结束主循环（和原来的 `return finish(conf)` 等价）。
    """
    print()
    recipe = local_rec
    # 和推荐详情同一套视图：两张表 + 一行结论，表出来时产价已经核过
    fee = scan.FEE_RATE
    # 本地配方在列表生成时已由 tier-index.json 填好磨损分布加权价与材料档位底价，
    # 详情页直接用本地快照秒开；真跑（r）才开浏览器逐件核实。
    live = {
        "buff_out": [
            {
                "cn": str(o.get("cn") or o.get("name") or ""),
                "prob": float(o.get("probability") or 0),
                "cs2up": float(o.get("price") or 0),
                "price_source": str(o.get("price_source") or "local"),
                "now": float(o.get("price") or 0) or None,
            }
            for o in (recipe.get("outputs") or [])
        ],
        "_fee": fee,
        "materials": [
            {
                "title": str(it.get("cn") or it.get("name") or ""),
                "want": int(it.get("count") or 0),
                "unit": float(it.get("unit_price") or 0),
                "cost": float(it.get("total_price") or 0),
                "buff": float(it.get("buff_sell_price") or it.get("unit_price") or 0) or None,
                "buff_num": None,
            }
            for it in (recipe.get("inputs") or [])
        ],
    }
    render_pick(live, recipe, {"items": recipe.get("inputs") or []})
    while True:
        try:
            act = input(ui.bold("回车返回 ｜ r 真跑 ｜ h 帮助 > ")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return EXIT
        if act == "h":
            print()
            if help_fn:
                help_fn("detail")
            if pause_fn:
                pause_fn("按回车回详情 ...")
            continue
        break
    if act == "r":
        return adopt_recipe(local_rec, conf)
    return ""


def handle_list_key(key: str, rows: list, local_recipes_by_id: dict, conf: dict, *,
                    help_fn=None, pause_fn=None):
    """处理 `v<序号>` / `r<序号>`。

    返回提示字符串；`None` = 不是这两个键（调用方继续处理其它键）；
    `EXIT` = 详情页里要求退出。
    """
    if not (key and key[0] in ("v", "r") and key[1:].isdigit()):
        return None
    idx = int(key[1:])
    if not (1 <= idx <= len(rows)):
        return ui.yellow(f"序号超出范围（这屏只有 {len(rows)} 条）")
    detail_id = int(rows[idx - 1]["detail_id"])
    local_rec = local_recipes_by_id.get(detail_id)
    if local_rec is None:
        return ui.yellow("这份配方不在本屏缓存里（按 f 重新拉一遍列表）。")
    if key[0] == "r":
        return adopt_recipe(local_rec, conf)
    return show_recipe_detail(local_rec, conf,
                              help_fn=help_fn, pause_fn=pause_fn)
