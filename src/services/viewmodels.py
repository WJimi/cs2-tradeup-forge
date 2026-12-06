r"""视图模型层（View Models）：TUI 与未来 Web 客户端共用的版本化纯 JSON 契约。

为什么要有这一层（见 `README.md` §三、§十四）：

* **唯一计算口径**：所有金额、概率、状态（预计到点待核/待冷却/待购买）、KPI 与停止线只在
  `services/` 里算一次；展示层（TUI 或未来的 Web 页面）只消费 `to_dict()` 的结果，
  绝不自己重算。
* **口径随行携带**：每个返回体都带 `schema: 1`、`as_of`（生成时刻）与 `source`
  （数据来源/精度），查不到的价格一律是 `None`（JSON `null`），不拿估计值冒充。
* **安全边界**：本模块只输出白名单业务字段，绝不包含令牌、Cookie 或 `.browser-profile` 路径。
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

from services import kpi, smart
from services import local_search as LS
from store import ledger

SCHEMA_VERSION = 1


def _now_iso() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def _short_stamp(r: dict) -> str:
    name = str(r.get("file") or "").removeprefix("buy_list_").removesuffix(".md")
    return name.split("_", 1)[0]


def today_viewmodel(conf: dict | None = None) -> dict[str, Any]:
    """今日面板视图模型：未填齐采购清单表 + 现金/在途 + 经济 KPI。"""
    conf = dict(conf or {})
    now = dt.datetime.now()
    all_lists = ledger.read_all()
    pendings = ledger.pending_lists()

    table_rows: list[dict[str, Any]] = []
    idx = 0
    for p in pendings:
        idx += 1
        table_rows.append({
            "index": idx,
            "kind": "pending",
            "file": p["file"],
            "stamp": _short_stamp(p),
            "detail_id": p.get("detail_id"),
            "cost": p.get("cost"),
            "unlock_text": "—",
            "unlock_source": None,
            "status": "待购买",
            "output": None,
            "quoted_cost": p.get("quoted_cost"), "paid_cost": None, "cost_source": "报价",
            "sold": None,
        })
    for r in all_lists:
        if ledger.is_filled(r):
            continue
        idx += 1
        unlock_dt = r.get("unlock")
        due = bool(unlock_dt and unlock_dt <= now)
        reminder = ("解锁已确认" if r.get("unlock_source") == "实际" else "预计到点·待核") if due else "待冷却"
        src = str(r.get("unlock_source") or "预计")
        ul = f"{src} {unlock_dt:%m-%d %H:%M}" if unlock_dt else "—"
        table_rows.append({
            "index": idx,
            "kind": "list",
            "file": r["file"],
            "stamp": _short_stamp(r),
            "detail_id": r.get("detail_id"),
            "cost": r.get("cost"),
            "unlock_text": ul,
            "unlock_source": src,
            "status": "待补产出" if r.get("sold") is not None else ("待售出" if r.get("output") else reminder),
            "output": r.get("output") or None,
            "quoted_cost": r.get("quoted_cost"), "paid_cost": r.get("paid_cost"), "cost_source": r.get("cost_source"),
            "sold": r.get("sold"),
        })

    # 在途 = 还在冷却里、没卖出的钱（与 shell 的 cash_status / budget.snapshot 同口径）；
    # 不是"所有未售出"——已解锁没卖的不算在途。
    in_flight = sum(float(r.get("cost") or 0) for r in all_lists
                    if not ledger.is_filled(r) and r.get("unlock")
                    and r["unlock"] > now and r.get("sold") is None)
    summary = kpi.summarize(all_lists, kpi.read_claims())
    state, why = summary["verdict"]
    w = summary["recent"]
    return {
        "schema": SCHEMA_VERSION,
        "as_of": _now_iso(),
        "source": "ledger",
        "balance": float(conf.get("balance") or 0.0),
        "balance_at": str(conf.get("balance_at") or ""),
        "in_flight": round(in_flight, 2),
        "rows": table_rows,
        "kpi": {
            "state": state,
            "reason": why,
            "settled_count": summary["settled"]["n"],
            "window_count": w.get("n", 0),
            "window_paid_count": w.get("paid_count", 0),
            "window_net": w.get("net"),
            "window_roi": w.get("roi"),
            "window_win_rate": w.get("hit_rate"),
            "window_realization": w.get("realization"),
        },
    }


# 列表页在 Web 上每次 GET 都跑一次 6~8 秒搜索是不可接受的：按条件缓存 30 秒。
# 不用文件 mtime 做键——快照可能被外部进程频繁触碰（Windows 侧刷新/杀软），
# 键会一直变、缓存永远不命中；30 秒 TTL 已经能保证"后台刷完价格最多 30 秒后生效"。
_LIST_CACHE: dict[str, Any] = {"key": None, "at": None, "value": None}
_LIST_TTL = 30.0


def _list_cache_key(conf: dict) -> str:
    return json.dumps(conf, sort_keys=True, ensure_ascii=False, default=str)


def list_viewmodel(conf: dict | None = None) -> dict[str, Any]:
    """配方列表视图模型（本地正偏度候选 + 9 项条件过滤）。"""
    conf = dict(conf or {})
    key = _list_cache_key(conf)
    now = dt.datetime.now()
    cached = _LIST_CACHE
    if (cached["key"] == key and cached["at"]
            and (now - cached["at"]).total_seconds() < _LIST_TTL):
        return cached["value"]
    rows, version, _by_id = LS.list_local_rows(conf)
    clean_rows = []
    for i, r in enumerate(rows, 1):
        clean_rows.append({
            "index": i,
            "detail_id": r.get("detail_id"),
            "title": r.get("display_title") or r.get("recipe"),
            "rarity_id": r.get("rarity_id"),
            "matchup": r.get("collection_matchup"),
            "cost": r.get("cost"),
            "expected_value": r.get("expected_value"),
            "break_even_pct": r.get("break_even"),
            "head_prob": r.get("_head_prob"),
            "multiple": r.get("max_output_multiple"),
            "score": r.get("_score"),
            "source": r.get("source", "local"),
            "price_precision": "quality",
        })
    value = {
        "schema": SCHEMA_VERSION,
        "as_of": _now_iso(),
        "source": version or "local",
        "rows": clean_rows,
    }
    _LIST_CACHE.update({"key": key, "at": now, "value": value})
    return value


def recommendation_viewmodel(picks: list[dict], *, pack_budget: float,
                             passed: list[dict] | None = None) -> dict[str, Any]:
    """推荐（评分前 5）视图模型：真实成本 + BUFF 现价口径。"""
    passed = passed if passed is not None else [r for r in picks if r.get("_passed")]
    out_picks = []
    for i, r in enumerate(picks, 1):
        b = r.get("buff") or {}
        out_picks.append({
            "index": i,
            "detail_id": r.get("id"),
            "title": r.get("title"),
            "real_cost": r.get("real_cost"),
            "theory_cost": r.get("theory_cost"),
            "net_profit": smart.net_profit(r),
            "break_even": b.get("p_break_even", r.get("p_break_even")),
            "head_prob": b.get("head_prob", r.get("head_prob")),
            "multiple": b.get("multiple_net", r.get("multiple_net")),
            "score": r.get("_score"),
            "passed": bool(r.get("_passed")),
            "why": r.get("_why") or "",
            "price_source": "buff_live",
            "price_precision": "bin",
        })
    return {
        "schema": SCHEMA_VERSION,
        "as_of": _now_iso(),
        "source": "buff_verified",
        "pack_budget": float(pack_budget),
        "passed_count": len(passed),
        "picks": out_picks,
    }


__all__ = [
    "SCHEMA_VERSION",
    "detail_viewmodel",
    "list_viewmodel",
    "pending_viewmodel",
    "recipe_tables_viewmodel",
    "resolve_output_choice",
    "recommendation_viewmodel",
    "today_viewmodel",
]


def resolve_output_choice(raw: str, outs: list[dict]) -> str | None:
    """回填「汰换产出」的输入 → 记录值（TUI 与 Web 共用同一条规则）。

      * `0`       → 「材料直售」；
      * 数字 1..N → 第 N 个（**按文件顺序**，不重排）；
      * 名字/片段 → 唯一匹配时取它；
      * 其它非空  → 原样记录；空输入 → `None`（跳过）。
    """
    text = str(raw or "").strip()
    if not text:
        return None
    if text == "0":
        return "材料直售"
    if text.isdigit():
        i = int(text)
        return str(outs[i - 1].get("cn") or "") if 1 <= i <= len(outs) else text
    hits = [str(o.get("cn") or "") for o in outs if text in str(o.get("cn") or "")]
    return hits[0] if len(hits) == 1 else text


def pending_viewmodel() -> dict[str, Any]:
    """待确认购买的清单（`tmp/pending/`）——Web 的「确认购买」页只读这个。"""
    pending = ledger.pending_lists()
    items = []
    for r in pending:
        tables = recipe_tables_viewmodel(r["path"])
        items.append({
            "file": r["file"],
            "path": str(r["path"]),
            "cost": r.get("cost"),
            "detail_id": r.get("detail_id"),
            "tables": tables,
        })
    return {
        "schema": SCHEMA_VERSION,
        "as_of": _now_iso(),
        "source": "pending",
        "total": round(sum(float(i.get("cost") or 0) for i in items), 2),
        "items": items,
    }


def detail_viewmodel(recipe: dict, *, result: dict | None = None,
                     fee: float = 0.0) -> dict[str, Any]:
    """一份配方的详情：材料/产物两张表 + 一行结论（Web 详情页的全部数据）。"""
    from services import verify

    result = result or {}
    rows = result.get("buff_out") or []
    real_cost = result.get("real_cost")
    quote = recipe.get("cost")
    base = float(real_cost or quote or 0)
    info = verify.analyse(rows, base, fee) if rows and base > 0 else {}
    mats = []
    for i, m in enumerate(recipe.get("inputs") or [], 1):
        mats.append({
            "index": i,
            "name": m.get("cn") or m.get("name"),
            "count": m.get("count"),
            "bin_lo": m.get("bin_lo"),
            "bin_hi": m.get("bin_hi"),
            "unit_price": m.get("unit_price"),
            "buff_price": m.get("buff_sell_price"),
        })
    outs = []
    for i, o in enumerate(recipe.get("outputs") or [], 1):
        outs.append({
            "index": i,
            "name": o.get("cn") or o.get("name"),
            "probability": float(o.get("probability") or 0),
            "price": o.get("price"),
            "price_source": o.get("price_source") or "",
        })
    # 已核价的产物（推荐/详情用）：优先给这份，Web 不用自己拼
    priced = []
    for i, r in enumerate(rows, 1):
        priced.append({
            "index": i,
            "name": r.get("cn"),
            "probability": r.get("prob"),
            "now": r.get("now"),
            "quote": r.get("cs2up"),
            "price_reason": r.get("price_reason") or "",
            "buy_num": r.get("buy_num"),
            "buy_price": r.get("buy_price"),
            "sell_num": r.get("sell_num"),
        })
    return {
        "schema": SCHEMA_VERSION,
        "as_of": _now_iso(),
        "source": "local" if str(recipe.get("source") or "") == "local" else "recipe_site",
        "title": recipe.get("display_title") or recipe.get("recipe"),
        "version": recipe.get("_version"),
        "cost": quote,
        "real_cost": real_cost,
        "materials": mats,
        "outputs": outs,
        "priced_outputs": priced,
        "analysis": {
            "ev_now": info.get("ev_now"),
            "roi_net": info.get("roi_net"),
            "cushion": info.get("cushion"),
            "breakeven": info.get("breakeven"),
            "flags": [{"tag": tag, "text": text}
                      for tag, text in (info.get("flags") or [])],
        } if info else {},
    }


def recipe_tables_viewmodel(path: Path | str) -> dict[str, Any]:
    """一份采购清单的「材料表 + 产物表」（`w` 回填 / `y` 确认 / Web 详情共用）。

    产物表按**文件里的顺序**返回，`index` 就是文件里的 `#`——回填写编号时必须一致。
    价格是数值或 `None`（`price_text` 保留原文，Web 可显示 ≈ / ⚠ 的来源说明）。
    """
    path = Path(path)
    mats = ledger.read_materials(path)
    outs = ledger.read_outputs(path)
    return {
        "schema": SCHEMA_VERSION,
        "as_of": _now_iso(),
        "source": "lists",
        "file": path.name,
        "materials": [
            {"index": i, "name": m.get("cn"), "want": m.get("want"),
             "got": m.get("got"), "wear_lo": m.get("lo"), "wear_hi": m.get("hi")}
            for i, m in enumerate(mats, 1)
        ],
        "outputs": [
            {"index": i, "name": o.get("cn"), "probability": o.get("prob"),
             "price": o.get("price"), "price_text": o.get("price_text")}
            for i, o in enumerate(outs, 1)
        ],
    }
