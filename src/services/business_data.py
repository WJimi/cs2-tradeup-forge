"""饰品数据表：静态字典 + 行情快照的导入与导出。

静态字典来自 ``src/data/*.json``（版本化、可复现的导入格式）。
动态行情来自 ``tmp/tier-index.json``（价格刷新的导出缓存）；导入后
``price_quote`` 是行情历史，``item_current`` 是“一种饰品 + 最新可用价”。

硬规则：
* 无挂单（``no_listing``）的旧价只进 ``price_raw``，``price`` 必须为 NULL；
* 价格缺失保持 NULL，不填 0；
* 同一份 tier-index 重复导入按文件 sha256 幂等，不重复记行情。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from pathlib import Path

from domain.enums import Rarity, parse_kind, parse_rarity
from paths import LISTS, SRC, TMP
from store import business_db
from store import ledger as ledger_store
from store.ledger_md import read_all_lists

DATA_DIR = SRC / "data"
LIVE_CACHE = TMP / "tier-index.json"


def _read(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _num(value) -> float | None:
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def _int(value) -> int | None:
    try:
        return None if value in (None, "") else int(value)
    except (TypeError, ValueError):
        return None


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _max_text(values) -> str | None:
    got = [str(v) for v in values if v not in (None, "")]
    return max(got) if got else None


def import_static(con, data_dir: str | Path | None = None) -> dict:
    """导入静态字典与参考维度；item/container 按主键 upsert，池/别名/游戏区间全量重建。"""
    d = Path(data_dir or DATA_DIR)
    catalog = _read(d / "catalog.json")
    containers = _read(d / "containers.json")
    ranges = _read(d / "float_ranges.json") if (d / "float_ranges.json").is_file() else {}
    sources = _read(d / "range_sources.json") if (d / "range_sources.json").is_file() else {}
    game_ranges = _read(d / "game_ranges.json") if (d / "game_ranges.json").is_file() else {}
    aliases = _read(d / "collection_map.json") if (d / "collection_map.json").is_file() else {}
    if not isinstance(catalog, list):
        raise ValueError("catalog.json 应当是数组")

    now = business_db.now_iso()
    container_ids = {int(k) for k in containers}
    item_ids: set[int] = set()
    item_rarity: dict[int, str | None] = {}
    pool_refs: list[tuple[int, int]] = []
    skipped_items = skipped_pools = 0

    with business_db.transaction(con):
        for cid, rec in containers.items():
            con.execute(
                "INSERT INTO container(container_id, name, container_type, created_at, comment)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(container_id) DO UPDATE SET"
                " name=excluded.name, container_type=excluded.container_type,"
                " created_at=excluded.created_at, comment=excluded.comment",
                (int(cid), str(rec.get("name") or rec.get("container") or cid),
                 rec.get("container_type"), rec.get("created_at"), rec.get("comment")))

        # 参考维度每次全量重建，避免旧分组（如把刀记在「隐秘」）残留。
        con.execute("DELETE FROM container_alias")
        for alias, cids in aliases.items():
            if isinstance(cids, (int, str)):
                cids = [cids]
            for cid in cids or []:
                if int(cid) not in container_ids:
                    continue
                con.execute(
                    "INSERT INTO container_alias(alias, container_id) VALUES (?, ?)"
                    " ON CONFLICT(alias, container_id) DO NOTHING",
                    (str(alias), int(cid)))

        for row in catalog:
            try:
                item_id = int(row["item_id"])
            except (KeyError, TypeError, ValueError):
                skipped_items += 1
                continue
            item_ids.add(item_id)
            rarity_raw = str(row.get("rarity") or "")
            # 先占位；下面归一化后覆盖。
            quality = str(row.get("quality") or "")
            # CSQAQ 把刀记成「隐秘」、手套记成「非凡」；★ 才是终端物品的权威判据。
            rarity = (Rarity.EXCEEDINGLY_RARE if quality.startswith("★")
                      else parse_rarity(rarity_raw))
            kind = parse_kind(quality)
            special = int(quality.startswith("★") or rarity is Rarity.EXCEEDINGLY_RARE)
            item_rarity[item_id] = rarity.value if rarity else None
            # 池直接从 catalog 的收藏品引用派生，与 catalog/pools.py 的 Pools.from_items 同口径；
            # pools.json 只是验收用的派生文件，不作为第二真源。
            for cid in row.get("containers") or []:
                pool_refs.append((int(cid), item_id))
            rng = ranges.get(str(item_id))
            if isinstance(rng, (list, tuple)) and len(rng) == 2:
                mn, mx = float(rng[0]), float(rng[1])
            else:
                mn, mx = _num(row.get("min_float")), _num(row.get("max_float"))
            src = sources.get(str(item_id)) or {}
            trusted = int(bool(src.get("trusted")))
            con.execute(
                "INSERT INTO item(item_id, market_hash_name, cn_name, short_name,"
                " rarity, rarity_raw, quality, kind, special_marked, exterior, type,"
                " def_index, paint_index, min_float, max_float, range_trusted,"
                " range_source, collection_ids, ids_json, source, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(item_id) DO UPDATE SET"
                " market_hash_name=excluded.market_hash_name,"
                " cn_name=excluded.cn_name, short_name=excluded.short_name,"
                " rarity=excluded.rarity, rarity_raw=excluded.rarity_raw,"
                " quality=excluded.quality, kind=excluded.kind,"
                " special_marked=excluded.special_marked, exterior=excluded.exterior,"
                " type=excluded.type, def_index=excluded.def_index,"
                " paint_index=excluded.paint_index, min_float=excluded.min_float,"
                " max_float=excluded.max_float, range_trusted=excluded.range_trusted,"
                " range_source=excluded.range_source,"
                " collection_ids=excluded.collection_ids, ids_json=excluded.ids_json,"
                " source=excluded.source, updated_at=excluded.updated_at",
                (item_id, row.get("market_hash_name"),
                 str(row.get("cn_name") or row.get("short_name") or item_id),
                 row.get("short_name"),
                 rarity.value if rarity else None, rarity_raw or None,
                 quality or None, kind.value if kind else None, special,
                 row.get("exterior"), row.get("type"),
                 _int(row.get("def_index")), _int(row.get("paint_index")),
                 mn, mx, trusted, src.get("source"),
                 _json(row.get("containers") or []),
                 _json(row.get("ids") or {}),
                 "src/data/catalog.json", now))

        con.execute("DELETE FROM pool")
        for cid_i, iid_i in pool_refs:
            if cid_i not in container_ids or iid_i not in item_ids:
                skipped_pools += 1
                continue
            # 用 item 自己的归一化稀有度，而不是 pools.json 的原始分组：
            # CSQAQ 把刀记在「隐秘」下，但运行时 Pools 按 ★ 归到特殊物品。
            rarity_s = item_rarity.get(iid_i)
            if rarity_s is None:
                skipped_pools += 1
                continue
            con.execute(
                "INSERT INTO pool(container_id, rarity, item_id) VALUES (?, ?, ?)"
                " ON CONFLICT(container_id, rarity, item_id) DO NOTHING",
                (cid_i, rarity_s, iid_i))

        con.execute("DELETE FROM game_range")
        for pid, rec in game_ranges.items():
            con.execute(
                "INSERT INTO game_range(paint_index, name, min_float, max_float)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(paint_index) DO UPDATE SET"
                " name=excluded.name, min_float=excluded.min_float,"
                " max_float=excluded.max_float",
                (int(pid), rec.get("name"),
                 _num(rec.get("min")), _num(rec.get("max"))))

    out = business_db.counts(con)
    out.update({"skipped_items": skipped_items, "skipped_pools": skipped_pools})
    return out


def import_prices(con, path: str | Path | None = None) -> dict:
    """导入一份 tier-index 行情；按文件 sha256 幂等。"""
    target = Path(path or LIVE_CACHE)
    raw = target.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    row = con.execute(
        "SELECT snapshot_id FROM price_snapshot WHERE digest = ?", (digest,)).fetchone()
    if row:
        sid = int(row["snapshot_id"])
        quotes = int(con.execute(
            "SELECT COUNT(*) FROM price_quote WHERE snapshot_id = ?", (sid,)).fetchone()[0])
        return {"snapshot_id": sid, "imported": False,
                "quotes": quotes, "missing_items": 0}

    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("tier-index 应当是对象")
    fetched = _max_text(v.get("fetched_at") for v in data.values()
                        if isinstance(v, dict))
    checked = _max_text(v.get("checked_at") for v in data.values()
                        if isinstance(v, dict))
    now = business_db.now_iso()
    quotes = missing = 0
    known_items = {int(r[0]) for r in con.execute("SELECT item_id FROM item")}

    with business_db.transaction(con):
        cur = con.execute(
            "INSERT INTO price_snapshot(source, fetched_at, checked_at, item_count,"
            " digest, raw_ref, imported_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("csqaq", fetched, checked, len(data), digest, str(target), now))
        sid = int(cur.lastrowid)
        for key, rec in data.items():
            if not isinstance(rec, dict):
                continue
            prefix, _, raw_id = str(key).partition(":")
            if prefix not in ("tier", "good"):
                continue
            item_id = _int(raw_id)
            if item_id is None or item_id not in known_items:
                missing += 1
                continue
            no_listing = bool(rec.get("no_listing"))
            raw_price = _num(rec.get("buff_sell_price"))
            if raw_price is None:
                raw_price = _num(rec.get("buffSellPrice"))
            price = None if no_listing else (
                raw_price if raw_price and raw_price > 0 else None)
            lo, hi = _num(rec.get("wear_lo")), _num(rec.get("wear_hi"))
            if lo is not None and hi is not None and hi > lo:
                price_kind = "bin"
            elif rec.get("wear_quality"):
                price_kind = "quality"
            else:
                price_kind = "item"
            observed = str(rec.get("checked_at") or rec.get("fetched_at")
                           or checked or now)
            con.execute(
                "INSERT INTO price_quote(snapshot_id, item_id, source, price_kind,"
                " wear_quality, wear_lo, wear_hi, price, price_raw, currency,"
                " sell_num, buy_num, buy_price, no_listing, observed_at, raw_ref)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (sid, item_id, "csqaq", price_kind, rec.get("wear_quality"),
                 lo, hi, price, raw_price, "CNY",
                 _int(rec.get("buff_sell_num", rec.get("buffSellNum"))),
                 _int(rec.get("buff_buy_num", rec.get("buy_num"))),
                 _num(rec.get("buff_buy_price", rec.get("buy_price"))),
                 1 if no_listing else 0, observed, str(target)))
            quotes += 1

    return {"snapshot_id": sid, "imported": True,
            "quotes": quotes, "missing_items": missing}


def _resolve_item(con, name: str):
    """按完整中文名找唯一的静态 item；0 个或多个都不猜。"""
    rows = con.execute(
        "SELECT item_id, min_float, max_float, collection_ids, rarity, kind"
        " FROM item WHERE cn_name = ? LIMIT 2", (str(name),)).fetchall()
    return rows[0] if len(rows) == 1 else None


def _first_collection(item) -> str | None:
    try:
        ids = json.loads(item["collection_ids"] or "[]")
    except (TypeError, ValueError):
        return None
    return str(ids[0]) if ids else None


def _line_id_fields(cn, want, bin_lo, bin_hi, index: int) -> str:
    signature = json.dumps([index, cn, want, bin_lo, bin_hi],
                           ensure_ascii=False)
    return hashlib.sha256(signature.encode("utf-8")).hexdigest()


def _line_id(material, index: int) -> str:
    """与 `services.inventory.open_purchases` 完全一致：认领按这个键对上材料行。"""
    return _line_id_fields(material.cn, material.want,
                           material.bin_lo, material.bin_hi, index)


def _prob01(value) -> float | None:
    """内部概率统一 0–1；列表写的是百分数，候选字典通常已是 0–1。"""
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f / 100.0 if f > 1 else f


def _metric(row: dict, key: str):
    b = row.get("buff") or {}
    value = b.get(key)
    return row.get(key) if value is None else value


def _purchase_id(pl) -> str:
    """新单用采购单号；旧单用与库存模块相同的 legacy:<规范化文件名>。"""
    if pl.purchase_id:
        return pl.purchase_id
    legacy = re.sub(r"^(buy_list_\d{8}-\d{4})x(?=\d)", r"\1_", pl.path.stem)
    return "legacy:" + legacy


def _estimated_unlock(generated_at: str) -> str | None:
    try:
        t = dt.datetime.strptime(str(generated_at), "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return None
    return (t + dt.timedelta(days=7.25)).strftime("%Y-%m-%d %H:%M")


def _purchase_state(sold, output: str, unlock_at: str | None, now: str) -> str:
    if sold is not None:
        return "settled"
    if output:
        return "outcome_filled"
    if unlock_at and unlock_at <= now:
        return "due"
    return "cooling"


def _import_purchase(con, pl, head, *, now: str, now_min: str,
                     recipe_version_id: str | None = None) -> dict:
    """写入一张清单的采购头、选中材料、冻结产物和实际结果。"""
    pid = _purchase_id(pl)
    head = head or {}
    generated = pl.generated_at or str(head.get("bought_at") or "")
    quoted = head.get("quoted_cost")
    if quoted is None:
        quoted = pl.total
    paid = head.get("paid_cost")
    if paid is None:
        paid = pl.paid_cost
    real = head.get("cost")
    if real is None:
        real = paid if paid is not None else quoted
    unlock = head.get("unlock_at") or _estimated_unlock(generated)
    unlock_source = head.get("unlock_source") or ("预计" if unlock else None)
    sold = head.get("sold")
    if sold is None:
        sold = pl.sold
    output = head.get("output") or pl.output
    state = _purchase_state(sold, output, unlock, now_min)

    con.execute(
        "INSERT INTO purchase(purchase_id, recipe_version_id, list_file,"
        " generated_at, detail_id, title, claimed_cost, quoted_cost, paid_cost,"
        " real_cost, unlock_at, unlock_source, state, note, score, imported_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(purchase_id) DO UPDATE SET"
        " recipe_version_id=excluded.recipe_version_id,"
        " list_file=excluded.list_file, generated_at=excluded.generated_at,"
        " detail_id=excluded.detail_id, title=excluded.title,"
        " claimed_cost=excluded.claimed_cost, quoted_cost=excluded.quoted_cost,"
        " paid_cost=excluded.paid_cost, real_cost=excluded.real_cost,"
        " unlock_at=excluded.unlock_at, unlock_source=excluded.unlock_source,"
        " state=excluded.state, note=excluded.note, score=excluded.score,"
        " imported_at=excluded.imported_at",
        (pid, recipe_version_id, pl.path.name, generated,
         pl.detail_id, pl.title, pl.claimed_cost, quoted, paid, real,
         unlock, unlock_source, state, head.get("note") or pl.note,
         head.get("score"), now))
    con.execute("DELETE FROM purchase_item WHERE purchase_id = ?", (pid,))
    con.execute("DELETE FROM purchase_outcome_snapshot WHERE purchase_id = ?", (pid,))
    con.execute("DELETE FROM purchase_result WHERE purchase_id = ?", (pid,))

    items = outcomes = result = bad_rows = 0
    seen_rows: set[tuple[int, int]] = set()
    for idx, m in enumerate(pl.materials, 1):
        count = int(m.want or 0)
        if count <= 0:
            continue
        line_id = _line_id(m, idx)
        for n, row in enumerate(m.rows, 1):
            row_index = int(row.index or 0) or n
            if (idx, row_index) in seen_rows:      # 坏清单不拖垮整批导入
                bad_rows += 1
                continue
            seen_rows.add((idx, row_index))
            item_id = hashlib.sha256(
                f"{pid}|{line_id}|{row_index}".encode("utf-8")).hexdigest()[:24]
            con.execute(
                "INSERT INTO purchase_item(purchase_item_id, purchase_id,"
                " input_line_id, line_index, row_index, asset_key, order_ref,"
                " wear, price) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (item_id, pid, line_id, idx, row_index, None,
                 row.order_ref, row.wear, row.price))
            items += 1

    for o in pl.outcomes:
        oid = hashlib.sha256(str(o.cn).encode("utf-8")).hexdigest()[:16]
        prob = (float(o.probability) / 100.0
                if o.probability is not None else None)
        con.execute(
            "INSERT INTO purchase_outcome_snapshot(purchase_id, outcome_id,"
            " name, cn_name, probability, price_hint)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(purchase_id, outcome_id) DO UPDATE SET"
            " name=excluded.name, cn_name=excluded.cn_name,"
            " probability=excluded.probability, price_hint=excluded.price_hint",
            (pid, oid, o.cn, o.cn, prob, o.price))
        outcomes += 1

    if output or sold is not None:
        con.execute(
            "INSERT INTO purchase_result(purchase_id, outcome_name, outcome_wear,"
            " sold_amount, source, recorded_at) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(purchase_id) DO UPDATE SET"
            " outcome_name=excluded.outcome_name,"
            " outcome_wear=excluded.outcome_wear,"
            " sold_amount=excluded.sold_amount, source=excluded.source,"
            " recorded_at=excluded.recorded_at",
            (pid, output or None, None, sold, "lists", now))
        result = 1
    return {"items": items, "outcomes": outcomes, "result": result,
            "bad_rows": bad_rows}


def upsert_recipe(con, recipe: dict, *, source: str = "search",
                  detail_id=None, local_id=None) -> str | None:
    """从候选配方字典写 recipe_version + 材料需求 + 可能产物；返回版本指纹。

    结构指纹已存在时不覆盖列表冻结的子行；只补缺失的子行。
    """
    from services.lists import recipe_version_id

    inputs = [i for i in (recipe.get("inputs") or []) if isinstance(i, dict)]
    outputs = [o for o in (recipe.get("outputs") or []) if isinstance(o, dict)]
    if not inputs or not outputs:
        return None
    size = sum(int(i.get("count") or i.get("want") or 0) for i in inputs)
    if size <= 0:
        return None
    vid = recipe_version_id(recipe)
    exists = con.execute(
        "SELECT 1 FROM recipe_version WHERE recipe_version_id = ?", (vid,)).fetchone()
    if not exists:
        ctype = ("ten_to_one" if size == 10
                 else "five_to_one" if size == 5 else None)
        rarity = parse_rarity(str(recipe.get("rarity_id")
                                  or recipe.get("rarity") or ""))
        con.execute(
            "INSERT INTO recipe_version(recipe_version_id, contract_type,"
            " contract_size, rarity, local_id, detail_id, source,"
            " rules_version, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(recipe_version_id) DO NOTHING",
            (vid, ctype, size, rarity.value if rarity else None,
             local_id or recipe.get("local_id"),
             detail_id if detail_id is not None else recipe.get("detail_id"),
             source, "forge-rules-1", business_db.now_iso()))

    have_req = int(con.execute(
        "SELECT COUNT(*) FROM recipe_material_req WHERE recipe_version_id = ?",
        (vid,)).fetchone()[0])
    if not have_req:
        for idx, i in enumerate(inputs, 1):
            cn = str(i.get("cn") or i.get("name") or "")
            count = int(i.get("count") or i.get("want") or 0)
            if not cn or count <= 0:
                continue
            line_id = _line_id_fields(cn, count, i.get("bin_lo"),
                                      i.get("bin_hi"), idx)
            item = None
            if i.get("good_id") is not None:
                try:
                    item = con.execute(
                        "SELECT item_id, min_float, max_float, collection_ids,"
                        " rarity, kind FROM item WHERE item_id = ?",
                        (int(i["good_id"]),)).fetchone()
                except (TypeError, ValueError):
                    item = None
            if item is None:
                item = _resolve_item(con, cn)
            con.execute(
                "INSERT INTO recipe_material_req(recipe_version_id,"
                " input_line_id, line_index, item_id, name, cn_name,"
                " collection, rarity, kind, count, bin_lo, bin_hi,"
                " target_lo, target_hi, min_float, max_float, unit_price,"
                " seen_in_range) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?, ?, ?, ?, ?)",
                (vid, line_id, idx, item["item_id"] if item else None,
                 cn, cn, i.get("collection") or (
                     _first_collection(item) if item else None),
                 item["rarity"] if item else None,
                 item["kind"] if item else None, count,
                 i.get("bin_lo"), i.get("bin_hi"),
                 i.get("target_lo"), i.get("target_hi"),
                 item["min_float"] if item else i.get("min_float"),
                 item["max_float"] if item else i.get("max_float"),
                 i.get("unit_price"), None))

    have_out = int(con.execute(
        "SELECT COUNT(*) FROM recipe_outcome WHERE recipe_version_id = ?",
        (vid,)).fetchone()[0])
    if not have_out:
        for o in outputs:
            cn = str(o.get("cn") or o.get("name") or "")
            if not cn:
                continue
            oid = hashlib.sha256(cn.encode("utf-8")).hexdigest()[:16]
            item = None
            if o.get("good_id") is not None:
                try:
                    item = con.execute(
                        "SELECT item_id, collection_ids FROM item WHERE item_id = ?",
                        (int(o["good_id"]),)).fetchone()
                except (TypeError, ValueError):
                    item = None
            if item is None:
                item = _resolve_item(con, cn)
            mass = o.get("quality_mass")
            con.execute(
                "INSERT INTO recipe_outcome(recipe_version_id, outcome_id,"
                " item_id, name, cn_name, collection, probability,"
                " wear_mean, wear_p10, wear_p90, quality_mass, price_hint,"
                " price_source, price_observed_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(recipe_version_id, outcome_id) DO UPDATE SET"
                " item_id=excluded.item_id, name=excluded.name,"
                " cn_name=excluded.cn_name, collection=excluded.collection,"
                " probability=excluded.probability, price_hint=excluded.price_hint,"
                " price_source=excluded.price_source",
                (vid, oid, item["item_id"] if item else None, cn, cn,
                 o.get("collection") or (
                     _first_collection(item) if item else None),
                 _prob01(o.get("probability")),
                 o.get("wear_mean"), o.get("wear_p10"), o.get("wear_p90"),
                 json.dumps(mass, ensure_ascii=False, sort_keys=True)
                 if isinstance(mass, dict) else None,
                 o.get("price"), o.get("price_source"), None))
    return vid


def import_lists(con, lists_dir: str | Path | None = None) -> dict:
    """把清单导入采购表；带配方指纹的清单同时导入版本/材料/产物。

    旧清单没有指纹：不补造版本，只计 legacy；采购头和选中材料仍导入。
    同一版本/同一采购单重复导入会重建子行，不膨胀。
    """
    d = Path(lists_dir or LISTS)
    lists = read_all_lists(d)
    now = business_db.now_iso()
    now_min = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    seen: set[str] = set()
    versions = reqs = outs = legacy = skipped = bad_materials = 0
    purchases = items = purchase_outs = results = bad_purchases = bad_rows = 0

    with business_db.transaction(con):
        for pl in lists:
            vid = (pl.recipe_version_id or "").strip()
            size = sum(int(m.want or 0) for m in pl.materials)
            recipe_ok = bool(vid and size > 0)
            head = ledger_store.read_one(pl.path)
            created = pl.generated_at or str((head or {}).get("bought_at") or now)

            # 先建版本，采购头才能安全引用它。
            if recipe_ok:
                ctype = ("ten_to_one" if size == 10
                         else "five_to_one" if size == 5 else None)
                con.execute(
                    "INSERT INTO recipe_version(recipe_version_id, contract_type,"
                    " contract_size, rarity, local_id, detail_id, source,"
                    " rules_version, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(recipe_version_id) DO NOTHING",
                    (vid, ctype, size, None, None, pl.detail_id, "lists",
                     "forge-rules-1", created))
                if vid not in seen:
                    versions += 1
                    seen.add(vid)

            # 采购头对所有清单都导入；没有时间/成本的就跳过并计数。
            if pl.generated_at or head:
                got = _import_purchase(
                    con, pl, head, now=now, now_min=now_min,
                    recipe_version_id=vid if recipe_ok else None)
                purchases += 1
                items += got["items"]
                purchase_outs += got["outcomes"]
                results += got["result"]
                bad_rows += got["bad_rows"]
            else:
                bad_purchases += 1

            if not vid:
                legacy += 1
                continue
            if size <= 0:
                skipped += 1
                continue

            con.execute("DELETE FROM recipe_material_req WHERE recipe_version_id = ?",
                        (vid,))
            con.execute("DELETE FROM recipe_outcome WHERE recipe_version_id = ?",
                        (vid,))
            for idx, m in enumerate(pl.materials, 1):
                count = int(m.want or 0)
                if count <= 0:              # 读不出件数的材料行不进表，不猜 1
                    bad_materials += 1
                    continue
                line_id = _line_id(m, idx)
                item = _resolve_item(con, m.cn)
                con.execute(
                    "INSERT INTO recipe_material_req(recipe_version_id,"
                    " input_line_id, line_index, item_id, name, cn_name,"
                    " collection, rarity, kind, count, bin_lo, bin_hi,"
                    " target_lo, target_hi, min_float, max_float, unit_price,"
                    " seen_in_range) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                    " ?, ?, ?, ?, ?, ?)",
                    (vid, line_id, idx, item["item_id"] if item else None,
                     m.cn, m.cn, _first_collection(item) if item else None,
                     item["rarity"] if item else None,
                     item["kind"] if item else None,
                     count, m.bin_lo, m.bin_hi, None, None,
                     item["min_float"] if item else None,
                     item["max_float"] if item else None,
                     None, m.seen_in_range))
                reqs += 1

            for o in pl.outcomes:
                oid = hashlib.sha256(str(o.cn).encode("utf-8")).hexdigest()[:16]
                item = _resolve_item(con, o.cn)
                prob = (float(o.probability) / 100.0
                        if o.probability is not None else None)
                con.execute(
                    "INSERT INTO recipe_outcome(recipe_version_id, outcome_id,"
                    " item_id, name, cn_name, collection, probability,"
                    " wear_mean, wear_p10, wear_p90, quality_mass, price_hint,"
                    " price_source, price_observed_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT(recipe_version_id, outcome_id) DO UPDATE SET"
                    " item_id=excluded.item_id, name=excluded.name,"
                    " cn_name=excluded.cn_name, collection=excluded.collection,"
                    " probability=excluded.probability, price_hint=excluded.price_hint,"
                    " price_source=excluded.price_source,"
                    " price_observed_at=excluded.price_observed_at",
                    (vid, oid, item["item_id"] if item else None, o.cn, o.cn,
                     _first_collection(item) if item else None, prob,
                     None, None, None, None, o.price, "lists", created))
                outs += 1

    return {"versions": versions, "materials": reqs, "outcomes": outs,
            "legacy": legacy, "skipped": skipped,
            "bad_materials": bad_materials, "purchases": purchases,
            "items": items, "purchase_outcomes": purchase_outs,
            "results": results, "bad_purchases": bad_purchases,
            "bad_rows": bad_rows}


def tier_index_dict(con) -> dict:
    """最新一次行情快照 → tier-index 兼容字典（不写文件）。"""
    snap = con.execute("SELECT MAX(snapshot_id) FROM price_snapshot").fetchone()[0]
    if snap is None:
        return {}
    rows = con.execute(
        "SELECT q.item_id, i.market_hash_name, i.cn_name, i.min_float,"
        " i.max_float, q.price, q.price_raw, q.no_listing, q.sell_num,"
        " q.observed_at, s.fetched_at"
        " FROM price_quote q"
        " JOIN item i ON i.item_id = q.item_id"
        " JOIN price_snapshot s ON s.snapshot_id = q.snapshot_id"
        " WHERE q.snapshot_id = ?"
        " ORDER BY q.item_id, q.quote_id", (snap,)).fetchall()
    out = {}
    for r in rows:
        # 无挂单时保留源里的旧价供追溯；消费者必须先看 no_listing。
        price = r["price_raw"] if r["no_listing"] else r["price"]
        out[f"tier:{r['item_id']}"] = {
            "id": r["item_id"],
            "name": r["cn_name"],
            "market_hash_name": r["market_hash_name"],
            "min_float": r["min_float"],
            "max_float": r["max_float"],
            "buff_sell_price": price,
            "buff_sell_num": r["sell_num"],
            "no_listing": bool(r["no_listing"]),
            "checked_at": r["observed_at"],
            "fetched_at": r["fetched_at"],
        }
    return out


def export_tier_index(con, path: str | Path | None = None) -> dict:
    """把业务库最新行情快照导回 tier-index 兼容格式（原子替换）。"""
    target = Path(path or LIVE_CACHE)
    out = tier_index_dict(con)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True),
                   encoding="utf-8")
    tmp.replace(target)
    return {"path": str(target), "records": len(out)}
