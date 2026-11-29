#!/usr/bin/env python3
r"""概率模型实证校验：拿真实配方验证底层定义 §3.2 / §3.3 的概率公式。

为什么要这一步：底层定义说"概率就是
`P(o) = Σ_c (k_c / N) · (1 / n_c)`"，而在拿到 `n_c`（池大小）之前，
我们只能用第三方（cs2up）给的概率。**在把自己的概率接进流水线之前，
必须先证明这条公式和真实世界一致** —— 否则只是换了个地方相信别人。

关键技巧：**不需要外部池数据，也能反推校验**。因为

    P(o) = (k_c / N) / n_c        （同一收藏品内每件产物等概率）

所以只要把一份配方的产物按收藏品分组，就能解出

    n_c = (k_c / N) / P(o)

于是可以逐条检查：

  ① 同一收藏品内的产物概率**是否严格相等**（"收藏品内严格均匀"）
  ② 每个收藏品的概率之和**是否等于 k_c / N**（"按材料数量加权"）
  ③ 反推出来的 n_c **是否等于该收藏品实际列出的产物件数**（池的完整性）
  ④ ΣP 是否为 1
  ⑤ 按定义算出来的 P(o) 与第三方给的概率**逐项差多少**

①~⑤ 全过 → 第三方的概率就是这条公式算出来的，本地实现可以对齐它；
任何一条不过 → 说明有别的规则或数据缺口，必须查清楚，而不是照抄。

用法（Windows PowerShell）：

    python src\tools\_impl\check_probability_model.py --top 20
    python src\tools\_impl\check_probability_model.py --top 40 --sort-by break_even
    python src\tools\_impl\check_probability_model.py --recipe 49232
    python src\tools\_impl\check_probability_model.py --top 20 --json tmp\probcheck.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

_SRC = Path(__file__).resolve().parents[2]      # tools/_impl/ → src/
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

# 复用现有实现：版本处理 / 令牌 / 403 提示都已经在里面了，不重写第二套
from adapters import recipe_ids  # noqa: E402

DEFAULT_TOL = 5e-4          # 第三方概率的舍入误差容限
N_GAP_TOL = 0.02            # 反推 n_c 与整数/实际件数的容差


@dataclass
class CollectionCheck:
    """一个收藏品在这一次汰换里的账。"""

    collection: str
    k: int                      # 来自该收藏品的材料件数
    n_observed: int             # 该收藏品在产物表里出现的件数
    p_sum: float                # 该收藏品的产物概率之和
    shared: float               # k / N（按定义应当是 p_sum）
    n_implied: float            # 由概率反推的池大小
    uniform: bool               # 内部概率是否严格相等
    share_ok: bool              # p_sum == k/N
    n_ok: bool                  # n_implied == n_observed

    @property
    def ok(self) -> bool:
        return self.uniform and self.share_ok and self.n_ok


@dataclass
class CheckResult:
    """一份配方的校验结果。"""

    detail_id: int
    title: str
    contract_size: int
    p_total: float
    max_prob_diff: float                 # 按定义重算 vs 第三方，逐项最大差
    collections: list[CollectionCheck] = field(default_factory=list)
    reasons: tuple[str, ...] = ()
    error: str = ""

    @property
    def consistent(self) -> bool:
        return not self.error and not self.reasons


def check_recipe(recipe: dict, *, tol: float = DEFAULT_TOL,
                 n_gap_tol: float = N_GAP_TOL) -> CheckResult:
    """校验一份配方（`recipe_ids.fetch_recipe` 的返回结构）。纯函数，可离线测。"""
    size = int(recipe.get("contract_size") or 10)
    inputs = recipe.get("inputs") or []
    outputs = recipe.get("outputs") or []
    detail_id = int(recipe.get("_id") or recipe.get("detail_id") or 0)
    title = str(recipe.get("recipe") or recipe.get("display_title") or "")

    if not inputs or not outputs or size <= 0:
        return CheckResult(detail_id=detail_id, title=title, contract_size=size,
                           p_total=0.0, max_prob_diff=0.0,
                           error="缺 inputs/outputs，无法校验")

    # ① 材料按收藏品计数（k_c）
    k_by_coll: Counter[str] = Counter()
    for it in inputs:
        k_by_coll[str(it.get("collection") or "")] += int(it.get("count") or 0)

    # ② 产物按收藏品分组
    out_by_coll: dict[str, list[float]] = defaultdict(list)
    for o in outputs:
        out_by_coll[str(o.get("collection") or "")].append(
            float(o.get("probability") or 0.0))

    checks: list[CollectionCheck] = []
    reasons: list[str] = []
    diffs: list[float] = []

    for coll, probs in sorted(out_by_coll.items(), key=lambda kv: -len(kv[1])):
        k = int(k_by_coll.get(coll, 0))
        n_obs = len(probs)
        p_sum = sum(probs)
        shared = k / size
        p_typ = (p_sum / n_obs) if n_obs else 0.0
        n_implied = (shared / p_typ) if p_typ > 0 else float("inf")
        uniform = (max(probs) - min(probs)) <= tol
        share_ok = abs(p_sum - shared) <= tol
        n_ok = abs(n_implied - n_obs) <= n_gap_tol

        # 按定义逐项重算这一收藏品里每件产物的概率
        predicted = (shared / n_obs) if n_obs else 0.0
        diffs.extend(abs(p - predicted) for p in probs)

        checks.append(CollectionCheck(
            collection=coll, k=k, n_observed=n_obs, p_sum=p_sum, shared=shared,
            n_implied=n_implied, uniform=uniform, share_ok=share_ok, n_ok=n_ok))
        if k == 0:
            reasons.append(f"[{coll}] 产物来自一个没有材料的收藏品")
        if not uniform:
            reasons.append(f"[{coll}] 收藏品内概率不等（{min(probs):.5f}~{max(probs):.5f}）")
        if not share_ok:
            reasons.append(f"[{coll}] 概率之和 {p_sum:.5f} ≠ k/N {shared:.5f}")
        if not n_ok:
            reasons.append(f"[{coll}] 反推池 {n_implied:.3f} ≠ 实际列出 {n_obs} 件")

    p_total = sum(p for probs in out_by_coll.values() for p in probs)
    if abs(p_total - 1.0) > max(tol, 1e-3):
        reasons.append(f"ΣP = {p_total:.5f}，不等于 1")

    missing = set(k_by_coll) - set(out_by_coll)
    for coll in sorted(missing):
        if coll:
            reasons.append(f"[{coll}] 有材料但产物表里一件都没有")

    return CheckResult(
        detail_id=detail_id, title=title, contract_size=size, p_total=p_total,
        max_prob_diff=max(diffs, default=0.0), collections=checks,
        reasons=tuple(reasons))


def _one_line(r: CheckResult) -> str:
    if r.error:
        return f"  跳过 {r.detail_id}：{r.error}"
    mark = "一致" if r.consistent else "不一致"
    colls = "、".join(f"{c.collection}(k={c.k} n={c.n_observed})"
                     for c in r.collections[:3])
    tail = "" if r.consistent else "  ← " + "；".join(r.reasons[:2])
    return (f"  {r.detail_id:>7}  {mark}  ΣP={r.p_total:.5f}  "
            f"ΔP≤{r.max_prob_diff:.2e}  {colls}{tail}")


def main() -> int:
    ap = argparse.ArgumentParser(description="用真实配方校验概率模型")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--top", type=int, metavar="N", help="取当前列表前 N 份配方")
    src.add_argument("--recipe", type=int, help="只校验这一份（detail_id）")
    ap.add_argument("--sort-by", default="roi", help="列表排序字段（默认 roi）")
    ap.add_argument("--json", type=Path, default=None, help="把结果写到文件")
    ap.add_argument("--save-baseline", type=Path, default=None,
                    help="把反推出来的池大小存成验收基准（可反复追加）")
    ap.add_argument("--tol", type=float, default=DEFAULT_TOL)
    args = ap.parse_args()

    results: list[CheckResult] = []
    rows_used: list[dict | None] = []
    if args.recipe:
        try:
            rec = recipe_ids.fetch_recipe(args.recipe)
        except SystemExit as e:
            raise SystemExit(f"拉配方失败：{e}") from None
        rec["_id"] = args.recipe
        results.append(check_recipe(rec, tol=args.tol))
        rows_used.append(None)
    else:
        rows, version = recipe_ids.list_recipes(args.top, sort_by=args.sort_by)
        print(f"取到 {len(rows)} 份候选（版本 {version}），逐份拉详情并校验 ……", flush=True)
        for i, row in enumerate(rows, 1):
            rid = int(row["detail_id"])
            try:
                rec = recipe_ids.fetch_recipe(rid, version=version)
            except SystemExit as e:
                results.append(CheckResult(detail_id=rid, title="", contract_size=0,
                                           p_total=0.0, max_prob_diff=0.0,
                                           error=str(e).splitlines()[0][:60]))
                rows_used.append(row)
                continue
            rec["_id"] = rid
            results.append(check_recipe(rec, tol=args.tol))
            rows_used.append(row)
            if i % 10 == 0:
                print(f"  … {i}/{len(rows)}", flush=True)

    print()
    print("逐份结果：")
    for r in results:
        print(_one_line(r))

    ok = [r for r in results if r.consistent]
    bad = [r for r in results if not r.consistent and not r.error]
    err = [r for r in results if r.error]
    print()
    print(f"合计 {len(results)} 份：一致 {len(ok)}、不一致 {len(bad)}、拉不到 {len(err)}")
    if ok:
        worst = max((r.max_prob_diff for r in ok), default=0.0)
        print(f"一致的那批里，按定义重算与第三方概率的最大差 = {worst:.2e}")
    if bad:
        print()
        print("不一致的原因（前 10 条）：")
        for r in bad[:10]:
            print(f"  {r.detail_id}：{'；'.join(r.reasons[:3])}")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(
            {"ok": len(ok), "bad": len(bad), "error": len(err),
             "results": [asdict(r) for r in results]},
            ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {args.json}")

    if args.save_baseline:
        _save_baseline(args.save_baseline, results, rows_used)
    return 0 if not bad else 1


def _save_baseline(path: Path, results: list[CheckResult],
                   rows_used: list[dict | None]) -> None:
    """把"反推出的池大小"存成基准文件，供以后验收本地池索引。

    为什么值得存：今天的校验证明的是**公式正确**；等本地把
    `(收藏品, 稀有度) → 物品列表` 的池建起来之后，要拿同一批数字去对。
    不留下来，就只能在需要的时候重新取一次数。
    """
    import datetime as dt

    base: dict = {}
    if path.is_file():
        base = json.loads(path.read_text(encoding="utf-8"))
    today = dt.date.today().isoformat()
    added = 0
    for r, row in zip(results, rows_used):
        if not r.consistent:
            continue
        rarity_id = str((row or {}).get("rarity_id") or "unknown")
        for c in r.collections:
            entry = base.setdefault(c.collection, {})
            slot = entry.setdefault(rarity_id, {})
            n_c = round(c.n_implied)
            if slot.get("n_c") not in (None, n_c):
                slot["conflict"] = sorted({slot.get("n_c"), n_c})
            slot.update({"n_c": n_c, "n_observed": c.n_observed,
                         "verified_at": today, "detail_id": r.detail_id})
            added += 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(base, ensure_ascii=False, indent=2, sort_keys=True),
                    encoding="utf-8")
    print(f"已写入基准 {path}（{len(base)} 个收藏品，本次更新 {added} 条）")


if __name__ == "__main__":
    sys.exit(main())
