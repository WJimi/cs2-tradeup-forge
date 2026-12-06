"""业务库连接、schema 版本、事务与完整性检查。

业务库是 B′ 的运行主库：``private-data/forge.sqlite3``。
它不复制库存原始观察；库存仍在 ``private-inventory/inventory.sqlite3``，
需要跨库查询时用 ATTACH 或仓库层分别读取。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import paths

SCHEMA_PATH = Path(__file__).with_name("business_schema.sql")
SCHEMA_VERSION = 4


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def db_path(path: str | Path | None = None) -> Path:
    return Path(path) if path else paths.BUSINESS_DB


def connect(path: str | Path | None = None, *, write: bool = False) -> sqlite3.Connection:
    """打开业务库；写模式会创建父目录并启用 WAL。"""
    target = db_path(path)
    if write:
        target.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(target), timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if write:
        con.execute("PRAGMA journal_mode = WAL")
    return con


def init_schema(con: sqlite3.Connection) -> int:
    """建表/补表；返回当前 schema 版本。空库或旧库都会被升到最新。"""
    con.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    row = con.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
    version = int(row["v"] or 0)
    if version < SCHEMA_VERSION:
        con.execute(
            "INSERT OR REPLACE INTO schema_version(version, applied_at) VALUES (?, ?)",
            (SCHEMA_VERSION, now_iso()))
        con.commit()
    return max(version, SCHEMA_VERSION)


@contextmanager
def transaction(con: sqlite3.Connection):
    """一次导入要么全进，要么全退。"""
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise


def counts(con: sqlite3.Connection) -> dict[str, int]:
    tables = ("item", "container", "container_alias", "pool", "game_range",
              "price_snapshot", "price_quote", "recipe_version",
              "recipe_material_req", "recipe_outcome", "purchase",
              "purchase_item", "purchase_outcome_snapshot", "purchase_result",
              "condition_state", "search_run", "candidate")
    out = {t: int(con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
           for t in tables}
    out["item_current"] = int(
        con.execute("SELECT COUNT(*) FROM item_current").fetchone()[0])
    out["current_priced"] = int(con.execute(
        "SELECT COUNT(*) FROM item_current "
        "WHERE quote_id IS NOT NULL AND price IS NOT NULL").fetchone()[0])
    return out


def check(con: sqlite3.Connection) -> list[str]:
    """返回问题清单；空列表 = 通过。只读，不修数据。"""
    issues: list[str] = []

    integrity = str(con.execute("PRAGMA integrity_check").fetchone()[0])
    if integrity != "ok":
        issues.append(f"integrity_check: {integrity}")

    fk = con.execute("PRAGMA foreign_key_check").fetchall()
    if fk:
        issues.append(f"foreign_key_check: {len(fk)} 行")

    row = con.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
    version = int((row["v"] if row else 0) or 0)
    if version != SCHEMA_VERSION:
        issues.append(f"schema_version={version}，期望 {SCHEMA_VERSION}")

    bad = int(con.execute(
        "SELECT COUNT(*) FROM price_quote "
        "WHERE no_listing = 1 AND price IS NOT NULL").fetchone()[0])
    if bad:
        issues.append(f"{bad} 条无挂单报价仍带可使用价")

    bad = int(con.execute(
        "SELECT COUNT(*) FROM price_quote "
        "WHERE price IS NOT NULL AND price <= 0").fetchone()[0])
    if bad:
        issues.append(f"{bad} 条报价使用了非正价格")

    bad = int(con.execute(
        "SELECT COUNT(*) FROM price_quote q "
        "LEFT JOIN item i ON i.item_id = q.item_id "
        "WHERE i.item_id IS NULL").fetchone()[0])
    if bad:
        issues.append(f"{bad} 条报价找不到 item")

    dup = int(con.execute(
        "SELECT COUNT(*) FROM ("
        " SELECT item_id, COUNT(*) c FROM item_current"
        " GROUP BY item_id HAVING c > 1)").fetchone()[0])
    if dup:
        issues.append(f"item_current 有 {dup} 个 item 重复")

    bad = int(con.execute(
        "SELECT COUNT(*) FROM recipe_material_req WHERE count <= 0").fetchone()[0])
    if bad:
        issues.append(f"{bad} 条材料需求件数 <= 0")

    bad = int(con.execute(
        "SELECT COUNT(*) FROM recipe_outcome WHERE probability IS NOT NULL"
        " AND (probability < 0 OR probability > 1)").fetchone()[0])
    if bad:
        issues.append(f"{bad} 条产物概率不在 0–1")

    bad = int(con.execute(
        "SELECT COUNT(*) FROM purchase WHERE purchase_id = ''"
        " OR quoted_cost < 0 OR paid_cost < 0 OR real_cost < 0").fetchone()[0])
    if bad:
        issues.append(f"{bad} 条采购单金额/编号异常")

    bad = int(con.execute(
        "SELECT COUNT(*) FROM purchase_item"
        " WHERE line_index <= 0 OR row_index <= 0").fetchone()[0])
    if bad:
        issues.append(f"{bad} 条采购材料行列号异常")

    bad = int(con.execute(
        "SELECT COUNT(*) FROM purchase_outcome_snapshot"
        " WHERE probability IS NOT NULL"
        " AND (probability < 0 OR probability > 1)").fetchone()[0])
    if bad:
        issues.append(f"{bad} 条采购冻结产物概率不在 0–1")

    bad = int(con.execute(
        "SELECT COUNT(*) FROM search_run WHERE shown_count < 0").fetchone()[0])
    if bad:
        issues.append(f"{bad} 次搜索的展示条数 < 0")

    bad = int(con.execute(
        "SELECT COUNT(*) FROM candidate WHERE rank IS NOT NULL AND rank <= 0"
    ).fetchone()[0])
    if bad:
        issues.append(f"{bad} 条候选的序号 <= 0")
    return issues


def backup(con: sqlite3.Connection, target: str | Path) -> Path:
    """用 VACUUM INTO 生成一致备份；目标目录不存在会创建。"""
    out = Path(target)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        raise FileExistsError(f"备份目标已存在：{out}")
    con.execute("VACUUM INTO ?", (str(out),))
    return out
