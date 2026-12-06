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
from services import business_read                    # noqa: E402
from services import business_state                   # noqa: E402
from services import inventory as inv_service         # noqa: E402
from store import business_db                         # noqa: E402
from store.inventory import InventoryStore            # noqa: E402


CATALOG = [
    {"item_id": 1, "market_hash_name": "示例枪 | 示例皮肤甲 (略有磨损)",
     "cn_name": "示例枪 | 示例皮肤甲 (略有磨损)",
     "short_name": "A", "rarity": "军规级", "quality": "普通", "exterior": "略有磨损",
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


FINGERPRINT = "a" * 64


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def write_buy_list(path: Path, *, fingerprint: str | None = None,
                   purchase_id: str | None = None,
                   output: str | None = None, sold: float | None = None) -> None:
    fp = f"- 配方指纹：{fingerprint}\n" if fingerprint else ""
    pid = f"- 采购单号：{purchase_id}\n" if purchase_id else ""
    sold_cell = f"￥{sold:.2f}" if sold is not None else "￥（待填）"
    output_cell = output or "（待填）"
    path.write_text(f"""# 采购清单（已关注）

- 生成时间：2099-01-01 10:00
{pid}{fp}- 配方 id：1234567　版本：test
- 配方：测试收藏品
- 配方声称：成本 ￥2.00；期望产出 ￥2.80；ROI +40.0%
- 合计 ￥2.10，售出 {sold_cell}
- 汰换产出：{output_cell}

## 1. 示例枪 | 示例皮肤甲 (略有磨损)

需要 10 件，本单 10 件，小计 ¥2.10（区间内共见到 12 件，磨损 0.07~0.15）

| # | 磨损(0.07-0.15) | 价格 |
| --- | --- | --- |
| 1 | 0.0812345678 | ¥0.21 |

## 可能产出（填「汰换产出」时照抄这里）

| # | 产物 | 磨损品质 | 概率 | 参考价 |
| --- | --- | --- | --- | --- |
| 1 | 示例枪 \\| 示例皮肤乙 | 略有磨损 | 60.0% | ¥3.00 |
| 2 | 示例枪 \\| 示例皮肤丙 | 久经沙场 | 40.0% | ¥1.50 |
""", encoding="utf-8")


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

            lists_dir = tmp / "lists"
            lists_dir.mkdir()
            write_buy_list(lists_dir / "buy_list_20260101-1000_1.md",
                           fingerprint=FINGERPRINT, purchase_id="c" * 32)
            write_buy_list(lists_dir / "buy_list_20260101-1100_2.md",
                           fingerprint=FINGERPRINT, purchase_id="d" * 32)
            write_buy_list(lists_dir / "buy_list_20260101-1200_3.md")
            write_buy_list(lists_dir / "buy_list_20260101-1300_4.md",
                           fingerprint=FINGERPRINT, purchase_id="e" * 32,
                           output="示例产物", sold=3.0)
            got = business_data.import_lists(con, lists_dir)
            print("  清单：", got)
            if got["versions"] != 1 or got["legacy"] != 1:
                failures.append("清单导入的版本/旧单计数不对")
            row = con.execute(
                "SELECT contract_size, contract_type FROM recipe_version").fetchone()
            if (row["contract_size"], row["contract_type"]) != (10, "ten_to_one"):
                failures.append("配方版本的合同类型/件数不对")
            if con.execute(
                    "SELECT COUNT(*) FROM recipe_material_req").fetchone()[0] != 1:
                failures.append("同一版本的材料需求应只有 1 行")
            if con.execute(
                    "SELECT COUNT(*) FROM recipe_outcome").fetchone()[0] != 2:
                failures.append("同一版本的产物应只有 2 行")
            row = con.execute(
                "SELECT count, bin_lo, bin_hi FROM recipe_material_req").fetchone()
            if (row["count"], row["bin_lo"], row["bin_hi"]) != (10, 0.07, 0.15):
                failures.append("材料需求的件数/买入窗口不对")
            probs = sorted(r[0] for r in con.execute(
                "SELECT probability FROM recipe_outcome"))
            if probs != [0.4, 0.6]:
                failures.append(f"产物概率应归一为 0–1：{probs}")

            for table, want in (("purchase", 4), ("purchase_item", 4),
                                ("purchase_outcome_snapshot", 8),
                                ("purchase_result", 1)):
                n = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if n != want:
                    failures.append(f"{table} 应有 {want} 行，实际 {n}")
            row = con.execute(
                "SELECT purchase_id, recipe_version_id, paid_cost, quoted_cost"
                " FROM purchase WHERE list_file = 'buy_list_20260101-1200_3.md'"
            ).fetchone()
            if (row["purchase_id"] != "legacy:buy_list_20260101-1200_3"
                    or row["recipe_version_id"] is not None):
                failures.append("旧单应使用 legacy 采购键且无配方版本")
            if row["paid_cost"] is not None or row["quoted_cost"] != 2.10:
                failures.append("旧单实付应保持 NULL，报价应为 2.10")
            row = con.execute(
                "SELECT outcome_name, sold_amount FROM purchase_result").fetchone()
            if (row["outcome_name"], row["sold_amount"]) != ("示例产物", 3.0):
                failures.append("实际结果没有按清单导入")
            states = {r[0] for r in con.execute("SELECT state FROM purchase")}
            if not {"settled", "cooling"} <= states:
                failures.append(f"采购状态不完整：{states}")

            # 采购材料行的键必须和库存认领模块完全一致。
            open_orders = inv_service.open_purchases(lists_dir)
            for o in open_orders:
                for line in o["lines"]:
                    hit = con.execute(
                        "SELECT 1 FROM purchase_item WHERE purchase_id = ?"
                        " AND input_line_id = ?",
                        (o["purchase"], line["line"])).fetchone()
                    if not hit:
                        failures.append(
                            f"采购材料键与库存认领不一致：{o['purchase']}")

            again2 = business_data.import_lists(con, lists_dir)
            if con.execute(
                    "SELECT COUNT(*) FROM recipe_version").fetchone()[0] != 1:
                failures.append("重复导入不应新增配方版本")
            if con.execute(
                    "SELECT COUNT(*) FROM purchase").fetchone()[0] != 4:
                failures.append("重复导入不应新增采购单")
            if again2["legacy"] != 1:
                failures.append("旧单仍应计为 legacy")

            # 库存单件表的只读表面：不复制私有库，只读最新完整快照。
            inv_store = InventoryStore(tmp / "inventory.sqlite3")
            raw = json.loads((ROOT / "examples" / "sample-inventory.json")
                             .read_text(encoding="utf-8-sig"))
            inv_service.ingest(raw, inv_store)
            items = inv_store.latest_items()
            if len(items) != 1 or items[0]["assetid"] != "101":
                failures.append(f"库存单件只读视图不对：{items}")
            if inv_store.active_claims() != []:
                failures.append("空库存不应有有效认领")
            projected = business_read.inventory_items(con=con, store=inv_store)
            if (len(projected) != 1 or projected[0]["item_id"] != 1
                    or projected[0]["resolution"] != "exact"
                    or projected[0]["rarity"] != "Mil-Spec"):
                failures.append(f"库存单件投影没有解析到 item：{projected[:1]}")

            # P4：条件状态去重、搜索运行与候选快照。
            conf = dict(panels_conf := {
                "rarity": "", "break_even_min": "50", "page_size": 5,
                "balance": 12.43, "min_keep": 0.35, "batch_min": 1,
                "batch_max": 2, "sort_by": "max_output", "sort_dir": "desc"})
            s1 = business_state.record_condition(conf, con=con)
            s2 = business_state.record_condition(dict(conf), con=con)
            if s1 != s2:
                failures.append("相同条件状态不应重复写")
            conf2 = dict(panels_conf, balance=20.0)
            s3 = business_state.record_condition(conf2, con=con)
            if s3 == s1:
                failures.append("条件变化应产生新状态")
            row = con.execute(
                "SELECT extra_json FROM condition_state WHERE state_id = ?",
                (s1,)).fetchone()
            if "min_keep" not in (row["extra_json"] or ""):
                failures.append("条件状态的 extra_json 应保留 k 偏好")

            recipe = {
                "recipe": "测试候选", "display_title": "测试候选",
                "contract_size": 10, "rarity_id": "rarity_rare_weapon",
                "cost": 2.0, "expected_value": 5.0, "roi": 1.5,
                "inputs": [{"cn": "示例枪 | 示例皮肤甲 (略有磨损)", "count": 10,
                            "bin_lo": 0.07, "bin_hi": 0.15,
                            "min_float": 0.0, "max_float": 1.0,
                            "collection": "测试收藏品"}],
                "outputs": [{"cn": "示例枪 | 示例皮肤乙 (略有磨损)",
                             "probability": 1.0, "price": 5.0,
                             "min_float": 0.0, "max_float": 1.0}],
                "_local_key": [[100, 10]],
            }
            cand = {
                "id": 123456, "title": "测试候选", "recipe": recipe,
                "real_cost": 2.0,
                "buff": {"p_break_even": 0.6, "head_prob": 0.2,
                         "multiple_net": 2.5, "roi_net": 0.1,
                         "max_gain": 3.0, "max_loss": -1.0},
                "summary": {"local_id": "candidate-test", "detail_id": 123456},
            }
            got = business_state.record_search(
                con=con, source="test", conf=conf2, rows=[cand])
            print("  P4：", got)
            if got["candidates"] != 1:
                failures.append("候选快照没有写入")
            row = con.execute(
                "SELECT recipe_version_id, cost, break_even, head_prob,"
                " multiple, roi, expected_value FROM candidate").fetchone()
            if not row["recipe_version_id"]:
                failures.append("候选应写入配方版本")
            if (row["cost"], row["break_even"], row["head_prob"],
                    row["multiple"], row["roi"], row["expected_value"]) != (
                    2.0, 0.6, 0.2, 2.5, 0.1, 5.0):
                failures.append("候选指标没有按 buff/recipe 字段写入")
            run = con.execute(
                "SELECT shown_count, condition_state_id, price_snapshot_id,"
                " scoring_version FROM search_run").fetchone()
            if (run["shown_count"], run["condition_state_id"],
                    run["price_snapshot_id"], run["scoring_version"]) != (
                    1, s3, 1, "unversioned"):
                failures.append("搜索运行的快照/条件/评分版本不对")
            if con.execute(
                    "SELECT COUNT(*) FROM recipe_version").fetchone()[0] != 2:
                failures.append("候选应新增一个配方版本")

            # P5：业务库只读面 + 双读校验。
            recs = business_read.purchase_records(con=con)
            if len(recs) != 4:
                failures.append(f"业务库采购只读面应返回 4 条，实际 {len(recs)}")
            legacy = next((r for r in recs if r["purchase_id"].startswith("legacy:")), None)
            if not legacy or legacy["cost"] != 2.10:
                failures.append("业务库采购记录的成本/旧单键不对")
            idx = business_read.tier_index(con=con)
            if not idx or idx["tier:1"]["buff_sell_price"] != 10.5:
                failures.append("业务库行情只读面价格不对")
            if not idx["tier:2"]["no_listing"] or idx["tier:2"]["buff_sell_price"] != 99.0:
                failures.append("业务库行情只读面没有保留无挂单标记")
            issues = business_read.verify(con=con, lists_dir=lists_dir,
                                          tier_index_path=tier_path)
            if issues:
                failures.append(f"双读校验应一致：{issues[:3]}")
            if business_read.tier_cache_key(con=con) is None:
                failures.append("行情缓存键不应为空")
            synced = business_state.sync_lists(con=con, lists_dir=lists_dir)
            if not synced or synced["purchases"] != 4:
                failures.append("写后同步没有重新导入 4 张采购单")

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
