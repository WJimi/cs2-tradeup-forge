#!/usr/bin/env python3
"""经济 KPI：只看真实账本，判断当前策略该继续、观察还是暂停加仓。

这个工具的优先级高于新的筛选功能。项目现在的第一目标是**稳定净盈利**，
不是"测试全绿"或"界面更好看"。它回答四个问题：

    ① 已结算的真实净盈亏、ROI、胜率是多少；
    ② 配方声称的期望产出，实际兑现了多少；
    ③ 最近 30 笔是否仍然成立（而不是只看历史累计）；
    ④ 现在应该继续小步验证、只观察，还是暂停扩大投入。

它**不写文件、不下单、不改清单**。数据源是 `lists/`，和 `w` 回填的是同一本账。

用法（Windows PowerShell）：

    python src\\services\\kpi.py
    python src\\services\\kpi.py --limit 20
    python src\\services\\kpi.py --no-color
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from collections import defaultdict

from pathlib import Path
_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
from store import ledger
import ui

# 经济门槛不是"预测"，是停止线：数据低于它时，先停止扩大投入。
MIN_SAMPLE = 20
TARGET_SAMPLE = 30
PAUSE_ROI = -0.05
PAUSE_REALIZATION = 0.75
GO_ROI = 0.05
GO_REALIZATION = 0.80

CLAIM_COST_RE = re.compile(r"配方声称：成本\s*[￥¥]\s*([0-9.]+)")
CLAIM_EV_RE = re.compile(r"期望产出\s*[￥¥]\s*([0-9.]+)")


def read_claims() -> dict[str, tuple[float | None, float | None]]:
    """从清单里读「配方声称成本」和「期望产出」；缺失就留 None。

    清单里的「期望产出」是 `Σ 概率 × 买时报价`。本项目按**手续费 0** 处理，
    所以它和账本里的「售出（实际到手）」可以直接比较；如果以后恢复手续费，
    这里和 `scan.FEE_RATE` 要一起改。
    """
    out: dict[str, tuple[float | None, float | None]] = {}
    for path in sorted(ledger.LISTS.glob("buy_list_*.md")):
        text = path.read_text(encoding="utf-8", errors="replace")
        mc = CLAIM_COST_RE.search(text)
        me = CLAIM_EV_RE.search(text)
        out[path.name] = (
            float(mc.group(1)) if mc else None,
            float(me.group(1)) if me else None,
        )
    return out


def _block(rows: list[dict], claims: dict[str, tuple[float | None, float | None]]) -> dict:
    """一组已结算清单的经济指标。"""
    cost = sum(float(r["cost"]) for r in rows)
    sold = sum(float(r["sold"]) for r in rows)
    nets = [float(r["sold"]) - float(r["cost"]) for r in rows]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x < 0]
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = sum(losses) / len(losses) if losses else None
    payoff = (avg_win / abs(avg_loss)) if (avg_win and avg_loss) else None
    required_hit = (1 / (1 + payoff)) if payoff else None

    claimed_rows = [r for r in rows
                    if (claims.get(r["file"], (None, None))[1] or 0) > 0]
    claimed_cost = sum(claims.get(r["file"], (None, None))[0] or 0
                       for r in claimed_rows)
    claimed_ev = sum(claims.get(r["file"], (None, None))[1] or 0
                     for r in claimed_rows)
    claimed_sold = sum(float(r["sold"]) for r in claimed_rows)
    claimed_roi = (claimed_ev / claimed_cost - 1) if claimed_cost else None
    realization = (claimed_sold / claimed_ev) if claimed_ev else None
    gross_win = sum(wins)
    top3 = sum(sorted(wins, reverse=True)[:3])
    return {
        "n": len(rows),
        "paid_count": sum(r.get("paid_cost") is not None for r in rows),
        "cost": cost,
        "sold": sold,
        "net": sold - cost,
        "roi": (sold / cost - 1) if cost else None,
        "win": len(wins),
        "loss": len(losses),
        "hit_rate": (len(wins) / len(rows)) if rows else None,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "payoff": payoff,
        "required_hit": required_hit,
        "claimed_cost": claimed_cost or None,
        "claimed_ev": claimed_ev or None,
        "claimed_roi": claimed_roi,
        "realization": realization,
        "top3_share": (top3 / gross_win) if gross_win else None,
        "ex_best": (sum(nets) - max(nets)) if nets else None,
    }


def _bands(rows: list[dict], claims: dict) -> list[dict]:
    out = []
    for label, lo, hi in (("≤ ¥3", 0.0, 3.0), ("¥3~6", 3.0, 6.0), ("> ¥6", 6.0, 10**9)):
        group = [r for r in rows if lo < float(r["cost"]) <= hi]
        if group:
            m = _block(group, claims)
            out.append({"label": label, **m})
    return out


def _weeks(rows: list[dict], claims: dict) -> list[dict]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        groups[r["bought"].strftime("%Y-W%V")].append(r)
    return [{"label": k, **_block(v, claims)} for k, v in sorted(groups.items())]


def verdict(m: dict) -> tuple[str, str]:
    """把指标压成一句可执行的状态。"""
    n = m.get("n") or 0
    if n < MIN_SAMPLE:
        return "INSUFFICIENT", f"样本不足（{n}/{MIN_SAMPLE}），只记录，不下结论。"
    reasons = []
    if m.get("roi") is not None and m["roi"] <= PAUSE_ROI:
        reasons.append(f"滚动 ROI {m['roi'] * 100:+.1f}% ≤ {PAUSE_ROI * 100:.0f}%")
    if m.get("realization") is not None and m["realization"] < PAUSE_REALIZATION:
        reasons.append(f"声称期望兑现率 {m['realization'] * 100:.0f}% < {PAUSE_REALIZATION * 100:.0f}%")
    if (m.get("required_hit") is not None and m.get("hit_rate") is not None
            and m["hit_rate"] < m["required_hit"]):
        reasons.append(f"胜率 {m['hit_rate'] * 100:.0f}% < 打平所需 {m['required_hit'] * 100:.0f}%")
    if reasons:
        return "PAUSE", "暂停扩大投入，先复盘：" + "；".join(reasons)
    if n < TARGET_SAMPLE:
        return "OBSERVE", f"样本 {n}/{TARGET_SAMPLE}，还没到放大条件；继续小步验证。"
    if (m.get("roi") is not None and m["roi"] >= GO_ROI
            and m.get("realization") is not None
            and m["realization"] >= GO_REALIZATION):
        return "GO", "滚动样本达到继续条件；可以小步增加投入，仍不自动下单。"
    return "OBSERVE", "样本够但优势还不稳定；维持小仓，不放大。"


def summarize(rows: list[dict], claims: dict, *, limit: int = TARGET_SAMPLE,
              now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now()
    settled = sorted([r for r in rows if r.get("sold") is not None],
                     key=lambda r: r["bought"])
    pending = [r for r in rows if not ledger.is_filled(r)]
    open_rows = [r for r in rows if r.get("sold") is None]
    recent = settled[-limit:]
    return {
        "now": now,
        "total": len(rows),
        "settled": _block(settled, claims),
        "recent": _block(recent, claims),
        "pending": {
            "n": len(pending),
            # 成本只算**还没售出**的；已售出但缺产出名的那条不重复算在途。
            "cost": sum(float(r["cost"]) for r in open_rows),
            "overdue": sum(1 for r in open_rows if r["unlock"] <= now),
            "overdue_actual": sum(1 for r in open_rows
                                   if r["unlock"] <= now and r.get("unlock_source") == "实际"),
            "overdue_estimated": sum(1 for r in open_rows
                                     if r["unlock"] <= now and r.get("unlock_source") != "实际"),
        },
        "bands": _bands(settled, claims),
        "weeks": _weeks(settled, claims),
        "last": settled[-5:],
        "verdict": verdict(_block(recent, claims)),
    }


def _signed(x: float | None) -> str:
    if x is None:
        return "—"
    return f"{'+' if x >= 0 else '-'}¥{abs(x):.2f}"


def _pct(x: float | None, digits: int = 1, *, signed: bool = True) -> str:
    if x is None:
        return "—"
    sign = "+" if signed else ""
    return f"{x * 100:{sign}.{digits}f}%"


def _line(label: str, a, b) -> list[str]:
    return [label, a, b]


def main() -> int:
    ap = argparse.ArgumentParser(description="只读经济 KPI：真实盈亏与停止线")
    ap.add_argument("--limit", type=int, default=TARGET_SAMPLE,
                    help=f"滚动窗口（默认最近 {TARGET_SAMPLE} 笔）")
    ap.add_argument("--no-color", action="store_true")
    args = ap.parse_args()
    if args.no_color:
        ui.set_color(False)

    rows = ledger.read_all()
    if not rows:
        print(ui.yellow(f"{ledger.LISTS} 里还没有采购清单。"))
        return 0
    s = summarize(rows, read_claims(), limit=max(1, args.limit))
    a, r = s["settled"], s["recent"]
    print()
    print(f"成本口径：已结算 {a['n']} 笔，实付有据 {a['paid_count']} 笔，其余沿用清单报价。")
    print(ui.bold("经济 KPI") + ui.dim("　（只读；真实账本）"))
    print(f"  清单 {s['total']} 份　已结算 {a['n']} 份　未填齐 {s['pending']['n']} 份"
          + ui.dim(f"　滚动窗口最近 {r['n']} 笔"))
    print()
    print(ui.table(
        ["指标", "全部已结算", f"最近 {r['n']} 笔"],
        [
            _line("投入", ui.money(a["cost"]), ui.money(r["cost"])),
            _line("售出", ui.money(a["sold"]), ui.money(r["sold"])),
            _line("净盈亏", _signed(a["net"]), _signed(r["net"])),
            _line("ROI", _pct(a["roi"]), _pct(r["roi"])),
            _line("声称 ROI", _pct(a["claimed_roi"]), _pct(r["claimed_roi"])),
            _line("胜率", _pct(a["hit_rate"], 0, signed=False),
                  _pct(r["hit_rate"], 0, signed=False)),
            _line("赔率（均赢/均亏）",
                  f"{a['payoff']:.2f} : 1" if a["payoff"] else "—",
                  f"{r['payoff']:.2f} : 1" if r["payoff"] else "—"),
            _line("声称期望兑现率",
                  _pct(a["realization"], 0, signed=False),
                  _pct(r["realization"], 0, signed=False)),
        ], ["<", ">", ">"]))

    state, why = s["verdict"]
    color = {"GO": ui.green, "PAUSE": ui.red, "OBSERVE": ui.yellow,
             "INSUFFICIENT": ui.dim}.get(state, ui.dim)
    print()
    print(ui.bold("当前状态：") + color(f"{state}　{why}"))

    if s["bands"]:
        print()
        print(ui.table(
            ["成本档", "份数", "净盈亏", "胜率", "ROI"],
            [[b["label"], str(b["n"]), _signed(b["net"]), _pct(b["hit_rate"], 0, signed=False),
              _pct(b["roi"])] for b in s["bands"]],
            ["<", ">", ">", ">", ">"]))

    if s["weeks"]:
        print()
        print(ui.table(
            ["周", "份数", "净盈亏", "胜率", "ROI"],
            [[w["label"], str(w["n"]), _signed(w["net"]),
              _pct(w["hit_rate"], 0, signed=False), _pct(w["roi"])]
             for w in s["weeks"]],
            ["<", ">", ">", ">", ">"]))

    p = s["pending"]
    print()
    print(f"  未填齐 ¥{p['cost']:.2f}　其中到解锁点 {p['overdue']} 份"
          + (f"（实际 {p['overdue_actual']} / 预计 {p['overdue_estimated']}）"
             if p["overdue"] else "")
          + ui.dim("　（在途不计入已实现盈亏）"))
    if s["last"]:
        print()
        print(ui.bold("最近 5 笔"))
        print(ui.table(
            ["下单", "投入", "售出", "净盈亏", "ROI", "产出"],
            [[f"{x['bought']:%m-%d %H:%M}", ui.money(x["cost"]), ui.money(x["sold"]),
              _signed(x["sold"] - x["cost"]), _pct(x["sold"] / x["cost"] - 1),
              (x.get("output") or "")[:28]] for x in s["last"]],
            ["<", ">", ">", ">", ">", "<"],
            optional=[5]))
    print()
    print(ui.dim("  这是账本成绩，不是对未来收益的保证；已结算样本可能早于当前算法。"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
