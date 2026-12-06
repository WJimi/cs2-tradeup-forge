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

import hashlib
import json
from pathlib import Path

from domain.enums import Rarity, parse_kind, parse_rarity
from paths import SRC, TMP
from store import business_db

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


def export_tier_index(con, path: str | Path | None = None) -> dict:
    """把业务库的当前报价导回 tier-index 兼容格式（原子替换）。"""
    target = Path(path or LIVE_CACHE)
    rows = con.execute(
        "SELECT c.item_id, c.market_hash_name, c.cn_name, c.min_float, c.max_float,"
        " c.quote_id, c.price, c.price_raw, c.no_listing, c.sell_num,"
        " c.price_observed_at, s.fetched_at"
        " FROM item_current c"
        " LEFT JOIN price_quote q ON q.quote_id = c.quote_id"
        " LEFT JOIN price_snapshot s ON s.snapshot_id = q.snapshot_id"
        " WHERE c.quote_id IS NOT NULL"
        " ORDER BY c.item_id").fetchall()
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
            "checked_at": r["price_observed_at"],
            "fetched_at": r["fetched_at"],
        }
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(out, ensure_ascii=False, sort_keys=True),
                   encoding="utf-8")
    tmp.replace(target)
    return {"path": str(target), "records": len(out)}
