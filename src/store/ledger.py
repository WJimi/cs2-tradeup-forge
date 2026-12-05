"""账本：采购清单（`lists/*.md`）的唯一解析处，外加两处共用的小统计。

有三个脚本要读同一批文件：

    budget.py     算余额、在途、回款排期
    settle.py     结算成 records.jsonl
    scorecard.py  看"当时的评分"和"最后真赚了多少"的相关性

以前每个文件各写一套正则，而且已经不一致了——budget 要求写出 `￥`，
settle 允许省略。同一份清单换个脚本就可能读不出来。现在只在这里读一次：
**清单的格式容错只有一处要维护**，改口径也只改这一个文件。
"""

from __future__ import annotations

import datetime as dt
import math
import re
from decimal import Decimal
from pathlib import Path

import sys
_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
from paths import LISTS, PENDING

# 买来的饰品多久后能参与汰换。
# BUFF 的冷却从**卖家发货**那一刻才开始算，而卖家可能拖到买后几小时、
# 最晚十几小时才发货（实测最晚 10 小时）。按下单/写入清单时间算的时候
# 给整批统一留 6 小时：下单 + 7 天 6 小时 = **最早可能**解锁的时刻。
# 这个值只用于提醒；如果清单里填了「实际解锁」，一律以实际为准。
COOLDOWN_DAYS = 7.25
TIME_RE = re.compile(r"生成时间：(\d{4}-\d{2}-\d{2} \d{2}:\d{2})")
ACTUAL_UNLOCK_RE = re.compile(
    r"(?m)^-\s*实际解锁：\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s*$")
ID_RE = re.compile(r"配方 id：(\d+)")
# ￥ 可有可无——手填的时候很可能顺手删掉，不能让一个符号把整条记录废掉
COST_RE = re.compile(r"合计\s*￥?\s*([\d.]+)")
SOLD_RE = re.compile(r"售出\s*￥?\s*([\d.]+)?")
# 产出名本身带括号（"AWP | 蝮蛇迷彩 (崭新出厂)"），所以整行取，不按括号截断
OUT_RE = re.compile(r"汰换产出：\s*(.*)")
# 2026-10-06 起写成「综合评价：」；更早是「评价：」「下单时的评价：」。三种都认，
# 因为评分是回头验证"准不准"的唯一凭据，不能因为改了叫法就把老清单读漏。
NOTE_RE = re.compile(r"(?:下单时的评价|综合评价|评价)：(.+)")
SCORE_RE = re.compile(r"综合分\s*([\d.]+)")
FEE_RE = re.compile(r"费率\s*([\d.]+)")

# 没填的时候清单里留的是（待填）或下划线，这些都不算"填了产出"
# （下划线是 2026-10-05 之前的写法，留着兼容老清单）
PLACEHOLDER = {"", "（待填）", "______", "___", "_", "____"}

# 「可能产出」在清单里有两种写法，两种都要认：
#   新（2026-10-16 起）：表格 `| 1 | AWP \| 砷化污染 | 略有磨损 | 15.0% | ¥2.89 |`
#   老：列表行 `1. AWP | 砷化污染 (略有磨损)　15.0%　买时报价 ¥2.89`
OUT_LINE_RE = re.compile(r"^\s*\d+\.\s+(?P<name>.+?)　(?P<prob>[\d.]+)%　买时报价\s+(?P<price>.+?)\s*$",
                         re.M)


def split_md_row(line: str) -> list[str]:
    """按 `|` 切一行 markdown 表格；`\\|` 是转义过的竖线，不算分隔符。

    产物名里天生带竖线（"MP9 | 噬裂"），所以在表格里必须写成 `MP9 \\| 噬裂`——
    直接 split 会把一格切成两格。
    """
    tmp = line.replace("\\|", "\x00")
    return [p.strip().replace("\x00", "|") for p in tmp.strip().strip("|").split("|")]


def read_outputs(path) -> list[dict]:
    """读清单里那份「可能产出」（2026-10-05 之前的清单没有，返回空）。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    # 新格式：表格。只在「可能产出」这一节里找，免得把材料表（3 列）也当成产物。
    tail = text.split("可能产出", 1)[1] if "可能产出" in text else ""
    rows: list[dict] = []
    for line in tail.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        parts = split_md_row(line)
        if len(parts) < 5 or not parts[0].isdigit() or not parts[3].endswith("%"):
            continue
        try:
            prob = float(parts[3].rstrip("%"))
        except ValueError:
            continue
        from domain.text import clean_wear_cell, parse_price_cell
        wear = clean_wear_cell(parts[2])
        name = parts[1] + (f" ({wear})" if wear else "")
        rows.append({"cn": name, "prob": prob,
                     "price": parse_price_cell(parts[4]),
                     "price_text": parts[4].strip()})
    if rows:
        return rows

    # 老格式：列表行
    from domain.text import parse_price_cell
    return [{"cn": m.group("name").strip(),
             "prob": float(m.group("prob")),
             "price": parse_price_cell(m.group("price")),
             "price_text": m.group("price").strip()}
            for m in OUT_LINE_RE.finditer(text)]


# 材料小节：`## 1. Tec-9 | 芭蕉叶 (久经沙场)` 后面跟着 `需要 1 件，本单 1 件…`
NEED_RE = re.compile(r"需要\s*(?P<want>\d+)\s*件")
WEAR_RE = re.compile(r"磨损\s*(?P<lo>[0-9.]+)\s*~\s*(?P<hi>[0-9.]+)")


def read_materials(path) -> list[dict]:
    """读这份清单买了哪些材料、各多少件、磨损区间（老清单可能没有区间）。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    mats = []
    for sec in re.split(r"(?m)^##\s*\d+\.\s+", text)[1:]:
        # 最后一个材料小节会一直延伸到「可能产出」；计数/取元信息都要先切掉它，
        # 否则产物表的行会被算进"本单买到几件"。
        body = sec.split("可能产出", 1)[0]
        head = body.splitlines()[0].strip() if body.splitlines() else ""
        want = int(m.group("want")) if (m := NEED_RE.search(body)) else 0
        wr = WEAR_RE.search(body)
        # 本单实际买到几件：数这一节的明细行（`| 1 | 磨损 | 价格 |`）。
        # 材料直售回填要用它——「需要 10 件、只凑到 6 件」时不该记 10 件。
        got = sum(1 for line in body.splitlines()
                  if re.match(r"^\|\s*\d+\s*\|", line))
        mats.append({"cn": head, "want": want, "got": got,
                     "lo": float(wr.group("lo")) if wr else None,
                     "hi": float(wr.group("hi")) if wr else None})
    return mats


PAID_RE = re.compile(r"(?m)^- 实付：\s*[￥¥]([0-9]+(?:\.[0-9]{1,2})?)\s*$")


def money_input(value) -> float:
    s = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", s):
        raise ValueError("金额应为非负数（元，最多两位小数）")
    return float(Decimal(s))


def write_back(path, *, output: str | None = None, sold: float | None = None, paid_cost: float | None = None):
    """把「汰换产出」和「售出」写回清单文件——只在控制台填完时用。

    只改本人填写的产出、售出、实付，其它字段保持原样：清单是我的账本，程序不该重排它。
    写完对一次文件名（填齐 → 时间戳和配方 id 之间换成 x），返回现在的路径。
    """
    text = path.read_text(encoding="utf-8")
    if paid_cost is not None:
        line = f"- 实付：￥{money_input(paid_cost):.2f}"
        if re.search(r"(?m)^- 实付：.*$", text):
            text = re.sub(r"(?m)^- 实付：.*$", line, text, count=1)
        else:
            text = text.rstrip("\n") + "\n" + line + "\n"
    if output is not None:
        text = re.sub(r"(?m)^(-\s*汰换产出：).*$", lambda m: m.group(1) + output, text, count=1)
    if sold is not None:
        sold = money_input(sold)
        text = re.sub(r"(售出\s*￥\s*)[^\s|]*", lambda m: f"{m.group(1)}{sold:.2f}",
                      text, count=1)
    path.write_text(text, encoding="utf-8")

    rec = read_one(path)
    want = target_name(path.name, is_filled(rec)) if rec else path.name
    if want != path.name and not (path.parent / want).exists():
        new = path.parent / want
        path.rename(new)
        return new
    return path


def read_all() -> list[dict]:
    """把 `lists/` 下的清单读成记录。缺字段就留空，**绝不猜**。

    「售出」只有我亲手填了才会有值——程序不拿现价冒充成交价。
    """
    out: list[dict] = []
    if not LISTS.is_dir():
        return out
    for md in sorted(LISTS.glob("buy_list_*.md")):
        rec = read_one(md)
        if rec:
            out.append(rec)
    return out


def read_one(path) -> dict | None:
    """读一份清单。读不出（没时间/没成本）就返回 None。"""
    t = path.read_text(encoding="utf-8", errors="replace")
    # 演练清单不算账本：它没花过钱。正常情况下演练写在 tmp/ 里，
    # 这里再拦一道，是防着有人手动把它复制进 lists/。
    head = t.lstrip().splitlines()[:1]
    if head and "演练" in head[0]:
        return None
    mo, mc = TIME_RE.search(t), COST_RE.search(t)
    if not (mo and mc):
        return None
    ms, mu, mn, mi = (SOLD_RE.search(t), OUT_RE.search(t),
                      NOTE_RE.search(t), ID_RE.search(t))
    output = (mu.group(1).strip() if mu else "")
    if output in PLACEHOLDER:
        output = ""
    score, fee = None, 0.0
    if mn:
        sm = SCORE_RE.search(mn.group(1))
        score = float(sm.group(1)) if sm else None
        fm = FEE_RE.search(mn.group(1))
        if fm:
            fee = float(fm.group(1))
    bought = dt.datetime.strptime(mo.group(1), "%Y-%m-%d %H:%M")
    sold = float(ms.group(1)) if (ms and ms.group(1)) else None
    actual_match = ACTUAL_UNLOCK_RE.search(t)
    actual_unlock = (dt.datetime.strptime(actual_match.group(1), "%Y-%m-%d %H:%M")
                     if actual_match else None)
    quoted = float(mc.group(1))
    mp = PAID_RE.search(t)
    paid = float(mp.group(1)) if mp else None
    estimated_unlock = bought + dt.timedelta(days=COOLDOWN_DAYS)
    unlock = actual_unlock or estimated_unlock
    def header(label):
        m = re.search(rf"(?m)^- {label}：([0-9a-f]+)$", t)
        return m.group(1) if m else None
    return {
        "purchase_id": header("采购单号"), "recipe_version_id": header("配方指纹"),
        "file": path.name,
        "detail_id": int(mi.group(1)) if mi else None,
        "bought_at": mo.group(1),
        "unlock_at": unlock.strftime("%Y-%m-%d %H:%M"),
        "unlock_source": "实际" if actual_unlock else "预计",
        "unlock_estimated_at": estimated_unlock.strftime("%Y-%m-%d %H:%M"),
        "actual_unlock_at": (actual_unlock.strftime("%Y-%m-%d %H:%M")
                             if actual_unlock else ""),
        "quoted_cost": quoted,
        "paid_cost": paid,
        "cost_source": "实付" if paid is not None else "报价",
        "cost": paid if paid is not None else quoted,
        "output": output,
        "sold": sold,                        # 只有写了才会有值
        "sold_source": ("手工" if sold is not None else ""),
        "fee": fee,
        "score": score,
        # 下面两个是 datetime，budget.py 拿来比时间用；写文件前会被裁掉
        "bought": bought,
        "unlock": unlock,
    }


# 文件名：`buy_list_<下单时间><分隔符><配方id>.md`
# 分隔符跟着内容走：待填项填齐了用 x，没填齐用 _。这是给眼睛看的标记——
# 不用打开文件就知道哪几份还欠着结果。
NAME_RE = re.compile(r"^(?P<head>buy_list_\d{8}-\d{4})(?P<sep>[_x])(?P<rid>\d+(?:-\d+)*)\.md$")


def is_filled(rec: dict) -> bool:
    """「汰换产出」和「售出」两样都写了，才算填齐。"""
    return bool(rec.get("output")) and rec.get("sold") is not None


def pending(limit: int | None = None) -> list[dict]:
    """还没填齐的清单，按**下单时间从早到晚**排；limit=None 表示全部。

    这里故意**不看冷却**：`w` 允许提前填最早几份，是否可汰换由用户自己判断。
    """
    rows = [r for r in read_all() if not is_filled(r)]
    rows.sort(key=lambda r: r["bought"])
    return rows[:limit] if limit is not None else rows


def target_name(name: str, filled: bool) -> str:
    """按填没填齐算出文件名该长什么样。名字对不上格式的原样返回。"""
    m = NAME_RE.match(name)
    if not m:
        return name
    return f"{m['head']}{'x' if filled else '_'}{m['rid']}.md"


def normalize_names() -> list[tuple[str, str]]:
    """把文件名对齐到内容：填齐的用 x，没填齐的用 _。返回改过的 (旧名, 新名)。"""
    changed: list[tuple[str, str]] = []
    for rec in read_all():
        want = target_name(rec["file"], is_filled(rec))
        if want == rec["file"]:
            continue
        old, new = LISTS / rec["file"], LISTS / want
        if new.exists():                    # 两个名字都在就别动，免得覆盖
            continue
        old.rename(new)
        changed.append((rec["file"], want))
    return changed


def pending_lists() -> list[dict]:
    """已关注、还没确认购买的清单（`tmp/pending/`），按下单时间排序。

    它们**不是账本**：没进 `lists/`、不进 KPI、不进回款排期。
    只有用户去 BUFF APP 买完、回程序确认后才移进 `lists/`。
    """
    if not PENDING.exists():
        return []
    rows = []
    for path in sorted(PENDING.glob("buy_list_*.md")):
        rec = read_one(path)
        if rec:
            rec["path"] = path
            rows.append(rec)
    rows.sort(key=lambda r: r["bought"])
    return rows


def confirm_pending(path: Path) -> Path:
    """把待确认清单移进 `lists/`；重名时加 `-2`、`-3`，绝不覆盖旧账本。"""
    LISTS.mkdir(parents=True, exist_ok=True)
    dest = LISTS / path.name
    n = 2
    while dest.exists():
        dest = LISTS / f"{path.stem}-{n}{path.suffix}"
        n += 1
    path.replace(dest)
    return dest


def discard_pending(path: Path) -> None:
    """放弃这次购买：删掉暂存清单（没进过账本，删了不影响 KPI）。"""
    path.unlink(missing_ok=True)


def for_storage(r: dict) -> dict:
    """裁成能写进 `records.jsonl` 的样子。

    记录里带着 `bought` / `unlock` 两个 datetime（budget.py 要用它们比时间），
    但 JSON 存不下，写入前必须裁掉——这里漏一次就会把整个结算打断。
    """
    return {k: v for k, v in r.items() if not isinstance(v, dt.datetime)}


def pearson(pairs: list[tuple[float, float]]) -> float | None:
    """皮尔逊相关系数：两个指标到底是不是"同一根轴"。样本少于 3 个不算。

    settle.py（评分 vs 实际收益）和 scorecard.py 都要用它，原来各写了一份**一模一样**的。
    """
    n = len(pairs)
    if n < 3:
        return None
    ma = sum(a for a, _ in pairs) / n
    mb = sum(b for _, b in pairs) / n
    cov = sum((a - ma) * (b - mb) for a, b in pairs) / n
    sa = math.sqrt(sum((a - ma) ** 2 for a, _ in pairs) / n)
    sb = math.sqrt(sum((b - mb) ** 2 for _, b in pairs) / n)
    return cov / (sa * sb) if sa and sb else None
