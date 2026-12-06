"""七张业务表的逻辑契约与物理映射。

这是“配置”，不是 ORM：只描述表、行、主键、来源和状态，供 MANIFEST、文档、
业务库构建与合规检查共用。物理表可以落在不同的库里；逻辑表名必须与
`src/tools/check_compliance.py` 的 `BUSINESS_TABLES` 保持一致。

六张记录表 + 第七张参考数据表（饰品数据表）。逻辑表不等于一张物理表：
采购清单、库存单件、饰品数据表都由多张物理表/视图组成。
"""

from __future__ import annotations

TABLES: tuple[dict, ...] = (
    {
        "zh": "条件状态表",
        "id": "condition_state",
        "grain": "一次本地设置快照",
        "keys": ("state_id",),
        "physical": ("condition_state",),
        "kind": "record",
        "status": "implemented",             # P4
        "source": "filters.json（种子/导出）",
        "db": "business",
        "owners": ("app/session.py", "app/panels_conditions.py",
                   "services/business_state.py"),
    },
    {
        "zh": "候选配方表",
        "id": "candidate_recipe",
        "grain": "一次搜索中的一条候选方案",
        "keys": ("search_id", "candidate_key"),
        "physical": ("search_run", "candidate"),
        "kind": "record",
        "status": "implemented",             # P4
        "source": "本地搜索 / 智能搜 / 守夜",
        "db": "business",
        "owners": ("services/smart.py", "services/local_search.py",
                   "services/business_state.py"),
    },
    {
        "zh": "配方材料需求表",
        "id": "recipe_material_req",
        "grain": "一个配方版本需要的一种材料规格",
        "keys": ("recipe_version_id", "input_line_id"),
        "physical": ("recipe_version", "recipe_material_req"),
        "kind": "record",
        "status": "implemented",             # P2
        "source": "配方结构 / 冻结清单",
        "db": "business",
        "owners": ("services/lists.py", "catalog/candidates.py"),
    },
    {
        "zh": "配方可能产物表",
        "id": "recipe_outcome",
        "grain": "一个配方版本的一种可能产物",
        "keys": ("recipe_version_id", "outcome_id"),
        "physical": ("recipe_outcome",),
        "kind": "record",
        "status": "implemented",             # P2
        "source": "本地概率/磨损计算 / 冻结清单",
        "db": "business",
        "owners": ("domain/contract.py", "services/lists.py"),
    },
    {
        "zh": "采购清单表",
        "id": "purchase",
        "grain": "一次采纳；子表是一行材料/一件实物/一种冻结产物",
        "keys": ("purchase_id",),
        "physical": ("purchase", "purchase_item",
                     "purchase_outcome_snapshot", "purchase_result"),
        "kind": "record",
        "status": "implemented",             # P3
        "source": "lists/*.md（原件/导出）",
        "db": "business",
        "owners": ("store/ledger.py", "store/ledger_md.py", "services/lists.py"),
    },
    {
        "zh": "库存单件表",
        "id": "inventory_item",
        "grain": "一次快照中的一件实物；认领是独立的有效关系",
        "keys": ("snapshot_id", "stream", "assetid"),
        "physical": ("observation", "claim"),   # inventory_item 是只读投影，不复制
        "kind": "record",
        "status": "implemented",             # P3
        "source": "private-inventory/inventory.sqlite3（原始观察）",
        "db": "private-inventory",
        "owners": ("store/inventory.py", "services/inventory.py"),
    },
    {
        "zh": "饰品数据表",
        "id": "item_data",
        "grain": "一种饰品档位（item_id）；行情历史在报价子表",
        "keys": ("item_id",),
        "physical": ("container", "container_alias", "item", "pool",
                     "game_range", "price_snapshot", "price_quote",
                     "item_current"),
        "kind": "reference",
        "status": "implemented",             # P1
        "source": "src/data/*.json（静态字典）+ 价格刷新（动态行情）",
        "db": "business",
        "owners": ("services/business_data.py", "store/business_db.py"),
    },
)


def table_names() -> tuple[str, ...]:
    return tuple(t["zh"] for t in TABLES)


def by_zh(name: str) -> dict | None:
    return next((t for t in TABLES if t["zh"] == name), None)


def by_id(name: str) -> dict | None:
    return next((t for t in TABLES if t["id"] == name), None)


def validate() -> list[str]:
    """检查登记本身是否自洽；不读写文件。"""
    errors: list[str] = []
    required = {"zh", "id", "grain", "keys", "physical", "kind",
                "status", "source", "db", "owners"}
    for t in TABLES:
        missing = required - set(t)
        if missing:
            errors.append(f"{t.get('zh', '?')}: 缺少字段 {sorted(missing)}")
            continue
        if t["kind"] not in ("record", "reference"):
            errors.append(f"{t['zh']}: kind 只能是 record/reference")
        if t["status"] not in ("planned", "implemented"):
            errors.append(f"{t['zh']}: status 只能是 planned/implemented")
        if not t["physical"]:
            errors.append(f"{t['zh']}: 没有物理表映射")
    names = [t.get("zh") for t in TABLES]
    ids = [t.get("id") for t in TABLES]
    if len(names) != len(set(names)):
        errors.append("逻辑表中文名重复")
    if len(ids) != len(set(ids)):
        errors.append("逻辑表 id 重复")
    return errors
