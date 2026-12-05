r"""账本库：把采购清单读进 SQLite，并提供"账实一致性"查询。

设计取舍：

* 表结构只覆盖**流水账**（合同 / 材料 / 产出 / 实收），价格与目录仍在各自的数据文件里 ——
  先让账本可查、可校验，再谈别的。
* `contract.list_file` 是唯一键，迁移因此**幂等**：同一份清单重跑只更新，不重复记账。
* 材料行保留**逐件精确磨损**（清单里的 10 位小数原样保留）—— 这是检测
  "同款相近磨损串方案"的前提。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from store.ledger_md import PurchaseList, split_wear_suffix

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
COOLDOWN_DAYS = 7.25          # 与 src/store/ledger.py 同一口径（下单 + 7 天 6 小时）


@dataclass(frozen=True)
class MaterialRef:
    """一件材料在账本里的位置。"""

    contract_id: int
    list_file: str
    skin_name: str
    wear: float
    price: float | None


@dataclass(frozen=True)
class SimilarPair:
    """同一款皮肤、磨损相近、但在**不同方案**里的两件货。"""

    skin_name: str
    wear_a: float
    file_a: str
    wear_b: float
    file_b: str

    @property
    def delta(self) -> float:
        return abs(self.wear_a - self.wear_b)


class Ledger:
    """账本。`:memory:` 可用于测试。"""

    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")

    # ------------------------------------------------------------------ 建库

    def init_schema(self) -> Ledger:
        self.conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        columns = {r[1] for r in self.conn.execute("PRAGMA table_info(contract)")}
        for name, typ in (("quoted_cost", "REAL"), ("paid_cost", "REAL"),
                          ("purchase_id", "TEXT"), ("recipe_version_id", "TEXT")):
            if name not in columns:
                self.conn.execute(f"ALTER TABLE contract ADD COLUMN {name} {typ}")
                if name == "quoted_cost":
                    self.conn.execute("UPDATE contract SET quoted_cost=real_cost")
        self.conn.commit()
        return self

    # ------------------------------------------------------------ 写入合同

    def upsert(self, pl: PurchaseList, *, unlock_days: float = COOLDOWN_DAYS) -> int:
        """写入/更新一份清单，返回 contract_id。**幂等**（按 list_file 覆盖）。"""
        cur = self.conn.execute(
            "SELECT contract_id FROM contract WHERE list_file = ?", (pl.path.name,))
        row = cur.fetchone()
        if row:
            cid = int(row["contract_id"])
            self.conn.execute("DELETE FROM contract WHERE contract_id = ?", (cid,))
        else:
            cid = int(self.conn.execute(
                "SELECT COALESCE(MAX(contract_id), 0) + 1 FROM contract").fetchone()[0])

        unlock = ""
        if pl.generated_at:
            try:
                unlock = (datetime.strptime(pl.generated_at, "%Y-%m-%d %H:%M")
                          + timedelta(days=unlock_days)).strftime("%Y-%m-%d %H:%M")
            except ValueError:
                unlock = ""
        self.conn.execute(
            "INSERT INTO contract (contract_id, list_file, detail_id, cs2up_version,"
            " title, generated_at, real_cost, claimed_cost, score, note,"
            " outcome_name, sold_amount, unlock_at, settled, quoted_cost, paid_cost, purchase_id, recipe_version_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, pl.path.name, pl.detail_id, pl.version, pl.title, pl.generated_at,
             pl.paid_cost if pl.paid_cost is not None else pl.total, pl.claimed_cost, _score_of(pl.note), pl.note,
             pl.output or None, pl.sold, unlock, 1 if pl.filled else 0,
             pl.total, pl.paid_cost, pl.purchase_id or None, pl.recipe_version_id or None))

        for li, m in enumerate(pl.materials, 1):
            skin = split_wear_suffix(m.cn)[0]
            for ri, r in enumerate(m.rows, 1):
                self.conn.execute(
                    "INSERT INTO contract_material (contract_id, line_index, row_index,"
                    " cn_name, skin_name, wear, price) VALUES (?,?,?,?,?,?,?)",
                    (cid, li, ri, m.cn, skin, r.wear, r.price))
        for o in pl.outcomes:
            self.conn.execute(
                "INSERT OR REPLACE INTO contract_outcome (contract_id, cn_name,"
                " probability, price_hint) VALUES (?,?,?,?)",
                (cid, o.cn, o.probability, o.price))
        return cid

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ 查询

    def contracts(self) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM contract ORDER BY generated_at, list_file"))

    def materials(self, contract_id: int | None = None) -> list[sqlite3.Row]:
        if contract_id is None:
            return list(self.conn.execute(
                "SELECT * FROM contract_material ORDER BY contract_id, line_index,"
                " row_index"))
        return list(self.conn.execute(
            "SELECT * FROM contract_material WHERE contract_id = ?"
            " ORDER BY line_index, row_index", (contract_id,)))

    def similar_across_contracts(self, eps: float = 1e-3) -> list[SimilarPair]:
        """**跨方案**的同款相近磨损对 —— 手工挑货最容易出事的地方。

        `eps` 是"相近"的阈值。默认 1e-3（千分之一），因为实测里那件放错的货
        与记录值只差 3e-4 —— 这种量级肉眼完全看不出来。
        """
        rows = self.conn.execute(
            "SELECT a.skin_name AS skin, a.wear AS wa, ca.list_file AS fa,"
            "       b.wear AS wb, cb.list_file AS fb"
            " FROM contract_material a"
            " JOIN contract_material b"
            "   ON a.skin_name = b.skin_name AND a.contract_id < b.contract_id"
            "  AND ABS(a.wear - b.wear) <= ?"
            " JOIN contract ca ON ca.contract_id = a.contract_id"
            " JOIN contract cb ON cb.contract_id = b.contract_id"
            " ORDER BY ABS(a.wear - b.wear), a.skin_name", (eps,))
        return [SimilarPair(skin_name=r["skin"], wear_a=r["wa"], file_a=r["fa"],
                            wear_b=r["wb"], file_b=r["fb"]) for r in rows]

    def shared_skin_summary(self, eps: float = 1e-3) -> list[dict]:
        """按皮肤汇总：出现在几个方案里、跨方案最小磨损差是多少、有多少对相近。"""
        out: dict[str, dict] = {}
        for p in self.similar_across_contracts(eps):
            d = out.setdefault(p.skin_name, {"skin": p.skin_name, "pairs": 0,
                                             "min_delta": p.delta, "files": set()})
            d["pairs"] += 1
            d["min_delta"] = min(d["min_delta"], p.delta)
            d["files"].update({p.file_a, p.file_b})
        return sorted(({"skin": v["skin"], "plans": len(v["files"]),
                        "pairs": v["pairs"], "min_delta": v["min_delta"]}
                       for v in out.values()),
                      key=lambda d: d["min_delta"])

    def counts(self) -> dict[str, int]:
        q = lambda sql: int(self.conn.execute(sql).fetchone()[0])  # noqa: E731
        return {"contracts": q("SELECT COUNT(*) FROM contract"),
                "materials": q("SELECT COUNT(*) FROM contract_material"),
                "outcomes": q("SELECT COUNT(*) FROM contract_outcome"),
                "settled": q("SELECT COUNT(*) FROM contract WHERE settled = 1")}


def _score_of(note: str) -> float | None:
    """从"当时的评价"里抠出综合分（清单里那一行的格式是固定的）。"""
    import re

    m = re.search(r"综合分\s*([\d.]+)", note or "")
    return float(m.group(1)) if m else None


def open_ledger(path: str | Path = ":memory:") -> Ledger:
    return Ledger(path).init_schema()
