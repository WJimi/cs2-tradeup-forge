#!/usr/bin/env python3
"""今日面板：采购清单表、现金/在途、KPI 行、启动自动刷价。

从 `app/shell.py` 拆出（阶段 6 第 6 步）；只搬函数，不改文案与计算。
依赖方向：本模块只收参数、只用 services / store / ui / `app.panels_fill`，**不 import shell**。
"""

from __future__ import annotations

import datetime as dt
import os

import ui
from store import ledger
from app.panels_conditions import render_conditions_table
from app.panels_fill import render_purchase_table


_STATUS_ORDER = {"到点待处理": 0, "待确认": 1, "冷却中": 2}

# 启动时自动刷新价格快照的阈值（小时）。超过就后台刷一次。
# 12 小时是"显示警告"的阈值；这里是"自动动手"的阈值，默认一天。
PRICE_AUTO_REFRESH_HOURS = float(os.environ.get("CS2_PRICE_REFRESH_HOURS") or 24)
_PRICE_REFRESHING = {"on": False}


def cash_line(conf: dict) -> str:
    """账上现金与在途金额。算不出来就返回空串。

    **现金按你填的「8 现金」算，程序不替你加减。** 你可能提现、也可能在别处花钱，
    只有你知道账上还剩多少；之前拿"已买/回款"去改这个数，填 53 却显示 7.32，
    看着像程序算错了。「自填写后又买了多少」只留在句尾当提醒。
    """
    try:
        bal = float(conf.get("balance") or 0)
    except ValueError:
        return ""
    if bal <= 0:
        return ""
    since = None
    if conf.get("balance_at"):
        try:
            import datetime as _dt
            since = _dt.datetime.strptime(str(conf["balance_at"]), "%Y-%m-%d %H:%M")
        except ValueError:
            since = None
    try:
        from services import budget
        snap = budget.snapshot(bal, since=since)   # since 只用来生成"之后又买了多少"的提示
    except Exception:                     # noqa: BLE001 - 没清单也不该报错
        return ""
    line = ui.dim("现金 ") + ui.bold(ui.money(bal)) + ui.dim("（你填的）")
    if snap["held_cost"]:
        line += ui.dim(f"　在途 {ui.money(snap['held_cost'])}")
    else:
        line += ui.dim("　没有在途，随你花")
    if snap["spent_since"] or snap["back_since"]:
        # 只是提醒：这个现金是「你填的时候」的，中间的买卖不影响它
        parts = []
        if snap["spent_since"]:
            parts.append(f"买了 {ui.money(snap['spent_since'])}")
        if snap["back_since"]:
            parts.append(f"回款 {ui.money(snap['back_since'])}")
        line += ui.dim(f"　（自 {since:%m-%d %H:%M} 起{'、'.join(parts)}"
                       f"，要更新就改 8 现金）")
    return line

def refresh_ledger() -> None:
    """启动时静默刷新 records.jsonl、让文件名对齐；不打印摘要。

    状态由「今日」的采购清单表直接给，不再单独打一行“到解锁时间…按 w…”。
    """
    try:
        from services import settle
        settle.refresh()
    except Exception:                     # noqa: BLE001 - 账本不该拖住界面
        pass

def economy_line() -> str:
    """一行经济状态，放在 k / 守夜开始前，防止 PAUSE 时继续扩大投入。"""
    try:
        from services import kpi

        s = kpi.summarize(ledger.read_all(), kpi.read_claims())
        state, why = s["verdict"]
    except Exception:                     # noqa: BLE001 - 经济提示不该拖住主流程
        return ""
    color = {"GO": ui.green, "PAUSE": ui.red, "OBSERVE": ui.yellow,
             "INSUFFICIENT": ui.dim}.get(state, ui.dim)
    return ui.bold("经济 KPI：") + color(f"{state}　{why}")

def maybe_auto_refresh_prices() -> None:
    """shell 启动时检查价格快照；超时就在**后台线程**全量刷新一次。

    为什么放后台：全量 6,752 档约 5~6 分钟，阻塞启动没人能接受。
    刷新只写 `tmp/tier-index.json`（原子替换），期间 `k`/`l` 仍可用旧快照，
    界面上的年龄会继续显示；刷新完下一次读就是新价。
    """
    try:
        from services import local_search as LS
        f = LS.freshness()
    except Exception:                                # noqa: BLE001 - 经济提示不该拖住启动
        return
    age = f.get("age_hours")
    stale_records = int(f.get("stale_records") or 0)
    if age is not None and age < PRICE_AUTO_REFRESH_HOURS and stale_records <= 5:
        return
    if _PRICE_REFRESHING["on"]:
        return
    _PRICE_REFRESHING["on"] = True
    shown = "未知" if age is None else f"{age:.1f}"
    print(ui.yellow(f"价格快照已 {shown} 小时没更新 → 启动时后台全量刷新"
                    f"（约 5~6 分钟，期间可正常用 k/l，界面仍显示旧快照年龄）"))

    import threading

    def _worker() -> None:
        try:
            from tools import refresh_prices as RP
            stats = RP.refresh(force=True, interval=3.0,
                               log=lambda m: None)   # 不刷屏；只看结果
            print(ui.green(f"[价格刷新] 完成：{stats.get('with_price')}/"
                           f"{stats.get('targets')} 档有价"))
        except Exception as e:                       # noqa: BLE001
            print(ui.red(f"[价格刷新] 失败：{type(e).__name__}: {e}"))
        finally:
            _PRICE_REFRESHING["on"] = False

    threading.Thread(target=_worker, daemon=True).start()

def list_rows() -> list[dict]:
    """lists/ 里所有还没填齐的清单，冷却已过的排前面。"""
    now = dt.datetime.now()
    rows = []
    for r in ledger.read_all():
        if ledger.is_filled(r):
            continue
        due = r["unlock"] <= now
        rows.append({**r, "_kind": "list",
                     "_status": "到点待处理" if due else "冷却中"})
    rows.sort(key=lambda r: (_STATUS_ORDER[r["_status"]], r["unlock"]))
    return rows

def purchase_rows() -> list[dict]:
    """今日要处理的全部采购清单：到点待处理 / 待确认 / 冷却中。"""
    rows = list_rows()
    pending = [{**r, "_kind": "pending", "_status": "待确认"}
               for r in ledger.pending_lists()]
    rows += pending
    rows.sort(key=lambda r: (_STATUS_ORDER[r["_status"]],
                             r["unlock"] if r["_kind"] == "list" else r["bought"]))
    return rows

def render_today(conf: dict) -> list[dict]:
    """今日面板：一张采购清单表 + 现金 + KPI。返回表里的行（提示行要用）。"""
    rows = purchase_rows()
    render_conditions_table(conf)
    print()
    print(ui.bold("今日"))
    render_purchase_table(rows)
    cash = cash_line(conf)
    if cash:
        print(cash)
    econ = economy_line()
    if econ:
        print("  " + econ)
    return rows
