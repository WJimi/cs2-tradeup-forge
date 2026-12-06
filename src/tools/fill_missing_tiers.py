#!/usr/bin/env python3
r"""补齐普通皮肤的**缺失档位行**（`catalog.json` 里少了某一档，实测落到那档时查不到价）。

为什么会有缺口：`container_detail` 偶尔不列某款皮肤的某个磨损档（2026-11 清点：
19 款普通皮肤各缺 1 档）。缺档的后果不是"少一条数据"，而是买完重算档位时
拿不到该档的 `market_hash_name` / `buff_id`，只能显示 `—`。

做法：按皮肤名去 CSQAQ 搜同款变体，命中缺失档位的那一条就取详情，
把行补进 `catalog.json` / `pools.json`，整款区间取游戏 `wear_remap`
（没有就沿用同款已有行的可信区间）。

用法（限速约 2.5 秒/次，19 款约 2 分钟）：

    python src\\tools\\fill_missing_tiers.py --dry-run
    python src\\tools\\fill_missing_tiers.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from adapters.csqaq import CsqaqClient                      # noqa: E402
from catalog.names import core_parts, weapon_matches        # noqa: E402
from services.local_search import incomplete_tiers          # noqa: E402
from store.ledger_md import split_wear_suffix               # noqa: E402

DATA = _SRC / "data"
CATALOG_PATH = DATA / "catalog.json"
POOLS_PATH = DATA / "pools.json"
CONTAINERS_PATH = DATA / "containers.json"
RANGES_PATH = DATA / "float_ranges.json"
SOURCES_PATH = DATA / "range_sources.json"
GAME_RANGES_PATH = DATA / "game_ranges.json"


def _load(path: Path, default):
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _atomic(path: Path, payload) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True)
                   if isinstance(payload, dict)
                   else json.dumps(payload, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(path)


def _same_skin(row_name: str, base: str) -> bool:
    got_w, got_f, _ = core_parts(str(row_name))
    want_w, want_f, _ = core_parts(base)
    return bool(want_f) and got_f == want_f and weapon_matches(want_w, got_w)


def main() -> int:
    ap = argparse.ArgumentParser(description="补齐普通皮肤缺失的档位行")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不写文件")
    ap.add_argument("--interval", type=float, default=2.5)
    ap.add_argument("--limit", type=int, default=0, help="本轮最多补几款")
    args = ap.parse_args()

    gaps = incomplete_tiers()
    if args.limit:
        gaps = gaps[:args.limit]
    if not gaps:
        print("没有缺失档位。")
        return 0
    print(f"待补 {len(gaps)} 款皮肤")

    catalog = _load(CATALOG_PATH, [])
    pools = _load(POOLS_PATH, {})
    ranges = _load(RANGES_PATH, {})
    sources = _load(SOURCES_PATH, {})
    game = _load(GAME_RANGES_PATH, {})
    by_id = {int(r["item_id"]): r for r in catalog if r.get("item_id") is not None}
    existing_ids = set(by_id)

    client = CsqaqClient(interval=args.interval, log=print)
    added = 0
    for i, (base, missing) in enumerate(gaps, 1):
        try:
            rows = client.search_good_id(base, page_size=50)
        except Exception as e:                        # noqa: BLE001
            print(f"  ! {base}：搜索失败 {type(e).__name__}")
            continue
        # 同一款皮肤在搜索结果里的各档位变体
        variants = []
        for row in rows:
            full = str(row.get("name") or "")
            _b, tier = split_wear_suffix(full)
            if tier in missing and _same_skin(full, base):
                variants.append((int(row["id"]), full, tier))
        if not variants:
            # CSQAQ 没有该档的商品（游戏里可能有这一档，但市场上没有可交易条目），
            # 补不了；程序在实测落到这一档时会显示「—（该档无在售）」，这是诚实结果。
            print(f"  · {base}：CSQAQ 无该档商品 {missing}（无法补，保留缺价）")
            continue
        for gid, full, tier in variants:
            if gid in existing_ids:
                continue
            try:
                data = client.good(gid)
            except Exception as e:                    # noqa: BLE001
                print(f"    ! {full}：详情失败 {type(e).__name__}")
                continue
            info = (data.get("goods_info") or {})
            cids = [int(c["id"]) for c in (data.get("container") or [])
                    if c.get("id") is not None]
            if not cids:
                # 搜不到归属就沿用同款已有行的收藏品
                cids = sorted({int(c) for r in catalog
                               if str(r.get("cn_name") or "").startswith(base)
                               for c in (r.get("containers") or [])})
            pi = info.get("paint_index")
            rng = game.get(str(pi)) if pi is not None else None
            if rng:
                lo, hi, src = float(rng["min"]), float(rng["max"]), "游戏 wear_remap（items_game）"
            else:
                # 没有游戏数据：沿用同款已有行的可信区间
                lo = hi = None
                src = ""
                for r in catalog:
                    if str(r.get("cn_name") or "").startswith(base):
                        sid = str(r["item_id"])
                        if sid in ranges and (sources.get(sid) or {}).get("trusted"):
                            lo, hi, src = *ranges[sid], (sources.get(sid) or {}).get("source", "")
                            break
                if lo is None:
                    print(f"    ! {full}：拿不到可信整款区间，跳过")
                    continue
            row = {
                "item_id": gid,
                "market_hash_name": info.get("market_hash_name") or "",
                "cn_name": info.get("name") or full,
                "short_name": base,
                "def_index": info.get("def_index"),
                "paint_index": pi,
                "min_float": info.get("min_float"),
                "max_float": info.get("max_float"),
                "rarity": info.get("rarity_localized_name") or "",
                "quality": info.get("quality_localized_name") or "普通",
                "exterior": info.get("exterior_localized_name"),
                "type": info.get("type_localized_name"),
                "group_hash_name": info.get("group_hash_name"),
                "ids": {"csqaq": gid, "buff": info.get("buff_id"),
                        "yyyp": info.get("yyyp_id"), "steam": info.get("steam_id"),
                        "c5": info.get("c5_id"), "igxe": info.get("igxe_id"),
                        "eco": info.get("eco_id"), "eco_sku": info.get("eco_sku_id")},
                "containers": cids,
            }
            catalog.append(row)
            existing_ids.add(gid)
            ranges[str(gid)] = [lo, hi]
            sources[str(gid)] = {"source": src, "trusted": True,
                                 "finish": base, "tier": tier,
                                 "paint_index": pi}
            for cid in cids:
                per = pools.setdefault(str(cid), {})
                bucket = per.setdefault(str(row["rarity"]), [])
                if gid not in bucket:
                    bucket.append(gid)
                    bucket.sort()
            added += 1
            print(f"  {i}/{len(gaps)} {base} + {tier}（id {gid}）区间 [{lo}, {hi}]")

    print(f"\n本轮补 {added} 行；仍缺 {len(incomplete_tiers())} 款")
    if args.dry_run:
        print("（dry-run，未写文件）")
        return 0
    catalog.sort(key=lambda r: int(r["item_id"]))
    _atomic(CATALOG_PATH, catalog)
    _atomic(POOLS_PATH, pools)
    _atomic(RANGES_PATH, ranges)
    _atomic(SOURCES_PATH, sources)
    print("已写入 catalog / pools / float_ranges / range_sources")
    return 0


if __name__ == "__main__":
    sys.exit(main())
