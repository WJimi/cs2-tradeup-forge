#!/usr/bin/env python3
"""离线自测：七张业务表契约 + 饰品数据表（静态字典/行情）导入导出。

只用临时目录里的合成数据；不读真实清单、库存或网络。
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from domain import business_tables                    # noqa: E402
from services import business_data                    # noqa: E402
from store import business_db                         # noqa: E402


CATALOG = [
    {"item_id": 1, "market_hash_name": "A (Factory New)", "cn_name": "A（崭新出厂）",
     "short_name": "A", "rarity": "军规级", "quality": "普通", "exterior": "崭新出厂",
     "type": "步枪", "def_index": 1, "paint_index": 10,
     "min_float": 0.0, "max_float": 0.7, "containers": [100],
     "ids": {"csqaq": 1, "buff": 11}},
    # CSQAQ 把刀记成「隐秘」；★ 才是终端物品的权威判据。
    {"item_id": 2, "market_hash_name": "B (Factory New)", "cn_name": "B（崭新出厂）",
     "short_name": "B", "rarity": "隐秘", "quality": "★", "exterior": "崭新出厂",
     "type": "手套", "def_index": 2, "paint_index": 20,
     "min_float": 0.06, "max_float": 0.8, "containers": [100],
     "ids": {"csqaq": 2, "buff": 12}},
    {"item_id": 3, "market_hash_name": "C (Field-Tested)", "cn_name": "C（久经沙场）",
     "short_name": "C", "rarity": "保密", "quality": "纪念品", "exterior": "久经沙场",
     "type": "步枪", "def_index": 3, "paint_index": 30,
     "min_float": 0.0, "max_float": 0.5, "containers": [100],
     "ids": {"csqaq": 3, "buff": 13}},
]

TIER_INDEX = {
    "tier:1": {"id": 1, "name": "A（崭新出厂）", "market_hash_name": "A (Factory New)",
               "min_float": 0.0, "max_float": 0.7, "buff_sell_price": 10.5,
               "buff_sell_num": 3, "no_listing": False,
               "checked_at": "2026-12-06T10:00+08:00",
               "fetched_at": "2026-12-06T10:01+08:00"},
    # 无挂单：源里残留旧价，但可使用价必须是 NULL
    "tier:2": {"id": 2, "name": "B（崭新出厂）", "market_hash_name": "B (Factory New)",
               "min_float": 0.06, "max_float": 0.8, "buff_sell_price": 99.0,
               "buff_sell_num": None, "no_listing": True,
               "checked_at": "2026-12-06T10:00+08:00", "fetched_at": None},
    # 价格缺失：保持 NULL，不填 0
    "tier:3": {"id": 3, "name": "C（久经沙场）", "market_hash_name": "C (Field-Tested)",
               "min_float": 0.0, "max_float": 0.5, "buff_sell_price": 0,
               "buff_sell_num": 0, "no_listing": False,
               "checked_at": "2026-12-06T10:00+08:00", "fetched_at": None},
    # 静态字典里没有：跳过并计数，不写孤儿报价
    "tier:404": {"id": 404, "name": "Missing", "market_hash_name": "Missing",
                 "buff_sell_price": 1.0, "no_listing": False,
                 "checked_at": "2026-12-06T10:00+08:00"},
}


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def make_inputs(tmp: Path) -> tuple[Path, Path]:
    data = tmp / "data"
    data.mkdir()
    write_json(data / "catalog.json", CATALOG)
    write_json(data / "containers.json", {
        "100": {"name": "测试收藏品", "container_type": "weapon_case",
                "created_at": "2020-01-01", "comment": "synthetic"}})
    write_json(data / "float_ranges.json", {
        "1": [0.0, 0.7], "2": [0.06, 0.8], "3": [0.0, 0.5]})
    write_json(data / "range_sources.json", {
        "1": {"trusted": True, "source": "test"},
        "2": {"trusted": True, "source": "test"},
        "3": {"trusted": False, "source": "test"}})
    write_json(data / "pools.json", {
        "100": {"军规级": [1], "非凡": [2], "保密": [3]}})
    write_json(data / "game_ranges.json", {
        "10": {"name": "a", "min": 0.0, "max": 0.7},
        "20": {"name": "b", "min": 0.06, "max": 0.8}})
    write_json(data / "collection_map.json", {"测试别名": [100]})
    tier = tmp / "tier-index.json"
    write_json(tier, TIER_INDEX)
    return data, tier


def main() -> int:
    failures = []
    errors = business_tables.validate()
    if errors:
        failures.append(f"契约自检失败：{errors}")
    if len(business_tables.TABLES) != 7:
        failures.append("应该登记 7 张逻辑表")
    item_data = business_tables.by_zh("饰品数据表")
    if not item_data or item_data["status"] != "implemented":
        failures.append("饰品数据表应标记为 implemented")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        data_dir, tier_path = make_inputs(tmp)
        db_path = tmp / "forge.sqlite3"
        con = business_db.connect(db_path, write=True)
        try:
            business_db.init_schema(con)
            business_db.init_schema(con)          # 幂等
            counts = business_data.import_static(con, data_dir)
            print("  静态：", counts)
            if counts["item"] != 3 or counts["container"] != 1:
                failures.append("静态字典 item/container 数量不对")
            if counts["pool"] != 3 or counts["game_range"] != 2:
                failures.append("pool/game_range 数量不对")
            if counts["container_alias"] != 1:
                failures.append("收藏品别名数量不对")
            row = con.execute(
                "SELECT rarity, special_marked FROM item WHERE item_id = 2").fetchone()
            if row["rarity"] != "ExceedinglyRare" or row["special_marked"] != 1:
                failures.append("★ 物品应归一化为 ExceedinglyRare 且 special_marked=1")
            row = con.execute(
                "SELECT COUNT(*) FROM pool WHERE item_id = 2 AND"
                " rarity = 'ExceedinglyRare'").fetchone()
            if row[0] != 1:
                failures.append("池里的 ★ 物品应归到 ExceedinglyRare")

            got = business_data.import_prices(con, tier_path)
            print("  行情：", got)
            if got["imported"] is not True or got["quotes"] != 3:
                failures.append("行情应导入 3 条")
            if got["missing_items"] != 1:
                failures.append("缺 item 的行情应跳过 1 条")

            row = con.execute(
                "SELECT price, price_raw, no_listing FROM item_current"
                " WHERE item_id = 2").fetchone()
            if row["price"] is not None or row["no_listing"] != 1:
                failures.append("无挂单必须 price=NULL")
            if row["price_raw"] != 99.0:
                failures.append("无挂单的源价应保留在 price_raw")
            row = con.execute(
                "SELECT price, no_listing FROM item_current WHERE item_id = 3").fetchone()
            if row["price"] is not None:
                failures.append("0 价应保持 NULL，不填 0")

            out = tmp / "export.json"
            exported = business_data.export_tier_index(con, out)
            if exported["records"] != 3:
                failures.append("导出应覆盖 3 个有报价的 item")
            back = json.loads(out.read_text(encoding="utf-8"))
            if back["tier:1"]["buff_sell_price"] != 10.5:
                failures.append("导出价不对")
            if not back["tier:2"]["no_listing"]:
                failures.append("导出应保留 no_listing")
            if back["tier:3"]["buff_sell_price"] is not None:
                failures.append("缺价导出应为 null")

            again = business_data.import_prices(con, tier_path)
            if again["imported"] is not False:
                failures.append("同一份行情应幂等")
            n = con.execute("SELECT COUNT(*) FROM price_snapshot").fetchone()[0]
            if n != 1:
                failures.append("重复导入不应新增 snapshot")

            issues = business_db.check(con)
            if issues:
                failures.append(f"业务库检查失败：{issues}")
        finally:
            con.close()

    if failures:
        print("\n失败：")
        for f in failures:
            print("  -", f)
        return 1
    print("\n全部通过（业务表契约 + 饰品数据表）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
