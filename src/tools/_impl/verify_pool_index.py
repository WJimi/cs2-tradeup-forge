#!/usr/bin/env python3
r"""用真实配方验收**我们自己的池索引**，并顺手产出跨源收藏品映射。

这是"本地算概率"通路上的关键一步。之前 `check_probability_model.py` 只能证明
**公式**对；这一步证明的是**我们的池数据**对 —— 也就是本地算出来的 `n_c`
与真实配方反推出来的 `n_c` 是否一致。

做法（只用我们已有的数据 + 公开接口，不需要人工维护映射表）：

1. 取一份 cs2up 配方，看它的材料（`market_hash_name` 是英文，可与 CSQAQ 直连）；
2. 逐个材料查 CSQAQ：`search(market_hash_name)` → good id → `info/good` 的
   `container` 字段给出**这件材料属于哪些收藏品/武器箱（带站内 id）**；
3. 于是 cs2up 的英文收藏品名 ↔ **我们的容器 id** 自动对上了（同一收藏品的材料
   会一致地落到同一个容器 id）—— 这份映射就是之前卡住的"跨源同一化"；
4. 用该容器 id + 材料稀有度查**我们自己的池**，得到 `n_c_我们`；
5. 用 cs2up 报的概率反推 `n_c_他们 = (k_c / N) / P(o)`，逐收藏品对照。

三种结果都有用：

* 一致 → 池索引可用了，本地概率可以替代第三方；
* 不一致 → 我们的池缺件（多半是那件材料所属收藏品没抓全）；
* 查不到池 → 直接列出**要补抓哪些容器**，只补这些就够（省一次全量抓取）。

用法：

    python src\tools\_impl\verify_pool_index.py --top 5
    python src\tools\_impl\verify_pool_index.py --recipe 38445
    python src\tools\_impl\verify_pool_index.py --top 5 --offline
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

_PKG = Path(__file__).resolve().parents[2]                # tools/_impl/ → src/
_SRC = _PKG
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from adapters import recipe_ids                                                # noqa: E402
from adapters.csqaq import CsqaqClient                 # noqa: E402
from catalog.datasets import load_dataset              # noqa: E402
from catalog.pools import Pools                        # noqa: E402
from domain.enums import parse_rarity                  # noqa: E402

DATA = _PKG / "data"
CACHE_PATH = _PKG.parent / "tmp" / "csqaq_cache.json"
MAP_PATH = DATA / "collection_map.json"
TOL = 0.02            # n_c 反推值的容差（概率是四舍五入到小数后几位的）

# 十合一的可输入档位（消费级 ~ 保密级）。扩容验收要**跨档位**取样：
# 只验一个档位，得到的是"这一档能用"，不是"本地概率能用"。
RARITY_IDS = ("rarity_common_weapon", "rarity_uncommon_weapon", "rarity_rare_weapon",
              "rarity_mythical_weapon", "rarity_legendary_weapon")


@dataclass
class CollectionRow:
    """一个收藏品在这一次验收里的账。"""

    ext_name: str                 # cs2up 的收藏品名（英文）
    container_id: int | None      # 我们对上的容器 id
    k: int                        # 该收藏品的材料件数
    n_ours: int | None            # 我们的池大小
    n_theirs: float | None        # 由 cs2up 概率反推
    ok: bool = False


@dataclass
class RecipeReport:
    detail_id: int
    title: str
    rarity: str
    contract_size: int
    rows: list[CollectionRow] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)      # 查不到 CSQAQ 物品的材料
    missing_pools: list[int] = field(default_factory=list)   # 有 id 但我们没抓池
    error: str = ""

    @property
    def verified(self) -> bool:
        return bool(self.rows) and all(r.ok for r in self.rows)


class Cache:
    """与其它工具共用同一份 csqaq_cache.json（格式一致）。"""

    def __init__(self, path: Path, client: CsqaqClient | None, offline: bool):
        self.path = path
        self.client = client
        self.offline = offline
        self.data: dict = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        self.dirty = False

    def _get(self, key: str, fetch):
        if key in self.data:
            return self.data[key]
        if self.offline or self.client is None:
            return None
        val = fetch()
        self.data[key] = val
        self.dirty = True
        return val

    def search(self, text: str, *, page: int = 1) -> list[dict]:
        # 第 1 页沿用原来的键（与既有缓存兼容），翻页用带页码的键
        key = f"search:{text}" if page <= 1 else f"search:{text}:p{page}"
        client = self.client
        if client is None:
            return []
        return self._get(
            key, lambda: client.search_good_id(text, page_index=page)) or []

    def good(self, good_id: int) -> dict:
        client = self.client
        if client is None:
            return {}
        return self._get(f"good:{good_id}", lambda: client.good(good_id)) or {}

    def prices(self, names: list[str]) -> dict:
        """按 `market_hash_name` 批量查价（键里带上名字集合，同一次查询复用）。"""
        names = sorted(n for n in names if n)
        if not names:
            return {}
        key = "prices:" + "|".join(names)
        client = self.client
        if client is None:
            return {}
        return self._get(key, lambda: client.price_batch(names)) or {}

    def save(self) -> None:
        if self.dirty:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, ensure_ascii=False,
                                            sort_keys=True), encoding="utf-8")
            self.dirty = False


def pick_good(rows: list[dict], market_hash_name: str) -> int | None:
    """从搜索结果里挑出与 market_hash_name 完全一致的那一个。"""
    for row in rows:
        if str(row.get("market_hash_name") or "") == market_hash_name:
            return int(row["id"])
    return None


def find_good(cache: "Cache", market_hash_name: str, text: str,
              *, pages: int = 3) -> int | None:
    """按英文名找站内物品，**单页命中不了就翻页**。

    为什么需要：搜索接口单页条数有限，长收藏品的材料常常不在首页结果里
    （实测 `The Boreal Collection` 消费级、`The Harlequin Collection` 工业级
    各有一例解析不到 → 本地算不出概率，只能退回第三方）。
    翻页只在首页没命中时才发生，所以绝大多数材料的开销不变。
    """
    for page in range(1, max(1, pages) + 1):
        gid = pick_good(cache.search(text, page=page), market_hash_name)
        if gid is not None:
            return gid
    return None


def fetch_recipe_cached(rid: int, version: str, cache: "Cache") -> dict | None:
    """拉配方详情并缓存 —— 重跑就不用再联网了（验收经常要跑好几轮）。"""
    key = f"recipe:{rid}:{version}"
    if key in cache.data:
        return cache.data[key]
    try:
        rec = recipe_ids.fetch_recipe(rid, version=version)
    except SystemExit as e:
        print(f"  跳过 {rid}：{str(e).splitlines()[0][:60]}")
        return None
    rec["_id"] = rid
    cache.data[key] = rec
    cache.dirty = True
    cache.save()                    # 立刻落盘：长跑中断也不丢已抓数据
    return rec


_CATALOG_CONTAINERS: dict[int, list[int]] | None = None


def _catalog_containers() -> dict[int, list[int]]:
    """`item_id → 它出现在哪些容器里` —— **来自我们自己的目录数据**。

    为什么不靠接口：实测 382 条 `info/good` 里有 **354 条没有 `container` 字段**
    （接口只对部分物品返回它）。而我们在抓"容器里有什么"的时候，
    天然就记下了每件物品属于哪个容器（`catalog.json` 的 `containers`），
    这份数据**反而更可靠**：只要那个容器抓过，就一定知道。
    """
    global _CATALOG_CONTAINERS
    if _CATALOG_CONTAINERS is None:
        from catalog.datasets import load_dataset

        _CATALOG_CONTAINERS = {i.item_id: list(i.container_ids)
                               for i in (load_dataset().items) if i.container_ids}
    return _CATALOG_CONTAINERS


def resolve_collections(recipe: dict, pools: Pools, cache: "Cache",
                        mat_rarity) -> tuple[dict[str, dict], list[str]]:
    """把一份配方的材料解析成"cs2up 收藏品名 → 我们的容器"。

    返回 `(每收藏品的解析结果, 查不到 CSQAQ 物品的材料)`，其中每项形如
    `{"container": id, "candidates": [id...], "has_pool": bool}`。

    抽出来给 `verify_pool_index` 与 `evaluate_recipe` 共用：
    "材料名 → 站内物品 → 所属容器"这套逻辑只该有一份。
    """
    by_ext: dict[str, Counter] = defaultdict(Counter)
    unresolved: list[str] = []
    for it in recipe.get("inputs") or []:
        ext = str(it.get("name") or "")
        cnt = int(it.get("count") or 0)
        coll = str(it.get("collection") or "")
        gid = find_good(cache, ext, ext)
        if gid is None:
            if ext and ext not in unresolved:
                unresolved.append(ext)
            continue
        # 优先用我们自己的目录数据；它对不上时才退回接口的 container 字段
        cids = _catalog_containers().get(int(gid)) or [
            int(c["id"]) for c in (cache.good(gid).get("container") or [])
            if c.get("id") is not None]
        for cid in cids:
            by_ext[coll][cid] += cnt

    out: dict[str, dict] = {}
    for coll, counter in by_ext.items():
        candidates = [cid for cid, _n in counter.most_common()]
        chosen, has_pool = (candidates[0] if candidates else None), False
        for cid in candidates:
            if pools.next_rarity_pool(cid, mat_rarity):
                chosen, has_pool = cid, True
                break
        out[coll] = {"container": chosen, "candidates": candidates,
                     "has_pool": has_pool}
    return out, unresolved


def analyse(recipe: dict, rarity_id: str, pools: Pools, cache: Cache,
            *, contract_size: int = 10) -> RecipeReport:
    rep = RecipeReport(detail_id=int(recipe.get("_id") or 0),
                       title=str(recipe.get("recipe") or ""),
                       rarity=rarity_id, contract_size=contract_size)
    mat_rarity = parse_rarity(rarity_id) or parse_rarity(
        str(recipe.get("rarity_id") or ""))
    if mat_rarity is None:
        rep.error = f"认不出材料稀有度（{rarity_id}）"
        return rep

    inputs = recipe.get("inputs") or []
    outputs = recipe.get("outputs") or []
    if not inputs or not outputs:
        rep.error = "配方缺 inputs/outputs"
        return rep

    # ① 材料 → 容器（与 evaluate_recipe 共用同一套解析）
    resolved, unresolved = resolve_collections(recipe, pools, cache, mat_rarity)
    rep.unresolved = unresolved
    k_by_ext: Counter[str] = Counter()
    for it in inputs:
        k_by_ext[str(it.get("collection") or "")] += int(it.get("count") or 0)

    # ② cs2up 的概率反推 n_c
    p_by_ext: dict[str, list[float]] = defaultdict(list)
    for o in outputs:
        p_by_ext[str(o.get("collection") or "")].append(
            float(o.get("probability") or 0.0))

    for ext_name, k in sorted(k_by_ext.items()):
        p_list = p_by_ext.get(ext_name) or []
        p_typ = (sum(p_list) / len(p_list)) if p_list else None
        n_theirs = ((k / contract_size) / p_typ) if p_typ else None

        info = resolved.get(ext_name) or {}
        chosen = info.get("container")
        n_ours = (len(pools.next_rarity_pool(chosen, mat_rarity))
                  if chosen is not None else None)
        if chosen is not None and not info.get("has_pool"):
            rep.missing_pools.append(chosen)
        ok = (n_ours is not None and n_theirs is not None
              and abs(n_ours - n_theirs) <= TOL)
        rep.rows.append(CollectionRow(ext_name=ext_name, container_id=chosen, k=k,
                                      n_ours=n_ours, n_theirs=n_theirs, ok=ok))
    cache.save()
    return rep


def main() -> int:
    ap = argparse.ArgumentParser(description="用真实配方验收池索引")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--top", type=int, metavar="N", help="取列表前 N 份配方")
    src.add_argument("--recipe", type=int, help="只验收这一份")
    src.add_argument("--per-rarity", type=int, metavar="N",
                     help="每个输入档位各取 N 份（扩容验收：跨档位覆盖）")
    ap.add_argument("--offline", action="store_true", help="只用缓存")
    ap.add_argument("--interval", type=float, default=2.5)
    args = ap.parse_args()

    ds = load_dataset()
    pools = Pools.from_items(ds.items)
    print(f"本地池：{pools.summary()}")
    client = None if args.offline else CsqaqClient(interval=args.interval, log=print)
    cache = Cache(CACHE_PATH, client, args.offline)

    reports: list[RecipeReport] = []
    if args.offline:
        # 离线：直接用缓存里的配方详情（配方列表接口也需要联网，所以不能用 --top/--per-rarity）
        cached = [(k.split(":")[1], v) for k, v in cache.data.items()
                  if k.startswith("recipe:")]
        print(f"离线模式：用缓存里的 {len(cached)} 份配方复算")
        for _rid, rec in cached:
            reports.append(analyse(rec, str(rec.get("rarity_id") or ""), pools, cache))
    elif args.recipe:
        rec = recipe_ids.fetch_recipe(args.recipe)
        rec["_id"] = args.recipe
        reports.append(analyse(rec, str(rec.get("rarity_id") or ""), pools, cache))
    elif args.per_rarity:
        seen: set[int] = set()
        for rid in RARITY_IDS:
            rows, version = recipe_ids.list_recipes(
                args.per_rarity, extra={"rarity": rid})
            print(f"  {rid}：取到 {len(rows)} 份")
            for row in rows:
                detail = int(row["detail_id"])
                if detail in seen:
                    continue
                seen.add(detail)
                rec = fetch_recipe_cached(detail, version, cache)
                if rec is None:
                    continue
                reports.append(analyse(rec, str(row.get("rarity_id") or rid),
                                       pools, cache))
    else:
        rows, version = recipe_ids.list_recipes(args.top)
        print(f"取到 {len(rows)} 份候选（版本 {version}）")
        for row in rows:
            rid = int(row["detail_id"])
            rec = fetch_recipe_cached(rid, version, cache)
            if rec is None:
                continue
            reports.append(analyse(rec, str(row.get("rarity_id") or ""), pools, cache))

    mapping: dict[str, list[int]] = {}
    print()
    for rep in reports:
        if rep.error:
            print(f"id {rep.detail_id}：{rep.error}")
            continue
        flag = "一致" if rep.verified else ("池缺" if rep.missing_pools else "不一致")
        print(f"id {rep.detail_id}　{flag}　{rep.title}")
        for r in rep.rows:
            if r.container_id is not None:
                mapping.setdefault(r.ext_name, [])
                if r.container_id not in mapping[r.ext_name]:
                    mapping[r.ext_name].append(r.container_id)
            mark = "✓" if r.ok else "✗"
            print(f"    {mark} {r.ext_name}（k={r.k}）　容器 {r.container_id}"
                  f"　n_c 我们={r.n_ours}　反推={None if r.n_theirs is None else round(r.n_theirs, 3)}")
        if rep.unresolved:
            print(f"    查不到 CSQAQ 物品的材料：{rep.unresolved}")
        if rep.missing_pools:
            print(f"    ⚠ 这些容器还没抓池，需补抓：{sorted(set(rep.missing_pools))}")

    if mapping and not args.offline:
        old = json.loads(MAP_PATH.read_text(encoding="utf-8")) if MAP_PATH.is_file() else {}
        for k, v in mapping.items():
            old[k] = sorted(set(old.get(k, [])) | set(v))
        MAP_PATH.write_text(json.dumps(old, ensure_ascii=False, indent=1, sort_keys=True),
                            encoding="utf-8")
        print(f"\n跨源收藏品映射已更新 → {MAP_PATH.name}（{len(old)} 条）")

    ok = sum(1 for r in reports if r.verified)
    print(f"\n合计 {len(reports)} 份：池索引验收通过 {ok} 份")

    # —— 覆盖表：哪些 (收藏品, 材料档位) 已经可以用本地概率 ——
    cover: dict[tuple[str, str], dict] = {}
    for rep in reports:
        for r in rep.rows:
            d = cover.setdefault((r.ext_name, rep.rarity),
                                 {"ok": 0, "bad": 0, "n_ours": r.n_ours,
                                  "n_theirs": r.n_theirs})
            d["ok" if r.ok else "bad"] += 1
    if cover:
        print("\n覆盖表（收藏品 ｜ 材料档位 ｜ n_c 我们/反推 ｜ 结论）：")
        for (coll, rar), d in sorted(cover.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            if not d["n_ours"]:
                verdict = "缺池（需补抓）"
            elif d["ok"] and not d["bad"]:
                verdict = "可用"
            else:
                verdict = "不一致"
            n_theirs = "—" if d["n_theirs"] is None else f"{d['n_theirs']:.1f}"
            print(f"  {coll[:38]:<38} {rar.replace('rarity_', '').replace('_weapon', ''):<12}"
                  f" {str(d['n_ours']):>4}/{n_theirs:<5} {verdict}（{d['ok']} 命中）")
    need = sorted({cid for rep in reports for cid in rep.missing_pools})
    if need:
        print(f"\n需补抓容器（补完用 --offline 重跑即可，配方详情已缓存）：{need}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
