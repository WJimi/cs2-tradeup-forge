r"""回填与确认购买的业务规则：**不打印、不读 stdin**，TUI 与 Web 共用。

为什么单独一层（2026-11 评审发现）：这些规则以前写在 `app/shell.py` 里，
和 `input()` / ANSI 颜色搅在一起。将来 Web 调用同一件事时，要么重写一遍
（两份规则必然漂移），要么去驱动终端（不可能）。

本模块只做数据变换，返回普通 dict / 列表（JSON 可序列化）；
界面层负责展示与提问。
"""

from __future__ import annotations

from pathlib import Path

from services import viewmodels as VM
from store import ledger

NONE_MARKERS = ("", "（待填）", "—", "-")


def _clean(value: str | None) -> str | None:
    text = str(value or "").strip()
    return None if text in NONE_MARKERS else text


def direct_sale_label(path: Path | str) -> str:
    """「材料直售（N 件）」——N 是**本单实际买到**的件数，不是计划件数。"""
    mats = ledger.read_materials(path)
    n = sum(int(m.get("got") or m.get("want") or 0) for m in mats)
    return f"材料直售（{n} 件）" if n else "材料直售"


def apply_fill(path: Path | str, *, output: str | None = None,
               sold: float | None = None) -> dict:
    """把「汰换产出 / 售出」写回清单，返回更新后的记录与表格（JSON）。

    `output` / `sold` 传 `None` 表示"这一项不改"；空串表示"清空"。
    价格只由调用方给（只有用户知道实际到手多少），本函数不估算。
    """
    path = Path(path)
    new_path = ledger.write_back(path, output=output, sold=sold)
    rec = ledger.read_one(new_path) or {}
    return {
        "file": new_path.name,
        "path": str(new_path),
        "record": ledger.for_storage(rec) if rec else {},
        "tables": VM.recipe_tables_viewmodel(new_path),
    }


def apply_material_sale(path: Path | str, *, proceeds: float | None) -> dict:
    """材料没汰换、直接卖掉：产出记「材料直售（N 件）」，售出 = 总回款。"""
    return apply_fill(path, output=direct_sale_label(path), sold=proceeds)


def confirm_purchases(paths) -> dict:
    """把 `tmp/pending/` 的清单移进 `lists/`（账本只收看这里）。

    返回 `{"moved": [文件名], "total": 合计成本}`；现金扣减由调用方的会话负责
    （TUI 存在 conf 里，Web 可以存在自己的 session 里）。
    """
    paths = [Path(p) for p in (paths or []) if p]
    moved: list[Path] = []
    total = 0.0
    for p in paths:
        rec = ledger.read_one(p) or {}
        total += float(rec.get("cost") or 0)
        moved.append(ledger.confirm_pending(p))
    return {"moved": [p.name for p in moved], "total": round(total, 2)}


def discard_purchases(paths) -> int:
    """放弃暂存清单（没进过账本）。返回删除数量。"""
    n = 0
    for p in paths or []:
        if p:
            ledger.discard_pending(Path(p))
            n += 1
    return n


__all__ = [
    "apply_fill",
    "apply_material_sale",
    "confirm_purchases",
    "direct_sale_label",
    "discard_purchases",
]
