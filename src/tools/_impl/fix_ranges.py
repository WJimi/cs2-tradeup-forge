#!/usr/bin/env python3
r"""区间校正：把每件物品的"皮肤整款区间"写进数据集（重构方案 §4.6 的落地）。

为什么必须做这件事（两条都是实测结论，不是推测）：

1. **归一化用的是皮肤整款区间**，不是磨损档位区间 —— 用真实汰换判定过
   （整款口径预测与实测差 1.5e-9，档位口径差 0.034）。而 CSQAQ 的 `info/good`
   给的是**档位区间**，所以必须用"同款各档位变体取并集"重建；
2. **纪念品的区间数据失真** —— MAC-10 | 赭色大马士革 普通版是 [0, 0.6]，
   纪念品版 CSQAQ 报 [0, 1.0]，而两单真实汰换反推出来的有效上界都是 ≈0.60。
   所以重建整款区间时**只用同款普通版**的变体。

输出两份文件（`datasets.load_dataset` 会自动套用）：

* `data/float_ranges.json`   item_id → `[lo, hi]`（**整款区间**）
* `data/range_sources.json`  item_id → `{source, trusted}` —— 标明这个区间是怎么来的、
  可不可信。**缺普通版数据时标 distrust，不许当真**（§0 原则 20）。

用法（默认只处理采购清单里出现过的皮肤，快且够用）：

    python src\tools\_impl\fix_ranges.py
    python src\tools\_impl\fix_ranges.py --skin "MAC-10（纪念品） | 赭色大马士革 (略有磨损)"
    python src\tools\_impl\fix_ranges.py --offline        # 只用缓存，不联网
    python src\tools\_impl\fix_ranges.py --dry-run        # 只看会改哪些，不写文件
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_PKG = Path(__file__).resolve().parents[2]                # tools/_impl/ → src/
_ROOT = _PKG.parent
if str(_PKG) not in sys.path:
    sys.path.insert(0, str(_PKG))

from adapters.csqaq import CsqaqClient                    # noqa: E402
from catalog.resolve import NameResolver                  # noqa: E402
from store.ledger_md import read_all_lists, split_wear_suffix   # noqa: E402
from catalog.names import (                              # noqa: E402
    core_parts,
    is_souvenir,
    search_name,
    souvenir_alias,
)

DATA = _PKG / "data"
CACHE_PATH = _ROOT / "tmp" / "csqaq_cache.json"
CATALOG_PATH = DATA / "catalog.json"
CONTAINERS_PATH = DATA / "containers.json"
POOLS_PATH = DATA / "pools.json"
RANGES_PATH = DATA / "float_ranges.json"
SOURCES_PATH = DATA / "range_sources.json"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _load_list(path: Path) -> list:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else []


def _atomic_write(path: Path, text: str) -> None:
    """先写临时文件再 `os.replace` 原子替换：避免后台长跑落盘那半秒被别的进程读到半截 JSON。"""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def sync_catalog_from_cache(catalog: list[dict], cache: dict,
                            ranges: dict, sources: dict) -> tuple[int, int, int]:
    """把 `csqaq_cache.json` 里已有的 search/good 记录回写到 `catalog.json`，
    并从普通版 5 档变体重建整款区间、扩散到 `catalog.json` 同一皮肤的所有档位变体。

    返回 `(补齐 market_hash_name 数, 补齐 buff_id 数, 扩散整款区间数)`。
    """
    search_by_id: dict[int, dict] = {}
    good_by_id: dict[int, dict] = {}
    for k, v in cache.items():
        if k.startswith("search:") and isinstance(v, list):
            for row in v:
                if isinstance(row, dict) and row.get("id") is not None:
                    search_by_id[int(row["id"])] = row
        elif k.startswith("good:") and isinstance(v, dict) and v.get("id") is not None:
            good_by_id[int(v["id"])] = v

    n_mhn = n_buff = 0
    by_finish: dict[tuple[str, str], list[dict]] = {}
    plain_by_finish: dict[tuple[str, str], list[dict]] = {}
    for r in catalog:
        iid = r.get("item_id")
        if iid is None:
            continue
        iid = int(iid)
        s = search_by_id.get(iid)
        g = good_by_id.get(iid)
        if s:
            if not r.get("market_hash_name") and s.get("market_hash_name"):
                r["market_hash_name"] = s["market_hash_name"]
                n_mhn += 1
            if s.get("name") and "(" in str(s.get("name")):
                r["cn_name"] = s["name"]
        if g:
            if not r.get("market_hash_name") and g.get("market_hash_name"):
                r["market_hash_name"] = g["market_hash_name"]
                n_mhn += 1
            if g.get("name") and "(" in str(g.get("name")):
                r["cn_name"] = g["name"]
            if g.get("exterior_localized_name"):
                r["exterior"] = g["exterior_localized_name"]
            if g.get("min_float") is not None:
                r["min_float"] = g["min_float"]
            if g.get("max_float") is not None:
                r["max_float"] = g["max_float"]
            if g.get("def_index") is not None:
                r["def_index"] = g["def_index"]
            if g.get("paint_index") is not None:
                r["paint_index"] = g["paint_index"]
            if g.get("type_localized_name"):
                r["type"] = g["type_localized_name"]
            if g.get("group_hash_name"):
                r["group_hash_name"] = g["group_hash_name"]
            ids = r.setdefault("ids", {})
            if g.get("buff_id") is not None and not ids.get("buff"):
                ids["buff"] = g["buff_id"]
                n_buff += 1
            for k_src, k_dst in (("yyyp_id", "yyyp"), ("steam_id", "steam"),
                                 ("c5_id", "c5"), ("igxe_id", "igxe"),
                                 ("eco_id", "eco"), ("eco_sku_id", "eco_sku")):
                if g.get(k_src) is not None and not ids.get(k_dst):
                    ids[k_dst] = g[k_src]

        q = str(r.get("quality") or "").strip()
        if not q.startswith("★"):
            base, _ = split_wear_suffix(str(r.get("short_name") or r.get("cn_name") or ""))
            w, f, sv = core_parts(base)
            if w and f:
                by_finish.setdefault((w, f), []).append(r)
                if q == "普通" and not sv:
                    plain_by_finish.setdefault((w, f), []).append(r)

    n_prop = 0
    for (w, f), rows in by_finish.items():
        known_rng = None
        known_src = None
        for r in rows:
            sid = str(r["item_id"])
            if sid in ranges and (sources.get(sid) or {}).get("trusted"):
                known_rng = ranges[sid]
                known_src = sources[sid]
                break
        # 若该皮肤的普通版全部变体都已在 good:<id> 缓存里，直接用普通版并集算出整款区间
        if known_rng is None:
            p_rows = plain_by_finish.get((w, f)) or []
            if p_rows and all(int(pr["item_id"]) in good_by_id for pr in p_rows):
                los, his = [], []
                for pr in p_rows:
                    g = good_by_id[int(pr["item_id"])]
                    mn, mx = g.get("min_float"), g.get("max_float")
                    if mn is not None and mx is not None and float(mx) > float(mn):
                        los.append(float(mn))
                        his.append(float(mx))
                if len(los) == len(p_rows) and los:
                    known_rng = [min(los), max(his)]
                    known_src = {"source": "普通版并集", "trusted": True,
                                 "finish": f"{w} | {f}"}
        if known_rng:
            for r in rows:
                sid = str(r["item_id"])
                tier = split_wear_suffix(str(r.get("cn_name") or ""))[1]
                if sid not in ranges and tier:
                    ranges[sid] = list(known_rng)
                    sources[sid] = {
                        "source": (known_src or {}).get("source", "普通版并集"),
                        "trusted": True,
                        "finish": (known_src or {}).get("finish", f"{w} | {f}"),
                        "tier": tier,
                    }
                    n_prop += 1
    return n_mhn, n_buff, n_prop


def skins_in_containers(container_ids: list[int] | None = None) -> list[str]:
    """从 `containers.json` + `pools.json` 取出权威武器收藏品里的全部普通武器皮肤名。"""
    containers = _load(CONTAINERS_PATH)
    pools = _load(POOLS_PATH)
    catalog = _load_list(CATALOG_PATH)
    by_id = {int(r["item_id"]): r for r in catalog if r.get("item_id") is not None}

    if container_ids:
        target_cids = [str(c) for c in container_ids if str(c) in pools]
    else:
        target_cids = [
            cid for cid in sorted(pools.keys(), key=int)
            if (containers.get(cid) or {}).get("container_type")
            in ("weapon_case", "map_collection")
        ]
    seen: dict[tuple[str, str], str] = {}
    for cid in target_cids:
        for _rarity, ids in (pools.get(cid) or {}).items():
            for iid in ids:
                r = by_id.get(int(iid))
                if not r:
                    continue
                q = str(r.get("quality") or "").strip()
                if q.startswith("★"):
                    continue
                raw = str(r.get("short_name") or r.get("cn_name") or "")
                base, _tier = split_wear_suffix(raw)
                plain = search_name(base)
                w, f, _sv = core_parts(plain)
                if w and f:
                    seen.setdefault((w, f), plain)
    return list(seen.values())


def skins_in_lists(lists_dir: Path) -> list[str]:
    """采购清单里出现过的皮肤 —— **材料与产出两端都要**。

    只扫材料行会漏掉"只作为候选产出出现"的皮肤（例如实际产出的那两件），
    而磨损投影的目标侧同样需要它的区间。
    """
    seen: dict[tuple[str, str], str] = {}
    for pl in read_all_lists(lists_dir):
        for m in pl.materials:
            finish, tier = split_wear_suffix(m.cn)
            seen.setdefault((finish, tier), m.cn)
        for o in pl.outcomes:                       # 「可能产出」表
            finish, tier = split_wear_suffix(o.cn)
            seen.setdefault((finish, tier), o.cn)
        if pl.output:                               # 已回填的实际产出
            finish, tier = split_wear_suffix(pl.output)
            seen.setdefault((finish, tier), pl.output)
    return sorted(seen.values())


def main() -> int:
    ap = argparse.ArgumentParser(description="把皮肤整款区间与跨源 ID 写进数据集")
    ap.add_argument("--skin", action="append", default=None,
                    help="只处理这些名字（可多次）。不给就处理采购清单里出现过的全部皮肤")
    ap.add_argument("--all-collections", action="store_true",
                    help="处理全部 91 个权威武器箱/地图收藏品的皮肤（长跑，可随时中断续跑）")
    ap.add_argument("--container-ids", default=None,
                    help="只处理指定容器 ID（逗号分隔，如 479,480,481,133）里的全部皮肤")
    ap.add_argument("--limit", type=int, default=0,
                    help="最多处理多少款尚未固化可信区间的皮肤（0 = 不限）")
    ap.add_argument("--lists", type=Path, default=_ROOT / "lists")
    ap.add_argument("--offline", action="store_true", help="不联网，只用缓存")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不写文件")
    ap.add_argument("--flush-every", type=int, default=10,
                    help="每处理多少款就把缓存与结果落盘一次（默认 10；长跑可中断续跑）")
    ap.add_argument("--cache-only", action="store_true",
                    help="后台长跑模式：中途只写 csqaq_cache.json（git 忽略文件），不改写 catalog.json 等跟踪文件，与前台开发零冲突")
    ap.add_argument("--sync", action="store_true",
                    help="纯离线秒级同步：把 csqaq_cache.json 已抓到的数据一次性刷进 catalog.json / float_ranges.json")
    ap.add_argument("--interval", type=float, default=2.5)
    args = ap.parse_args()

    cache = _load(CACHE_PATH)
    catalog = _load_list(CATALOG_PATH)
    ranges = _load(RANGES_PATH)
    sources = _load(SOURCES_PATH)

    if args.sync:
        n_mhn, n_buff, n_prop = sync_catalog_from_cache(catalog, cache, ranges, sources)
        _atomic_write(RANGES_PATH, json.dumps(ranges, sort_keys=True))
        _atomic_write(SOURCES_PATH, json.dumps(sources, ensure_ascii=False,
                                               sort_keys=True, indent=1))
        if catalog:
            _atomic_write(CATALOG_PATH, json.dumps(catalog, ensure_ascii=False))
        print(f"离线同步完成：新增英文名 {n_mhn} 条、buff_id {n_buff} 条、整款区间 {n_prop} 条"
              f"（当前总计区间 {len(ranges)} 条）")
        return 0

    if args.skin:
        names = args.skin
    elif args.container_ids:
        cids = [int(x) for x in str(args.container_ids).replace("，", ",").split(",") if x.strip()]
        names = skins_in_containers(cids)
    elif args.all_collections:
        names = skins_in_containers(None)
    else:
        names = skins_in_lists(args.lists)

    # 先把 cache 里已有的记录同步进 catalog / ranges（离线也能立刻获益）
    sync_catalog_from_cache(catalog, cache, ranges, sources)

    if args.limit and args.limit > 0:
        # 过滤掉已经有 trusted 整款区间的皮肤，只跑还没固化的前 limit 款
        trusted_finishes = {
            core_parts(str(v.get("finish") or ""))[:2]
            for v in sources.values()
            if isinstance(v, dict) and v.get("trusted")
        }
        todo = [n for n in names if core_parts(search_name(n))[:2] not in trusted_finishes]
        print(f"候选皮肤 {len(names)} 款，其中未固化 {len(todo)} 款，本轮取前 {args.limit} 款")
        names = todo[:args.limit]
    else:
        if not names:
            raise SystemExit("没有待处理的皮肤")
        print(f"待校正皮肤 {len(names)} 款")

    client = None if args.offline else CsqaqClient(interval=args.interval, log=print)
    dirty = [False]

    def search(text: str) -> list[dict]:
        key = f"search:{text}"
        if key in cache:
            return cache[key]
        if client is None:
            return []
        rows = client.search_good_id(text)
        cache[key] = rows
        dirty[0] = True
        return rows

    def info(good_id: int) -> dict:
        key = f"good:{good_id}"
        cached = cache.get(key)
        if isinstance(cached, dict) and cached.get("id") is not None:
            return cached
        if client is None:
            return {}
        data = client.good_info(good_id)
        if isinstance(data, dict) and data.get("id") is not None:
            cache[key] = data
            dirty[0] = True
        return data or {}

    resolver = NameResolver(search, info)

    def flush(*, final: bool = False) -> None:
        """把缓存与已算出的区间、以及同步后的 catalog.json 原子落盘。

        `--cache-only` 时中途只写 `csqaq_cache.json`（git 忽略文件），
        避免与另一个终端的代码编辑或 git 操作产生文件冲突；跑完时仍会同步落盘。
        """
        if args.dry_run:
            return
        DATA.mkdir(parents=True, exist_ok=True)
        if dirty[0]:
            _atomic_write(CACHE_PATH, json.dumps(cache, ensure_ascii=False, sort_keys=True))
            dirty[0] = False
        if args.cache_only and not final:
            return
        sync_catalog_from_cache(catalog, cache, ranges, sources)
        _atomic_write(RANGES_PATH, json.dumps(ranges, sort_keys=True))
        _atomic_write(SOURCES_PATH, json.dumps(sources, ensure_ascii=False,
                                               sort_keys=True, indent=1))
        if catalog:
            _atomic_write(CATALOG_PATH, json.dumps(catalog, ensure_ascii=False))

    ok = untrusted = nodata = 0
    # 预先按 (weapon, finish) 建 catalog 普通版与纪念品版的 item_id 索引：
    # 这样在 `catalog.json` 里本来就有的皮肤，直接按 `good_info(iid)` 查，
    # 不需要每次再发 1~3 次 `search_good_id` 模糊搜索。
    plain_ids_by_wf: dict[tuple[str, str], list[int]] = {}
    all_ids_by_wf: dict[tuple[str, str], list[int]] = {}
    for r in catalog:
        iid = r.get("item_id")
        if iid is None:
            continue
        q = str(r.get("quality") or "").strip()
        if q.startswith("★"):
            continue
        raw = str(r.get("short_name") or r.get("cn_name") or "")
        if "|" not in raw:
            continue
        base, _ = split_wear_suffix(raw)
        w, f, sv = core_parts(base)
        if not (w and f):
            continue
        all_ids_by_wf.setdefault((w, f), []).append(int(iid))
        if q == "普通" and not sv:
            plain_ids_by_wf.setdefault((w, f), []).append(int(iid))

    for i, name in enumerate(names, 1):
        base, _ = split_wear_suffix(name)
        w, f, _sv = core_parts(search_name(base))
        cat_plain_ids = plain_ids_by_wf.get((w, f)) or []
        if cat_plain_ids:
            # 直接按 catalog 已知的普通版 item_id 拉详情，省掉 search_good_id 调用
            los: list[float] = []
            his: list[float] = []
            fetched_all = True
            for iid in cat_plain_ids:
                g = info(iid)
                mn, mx = g.get("min_float"), g.get("max_float")
                if mn is not None and mx is not None and float(mx) > float(mn):
                    los.append(float(mn))
                    his.append(float(mx))
                else:
                    fetched_all = False
            if fetched_all and los and his:
                fr = (min(los), max(his))
                trusted = True
                src_label = "普通版并集"
                target_ids = sorted(set(all_ids_by_wf.get((w, f)) or cat_plain_ids))
                for iid in target_ids:
                    # 游戏 wear_remap 是权威值，不能被 CSQAQ 并集覆盖
                    if str((sources.get(str(iid)) or {}).get("source", "")).startswith("游戏"):
                        continue
                    g = cache.get(f"good:{iid}") or {}
                    tier = split_wear_suffix(str(g.get("name") or ""))[1]
                    if not tier:
                        continue
                    ranges[str(iid)] = [fr[0], fr[1]]
                    sources[str(iid)] = {"source": src_label, "trusted": True,
                                         "finish": f"{w} | {f}", "tier": tier}
                ok += 1
                print(f"  {i:>3}/{len(names)} {name}　整款区间 [{fr[0]}, {fr[1]}]"
                      f"　来源 {src_label}　覆盖 {len(target_ids)} 个变体", flush=True)
                if args.flush_every and i % args.flush_every == 0:
                    flush()
                continue

        rs = resolver.resolve(name, with_reference=True)
        fr = rs.finish_range
        if fr is None:
            nodata += 1
            print(f"  ! {name}：拿不到区间（{rs.note or '搜不到变体'}）")
            continue
        trusted = rs.range_trusted
        # 同款两种属性、**全部档位**都写上整款区间：
        # 游戏对普通与纪念品用的是同一套皮肤区间，所以一次校正要把两边都覆盖，
        # 将来任何一件拿来当材料或当目标都能直接查到可信区间。
        plain = search_name(rs.finish)
        variants = resolver.variants_of(plain, souvenir=False)
        # 模糊搜索把「（纪念品）」当筛选条件，所以两种写法都要搜
        for q in {souvenir_alias(plain), rs.finish if is_souvenir(rs.finish) else ""}:
            if q:
                variants += resolver.variants_of(q, souvenir=True)
        allv = variants
        uniq = {v.good_id: v for v in allv}
        allv = list(uniq.values())
        if trusted:
            ok += 1
        else:
            untrusted += 1
        for v in allv:
            if str((sources.get(str(v.good_id)) or {}).get("source", "")).startswith("游戏"):
                continue                     # 权威值优先，别被并集覆盖
            ranges[str(v.good_id)] = [fr[0], fr[1]]
            sources[str(v.good_id)] = {"source": rs.range_source, "trusted": trusted,
                                      "finish": rs.finish, "tier": v.wear_tier}
        flag = "" if trusted else "  ← 区间不可信（缺普通版）"
        print(f"  {i:>3}/{len(names)} {name}　整款区间 [{fr[0]}, {fr[1]}]"
              f"　来源 {rs.range_source}　覆盖 {len(allv)} 个变体{flag}", flush=True)
        if args.flush_every and i % args.flush_every == 0:
            flush()

    flush(final=True)

    print()
    print(f"可信 {ok} 款 ｜ 不可信 {untrusted} 款 ｜ 拿不到数据 {nodata} 款")
    print(f"覆盖物品 {len(ranges)} 件 → {'(dry-run，未写)' if args.dry_run else RANGES_PATH.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
