r"""读采购清单（`lists/buy_list_*.md`），**连每件材料的磨损一起读出来**。

和现有 `src/store/ledger.py` 的分工：`ledger.py` 只取"买了哪些材料、各几件"（够记账用），
**没有取每件的磨损**；而校验产物磨损公式必须逐件拿磨损。
所以这里是**补充**而不是重复。等阶段 3 把账本挪进 SQLite 之后，两处会合并成一处。

顺带回答一个常被问的问题：**清单里的磨损精度是多少？**

* 写入处是 `run_pipeline.write_list` 的 `x['wear_text']`（BUFF 页面的原始字符串，
  约 17 位有效数字）；没有原始串时退回 `f"{wear:.17g}"`。
  2026-11 之前写的是 `:.10f`，虽然误差只有 1e-11 量级，但清单是事后复算的唯一凭据，
  能原样保留就不该截断；
* 来源是 BUFF 页面行属性 `data-asset-info.paintwear`，由 `focus_buy` 用
  `parseFloat` 原样读入，未加工；
* 因此清单值可能比真值小 1e-10 量级（第 10 位被截断/进位）。
  对磨损投影的影响同量级（平均归一化误差 ~1e-10），可以忽略。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from domain.text import clean_wear_cell, parse_price_cell, split_wear_suffix
from store.ledger import PAID_RE

TIME_RE = re.compile(r"生成时间：(\d{4}-\d{2}-\d{2} \d{2}:\d{2})")
ID_RE = re.compile(r"配方 id：(\d+)")
VER_RE = re.compile(r"版本：([\w\-]+)")
TITLE_RE = re.compile(r"(?m)^-\s*配方：(.+?)\s*$")
# 注意：清单里混用了两个"元"字符 —— 表头（合计/售出/配方声称）用全角 `￥`(U+FFE5)，
# 材料表格行与小计用 `¥`(U+00A5)。两种都必须认，否则整行读不出来。
_CUR = r"[¥￥]"
CLAIMED_COST_RE = re.compile(rf"配方声称：成本\s*{_CUR}\s*([\d.]+)")
TOTAL_RE = re.compile(rf"合计\s*{_CUR}\s*([\d.]+)")
SOLD_RE = re.compile(rf"售出\s*{_CUR}\s*([\d.]+)?")
# 注意：不要加 `$` —— 清单里"评价"是**行内**段落，`$` 会要求它一直匹配到文末
OUTPUT_RE = re.compile(r"(?m)^-\s*汰换产出：(.*)$")
NOTE_RE = re.compile(r"(?:下单时的评价|综合评价|评价)：(.+)")

# 材料小节：`## 1. AUG | 特种兵连 (崭新出厂)` + `需要 2 件，本单 2 件，小计 ¥0.40（区间内共见到 10 件）`
SECTION_RE = re.compile(r"(?m)^##\s*(\d+)\.\s*(.+?)\s*$")
META_RE = re.compile(
    rf"需要\s*(\d+)\s*件，本单\s*(\d+)\s*件，小计\s*{_CUR}\s*([\d.]+)"
    r"(?:（区间内共见到\s*(\d+)\s*件）)?")
# 买入磨损窗口：正文里写 `磨损 0.0~0.07`，表头写 `磨损(0.0-0.07)` —— 两种都认。
BIN_RE = re.compile(r"磨损\s*[（(]?\s*([0-9.]+)\s*[~\-–]\s*([0-9.]+)\s*[)）]?")
# 明细行：`| 1 | 0.0315760188 | ¥0.2 |`（表头 `| # | 磨损 | 价格 |` 因为 `#` 不是数字自然跳过）
ROW_RE = re.compile(rf"(?m)^\|\s*(\d+)\s*\|\s*([\d.]+)\s*\|\s*{_CUR}\s*([\d.]+)\s*\|(?:\s*([0-9]+)\s*\|)?")

PLACEHOLDER = {"", "（待填）", "______", "___", "_", "____"}


# 「可能产出」列表：`1. MP9 | 噬裂 (久经沙场)　15.0%　买时报价 ¥1.78`
OUT_LINE_RE = re.compile(
    r"(?m)^\s*\d+\.\s*(?P<cn>.+?)\u3000(?P<prob>[\d.]+)%\u3000"
    r"买时报价\s*[¥￥]\s*(?P<price>[\d.]+)\s*$")


@dataclass(frozen=True)
class ListedRow:
    """一行在售明细。"""

    index: int
    wear: float
    price: float
    order_ref: str | None = None


@dataclass(frozen=True)
class ListedOutcome:
    """清单里记的「可能产出」：名字 + 概率 + 买时报价。"""

    cn: str
    probability: float
    price: float | None


@dataclass
class ListedMaterial:
    """一条材料：皮肤名 + 要几件 + 实际买到的那几件的磨损与价格。"""

    cn: str
    want: int = 0
    got: int = 0
    seen_in_range: int = 0
    bin_lo: float | None = None      # 买入磨损窗口（清单里写的区间）
    bin_hi: float | None = None
    rows: list[ListedRow] = field(default_factory=list)

    @property
    def cost(self) -> float:
        return sum(r.price for r in self.rows)

    @property
    def wears(self) -> list[float]:
        return [r.wear for r in self.rows]

    @property
    def wear_mean(self) -> float | None:
        return (sum(self.wears) / len(self.rows)) if self.rows else None

    @property
    def wear_span(self) -> tuple[float, float] | None:
        return (min(self.wears), max(self.wears)) if self.rows else None


@dataclass
class PurchaseList:
    """一张采购清单。"""

    path: Path
    generated_at: str = ""
    detail_id: int | None = None
    version: str = ""
    title: str = ""
    claimed_cost: float | None = None
    total: float | None = None
    output: str = ""
    sold: float | None = None
    note: str = ""
    purchase_id: str = ""
    recipe_version_id: str = ""
    paid_cost: float | None = None
    materials: list[ListedMaterial] = field(default_factory=list)
    outcomes: list[ListedOutcome] = field(default_factory=list)

    @property
    def filled(self) -> bool:
        """两处待填都填了才算填齐（与 `ledger.is_filled` 同一口径）。"""
        return bool(self.output) and self.sold is not None

    @property
    def material_count(self) -> int:
        return sum(len(m.rows) for m in self.materials)

    def all_rows(self) -> list[tuple[str, ListedRow]]:
        return [(m.cn, r) for m in self.materials for r in m.rows]


def read_purchase_list(path: Path | str) -> PurchaseList:
    """读一张清单。读不出关键字段就抛 `ValueError`（不猜）。"""
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace")
    if '演练' in next(iter(text.lstrip().splitlines()), ''):
        raise ValueError(f"{p.name}：演练清单不进账")
    pl = PurchaseList(path=p)

    for field, label in (("purchase_id", "采购单号"), ("recipe_version_id", "配方指纹")):
        if (m := re.search(rf"(?m)^- {label}：([0-9a-f]+)$", text)):
            setattr(pl, field, m.group(1))
    if (m := TIME_RE.search(text)):
        pl.generated_at = m.group(1)
    if (m := ID_RE.search(text)):
        pl.detail_id = int(m.group(1))
    else:
        raise ValueError(f"{p.name}：读不出配方 id，格式可能变了")
    if (m := VER_RE.search(text)):
        pl.version = m.group(1)
    if (m := TITLE_RE.search(text)):
        pl.title = m.group(1)
    if (m := PAID_RE.search(text)):
        pl.paid_cost = float(m.group(1))
    if (m := CLAIMED_COST_RE.search(text)):
        pl.claimed_cost = float(m.group(1))
    if (m := TOTAL_RE.search(text)):
        pl.total = float(m.group(1))
    if (m := OUTPUT_RE.search(text)):
        out = m.group(1).strip()
        pl.output = "" if out in PLACEHOLDER else out
    if (m := SOLD_RE.search(text)):
        pl.sold = float(m.group(1)) if m.group(1) else None
    if (m := NOTE_RE.search(text)):
        pl.note = m.group(1).strip()

    # 「可能产出」两种写法都要认（与 src/store/ledger.py 同一口径）：
    #   新（2026-10-16 起）：表格，放在材料之后
    #   老：列表行（`1. 名字　15.0%　买时报价 ¥1.78`）
    pl.outcomes = _read_outcomes(text)

    # 材料小节：按 `## N.` 切开，逐段取元信息与明细行
    marks = list(SECTION_RE.finditer(text))
    for i, mk in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[mk.end():end]
        mat = ListedMaterial(cn=mk.group(2).strip())
        if (mm := META_RE.search(body)):
            mat.want = int(mm.group(1))
            mat.got = int(mm.group(2))
            mat.seen_in_range = int(mm.group(4)) if mm.group(4) else 0
        if (mb := BIN_RE.search(body)):
            lo, hi = float(mb.group(1)), float(mb.group(2))
            if hi > lo:
                mat.bin_lo, mat.bin_hi = lo, hi
        mat.rows = [ListedRow(index=int(r.group(1)), wear=float(r.group(2)),
                              price=float(r.group(3)), order_ref=r.group(4)) for r in ROW_RE.finditer(body)]
        pl.materials.append(mat)
    return pl


def _read_outcomes(text: str) -> list["ListedOutcome"]:
    """读「可能产出」。新表格优先，读不到再按老列表行读。"""
    tail = text.split("可能产出", 1)[1] if "可能产出" in text else ""
    rows: list[ListedOutcome] = []
    for line in tail.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        # `\|` 是转义过的竖线（产物名里天生带 `|`），不能当分隔符
        parts = [p.strip().replace("\x00", "|")
                 for p in line.replace("\\|", "\x00").strip().strip("|").split("|")]
        if len(parts) < 5 or not parts[0].isdigit() or not parts[3].endswith("%"):
            continue
        try:
            prob = float(parts[3].rstrip("%"))
        except ValueError:
            continue
        # 价格格可能是 `¥4.70 ⚠（原估档 ¥11.00）` / `≈¥X` / `—（该档无在售）`：
        # 只取数值；读不出就留 None（不拿别的价冒充），而不是丢掉整行。
        price = parse_price_cell(parts[4])
        wear = clean_wear_cell(parts[2])
        cn = parts[1] + (f" ({wear})" if wear else "")
        rows.append(ListedOutcome(cn=cn, probability=prob, price=price))
    if rows:
        return rows
    return [ListedOutcome(cn=g.group("cn").strip(),
                          probability=float(g.group("prob")),
                          price=float(g.group("price")))
            for g in OUT_LINE_RE.finditer(text)]


def read_all_lists(lists_dir: Path | str) -> list[PurchaseList]:
    """读一个目录下的全部清单，按生成时间排序。"""
    d = Path(lists_dir)
    out: list[PurchaseList] = []
    for f in sorted(d.glob("buy_list_*.md")):
        try:
            out.append(read_purchase_list(f))
        except ValueError:
            continue                    # 演练/异常文件不进账
    return sorted(out, key=lambda p: (p.generated_at, p.path.name))


# 磨损档位后缀：从名字里摘掉它才能拿去搜索，也能据此判断该买哪一档变体
WEAR_SUFFIX_RE = re.compile(
    r"\s*[（(](崭新出厂|略有磨损|久经沙场|破损不堪|战痕累累)[）)]\s*$")



__all__ = [
    "ListedMaterial",
    "ListedRow",
    "PurchaseList",
    "read_all_lists",
    "read_purchase_list",
    "split_wear_suffix",
]
