#!/usr/bin/env python3
r"""档位价格快照：把 91 个权威收藏品的「皮肤 × 磨损档」现价批量刷进 `tmp/tier-index.json`。

为什么单独一层（和 `catalog_data.py --mode fix` 的分工）：

* `--mode fix` 管的是**死数据**（皮肤属于哪个收藏品、英文名、`buff_id`、整款磨损区间），
  这些一辈子不变，跑一次就够；
* 本模块管的是**活数据**（BUFF 在售价）。同一个 `market_hash_name` 的价格天天变，
  所以它按需批量刷新，落盘在 `tmp/`（派生数据，不进版本库）。

实现方式：`/api/v1/goods/getPriceByMarketHashName` 一次 50 个名字，比逐件开浏览器
便宜几个数量级；拿到的是「该档位当前最低在售价」，用于本地候选的粗筛。
精算真实成本（同一档位里具体磨损段的货）仍然由 `k` 开浏览器逐件核对。

用法（可随时中断续跑，每批自动落盘）：

    python src\tools\refresh_prices.py                 # 全量刷新（约 145 次调用）
    python src\tools\refresh_prices.py --limit 500     # 只刷前 500 件
    python src\tools\refresh_prices.py --offline       # 只看覆盖率，不联网
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from adapters.csqaq import CsqaqClient          # noqa: E402
from services.tier_prices import LIVE_CACHE     # noqa: E402

DATA = _SRC / "data"
CATALOG_PATH = DATA / "catalog.json"
CONTAINERS_PATH = DATA / "containers.json"
CANONICAL_TYPES = ("weapon_case", "map_collection")

# 磨损档的中文名（catalog 的 cn_name 末尾就是它）
TIER_ZH = {"崭新出厂", "略有磨损", "久经沙场", "破损不堪", "战痕累累"}
# 无挂单的记录也要定期复核，但不能被当成"还有旧价"。
REFRESH_RECHECK_HOURS = 24


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def canonical_containers() -> set[str]:
    containers = _load(CONTAINERS_PATH)
    return {cid for cid, c in containers.items()
            if isinstance(c, dict) and c.get("container_type") in CANONICAL_TYPES}


def collect_targets() -> list[dict]:
    """91 个权威收藏品里的「普通武器皮肤 × 磨损档」条目（每件一个 item_id）。"""
    canon = canonical_containers()
    out: list[dict] = []
    for row in _load(CATALOG_PATH) or []:
        if not isinstance(row, dict):
            continue
        iid = row.get("item_id")
        if iid is None:
            continue
        if str(row.get("quality") or "").strip() != "普通":
            continue
        cids = {str(c) for c in (row.get("containers") or [])}
        if not (cids & canon):
            continue
        mhn = row.get("market_hash_name")
        cn = str(row.get("cn_name") or "")
        if not mhn or "(" not in cn:
            continue
        tier = cn.rsplit("(", 1)[-1].rstrip(") ")
        if tier not in TIER_ZH:
            continue
        out.append({
            "item_id": int(iid),
            "name": cn,
            "market_hash_name": str(mhn),
            "tier": tier,
            "min_float": row.get("min_float"),
            "max_float": row.get("max_float"),
        })
    return out


def _age_hours(record: dict) -> float | None:
    raw = record.get("checked_at") or record.get("fetched_at")
    if not raw:
        return None
    try:
        when = datetime.fromisoformat(str(raw))
        now = datetime.now(when.tzinfo) if when.tzinfo else datetime.now()
        return (now - when).total_seconds() / 3600.0
    except (TypeError, ValueError):
        return None


def _needs_refresh(record: dict | None, *, force: bool) -> bool:
    if force or not record:
        return True
    if not record.get("buff_sell_price"):
        return True
    if record.get("no_listing"):
        age = _age_hours(record)
        return age is None or age >= REFRESH_RECHECK_HOURS
    return False


def coverage() -> dict:
    targets = collect_targets()
    snapshot = _load(LIVE_CACHE)
    have = sum(1 for t in targets if f"tier:{t['item_id']}" in snapshot)
    with_price = sum(
        1 for t in targets
        if ((snapshot.get(f"tier:{t['item_id']}") or {}).get("buff_sell_price")
            and not (snapshot.get(f"tier:{t['item_id']}") or {}).get("no_listing")))
    return {"targets": len(targets), "cached": have, "with_price": with_price,
            "path": str(LIVE_CACHE)}


def refresh(*, token: str | None = None, interval: float = 1.2, limit: int = 0,
            force: bool = False, mirror: bool = False, log=print) -> dict:
    """批量刷新档位价。每 50 个名字一次调用，逐批落盘（可中断续跑）。"""
    targets = collect_targets()
    snapshot = _load(LIVE_CACHE)
    todo = [t for t in targets
            if _needs_refresh(snapshot.get(f"tier:{t['item_id']}"), force=force)]
    if limit and limit > 0:
        todo = todo[:limit]
    log(f"目标 {len(targets)} 件，已有价 {len(targets) - len(todo)} 件，本轮刷 {len(todo)} 件")

    by_mhn: dict[str, list[dict]] = {}
    for t in todo:
        by_mhn.setdefault(t["market_hash_name"], []).append(t)

    client = CsqaqClient(token, interval=interval, log=log)
    stamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="minutes")
    names = list(by_mhn)
    done = priced = 0
    for i in range(0, len(names), 50):
        chunk = names[i:i + 50]
        try:
            got = client.price_batch(chunk)
        except Exception as e:                       # noqa: BLE001
            log(f"  ! 第 {i // 50 + 1} 批失败：{type(e).__name__}: {e}")
            continue
        for mhn, rec in (got or {}).items():
            sell = rec.get("buffSellPrice")
            empty = sell in (None, "", 0, "0")
            for t in by_mhn.get(mhn, []):
                key = f"tier:{t['item_id']}"
                old = snapshot.get(key) or {}
                snapshot[key] = {
                    "id": t["item_id"],
                    "name": t["name"],
                    "market_hash_name": mhn,
                    "min_float": t["min_float"],
                    "max_float": t["max_float"],
                    # 无挂单时保留旧价仅供追溯，但标记 no_listing，估值不再使用。
                    "buff_sell_price": old.get("buff_sell_price") if empty else float(sell),
                    "buff_sell_num": old.get("buff_sell_num") if empty else rec.get("buffSellNum"),
                    "fetched_at": old.get("fetched_at") if empty else stamp,
                    "checked_at": stamp,
                    "no_listing": empty,
                }
                priced += 0 if empty else 1
        done += len(chunk)
        _atomic_write(LIVE_CACHE, json.dumps(snapshot, ensure_ascii=False,
                                             sort_keys=True))
        log(f"  … {done}/{len(names)} 个名字，已写入 {priced} 档价")
    if mirror:
        _mirror_business_db(log)
    stats = coverage()
    stats["priced_this_run"] = priced
    return stats


def _mirror_business_db(log) -> None:
    """把刷新后的 tier-index 镜像进业务库；DB 不存在或失败不拖住缓存。"""
    from paths import BUSINESS_DB
    if not BUSINESS_DB.is_file():
        return
    try:
        from services import business_data
        from store import business_db
        con = business_db.connect(write=True)
        try:
            business_db.init_schema(con)
            got = business_data.import_prices(con)
            log(f"  业务库行情：snapshot {got['snapshot_id']}，"
                f"报价 {got['quotes']} 条"
                + ("（已存在，跳过）" if not got["imported"] else ""))
        finally:
            con.close()
    except Exception as e:                           # noqa: BLE001
        log(f"  ! 业务库镜像失败（缓存仍可用）：{type(e).__name__}: {e}")


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="批量刷新 BUFF 档位现价快照")
    ap.add_argument("--limit", type=int, default=0, help="本轮最多刷多少件（0 = 不限）")
    ap.add_argument("--interval", type=float, default=1.2, help="请求间隔秒数")
    ap.add_argument("--force", action="store_true", help="已有价也重新刷")
    ap.add_argument("--offline", action="store_true", help="不联网，只看覆盖率")
    args = ap.parse_args()
    if args.offline:
        print(json.dumps(coverage(), ensure_ascii=False, indent=1))
        return 0
    stats = refresh(interval=args.interval, limit=args.limit, force=args.force,
                    mirror=True)
    print(json.dumps(stats, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
