"""条件状态、搜索运行与候选快照的持久化（P4）。

数据库优先但**不拖住界面**：业务库不存在时静默跳过；写失败由调用方决定是否提示。
同一份条件内容只写一次；候选只存展示过的行，不存全部内部候选。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

import paths
from services import business_data
from store import business_db

TYPED = ("rarity", "collection", "output_name",
         "break_even_min", "break_even_max",
         "max_multiple_min", "max_multiple_max",
         "cost_min", "cost_max", "roi_min", "roi_max",
         "head_prob_min", "head_prob_max",
         "sort_by", "sort_dir", "page_size", "balance", "balance_at")


def _text(value):
    return None if value in ("", None) else str(value)


def _num(value):
    try:
        return None if value in ("", None) else float(value)
    except (TypeError, ValueError):
        return None


def _int(value):
    try:
        return None if value in ("", None) else int(value)
    except (TypeError, ValueError):
        return None


def _record_condition(con, conf: dict) -> int:
    payload = json.dumps(conf, ensure_ascii=False, sort_keys=True, default=str)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    row = con.execute(
        "SELECT state_id FROM condition_state WHERE digest = ?", (digest,)).fetchone()
    if row:
        return int(row["state_id"])
    extra = {k: v for k, v in conf.items() if k not in TYPED}
    cur = con.execute(
        "INSERT INTO condition_state(effective_at, digest, rarity, collection,"
        " output_name, break_even_min, break_even_max, max_multiple_min,"
        " max_multiple_max, cost_min, cost_max, roi_min, roi_max,"
        " head_prob_min, head_prob_max, sort_by, sort_dir, page_size,"
        " balance, balance_at, extra_json, payload_json)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (business_db.now_iso(), digest,
         _text(conf.get("rarity")), _text(conf.get("collection")),
         _text(conf.get("output_name")),
         _num(conf.get("break_even_min")), _num(conf.get("break_even_max")),
         _num(conf.get("max_multiple_min")), _num(conf.get("max_multiple_max")),
         _num(conf.get("cost_min")), _num(conf.get("cost_max")),
         _num(conf.get("roi_min")), _num(conf.get("roi_max")),
         _num(conf.get("head_prob_min")), _num(conf.get("head_prob_max")),
         _text(conf.get("sort_by")), _text(conf.get("sort_dir")),
         _int(conf.get("page_size")), _num(conf.get("balance")),
         _text(conf.get("balance_at")),
         json.dumps(extra, ensure_ascii=False, sort_keys=True, default=str),
         payload))
    return int(cur.lastrowid)


def _with_con(con, path, fn):
    if con is not None:
        with business_db.transaction(con):
            return fn(con)
    target = business_db.db_path(path)
    if not target.is_file():
        return None
    c = business_db.connect(target, write=True)
    try:
        business_db.init_schema(c)
        with business_db.transaction(c):
            return fn(c)
    finally:
        c.close()


def record_condition(conf: dict, *, con=None, path=None) -> int | None:
    """写一份条件快照；相同内容不重复。业务库不存在时返回 None。"""
    return _with_con(con, path, lambda c: _record_condition(c, conf))


def record_from_filters(*, con=None, path=None) -> int | None:
    """把 filters.json 的当前内容写成条件快照（init/手动同步用）。"""
    target = Path(path or paths.FILTERS)
    if not target.is_file():
        return None
    conf = json.loads(target.read_text(encoding="utf-8"))
    return record_condition(conf, con=con, path=path)


def sync_lists(*, con=None, path=None, lists_dir=None) -> dict | None:
    """把 lists/*.md 重新导入业务库（启动/确认购买/回填后）。

    只在真实清单目录上自动运行；测试/临时目录必须显式传 lists_dir。
    """
    from store import ledger as ledger_store

    if lists_dir is None:
        if Path(ledger_store.LISTS).resolve() != paths.LISTS.resolve():
            return None
        lists_dir = paths.LISTS
    got = _with_con(con, path,
                    lambda c: business_data.import_lists(c, lists_dir))
    if got is not None:
        try:
            from services import business_read
            business_read.reset_cache()       # 业务库变了，下次读前重新校验
        except Exception:                     # noqa: BLE001
            pass
    return got


def _metric(row: dict, key: str):
    b = row.get("buff") or {}
    value = b.get(key)
    return row.get(key) if value is None else value


def _frac(value):
    """候选里有的比率是 0–1，有的是百分数；落库统一 0–1。"""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f / 100.0 if abs(f) > 1 else f


def _record_search(con, *, source: str, conf: dict, rows: list,
                   version: str = "", scoring_version: str = "unversioned",
                   recipes_by_id: dict | None = None) -> dict:
    rows = [r for r in (rows or []) if isinstance(r, dict)]
    state_id = _record_condition(con, conf)
    price_snapshot_id = con.execute(
        "SELECT MAX(snapshot_id) FROM price_snapshot").fetchone()[0]
    search_id = uuid.uuid4().hex
    con.execute(
        "INSERT INTO search_run(search_id, source, started_at,"
        " condition_state_id, price_snapshot_id, scoring_version,"
        " shown_count, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (search_id, source, business_db.now_iso(), state_id,
         price_snapshot_id, scoring_version, len(rows),
         json.dumps({"source": source, "version": version},
                    ensure_ascii=False, sort_keys=True, default=str)))

    seen: set[str] = set()
    written = 0
    for rank, row in enumerate(rows, 1):
        recipe = row.get("recipe")
        if not isinstance(recipe, dict):
            plan = row.get("_plan")
            if isinstance(plan, dict):
                recipe = plan.get("recipe")
        if not isinstance(recipe, dict):
            recipes_by_id = recipes_by_id or {}
            recipe = recipes_by_id.get(row.get("id") or row.get("detail_id"))
        summary = row.get("summary") or {}
        detail_id = summary.get("detail_id") or row.get("detail_id") or row.get("id")
        local_id = summary.get("local_id") or row.get("local_id")
        vid = None
        if isinstance(recipe, dict):
            vid = business_data.upsert_recipe(
                con, recipe, source=source, detail_id=detail_id,
                local_id=local_id)
        key = str(local_id or detail_id or f"rank-{rank}")
        if key in seen:
            key = f"{key}-{rank}"
        seen.add(key)

        cost = row.get("real_cost")
        if cost is None:
            cost = row.get("cost")
        if cost is None and isinstance(recipe, dict):
            cost = recipe.get("cost")
        expected = row.get("expected_value")
        if expected is None and isinstance(recipe, dict):
            expected = recipe.get("expected_value")
        if expected is None:
            expected = _metric(row, "ev_net")
        break_even = _metric(row, "p_break_even")
        if break_even is None:
            break_even = row.get("break_even_rate")
        if break_even is None:
            break_even = row.get("break_even")
        head_prob = _metric(row, "head_prob")
        if head_prob is None:
            head_prob = row.get("_head_prob")
        multiple = _metric(row, "multiple_net")
        if multiple is None:
            multiple = row.get("max_output_multiple")
        roi = _metric(row, "roi_net")
        if roi is None:
            roi = row.get("real_roi_net")
        if roi is None:
            roi = row.get("roi")
        best = _metric(row, "max_gain")
        worst = _metric(row, "max_loss")
        if worst is None:
            worst = row.get("worst_net")
        payload = {k: v for k, v in row.items() if k not in ("_plan", "items")}
        if vid is not None:
            payload.pop("recipe", None)      # 结构已在 recipe_* 表里
        con.execute(
            "INSERT INTO candidate(search_id, candidate_key, recipe_version_id,"
            " rank, title, detail_id, local_id, cost, break_even, head_prob,"
            " multiple, expected_value, roi, best_case, worst_case,"
            " payload_json, adopted_purchase_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
            (search_id, key, vid, rank,
             row.get("title") or row.get("display_title")
             or (recipe or {}).get("display_title") or summary.get("display_title"),
             _int(detail_id), _text(local_id), _num(cost),
             _num(_frac(break_even)), _num(_frac(head_prob)),
             _num(multiple), _num(expected), _num(_frac(roi)),
             _num(best), _num(worst),
             json.dumps(payload, ensure_ascii=False, default=str)))
        written += 1
    return {"search_id": search_id, "candidates": written,
            "condition_state_id": state_id}


def record_search(*, source: str, conf: dict, rows: list,
                  version: str = "", scoring_version: str = "unversioned",
                  recipes_by_id: dict | None = None,
                  con=None, path=None) -> dict | None:
    """写一次搜索/列表刷新；业务库不存在时返回 None。"""
    return _with_con(con, path, lambda c: _record_search(
        c, source=source, conf=conf, rows=rows, version=version,
        scoring_version=scoring_version, recipes_by_id=recipes_by_id))
