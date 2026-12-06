"""业务库只读面与双读校验（P5）。

读源由 `CS2_READ_SOURCE` 控制：

    business  默认；校验通过后读业务库；失败自动回退 files
    dual      原文件当权威，首次对业务库做一次校验；有差异只提示
    files     强制读原文件，回滚用

校验只读，不修数据；结果按进程缓存，避免每次重画都扫 6,000+ 条行情。
"""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

import paths
from services import business_data
from store import business_db, ledger

VALID_SOURCES = ("files", "dual", "business")
_CACHE = {"done": False, "issues": None, "warned": False, "stamp": None}


def source() -> str:
    value = os.environ.get("CS2_READ_SOURCE", "business").strip().lower()
    return value if value in VALID_SOURCES else "business"


def _open(con=None, path=None):
    if con is not None:
        return con, False
    target = business_db.db_path(path)
    if not target.is_file():
        return None, False
    return business_db.connect(target, write=False), True


def _dt(text):
    try:
        return dt.datetime.strptime(str(text), "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return None


def _record(row) -> dict:
    bought = _dt(row["generated_at"]) or dt.datetime.now()
    unlock = _dt(row["unlock_at"]) or (bought + dt.timedelta(days=7.25))
    estimated = bought + dt.timedelta(days=7.25)
    paid = row["paid_cost"]
    sold = row["sold_amount"]
    output = row["outcome_name"] or ""
    return {
        "purchase_id": row["purchase_id"],
        "recipe_version_id": row["recipe_version_id"],
        "file": row["list_file"],
        "detail_id": row["detail_id"],
        "bought_at": row["generated_at"] or bought.strftime("%Y-%m-%d %H:%M"),
        "unlock_at": row["unlock_at"] or unlock.strftime("%Y-%m-%d %H:%M"),
        "unlock_source": row["unlock_source"] or "预计",
        "unlock_estimated_at": estimated.strftime("%Y-%m-%d %H:%M"),
        "actual_unlock_at": (unlock.strftime("%Y-%m-%d %H:%M")
                             if row["unlock_source"] == "实际" else ""),
        "quoted_cost": row["quoted_cost"],
        "paid_cost": paid,
        "cost_source": "实付" if paid is not None else "报价",
        "cost": (row["real_cost"] if row["real_cost"] is not None
                 else (paid if paid is not None else row["quoted_cost"])),
        "output": output,
        "sold": sold,
        "sold_source": "手工" if sold is not None else "",
        "fee": 0.0,
        "score": row["score"],
        "note": row["note"],
        "bought": bought,
        "unlock": unlock,
    }


def purchase_records(con=None, path=None):
    """业务库采购记录 → 与 `store.ledger.read_all()` 同形；库不存在返回 None。"""
    c, close = _open(con, path)
    if c is None:
        return None
    try:
        rows = c.execute(
            "SELECT p.*, r.outcome_name, r.sold_amount"
            " FROM purchase p LEFT JOIN purchase_result r"
            " ON r.purchase_id = p.purchase_id"
            " ORDER BY p.generated_at, p.list_file").fetchall()
        return [_record(r) for r in rows]
    finally:
        if close:
            c.close()


def _enrich(item: dict, row, resolution: str) -> None:
    try:
        collections = json.loads(row["collection_ids"] or "[]")
    except (TypeError, ValueError):
        collections = []
    item.update({
        "item_id": row["item_id"],
        "matched_name": row["cn_name"],
        "rarity": row["rarity"],
        "collection": str(collections[0]) if collections else None,
        "min_float": row["min_float"],
        "max_float": row["max_float"],
        "special_marked": row["special_marked"],
        "resolution": resolution,
    })


def inventory_items(con=None, path=None, store=None):
    """库存单件只读投影：观察字段保留，静态字段从 item 解析/补齐。

    一行仍是「某次观察里的一件实物」。解析顺序：
    完整中文名精确匹配 → 武器/皮肤/档位归一（允许 CZ75自动型/CZ75 这类前缀差异）→
    0 个或多个匹配都留空，不猜。
    """
    from catalog.names import core_parts, weapon_matches
    from domain.text import split_wear_suffix
    from store.inventory import InventoryStore

    items = (store or InventoryStore(paths.INVENTORY_DB)).latest_items()
    c, close = _open(con, path)
    try:
        if c is None:
            for item in items:
                item["item_id"] = None
                item["resolution"] = "no_business_db"
            return items

        rows = c.execute(
            "SELECT item_id, cn_name, rarity, collection_ids, min_float,"
            " max_float, special_marked FROM item").fetchall()
        exact = {str(r["cn_name"]): r for r in rows}
        normalized = []
        for row in rows:
            name = str(row["cn_name"])
            parts = core_parts(name)
            _base, tier = split_wear_suffix(name)
            normalized.append((parts.weapon, parts.finish, parts.souvenir,
                               tier, row))

        for item in items:
            name = str(item.get("name") or "")
            row = exact.get(name)
            if row is not None:
                _enrich(item, row, "exact")
                continue
            parts = core_parts(name)
            tier = item.get("tier") or split_wear_suffix(name)[1]
            hits = [row for weapon, finish, souvenir, row_tier, row in normalized
                    if finish == parts.finish and souvenir == parts.souvenir
                    and row_tier == tier and weapon_matches(parts.weapon, weapon)]
            if len(hits) == 1:
                _enrich(item, hits[0], "normalized")
            elif len(hits) > 1:
                item["item_id"] = None
                item["resolution"] = "ambiguous"
            else:
                item["item_id"] = None
                item["resolution"] = "unknown"
        return items
    finally:
        if close and c is not None:
            c.close()


def tier_index(con=None, path=None):
    """业务库最新行情快照 → tier-index 字典；库不存在或空返回 None。"""
    c, close = _open(con, path)
    if c is None:
        return None
    try:
        out = business_data.tier_index_dict(c)
        return out or None
    finally:
        if close:
            c.close()


def tier_cache_key(con=None, path=None):
    c, close = _open(con, path)
    if c is None:
        return None
    try:
        row = c.execute(
            "SELECT (SELECT MAX(quote_id) FROM price_quote),"
            " (SELECT MAX(snapshot_id) FROM price_snapshot)").fetchone()
        return tuple(row) if row else None
    finally:
        if close:
            c.close()


def _file_records(lists_dir=None) -> dict[str, dict]:
    if lists_dir is None:
        return {r["file"]: r for r in ledger.read_all()}
    out = {}
    for p in sorted(Path(lists_dir).glob("buy_list_*.md")):
        rec = ledger.read_one(p)
        if rec:
            out[rec["file"]] = rec
    return out


def _close(a, b) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    try:
        return abs(float(a) - float(b)) <= 1e-6
    except (TypeError, ValueError):
        return str(a) == str(b)


def verify(con=None, path=None, lists_dir=None, tier_index_path=None) -> list[str]:
    """对比业务库与文件原件；返回差异清单，空 = 一致。只读。"""
    # 测试/临时目录不是真实账本：不拿它和真实业务库比，避免误报和慢启动。
    if (lists_dir is None
            and Path(ledger.LISTS).resolve() != paths.LISTS.resolve()):
        return []
    c, close = _open(con, path)
    if c is None:
        return ["业务库不存在"]
    issues: list[str] = []
    try:
        files = _file_records(lists_dir)
        db_rows = c.execute(
            "SELECT p.*, r.outcome_name, r.sold_amount"
            " FROM purchase p LEFT JOIN purchase_result r"
            " ON r.purchase_id = p.purchase_id").fetchall()
        db_by_file = {r["list_file"]: r for r in db_rows}
        for name in sorted(set(files) - set(db_by_file)):
            issues.append(f"业务库缺采购单：{name}")
        for name in sorted(set(db_by_file) - set(files)):
            issues.append(f"业务库多采购单：{name}")
        for name in sorted(set(files) & set(db_by_file)):
            rec, row = files[name], db_by_file[name]
            checks = (
                ("成本", rec.get("cost"), row["real_cost"]),
                ("实付", rec.get("paid_cost"), row["paid_cost"]),
                ("售出", rec.get("sold"), row["sold_amount"]),
                ("产出", rec.get("output") or "", row["outcome_name"] or ""),
                ("下单时间", rec.get("bought_at") or "",
                 row["generated_at"] or ""),
            )
            for label, a, b in checks:
                if label in ("成本", "实付", "售出"):
                    if not _close(a, b):
                        issues.append(f"{name} {label}：文件 {a} / 库 {b}")
                elif a != b:
                    issues.append(f"{name} {label}：文件 {a!r} / 库 {b!r}")

        target = Path(tier_index_path or business_data.LIVE_CACHE)
        if target.is_file():
            try:
                fdata = json.loads(target.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                fdata = {}
            if isinstance(fdata, dict):
                dbmap = business_data.tier_index_dict(c)
                for key, rec in fdata.items():
                    if not str(key).startswith("tier:") or not isinstance(rec, dict):
                        continue
                    try:
                        item_id = int(str(key).split(":", 1)[1])
                    except (TypeError, ValueError):
                        continue
                    if c.execute("SELECT 1 FROM item WHERE item_id = ?",
                                 (item_id,)).fetchone() is None:
                        continue          # 静态字典里没有，TUI 也不会用它
                    if key not in dbmap:
                        issues.append(f"业务库缺行情：{key}")
                        continue
                    fp = None if rec.get("no_listing") else rec.get("buff_sell_price")
                    try:
                        if fp is not None and float(fp) <= 0:
                            fp = None
                    except (TypeError, ValueError):
                        fp = None
                    dp = (None if dbmap[key]["no_listing"]
                          else dbmap[key]["buff_sell_price"])
                    if not _close(fp, dp):
                        issues.append(f"{key} 行情：文件 {fp} / 库 {dp}")
                for key in dbmap:
                    if key not in fdata:
                        issues.append(f"业务库多行情：{key}")
    finally:
        if close:
            c.close()
    if len(issues) > 50:
        issues = issues[:50] + [f"…另有 {len(issues) - 50} 条差异"]
    return issues


def _stamp(path) -> int | None:
    try:
        return Path(path).stat().st_mtime_ns
    except OSError:
        return None


def _source_stamp():
    """清单或行情缓存变了，就重新校验，避免长时间运行后读到旧库。"""
    return (_stamp(ledger.LISTS), _stamp(business_data.LIVE_CACHE))


def cached_issues() -> list[str]:
    """按文件 mtime 缓存校验；清单/行情变化后自动重验。"""
    stamp = _source_stamp()
    if _CACHE["stamp"] != stamp:
        _CACHE.update({"done": False, "issues": None, "warned": False,
                       "stamp": stamp})
    if not _CACHE["done"]:
        if not business_db.db_path().is_file():
            _CACHE["issues"] = ["业务库不存在"]
        else:
            try:
                _CACHE["issues"] = verify()
            except Exception as e:                # noqa: BLE001
                _CACHE["issues"] = [f"校验失败：{type(e).__name__}: {e}"]
        _CACHE["done"] = True
    return list(_CACHE["issues"] or [])


def ready() -> bool:
    """business 模式且校验通过；测试/临时清单目录一律 False。"""
    if source() != "business":
        return False
    if Path(ledger.LISTS).resolve() != paths.LISTS.resolve():
        return False
    return not cached_issues()


def issues_for_warning() -> list[str]:
    """dual/business 模式下首次有差异时返回一次，供调用方打印。"""
    if source() == "files" or _CACHE["warned"]:
        return []
    issues = cached_issues()
    if issues:
        _CACHE["warned"] = True
        return issues
    return []


def reset_cache() -> None:
    _CACHE.update({"done": False, "issues": None, "warned": False,
                   "stamp": None})
