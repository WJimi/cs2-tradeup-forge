#!/usr/bin/env python3
"""9 项条件：菜单数据、显示、解析与问答。

从 `app/shell.py` 拆出（阶段 6 第 5 步）；只搬函数与菜单数据，不改文案。
依赖方向：本模块只收参数、只用 services / ui / `app.session`，**不 import shell**。
现金行由调用方传入（`conditions_text(..., cash=...)`）。
"""

from __future__ import annotations

import argparse

import ui
from services import run_pipeline
from app.session import stamp_balance


# 条件菜单：编号 = 下标 + 1。成对的上下限合成一项，编号自然往上收
# （2026-10-09 重构：品质/收藏品/产物名 合并成「特定品类」；费率不再是条件）。
# kind 决定"怎么问"：
#   triple  品质 → 收藏品 → 产物名，依次问（回车=不限）
#   pair    先问下限，再问上限（回车=不限）
#   sort    排序字段（输中文名或序号）
#   int     一次拉取几份候选
#   money   账上现金
#
# 真实保本率这道门槛**不在这里**：它只对 k 智能搜（和守夜）生效，
# 所以在 k 自己的界面里改，见 smart_search 和 gate_text。
CONDITIONS: list[dict] = [
    {"kind": "triple", "label": "特定品类", "short": "品类",
     "help": "品质 → 收藏品 → 产物名，依次输入（回车=不限）",
     "asks": (("品质（如 军规级 / 受限级）", "rarity"),
              ("收藏品（英文名，多个用 | 分隔）", "collection"),
              ("产物名包含的关键词", "output_name"))},
    {"kind": "pair", "label": "保本区间", "short": "保本",
     "help": "保本率 = 不亏的概率（百分数）",
     "asks": (("下限（%，如 50）", "break_even_min"),
              ("上限（%，如 80）", "break_even_max"))},
    {"kind": "pair", "label": "倍数区间", "short": "倍数",
     "help": "最高倍数 = 最好的产物能翻几倍",
     "asks": (("下限（倍）", "max_multiple_min"),
              ("上限（倍）", "max_multiple_max"))},
    {"kind": "pair", "label": "成本区间", "short": "成本",
     "help": "配方成本（元）——这是配方站口径，真实成本要实测",
     "asks": (("下限（元）", "cost_min"),
              ("上限（元）", "cost_max"))},
    {"kind": "pair", "label": "ROI 区间", "short": "ROI",
     "help": "ROI = 平均赚的钱 ÷ 成本（百分数）",
     "asks": (("下限（%）", "roi_min"),
              ("上限（%）", "roi_max"))},
    {"kind": "pair", "label": "头号概率区间", "short": "头号",
     "help": "头号产物（到手价 ≥2×成本 或 单件赚 ≥¥5）的概率之和（%）——一定 ≤ 保本率",
     "asks": (("下限（%，如 20）", "head_prob_min"),
              ("上限（%，如 100）", "head_prob_max"))},
    {"kind": "sort", "label": "排序", "short": "排序",
     "help": "列表按什么排（输名字或序号）"},
    {"kind": "int", "label": "拉取条数", "short": "拉取",
     "help": "一次拉几份候选（1-20）"},
    {"kind": "money", "label": "现金", "short": "现金",
     "help": "账上现金：只用来算这几天每天能花多少，下单时程序才扣"},
]

DEFAULTS = {
    "rarity": "",
    "break_even_min": "",
    "break_even_max": "",
    "max_multiple_min": "",
    "max_multiple_max": "",
    "cost_min": "",
    "cost_max": "",
    "roi_min": "",
    "roi_max": "",
    "collection": "",
    "output_name": "",
    "sort_by": "break_even",
    "sort_dir": "desc",
    "page_size": 10,
    "min_keep": 0.35,
    "batch_min": 1,
    "batch_max": 3,
    "balance": "",
    "balance_at": "",
    "head_prob_min": "",
    "head_prob_max": "",
}


def sort_name(conf: dict) -> str:
    key = conf.get("sort_by")
    if not isinstance(key, str) or not key:
        return ""
    return run_pipeline.SORT_ZH.get(key, key)

def range_text(conf: dict, item: dict) -> str:
    """把一项条件（区间 / 特定品类）的当前值说成一句人话。"""
    kind = item["kind"]
    if kind == "pair":
        lo_key, hi_key = item["asks"][0][1], item["asks"][1][1]
        lo, hi = conf.get(lo_key), conf.get(hi_key)
        if lo in ("", None) and hi in ("", None):
            return "不限"
        if lo in ("", None):
            return f"≤{hi}"
        if hi in ("", None):
            return f"≥{lo}"
        return f"{lo} ~ {hi}"
    if kind == "triple":
        parts = []
        for i, (_ask, key) in enumerate(item["asks"]):
            v = conf.get(key)
            if v not in ("", None):
                parts.append(f"{('品质', '收藏品', '产物名')[i]} {v}")
        return " ｜ ".join(parts) if parts else "不限"
    return ""

def to_namespace(conf: dict) -> argparse.Namespace:
    """把设置字典翻成 run_pipeline 认识的参数对象。"""
    def num(v):
        return None if v in ("", None) else float(v)

    return argparse.Namespace(
        rarity=conf["rarity"] or None,
        break_even_min=num(conf["break_even_min"]),
        break_even_max=num(conf["break_even_max"]),
        max_multiple_min=num(conf["max_multiple_min"]),
        max_multiple_max=num(conf["max_multiple_max"]),
        cost_min=num(conf["cost_min"]),
        cost_max=num(conf["cost_max"]),
        roi_min=num(conf["roi_min"]),
        roi_max=num(conf["roi_max"]),
        collection=conf["collection"] or None,
        output_name=conf["output_name"] or None,
        filter=[],
        sort_by=conf["sort_by"],
        sort_dir=conf["sort_dir"],
        # scan.judge() 那套检查要用的。σ 不再进用户视野、也不再当门槛：
        # 它只是"收益靠不靠得住"的内部指标，藏起来的是噪声、藏不住的是风险，
        # 真正给人看的是保本率与最差亏多少。
        max_sigma=None,
        min_keep=num(conf["min_keep"]),
    )

def conditions_text(conf: dict, *, cash: str = "") -> str:
    """条件块只留「设了什么」和现金。

    编号表、每项含义都搬进 `h` 帮助：这里是自用项目，规则用户熟，
    主屏只放做决定要用的数。`cash` 由调用方算好传入（本模块不读账本）。
    """
    set_parts = []
    for item in CONDITIONS:
        kind = item["kind"]
        if kind in ("pair", "triple"):
            txt = range_text(conf, item)
            if txt != "不限":
                set_parts.append(f"{item['short']} {txt}")
        elif kind == "sort":
            set_parts.append(f"排序 {sort_name(conf)} "
                             f"{'↓' if conf.get('sort_dir') == 'desc' else '↑'}")
        elif kind == "int":
            set_parts.append(f"拉取 {conf.get('page_size')} 份")
        # money（现金）不挤进这一行——调用方单独给一行

    line = ui.bold("当前条件：") + (" ｜ ".join(set_parts) if set_parts else "不限")
    lines = [ui.para(line)]
    if cash:
        lines.append(ui.para(cash))
    return "\n".join(lines)

def _condition_value(conf: dict, item: dict, cash: str = "") -> str:
    kind = item["kind"]
    if kind in ("pair", "triple"):
        text = range_text(conf, item)
        if text != "不限" and item["short"] in ("保本", "ROI", "头号"):
            text += "%"
        return text
    if kind == "sort":
        return f"{sort_name(conf)} {'↓' if conf.get('sort_dir') == 'desc' else '↑'}"
    if kind == "int":
        return f"{conf.get('page_size')} 份"
    if kind == "money":
        if cash:
            return cash
        try:
            bal = float(conf.get("balance") or 0)
        except (TypeError, ValueError):
            bal = 0.0
        return ui.money(bal) if bal > 0 else "未填"
    return "不限"


def conditions_rows(conf: dict, *, cash: str = "") -> list[dict]:
    """九项条件的展示行；只读，不改变 conf。"""
    rows = []
    for n, item in enumerate(CONDITIONS, 1):
        value = _condition_value(conf, item, cash)
        rows.append({"num": n, "name": item["short"], "value": value,
                     "default": value in ("不限", "未填")})
    return rows


_MAX_CELL = 24          # 单列上限；再长就省略，完整含义留给 h


def _clip(text) -> str:
    """状态列可能带颜色；按显示宽度省略，别让一个长句把整张表撑歪。"""
    return ui.clip(text, _MAX_CELL) if ui.dwidth(text) > _MAX_CELL else text


def _chunk(columns: list[dict], limit: int) -> list[list[dict]]:
    """按每列实际显示宽度分块：能并排就并排，放不下才换行。"""
    chunks: list[list[dict]] = []
    cur: list[dict] = []
    used = 4                                  # 「选项/按钮/状态」这一列
    for col in columns:
        w = max(ui.dwidth(_clip(col["name"])), ui.dwidth(_clip(col["key"])),
                ui.dwidth(_clip(col["value"])))
        need = w + 2                          # 与「选项/按钮/状态」列之间的间距
        if cur and used + need > limit:
            chunks.append(cur)
            cur, used = [], 4
        cur.append(col)
        used += need
    if cur:
        chunks.append(cur)
    return chunks


def _matrix(columns: list[dict], *, title: str) -> None:
    """选项/按钮/状态三行矩阵；按终端宽度分块。"""
    seen = set()
    for col in columns:
        if col["key"] in seen:
            raise ValueError(f"功能键重名：{col['key']}")
        seen.add(col["key"])
    print(ui.bold(title))
    limit = max(40, ui.term_width() - 1)      # 与 ui.table 的默认宽度一致
    for chunk in _chunk(columns, limit):
        headers = ["选项"] + [_clip(c["name"]) for c in chunk]
        buttons = ["按钮"] + [_clip(c["key"]) for c in chunk]
        states = ["状态"] + [_clip(c["value"]) for c in chunk]
        print(ui.table(headers, [buttons, states], ["<"] * (1 + len(chunk))))


def render_conditions_table(conf: dict, *, scope: str = "list",
                            keys: list[tuple[str, str]] | None = None,
                            cash: str = "") -> None:
    """常驻条件/功能矩阵：选项、按钮、状态三行；宽屏并排、窄屏分块。"""
    rows = conditions_rows(conf, cash=cash)
    scope_label = {"today": "今日", "list": "列表", "k": "推荐"}.get(scope, scope)
    _matrix([
        {"name": r["name"], "key": str(r["num"]),
         "value": ui.dim(r["value"]) if r["default"] else r["value"]}
        for r in rows
    ], title="条件状态表")
    if keys:
        print()
        _matrix([
            {"name": label, "key": ui.cyan(key),
             # 帮助/退出在所有屏都可用，不标具体屏
             "value": ui.dim("—" if key in ("h", "q") else scope_label)}
            for key, label in keys
        ], title="功能键")
    if scope == "k":
        print(ui.dim("  k 只认现金；以上列表条件不参与。"))

def parse_value(key: str, raw: str):
    raw = raw.strip()
    if raw == "":
        return DEFAULTS[key] if key in DEFAULTS else ""
    if key == "page_size":
        return max(1, min(20, int(raw)))
    if key in ("batch_min", "batch_max"):
        return max(1, min(20, int(raw)))
    if key == "sort_by":
        # 界面上一律中文；接口要的是英文键，所以在这里翻一次。
        # 直接输英文键也认——写脚本、抄旧命令时不至于突然不认。
        if raw in run_pipeline.SORT_ZH:
            return raw
        zh = {v: k for k, v in run_pipeline.SORT_ZH.items()}
        if raw in zh:
            return zh[raw]
        raise ValueError(f"排序字段只认：{' / '.join(run_pipeline.SORT_ZH.values())}")
    if key in ("collection", "output_name", "rarity"):
        return raw
    return float(raw)

def apply_edit(conf: dict, n: int, raw: str) -> str:
    """一次写清的改法（不想被一项一项问时用）。返回一句说明（改了什么）。

        `2 50-80`      保本区间 50 ~ 80
        `4 2`          成本下限设成 2（只写一个值改的是下限）
        `7 预期利润`   排序按预期利润
        `9 50`         现金填 50
    """
    item = CONDITIONS[n - 1]
    kind, label = item["kind"], item["label"]
    raw = raw.strip()
    if raw.startswith("="):
        raw = raw[1:]

    if kind == "pair":
        lo_key, hi_key = item["asks"][0][1], item["asks"][1][1]
        if "-" in raw:
            lo, _, hi = raw.partition("-")
            conf[lo_key] = parse_value(lo_key, lo)
            conf[hi_key] = parse_value(hi_key, hi)
        else:
            conf[lo_key] = parse_value(lo_key, raw)
        return f"{label} 设成 {range_text(conf, item)}"
    if kind == "triple":
        key = item["asks"][0][1]
        conf[key] = parse_value(key, raw)
        return f"品质 设成 {conf[key] or '不限'}"

    if kind == "sort":
        parts = raw.split()
        conf["sort_by"] = parse_value("sort_by", parts[0])
        # 第二个词是方向：`6 成本 升`。不写就按需求默认降序。
        conf["sort_dir"] = ("asc" if len(parts) > 1
                            and parts[1].lower() in ("升", "升序", "asc", "↑") else "desc")
        return (f"排序 设成 {sort_name(conf)} "
                f"{'升序' if conf['sort_dir'] == 'asc' else '降序'}")

    key = {"int": "page_size", "money": "balance"}[kind]
    conf[key] = parse_value(key, raw)
    if key == "balance":
        stamp_balance(conf)
    return f"{label} 设成 {conf[key]}"

def edit_condition(conf: dict, n: int) -> str:
    """按编号改条件：一项一项地问，像 w 回填那样。返回一句说明（空串=没改）。

    区间和特定品类都是"问一句、答一句"，回车 = 不限（不是保持原值）；
    单个值和排序的回车 = 不动。
    """
    item = CONDITIONS[n - 1]
    kind, label = item["kind"], item["label"]
    print(ui.bold(label) + ui.dim(f"　{item['help']}"))

    if kind in ("pair", "triple"):
        for ask, key in item["asks"]:
            cur = conf.get(key)
            now = f"（现在：{cur}）" if cur not in ("", None) else ""
            raw = input(f"  {ask}{now}（回车=不限）：").strip()
            conf[key] = parse_value(key, raw)
        return f"{label} 设成 {range_text(conf, item)}"

    if kind == "sort":
        names = list(run_pipeline.SORT_ZH.items())      # [(英文键, 中文名), ...]
        print("  " + " ｜ ".join(f"{i} {zh}" for i, (_k, zh) in enumerate(names, 1)))
        raw = input(f"  排序（现在：{sort_name(conf)}；输序号或名字，回车=不动）：").strip()
        if not raw:
            return ""
        if raw.isdigit() and 1 <= int(raw) <= len(names):
            conf["sort_by"] = names[int(raw) - 1][0]
        else:
            conf["sort_by"] = parse_value("sort_by", raw)
        d = input(f"  升序还是降序（现在："
                  f"{'升序' if conf.get('sort_dir') == 'asc' else '降序'}；"
                  f"输 升 改升序，回车=降序）：").strip().lower()
        conf["sort_dir"] = "asc" if d in ("升", "升序", "asc", "↑") else "desc"
        return (f"排序 设成 {sort_name(conf)} "
                f"{'升序' if conf['sort_dir'] == 'asc' else '降序'}")

    if kind == "int":
        raw = input(f"  拉取条数（现在：{conf.get('page_size')}；1-20，回车=不动）：").strip()
        if not raw:
            return ""
        conf["page_size"] = parse_value("page_size", raw)
        return f"拉取条数 设成 {conf['page_size']}"

    # money：现金
    raw = input(f"  现金（现在：{conf.get('balance') or '未填'}；回车=不动）：￥").strip()
    if not raw:
        return ""
    conf["balance"] = parse_value("balance", raw)
    stamp_balance(conf)
    return f"现金 设成 {ui.money(conf['balance'])}"
