#!/usr/bin/env python3
"""业务库 CLI：初始化、导入静态字典/行情、导出缓存、检查与备份。

    python src/tools/business_db.py init
    python src/tools/business_db.py import-static
    python src/tools/business_db.py import-prices
    python src/tools/business_db.py export-tier-index
    python src/tools/business_db.py check
    python src/tools/business_db.py backup

P1 只落“饰品数据表”（静态字典 + 行情）；其余逻辑表按 P2–P4 增加。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import paths                                      # noqa: E402
from domain import business_tables                 # noqa: E402
from services import business_data                 # noqa: E402
from services import business_read                 # noqa: E402
from services import business_state                # noqa: E402
from store import business_db                      # noqa: E402


def _open(db: str | None, *, write: bool):
    target = business_db.db_path(db)
    if not write and not target.is_file():
        raise SystemExit(f"业务库不存在：{target}\n先运行 init / import-static / import-prices。")
    return business_db.connect(target, write=write)


def _print_counts(counts: dict) -> None:
    keys = ("item", "container", "container_alias", "pool", "game_range",
            "price_snapshot", "price_quote", "recipe_version",
            "recipe_material_req", "recipe_outcome", "purchase",
            "purchase_item", "purchase_outcome_snapshot", "purchase_result",
            "condition_state", "search_run", "candidate",
            "item_current", "current_priced")
    print("  " + " ｜ ".join(f"{k} {counts.get(k, 0)}" for k in keys))
    for k in ("skipped_items", "skipped_pools"):
        if counts.get(k):
            print(f"  跳过 {k}: {counts[k]}")


def main() -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", help=f"业务库路径（默认 {paths.BUSINESS_DB}）")
    common.add_argument("--data-dir", help="静态数据集目录（默认 src/data）")
    common.add_argument("--tier-index", help="行情缓存路径（默认 tmp/tier-index.json）")

    ap = argparse.ArgumentParser(description="业务库（private-data/forge.sqlite3）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", parents=[common], help="建库/升级 schema")
    sub.add_parser("import-static", parents=[common],
                   help="导入 src/data 静态字典与参考维度")
    sub.add_parser("import-prices", parents=[common],
                   help="导入 tier-index 行情快照（幂等）")
    p_lists = sub.add_parser("import-lists", parents=[common],
                             help="从带配方指纹的 lists/*.md 导入配方版本/材料/产物")
    p_lists.add_argument("--lists", help=f"清单目录（默认 {paths.LISTS}）")
    sub.add_parser("sync-conditions", parents=[common],
                   help="把 filters.json 的当前内容写成条件状态快照")
    sub.add_parser("verify-read", parents=[common],
                   help="双读校验：业务库 vs lists/*.md 与 tier-index.json")
    sub.add_parser("audit", parents=[common],
                   help="数据质量审计：诚实性口径与关系覆盖率（只读）")
    sub.add_parser("export-tier-index", parents=[common],
                   help="把当前报价导出为 tier-index 兼容 JSON")
    sub.add_parser("check", parents=[common],
                   help="完整性、外键、schema 与关键计数")
    p_backup = sub.add_parser("backup", parents=[common],
                              help="用 VACUUM INTO 生成一致备份")
    p_backup.add_argument("--out", help="备份文件路径（默认 private-data/backups/…）")

    args = ap.parse_args()

    if args.cmd == "init":
        con = _open(args.db, write=True)
        try:
            version = business_db.init_schema(con)
            state_id = business_state.record_from_filters(con=con)
            print(f"业务库 {business_db.db_path(args.db)} ｜ schema v{version}"
                  + (f" ｜ 条件状态 {state_id}" if state_id else ""))
            _print_counts(business_db.counts(con))
        finally:
            con.close()
        return 0

    if args.cmd == "audit":
        con = _open(args.db, write=False)
        try:
            report = business_db.audit(con)
            print("计数：")
            _print_counts(report["counts"])
            print("口径：")
            for name, value in report["checks"].items():
                print(f"  {name:32} {value}")
            checks = report["checks"]
            if checks["integrity"] != "ok" or checks["foreign_key_rows"]:
                print("审计失败：完整性/外键异常。")
                return 1
            print("审计完成；NULL/legacy 是未知，不是 0。")
            return 0
        finally:
            con.close()

    if args.cmd == "verify-read":
        issues = business_read.verify(path=args.db)
        for issue in issues[:20]:
            print(f"  - {issue}")
        if issues:
            print(f"双读不一致：{len(issues)} 项")
            return 1
        print("双读一致。")
        return 0

    if args.cmd == "sync-conditions":
        con = _open(args.db, write=True)
        try:
            business_db.init_schema(con)
            state_id = business_state.record_from_filters(con=con)
            print(f"条件状态：{state_id}" if state_id else "filters.json 不存在或未变")
            _print_counts(business_db.counts(con))
        finally:
            con.close()
        return 0

    if args.cmd == "import-static":
        con = _open(args.db, write=True)
        try:
            business_db.init_schema(con)
            counts = business_data.import_static(con, args.data_dir)
            print("静态字典已导入")
            _print_counts(counts)
        finally:
            con.close()
        return 0

    if args.cmd == "import-prices":
        con = _open(args.db, write=True)
        try:
            business_db.init_schema(con)
            got = business_data.import_prices(con, args.tier_index)
            print(("行情已导入" if got["imported"] else "同一份行情已存在，跳过")
                  + f" ｜ snapshot {got['snapshot_id']}"
                  + f" ｜ 报价 {got['quotes']} 条"
                  + (f" ｜ 缺 item {got['missing_items']} 条"
                     if got["missing_items"] else ""))
            _print_counts(business_db.counts(con))
        finally:
            con.close()
        return 0

    if args.cmd == "import-lists":
        con = _open(args.db, write=True)
        try:
            business_db.init_schema(con)
            got = business_data.import_lists(con, args.lists)
            print("清单已导入"
                  f" ｜ 采购单 {got['purchases']} ｜ 选中材料 {got['items']}"
                  f" ｜ 冻结产物 {got['purchase_outcomes']}"
                  f" ｜ 有结果 {got['results']}"
                  + (f" ｜ 配方版本 {got['versions']}"
                     if got["versions"] else "")
                  + (f" ｜ 版本材料 {got['materials']}"
                     if got["materials"] else "")
                  + (f" ｜ 旧单无指纹 {got['legacy']}" if got["legacy"] else "")
                  + (f" ｜ 跳过 {got['skipped']}" if got["skipped"] else "")
                  + (f" ｜ 坏材料行 {got['bad_materials']}"
                     if got["bad_materials"] else "")
                  + (f" ｜ 坏选中行 {got['bad_rows']}"
                     if got["bad_rows"] else "")
                  + (f" ｜ 无时间/成本 {got['bad_purchases']}"
                     if got["bad_purchases"] else ""))
            _print_counts(business_db.counts(con))
        finally:
            con.close()
        return 0

    if args.cmd == "export-tier-index":
        con = _open(args.db, write=False)
        try:
            got = business_data.export_tier_index(con, args.tier_index)
            print(f"已导出 {got['records']} 条 → {got['path']}")
        finally:
            con.close()
        return 0

    if args.cmd == "check":
        errs = business_tables.validate()
        for e in errs:
            print(f"  契约：{e}")
        con = _open(args.db, write=False)
        try:
            counts = business_db.counts(con)
            issues = business_db.check(con)
            _print_counts(counts)
            for issue in issues:
                print(f"  问题：{issue}")
            if errs or issues:
                print("业务库检查未通过。")
                return 1
            print("业务库检查通过。")
        finally:
            con.close()
        return 0

    if args.cmd == "backup":
        con = _open(args.db, write=False)
        try:
            out = Path(args.out) if args.out else (
                paths.PRIVATE_DATA / "backups" /
                f"forge-{business_db.now_iso().replace(':', '')}.sqlite3")
            got = business_db.backup(con, out)
            print(f"已备份 → {got}")
        finally:
            con.close()
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
