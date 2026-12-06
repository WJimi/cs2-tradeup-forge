r"""本地正偏度搜索的门面：加载数据集与价格快照，调用 `catalog/local_search.py`。

分工（和 `services/local_candidates.py` 一样）：

* `catalog/local_search.py` —— 纯枚举与收益结构计算，不读文件、不联网；
* 本模块 —— 读 `src/data/catalog.json` 与 `tmp/tier-index.json`，把「皮肤 → 各档现价/在售数」
  准备好；价格快照由 `tools/refresh_prices.py` 批量刷新；
* `services/scan.py` —— 把排好序的候选接进采购链路（开浏览器核真实成本）。

**没有价格快照时的行为**：不会退回「配方价 × 系数」估算（那是不诚实的源头），
而是明确告诉调用方「先跑 refresh_prices」并返回空列表。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Sequence

from catalog.local_search import Candidate, DEFAULT_TIERS, search as _search
from catalog.tier_index import TIER_ZH
from domain.enums import RARITY_ZH_NAME, Rarity, WearQuality, next_rarity
from services.calibration import BandPosition, band_position
from services.local_candidates import (
    as_recipe_dicts,
    load_context,
    normalize_rarities,
    parse_contract,
)
from services.tier_prices import LIVE_CACHE
from store.ledger_md import split_wear_suffix

DATA = Path(__file__).resolve().parent.parent / "data"
CATALOG_PATH = DATA / "catalog.json"

_PRICES: dict[str, dict[WearQuality, float]] | None = None
_DEPTHS: dict[str, dict[WearQuality, int]] | None = None
_GOOD_META: dict[tuple[str, WearQuality], tuple[int | None, str, int | None]] | None = None
_RANGES: dict[str, tuple[float, float]] | None = None
_CACHE_KEY: tuple | None = None
_RANGES_KEY: tuple | None = None


def _file_stamp(path: Path) -> tuple[str, int | None]:
    try:
        return (str(path), path.stat().st_mtime_ns)
    except OSError:
        return (str(path), None)


def _cache_key(snapshot_path: Path | None) -> tuple:
    from services import business_read
    if (snapshot_path is None and business_read.source() == "business"
            and business_read.ready()):
        return ("db", business_read.tier_cache_key(),
                _file_stamp(CATALOG_PATH),
                _file_stamp(DATA / "float_ranges.json"),
                _file_stamp(DATA / "range_sources.json"))
    return (_file_stamp(Path(snapshot_path or LIVE_CACHE)),
            _file_stamp(CATALOG_PATH),
            _file_stamp(DATA / "float_ranges.json"),
            _file_stamp(DATA / "range_sources.json"))


def _load_snapshot_maps(snapshot_path: Path | None = None):
    """读快照 + 目录，返回 (价格, 在售数, 元数据)。

    缓存按**文件 mtime** 失效：后台刷新完 tmp/tier-index.json 后，
    下一次 `l`/`k` 自动用新价——不会像以前那样把启动时的旧表永久缓存。
    """
    global _PRICES, _DEPTHS, _GOOD_META, _CACHE_KEY
    key = _cache_key(snapshot_path)
    if (_CACHE_KEY == key and _PRICES is not None and _DEPTHS is not None
            and snapshot_path is None):
        return _PRICES, _DEPTHS, (_GOOD_META or {})
    if snapshot_path is None:
        _CACHE_KEY = key
    target = Path(snapshot_path or LIVE_CACHE)
    from services import business_read
    use_db = (snapshot_path is None and business_read.source() == "business"
              and business_read.ready())
    snapshot = business_read.tier_index() if use_db else {}
    if use_db and not snapshot:
        use_db = False
    if not use_db:
        snapshot = (json.loads(target.read_text(encoding="utf-8"))
                    if target.is_file() else {})
    snapshot = snapshot or {}
    catalog = (json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
               if CATALOG_PATH.is_file() else [])
    prices: dict[str, dict[WearQuality, float]] = {}
    depths: dict[str, dict[WearQuality, int]] = {}
    meta: dict[tuple[str, WearQuality], tuple[int | None, str, int | None]] = {}
    for row in catalog if isinstance(catalog, list) else []:
        iid = row.get("item_id")
        if iid is None:
            continue
        cn = str(row.get("cn_name") or "")
        base, tier = split_wear_suffix(cn)
        if not tier:
            continue
        quality = TIER_ZH.get(tier)
        if quality is None:
            continue
        iid_int = int(iid)
        mhn = str(row.get("market_hash_name") or "")
        bid = (row.get("ids") or {}).get("buff")
        bid_int = int(bid) if bid is not None else None
        meta[(base, quality)] = (iid_int, mhn, bid_int)
        rec = snapshot.get(f"tier:{iid_int}") or {}
        if rec.get("no_listing"):
            continue                  # 已确认当前无挂单：旧价不参与估值
        price = rec.get("buff_sell_price")
        if price:
            prices.setdefault(base, {})[quality] = float(price)
        snum = rec.get("buff_sell_num")
        if snum is not None and snum != "":
            try:
                depths.setdefault(base, {})[quality] = int(snum)
            except (TypeError, ValueError):
                pass
    prices = {k: v for k, v in prices.items() if v}
    if target == LIVE_CACHE:
        _PRICES, _DEPTHS, _GOOD_META = prices, depths, meta
    return prices, depths, meta


def load_prices_by_skin(snapshot_path: Path | None = None) -> dict[str, dict[WearQuality, float]]:
    """`皮肤（去掉档位的中文名） → {磨损档: BUFF 在售最低价}`。"""
    prices, _depths, _meta = _load_snapshot_maps(snapshot_path)
    return prices


def load_depths_by_skin(snapshot_path: Path | None = None) -> dict[str, dict[WearQuality, int]]:
    """`皮肤（去掉档位的中文名） → {磨损档: BUFF 在售总件数}`。"""
    _prices, depths, _meta = _load_snapshot_maps(snapshot_path)
    return depths


def reload_prices() -> None:
    global _PRICES, _DEPTHS, _GOOD_META, _RANGES, _CACHE_KEY, _RANGES_KEY
    _PRICES = None
    _DEPTHS = None
    _GOOD_META = None
    _RANGES = None
    _CACHE_KEY = None
    _RANGES_KEY = None


def coverage() -> dict:
    """价格快照覆盖了多少款皮肤（给界面提示「要不要先刷新价格」）。"""
    prices = load_prices_by_skin()
    priced = sum(1 for v in prices.values() if v)
    full = sum(1 for v in prices.values() if len(v) >= 3)
    return {"skins": len(prices), "priced": priced, "with_3plus_tiers": full}


# 快照超过这个小时数就算「可能失真」：档位底价一天能变几成，保本率对成本是悬崖。
SNAPSHOT_STALE_HOURS = 12.0


_TIER_MID = {"FN": 0.035, "MW": 0.11, "FT": 0.265, "WW": 0.415, "BS": 0.725}


def tier_name(quality) -> str:
    """`WearQuality.FN` → 「崭新出厂」。"""
    from domain.wear import wear_quality_zh
    key = getattr(quality, "value", str(quality))
    return wear_quality_zh(_TIER_MID.get(key, 0.5))


def mapping_gaps() -> dict:
    """静态字典里缺 `market_hash_name` / `buff_id` 的物品数量（产物取价的前提）。

    缺映射的产物只能显示「—」并标原因；这个数应该在 0 附近，变大就是数据缺口。
    """
    catalog = (json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
               if CATALOG_PATH.is_file() else [])
    rows = [r for r in catalog if isinstance(r, dict)]
    normal = [r for r in rows if str(r.get("quality") or "").strip() == "普通"]
    no_mhn = sum(1 for r in rows if not r.get("market_hash_name"))
    no_bid = sum(1 for r in rows if not (r.get("ids") or {}).get("buff"))
    n_no_mhn = sum(1 for r in normal if not r.get("market_hash_name"))
    n_no_bid = sum(1 for r in normal if not (r.get("ids") or {}).get("buff"))

    # 档位行完整性：一款皮肤的整款区间覆盖几个档位，就该有对应几条 catalog 行。
    # 少了的那档在"实测后重写档位"时会查不到 mhn/buff_id（只能显示 —）。
    from domain.wear import WEAR_QUALITY_BOUNDS
    from domain.text import TIER_ZH

    ranges = market_hash_map()
    tiers_of: dict[str, set[str]] = {}
    for r in normal:
        base, tier = split_wear_suffix(str(r.get("cn_name") or ""))
        if base and tier:
            tiers_of.setdefault(base, set()).add(tier)
    incomplete: list[str] = []
    for base, have in tiers_of.items():
        rng = ranges.get(base)
        if rng is None:
            continue
        # 皮肤区间与全局档位窗口有交集的档位，就是它"应该出得了"的档位
        expect = {name for (lo, hi), name in zip(
            ((lo, hi) for _q, lo, hi in WEAR_QUALITY_BOUNDS), TIER_ZH)
            if min(hi, rng[1]) > max(lo, rng[0])}
        if expect - have:
            incomplete.append(base)
    return {"items": len(rows), "no_mhn": no_mhn, "no_buff_id": no_bid,
            "normal_items": len(normal),
            "normal_no_mhn": n_no_mhn, "normal_no_buff_id": n_no_bid,
            "normal_incomplete_tiers": len(incomplete),
            "incomplete_examples": incomplete[:5]}


def incomplete_tiers() -> list[tuple[str, list[str]]]:
    """`[(皮肤名, [缺的档位])]`——补数据工具与 doctor 共用的同一份判定。"""
    from domain.wear import WEAR_QUALITY_BOUNDS
    from domain.text import TIER_ZH

    catalog = (json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
               if CATALOG_PATH.is_file() else [])
    ranges = market_hash_map()
    tiers_of: dict[str, set[str]] = {}
    for r in catalog if isinstance(catalog, list) else []:
        if str(r.get("quality") or "").strip() != "普通":
            continue
        base, tier = split_wear_suffix(str(r.get("cn_name") or ""))
        if base and tier:
            tiers_of.setdefault(base, set()).add(tier)
    out: list[tuple[str, list[str]]] = []
    for base, have in tiers_of.items():
        rng = ranges.get(base)
        if rng is None:
            continue
        expect = [name for (lo, hi), name in zip(
            ((lo, hi) for _q, lo, hi in WEAR_QUALITY_BOUNDS), TIER_ZH)
            if min(hi, rng[1]) > max(lo, rng[0])]
        missing = [t for t in expect if t not in have]
        if missing:
            out.append((base, missing))
    return out


def buff_id_by_tier(skin_cn: str) -> int | None:
    """某款皮肤在**指定磨损档**上的 BUFF 商品号（用于直查在售最低价）。"""
    base, tier = split_wear_suffix(str(skin_cn or ""))
    q = TIER_ZH.get(tier)
    if q is None:
        return None
    _prices, _depths, meta = _load_snapshot_maps()
    bid = (meta.get((base, q)) or (None, "", None))[2]
    return int(bid) if bid is not None else None


def market_hash_by_tier(skin_cn: str) -> str | None:
    """某款皮肤在**指定磨损档**上的英文名（BUFF/CSQAQ 的 market_hash_name）。"""
    base, tier = split_wear_suffix(str(skin_cn or ""))
    q = TIER_ZH.get(tier)
    if q is None:
        return None
    _prices, _depths, meta = _load_snapshot_maps()
    mhn = (meta.get((base, q)) or (None, "", None))[1]
    return mhn or None


def market_hash_map() -> dict[str, tuple[float, float]]:
    """`皮肤名（去掉档位） → (整款下界, 整款上界)`，只收可信区间。

    用途：cs2up 配方的产物常常只有 `expected_wear`、没有区间；
    按实测磨损重写档位时用这张表补。同样按文件 mtime 缓存。
    """
    global _RANGES, _RANGES_KEY
    key = _cache_key(None)
    if _RANGES is not None and _RANGES_KEY == key:
        return _RANGES
    catalog = (json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
               if CATALOG_PATH.is_file() else [])
    ranges = json.loads((DATA / "float_ranges.json").read_text(encoding="utf-8")) \
        if (DATA / "float_ranges.json").is_file() else {}
    sources = json.loads((DATA / "range_sources.json").read_text(encoding="utf-8")) \
        if (DATA / "range_sources.json").is_file() else {}
    out: dict[str, tuple[float, float]] = {}
    for row in catalog if isinstance(catalog, list) else []:
        iid = str(row.get("item_id"))
        base = split_wear_suffix(str(row.get("cn_name") or ""))[0]
        if base in out:
            continue
        if iid in ranges and (sources.get(iid) or {}).get("trusted"):
            lo, hi = ranges[iid]
            out[base] = (float(lo), float(hi))
    _RANGES = out
    _RANGES_KEY = key
    return out


def price_by_tier(skin_cn: str) -> dict[str, float]:
    """一款皮肤的「磨损档中文名 → 快照现价」。用于买完后按**实际档位**重新报价。"""
    base = split_wear_suffix(str(skin_cn or ""))[0]
    prices, _depths, _meta = _load_snapshot_maps()
    return {tier_name(q): float(p) for q, p in (prices.get(base) or {}).items() if p}


def freshness(snapshot_path: Path | None = None) -> dict:
    """价格快照有多新：最旧/最新的 `fetched_at`、年龄（小时）、是否过期。

    **这是价格同步的诚实边界**：`l` 的保本率/排序、`k` 的候选提名都基于这份快照；
    真实成本仍由开浏览器核（那一端永远是新鲜的）。快照太旧时必须让人看见。
    """
    target = Path(snapshot_path or LIVE_CACHE)
    snap = (json.loads(target.read_text(encoding="utf-8"))
            if target.is_file() else {})
    from datetime import datetime

    stamps: list[str] = []
    stale_n = 0
    no_listing_n = 0
    for rec in snap.values():
        if not isinstance(rec, dict):
            continue
        ts = rec.get("checked_at") or rec.get("fetched_at")
        stamp = str(ts) if ts else ""
        if rec.get("no_listing"):
            no_listing_n += 1
        if not stamp:
            if not rec.get("no_listing"):
                stale_n += 1
            continue
        stamps.append(stamp)
        try:
            when = datetime.fromisoformat(stamp)
            age_h = (datetime.now(when.tzinfo) - when).total_seconds() / 3600.0
        except ValueError:
            age_h = None
        if not rec.get("no_listing") and (age_h is None or age_h > SNAPSHOT_STALE_HOURS):
            stale_n += 1
    if not stamps:
        return {"records": len(snap), "oldest": "", "newest": "",
                "age_hours": None, "stale": True, "stale_records": len(snap)}
    oldest, newest = min(stamps), max(stamps)
    try:
        newest_dt = datetime.fromisoformat(newest)
        age = (datetime.now(newest_dt.tzinfo) - newest_dt).total_seconds() / 3600.0
    except ValueError:
        age = None
    # 判定标准：主批次过期，或有过旧记录（超过 1% 或 5 条）。
    stale_share_bad = stale_n > max(5, len(snap) // 100)
    return {"records": len(snap), "oldest": oldest, "newest": newest,
            "age_hours": age, "stale_records": stale_n, "no_listing": no_listing_n,
            "stale": (age is None or age > SNAPSHOT_STALE_HOURS or stale_share_bad)}


def freshness_line(snapshot_path: Path | None = None) -> str:
    """给界面用的一句话（可空）。"""
    f = freshness(snapshot_path)
    if not f["records"]:
        return "价格快照为空：先跑 python src\\tools\\refresh_prices.py"
    age = f["age_hours"]
    if age is None:
        return "价格快照没有时间戳：无法判断新鲜度"
    parts = []
    if f.get("stale_records"):
        parts.append(f"{f['stale_records']} 档是旧数据")
    if f.get("no_listing"):
        parts.append(f"{f['no_listing']} 档当前无挂单")
    tail = f"，其中 {'，'.join(parts)}" if parts else ""
    if not f["stale"]:
        return f"价格快照 {age:.1f} 小时前刷新（{f['records']} 档{tail}）"
    return (f"⚠ 价格快照已 {age:.1f} 小时没刷新（最新 {f['newest'][:16]}{tail}）——"
            f"保本率/排序可能失真，真实成本仍以浏览器实测为准；"
            f"建议先跑 python src\\tools\\refresh_prices.py")


def search(budget: float, *, contract_type: str = "ten",
           rarity: Sequence[str] | Rarity | None = None,
           tiers: Sequence[WearQuality] | None = None,
           max_collections: int = 3, top: int = 10, detail: int = 80,
           max_per_main: int = 2,
           band: BandPosition | None = None,
           exclude: set[tuple] | None = None, log=None) -> list[Candidate]:
    """按「正偏度结构分」返回前 N 份本地候选（自动排除在售深度不够的孤品与主池刷屏）。

    `budget` 是账上现金（硬约束：真实成本一定 ≤ 它）；`exclude` 是已经实测过的
    配方身份（`Candidate.key`），扩批时传进来避免重复开浏览器。
    """
    ct = parse_contract(contract_type)
    # 五合一（刀/手套）按当前项目决策暂不接入本地搜索，静默返回空列表
    if ct.value == "five_to_one":
        if log:
            log("  五合一（刀/手套）暂未接入本地搜索，待十合一成熟后再开启。")
        return []
    ctx = load_context()
    prices, depths, _meta = _load_snapshot_maps()
    if not prices:
        if log:
            log("  没有价格快照：先跑 python src\\tools\\refresh_prices.py")
        return []
    rarities = normalize_rarities(rarity, ct)
    bp = band or band_position()
    return _search(ctx.pools, prices, budget=float(budget),
                   depths_by_skin=depths,
                   rarities=rarities, tiers=list(tiers or DEFAULT_TIERS),
                   max_collections=int(max_collections), top=int(top),
                   detail=int(detail), max_per_main=int(max_per_main),
                   band_mean=bp.mean, band_span=bp.span,
                   exclude=exclude, log=log)


def candidate_to_priced_dict(cand: Candidate, *, context=None,
                             prices: dict | None = None,
                             meta: dict | None = None) -> dict | None:
    """把一份 `Candidate`（含 `LocalRecipe`）直接用本地快照填好材料/产物价格与 `buff_id`。

    **0 次网络请求**：用于 `l`（配方列表）秒级渲染、详情 `v<序号>` 秒开、
    以及 `scan.local_plans` 免去重复查价。
    """
    if cand.recipe is None:
        return None
    ctx = context or load_context()
    if prices is None or meta is None:
        prices, _depths, meta = _load_snapshot_maps()
    d = as_recipe_dicts([cand.recipe], ctx)[0]
    for slot, row in zip(cand.recipe.slots, d["inputs"]):
        base = split_wear_suffix(slot.item.cn_name)[0]
        p = (prices.get(base) or {}).get(cand.tier)
        if not p:
            return None
        gid, mhn, bid = meta.get((base, cand.tier), (None, "", None))
        row["unit_price"] = float(p)
        row["total_price"] = float(p) * slot.count
        row["buff_sell_price"] = float(p)
        if mhn:
            row["name"] = mhn
        if gid is not None:
            row["good_id"] = gid
        if bid is not None:
            row["buff_id"] = bid

    for o, row in zip(cand.recipe.outcomes, d["outputs"]):
        base = split_wear_suffix(o.item.cn_name)[0]
        pmap = prices.get(base) or {}
        mass = o.quality_mass or {}
        if not mass or any(m >= 0.02 and q not in pmap for q, m in mass.items()):
            return None
        mix = sum(m * pmap[q] for q, m in mass.items() if q in pmap)
        rep_q = max(mass.items(), key=lambda kv: kv[1])[0]
        gid, mhn, bid = meta.get((base, rep_q), (None, "", None))
        row["price"] = float(mix)
        row["price_basis"] = "磨损分布加权"
        row["price_source"] = "本地快照（磨损分布加权）"
        if mhn:
            row["name"] = mhn
        if gid is not None:
            row["good_id"] = gid
        if bid is not None:
            row["buff_id"] = bid

    d["cost"] = float(cand.cost)
    d["expected_value"] = float(cand.ev)
    d["roi"] = (cand.ev / cand.cost - 1.0) if cand.cost > 0 else 0.0
    d["_version"] = "local"
    d["wear_status"] = cand.recipe.wear_status
    return d


def list_local_rows(conf: dict) -> tuple[list[dict], str, dict[int, dict]]:
    """给 `l`（配方列表）用的本地列表生成器：支持全部 9 项列表条件与排序，0 网络延迟。

    返回 `(rows, "local", recipes_by_id)`，其中每行 `row` 与 `recipe_ids.list_recipes()`
    的字段完全同形，且已预填 `_prices` 与 `_head_prob`，`print_list()` 无需改一行。
    """
    import hashlib
    from services import smart

    def _f(key):
        v = conf.get(key)
        if v in (None, ""):
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    cost_min = _f("cost_min")
    cost_max = _f("cost_max")
    be_min = _f("break_even_min")
    be_max = _f("break_even_max")
    mult_min = _f("max_multiple_min")
    mult_max = _f("max_multiple_max")
    roi_min = _f("roi_min")
    roi_max = _f("roi_max")
    head_min = _f("head_prob_min")
    head_max = _f("head_prob_max")
    bal = _f("balance") or 1000.0
    search_budget = cost_max if (cost_max is not None and cost_max > 0) else max(bal, 50.0)

    raw_rarity = str(conf.get("rarity") or "").strip()
    rarities = [p.strip() for p in re.split(r"[|,，]", raw_rarity) if p.strip()] or None
    coll_kw = str(conf.get("collection") or "").strip().lower()
    out_kw = str(conf.get("output_name") or "").strip().lower()
    want = max(1, int(conf.get("page_size") or 10))
    try:
        max_coll = max(1, int(conf.get("local_max_collections") or 2))
    except (TypeError, ValueError):
        max_coll = 2

    bp = band_position()
    cands = search(search_budget, rarity=rarities, max_collections=max_coll,
                   top=max(120, want * 8), detail=160, max_per_main=4,
                   band=bp)
    ctx = load_context()
    prices, _depths, meta = _load_snapshot_maps()
    rows: list[dict] = []
    by_id: dict[int, dict] = {}
    for c in cands:
        if c.recipe is None:
            continue
        d = candidate_to_priced_dict(c, context=ctx, prices=prices, meta=meta)
        if d is None:
            continue
        nxt_r = next_rarity(c.rarity)
        nxt_label = RARITY_ZH_NAME.get(nxt_r, "") if nxt_r is not None else ""
        d["next_rarity_label"] = nxt_label
        matchup = "打".join(f"{k}" for _cid, k in c.collections) if len(c.collections) > 1 else "10"
        d["collection_matchup"] = matchup
        title = str(d.get("display_title") or d.get("recipe") or "")
        if coll_kw and coll_kw not in title.lower():
            continue
        if out_kw and not any(out_kw in str(o.get("cn") or "").lower()
                              or out_kw in str(o.get("name") or "").lower()
                              for o in (d.get("outputs") or [])):
            continue
        m = smart.metrics(d, fee=0.0)
        if not m:
            continue
        cost = m["cost"]
        be_pct = m["break_even"] * 100.0
        mult = m["multiple"]
        roi_pct = m["roi"] * 100.0
        hp_pct = m["head_prob"] * 100.0
        if cost_min is not None and cost < cost_min - 1e-9:
            continue
        if cost_max is not None and cost > cost_max + 1e-9:
            continue
        if be_min is not None and be_pct < be_min - 1e-9:
            continue
        if be_max is not None and be_pct > be_max + 1e-9:
            continue
        if mult_min is not None and mult < mult_min - 1e-9:
            continue
        if mult_max is not None and mult > mult_max + 1e-9:
            continue
        if roi_min is not None and roi_pct < roi_min - 1e-9:
            continue
        if roi_max is not None and roi_pct > roi_max + 1e-9:
            continue
        if head_min is not None and hp_pct < head_min - 1e-9:
            continue
        if head_max is not None and hp_pct > head_max + 1e-9:
            continue

        rid = 1000000 + (int(hashlib.sha1(c.recipe.stable_id.encode("utf-8")).hexdigest()[:12], 16) % 9000000)
        d["_id"] = rid
        by_id[rid] = d
        rows.append({
            "detail_id": rid,
            "display_title": title,
            "recipe": title,
            "rarity_id": d.get("rarity_id", ""),
            "next_rarity_label": nxt_label,
            "collection_matchup": matchup,
            "cost": cost,
            "expected_value": m["expected"],
            "expected_profit": m["expected"] - cost,
            "roi": m["roi"] * 100.0,
            "break_even": m["break_even"] * 100.0,
            "break_even_rate": m["break_even"],
            "max_output_multiple": mult,
            "source": "local",
            "local_id": c.recipe.stable_id,
            "_version": "local",
            "_prices": [float(o.get("price") or 0) for o in (d.get("outputs") or [])],
            "_head_prob": m["head_prob"],
            "_score": c.score,
        })

    sort_by = str(conf.get("sort_by") or "break_even")
    rev = str(conf.get("sort_dir") or "desc") != "asc"
    key_map = {
        "break_even": lambda r: (r["break_even"], r["_score"]),
        "max_output_multiple": lambda r: (r["max_output_multiple"], r["_score"]),
        "cost": lambda r: (r["cost"], -r["_score"]),
        "expected_profit": lambda r: (r["expected_profit"], r["_score"]),
        "roi": lambda r: (r["roi"], r["_score"]),
    }
    rows.sort(key=key_map.get(sort_by, lambda r: r["_score"]), reverse=rev)
    # 排好序之后按 display_title（收藏品组合）去重：同一组收藏品的 9打1 / 8打2 / 7打3
    # 默认只展示当前排序下最优的那 1 种配对，防止一屏全是同一组收藏品刷屏。
    deduped: list[dict] = []
    overflow_rows: list[dict] = []
    seen_titles: set[str] = set()
    for r in rows:
        t = str(r.get("display_title") or "")
        if t not in seen_titles:
            seen_titles.add(t)
            deduped.append(r)
            if len(deduped) >= want:
                break
        else:
            overflow_rows.append(r)
    for r in overflow_rows:
        if len(deduped) >= want:
            break
        deduped.append(r)
    return deduped[:want], "local", by_id


__all__ = [
    "BandPosition",
    "SNAPSHOT_STALE_HOURS",
    "Candidate",
    "band_position",
    "buff_id_by_tier",
    "candidate_to_priced_dict",
    "coverage",
    "freshness",
    "freshness_line",
    "price_by_tier",
    "tier_name",
    "list_local_rows",
    "incomplete_tiers",
    "mapping_gaps",
    "market_hash_map",
    "market_hash_by_tier",
    "load_depths_by_skin",
    "load_prices_by_skin",
    "reload_prices",
    "search",
]
