#!/usr/bin/env python3
r"""从 CSQAQ 抓目录数据，落成数据集文件（`src/data/`）。

为什么需要它：底层定义里两条 TODO 都是**数据缺口**，不是算法缺口 ——

* §8 "特殊物品 minWear / maxWear 的完整数据集"
* §8 "五合一各武器箱 contains_rare 池的完整列表"

主力接口是 `/api/v1/goods/get_goods_template`（分页，单页最大 1000）：它一次给出
每件物品的 `min_float`/`max_float`、稀有度、类别、各平台 ID，以及该物品所属的
**收藏品/武器箱列表**。有了它，两条 TODO 的数据一次到位：

* 特殊物品的磨损区间 = `rarity_localized_name == 非凡` 的那些行；
* `contains_rare` 池 = 把"特殊物品 → 它所属的箱子"反过来建成"箱子 → 特殊物品集合"。

若该接口对企业权限之外不可用（403/404），自动退回到公开路径：
`/api/v1/info/container_data_info`（收藏品清单）+ `/api/v1/info/good/container_detail`
（单个收藏品的包含物）。两条路径产出的数据集格式一致。

限速与礼貌：CSQAQ 是单 IP 1 次/秒，这里按 1.3 秒间隔串行请求；
遇到 429 用递增退避重试，绝不刷屏。

用法：

    python src\tools\_impl\fetch_catalog.py                 # 全量
    python src\tools\_impl\fetch_catalog.py --pages 2       # 只抓前 2 页（试权限）
    python src\tools\_impl\fetch_catalog.py --from-containers  # 强制走公开路径
    python src\tools\_impl\fetch_catalog.py --special-floats   # 补特殊物品磨损区间
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TOOLS = Path(__file__).resolve().parent          # src/tools/_impl
PKG = TOOLS.parent.parent                        # src
ROOT = PKG.parent                        # 项目根
DATA = PKG / "data"
# 抓取缓存（一个收藏品一个文件）。**它不是资产、是缓存**：删了只是要重抓。
# 所以放在 `tmp/` 下 —— 免得让它和数据集混在一起，也不要它出现在 git status 里
# （`tmp/` 已被 .gitignore 忽略）。挪过位置之后，旧目录里的文件会被忽略。
CACHE = PKG.parent / "tmp" / "catalog-cache"

CSQAQ = "https://api.csqaq.com"
INTERVAL = 2.5                           # 秒；文档写 1 次/秒，但实测踩 429 更频繁
ONLY_CASES = [False]                     # --only-cases：只取武器箱/掉落类
LOCK = DATA / ".fetch.lock"              # 防止两个实例同时打同一个接口
LISTING_CACHE = CACHE / "_listing.json"  # 收藏品清单（--from-cache 用）
FROM_CACHE = [False]                     # --from-cache：不联网，只用手上的缓存
ONLY_IDS: list[list[int] | None] = [None]  # --container-ids：只抓这几个收藏品/箱


def token() -> str:
    import os

    t = (os.environ.get("CSQAQ_TOKEN") or "").strip()
    if t:
        return t
    for name in ("token.txt", ".csqaq_token", "csqaq_token.txt"):
        p = ROOT / name
        if p.is_file():
            t = p.read_text(encoding="utf-8").strip()
            if t:
                return t
    raise SystemExit("没找到 CSQAQ 令牌（token.txt / .csqaq_token / CSQAQ_TOKEN）")


_last = 0.0
_bind_done = [False]


def bind_local_ip(tok: str) -> None:
    """把当前出口 IP 绑进白名单（CSQAQ 官方接口，**限速 30 秒 1 次**）。

    非固定 IP 场景下这是官方给的解法（文档原话：适用于非固定 IP 场景），
    现有项目的 `recipe_ids.bind_local_ip` 也是这么做的。

    这里刻意不复用 `call()`：绑定接口的 30 秒限速比普通接口的 1 秒严得多，
    而且触发绑定往往正是因为刚刚连着打了几个请求——所以先等满 35 秒再打。
    """
    _bind_done[0] = True
    body = json.dumps({}).encode()
    for attempt in range(3):
        time.sleep(35)
        req = urllib.request.Request(
            f"{CSQAQ}/api/v1/sys/bind_local_ip", data=body,
            headers={"ApiToken": tok, "Content-Type": "application/json",
                     "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                resp = json.loads(r.read().decode("utf-8", "replace"))
            print(f"    · 绑定结果：{resp.get('msg')} {resp.get('data')}", flush=True)
            return
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")[:140]
            if e.code == 429:
                print(f"    · 绑定接口被限速，再等 35 秒（{attempt + 1}/3）", flush=True)
                continue
            print(f"    · 绑定没成功：HTTP {e.code} {text}", flush=True)
            return
        except Exception as e:  # noqa: BLE001
            print(f"    · 绑定没成功：{type(e).__name__}: {e}", flush=True)
            return
    print("    · 绑定放弃了（连续被限速）", flush=True)


def _sleep() -> None:
    global _last
    wait = INTERVAL - (time.monotonic() - _last)
    if wait > 0:
        time.sleep(wait)
    _last = time.monotonic()


def call(path: str, payload: dict | None, tok: str, *, tries: int = 4) -> dict:
    """一次请求。429 退避重试；4xx 直接报（带提示），不打印响应体全文。"""
    body = json.dumps(payload).encode() if payload is not None else None
    hdrs = {"ApiToken": tok, "Accept": "application/json"}
    if body:
        hdrs["Content-Type"] = "application/json"
    last_err = ""
    for attempt in range(tries):
        _sleep()
        req = urllib.request.Request(f"{CSQAQ}{path}", data=body, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = 20 * (attempt + 1)
                print(f"    · 429 被限速，等 {wait}s 重试（{attempt + 1}/{tries}）",
                      flush=True)
                time.sleep(wait)
                continue
            snippet = e.read().decode("utf-8", "replace")[:160]
            last_err = f"HTTP {e.code}: {snippet}"
            if e.code == 401 and "IP" in snippet and not _bind_done[0]:
                print(f"    · 出口 IP 未绑定：{snippet[:90]}", flush=True)
                bind_local_ip(tok)
                continue
            if e.code in (400, 401, 403, 404):
                raise SystemExit(f"[{last_err}] {path}\n"
                                 "  提示：令牌不对 / 出口 IP 不在白名单 / 该接口需要企业权限。")
            raise SystemExit(f"[{last_err}] {path}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            last_err = f"{type(e).__name__}: {e}"
            time.sleep(3 * (attempt + 1))
    raise SystemExit(f"[重试若干次仍失败] {path}  {last_err}")


# ------------------------------------------------------------------ 主力路径

def fetch_template(tok: str, *, pages: int | None, page_size: int = 1000) -> tuple[list, dict]:
    """分页拉模板。返回 (items, containers)。带页级缓存，中断可续。"""
    CACHE.mkdir(parents=True, exist_ok=True)
    items: list[dict] = []
    containers: dict[str, dict] = {}
    page = 1
    total = None
    while True:
        cache_file = CACHE / f"template_p{page:04d}.json"
        if cache_file.is_file():
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            print(f"  第 {page} 页：用缓存", flush=True)
        else:
            resp = call("/api/v1/goods/get_goods_template",
                        {"page_index": page, "page_size": page_size}, tok)
            code = resp.get("code")
            if code != 200:
                raise SystemExit(f"接口返回 code={code} msg={resp.get('msg')}")
            data = resp.get("data") or {}
            cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            print(f"  第 {page} 页：拉到 {len(data.get('template_info') or [])} 条", flush=True)

        rows = data.get("template_info") or []
        items.extend(rows)
        for row in rows:
            for c in row.get("container") or []:
                cid = str(c.get("id"))
                containers.setdefault(cid, {
                    "id": c.get("id"),
                    "name": c.get("name"),
                    "container": c.get("container"),
                    "container_type": c.get("container_type"),
                    "comment": c.get("comment"),
                    "created_at": c.get("created_at"),
                })
        total = data.get("total") or total
        has_next = data.get("is_has_next_page")
        if pages is not None and page >= pages:
            break
        if not has_next or not rows:
            break
        page += 1
        if page > 200:
            break
    print(f"  累计 {len(items)} 条物品，{len(containers)} 个收藏品/箱",
          f"（接口称总数 {total}）", flush=True)
    return items, containers


# ------------------------------------------------------------------ 备用路径

def fetch_via_containers(tok: str) -> tuple[list, dict]:
    """公开路径：先取收藏品清单，再逐个取包含物。"""
    CACHE.mkdir(parents=True, exist_ok=True)
    if FROM_CACHE[0]:
        if not LISTING_CACHE.is_file():
            raise SystemExit(f"--from-cache 需要 {LISTING_CACHE}，但还没有。先跑一次联网抓取。")
        listing = json.loads(LISTING_CACHE.read_text(encoding="utf-8"))
        print(f"  （离线模式）用缓存的收藏品清单：{len(listing)} 个", flush=True)
    else:
        resp = call("/api/v1/info/container_data_info", {}, tok)
        listing = resp.get("data") or []
        LISTING_CACHE.write_text(json.dumps(listing, ensure_ascii=False), encoding="utf-8")
    print(f"  收藏品/武器箱共 {len(listing)} 个", flush=True)
    # ★ 过滤只作用于"抓取哪些"，**绝不作用于"用哪些重建数据集"**。
    #   否则 `--container-ids 545` 这种补抓会把 catalog 缩成只剩那一个容器
    #   （实测踩过两次：10512 条 → 95 条 / 239 条）。重建永远用全量清单 + 全部缓存。
    all_containers = listing
    if ONLY_CASES[0]:
        keep = [c for c in listing
                if "武器箱" in str(c.get("name") or "")
                or "掉落" in str(c.get("comment") or "")]
        print(f"  只取武器箱/掉落类：{len(keep)}/{len(listing)} 个", flush=True)
        listing = keep
    only_ids = ONLY_IDS[0]
    if only_ids:
        want = set(only_ids)
        keep = [c for c in listing if int(c["id"]) in want]
        print(f"  只取指定容器：{len(keep)}/{len(listing)} 个（{sorted(want)}）",
              flush=True)
        listing = keep
    containers = {str(c["id"]): {"id": c["id"], "name": c.get("name"),
                                "container": c.get("name"),
                                "container_type": "unknown",
                                "comment": c.get("comment"),
                                "created_at": c.get("created_at")}
                  for c in all_containers}
    items: list[dict] = []
    failures: list = []
    CACHE.mkdir(parents=True, exist_ok=True)
    # ① 只抓"该抓的"（受 --only-cases / --container-ids 约束），抓到就进缓存
    for i, c in enumerate(listing, 1):
        cid = c["id"]
        cache_file = CACHE / f"container_{cid}.json"
        if cache_file.is_file() or FROM_CACHE[0]:
            continue                         # 已有缓存 / 离线模式：只抓不补
        try:
            r = call(f"/api/v1/info/good/container_detail?id={cid}", None, tok)
        except SystemExit as e:
            # 单个收藏品失败不该毁掉整轮：跳过、记下来，下次跑会从缓存续上
            print(f"    ! 跳过收藏品 {cid}：{str(e).splitlines()[0][:90]}", flush=True)
            failures.append(cid)
            continue
        cache_file.write_text(json.dumps(r.get("data") or [], ensure_ascii=False),
                              encoding="utf-8")
        if i % 20 == 0:
            print(f"    … 抓取进度 {i}/{len(listing)}", flush=True)

    # ② 重建数据集：用**全部有缓存的容器**，而不是"本次抓到的"。
    #    否则 `--container-ids 545` 这种补抓会把数据集缩成只剩那一个容器（踩过）。
    for c in all_containers:
        cache_file = CACHE / f"container_{c['id']}.json"
        if not cache_file.is_file():
            continue
        cid = c["id"]
        for row in json.loads(cache_file.read_text(encoding="utf-8")):
            items.append({
                "id": row.get("id"),
                "name": row.get("short_name"),
                "market_hash_name": None,
                "short_name": row.get("short_name"),
                "min_float": None,
                "max_float": None,
                "rarity_localized_name": row.get("rln"),
                "quality_localized_name": row.get("qln"),
                "exterior_localized_name": None,
                "container": [{"id": cid, "name": c.get("name"),
                               "container_type": "unknown"}],
                "_price_hint": row.get("price"),
            })
    if failures:
        print(f"  有 {len(failures)} 个收藏品没抓到（重跑会自动续）：{failures[:10]}",
              flush=True)
    print(f"  从 {len(list(CACHE.glob('container_*.json')))} 个缓存容器重建，"
          f"共 {len(items)} 条物品", flush=True)
    return items, containers


# ------------------------------------------------------------------ 归一与落盘

def trim(row: dict) -> dict:
    """只留我们要的字段（数据集是给领域层用的，不是照抄接口）。"""
    return {
        "item_id": row.get("id"),
        "market_hash_name": row.get("market_hash_name"),
        "cn_name": row.get("name"),
        "short_name": row.get("short_name"),
        "def_index": row.get("def_index"),
        "paint_index": row.get("paint_index"),
        "min_float": row.get("min_float"),
        "max_float": row.get("max_float"),
        "rarity": row.get("rarity_localized_name"),
        "quality": row.get("quality_localized_name"),
        "exterior": row.get("exterior_localized_name"),
        "type": row.get("type_localized_name"),
        "group_hash_name": row.get("group_hash_name"),
        "ids": {
            "csqaq": row.get("id"),
            "buff": row.get("buff_id"),
            "yyyp": row.get("yyyp_id"),
            "steam": row.get("steam_id"),
            "c5": row.get("c5_id"),
            "igxe": row.get("igxe_id"),
            "eco": row.get("eco_id"),
            "eco_sku": row.get("eco_sku_id"),
        },
        "containers": [c.get("id") for c in (row.get("container") or [])],
    }


def is_knife_or_glove(row: dict) -> bool:
    """是不是刀/手套（终端产物）。

    **判据只能用类别 `qln` 的 `★`，不能用稀有度。** 实测（容器数据全量统计）：

        非凡 + ★  → 手套
        隐秘 + ★  → 刀          ← 刀被记成「隐秘」，不是「非凡」
        非凡 + 普通 → 金色印花     ← 也会被算作「非凡」，但不是刀/手套
        隐秘 + 普通 → 普通的隐秘级武器

    如果按稀有度判断，会同时犯两个错：漏掉**全部**刀（五合一的池只剩手套），
    并且让刀被当成普通隐秘级武器（于是它会被允许当作材料）。
    """
    return (row.get("quality") or "").strip().startswith("★")


def _floats_only(args) -> int:
    """只补 min/max 磨损：逐件 `info/good`，带件级缓存，可中断续跑。

    为什么必须逐件查：`container_detail` 只给 id/名称/稀有度/类别/价格，
    **不给磨损区间**；而五合一的磨损投影正需要"产物自己"的区间。
    """
    if LOCK.exists() and not args.force:
        raise SystemExit(f"已经有实例在跑（锁文件 {LOCK}）。确认没有别的实例时用 --force。")
    DATA.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    LOCK.write_text("running", encoding="utf-8")
    try:
        return _fetch_floats(token(), limit=args.floats_limit)
    finally:
        LOCK.unlink(missing_ok=True)


def _fetch_floats(tok: str, *, limit: int = 0) -> int:
    # 注意：这里产出的只是**原始档位区间**，不是能直接用于磨损公式的区间。
    # 归一化要的是"皮肤整款区间"，必须再跑 tools/_impl/fix_ranges.py 校正（并带可信标记）。
    out_path = DATA / "raw_float_ranges.json"
    catalog_path = DATA / "catalog.json"
    if not catalog_path.is_file():
        raise SystemExit("先跑一次（联网或 --from-cache）生成 catalog.json")
    special = [r for r in json.loads(catalog_path.read_text(encoding="utf-8"))
               if is_knife_or_glove(r)]
    ranges: dict[str, list[float]] = {}
    if out_path.is_file():
        ranges = json.loads(out_path.read_text(encoding="utf-8"))
    todo = [r for r in special if str(r["item_id"]) not in ranges]
    if limit:
        todo = todo[:limit]
    print(f"特殊物品 {len(special)} 件，已有区间 {len(ranges)} 件，本轮补 {len(todo)} 件",
          flush=True)
    got = 0
    for i, row in enumerate(todo, 1):
        iid = row["item_id"]
        cf = CACHE / f"float_{iid}.json"
        if cf.is_file():
            info = json.loads(cf.read_text(encoding="utf-8"))
        else:
            try:
                resp = call(f"/api/v1/info/good?id={iid}", None, tok)
            except SystemExit as e:
                print(f"    ! 跳过 {iid}：{str(e).splitlines()[0][:80]}", flush=True)
                continue
            info = ((resp.get("data") or {}).get("goods_info") or {})
            cf.write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
        mn, mx = info.get("min_float"), info.get("max_float")
        if mn is None or mx is None:
            continue
        try:
            ranges[str(iid)] = [float(mn), float(mx)]
            got += 1
        except (TypeError, ValueError):
            continue
        if i % 25 == 0:
            print(f"    … {i}/{len(todo)}（已拿到 {got}）", flush=True)
    out_path.write_text(json.dumps(ranges, sort_keys=True), encoding="utf-8")
    print(f"本轮补到 {got} 件；累计 {len(ranges)}/{len(special)} 件 → data/raw_float_ranges.json",
          flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="抓 CSQAQ 目录 → src/data/")
    ap.add_argument("--pages", type=int, default=None, help="只抓前 N 页（试权限用）")
    ap.add_argument("--from-containers", action="store_true",
                    help="强制走公开路径（收藏品 + 包含物）")
    ap.add_argument("--only-cases", action="store_true",
                    help="只取武器箱/掉落类（五合一的箱池只在这些里面）")
    ap.add_argument("--force", action="store_true",
                    help="忽略并发锁（确认没有别的实例在跑再用）")
    ap.add_argument("--from-cache", action="store_true",
                    help="不联网：只用 data/raw 里已有的缓存生成数据集（可离线复现）")
    ap.add_argument("--container-ids", default=None,
                    help="只抓这几个收藏品/箱（逗号分隔）—— 补抓缺失的池时用")
    ap.add_argument("--floats", action="store_true",
                    help="给特殊物品补 min/max 磨损（逐件 info/good，可中断续跑）")
    ap.add_argument("--floats-limit", type=int, default=0,
                    help="本次最多补几件（0 = 不限）")
    args = ap.parse_args()

    ONLY_CASES[0] = bool(args.only_cases)
    FROM_CACHE[0] = bool(args.from_cache)
    if args.container_ids:
        ONLY_IDS[0] = [int(x) for x in str(args.container_ids).replace("，", ",").split(",")
                       if x.strip()]
    if args.floats:
        return _floats_only(args)
    if LOCK.exists() and not args.force:
        raise SystemExit(
            f"已经有实例在跑（锁文件 {LOCK}）。\n"
            "  CSQAQ 单 IP 限速，两个实例并行只会互相踩 429。\n"
            "  确认没有别的实例时用 --force，或删掉那个锁文件。")
    DATA.mkdir(parents=True, exist_ok=True)
    LOCK.write_text("running", encoding="utf-8")
    try:
        return _run(args)
    finally:
        LOCK.unlink(missing_ok=True)


def _run(args) -> int:
    tok = "" if FROM_CACHE[0] else token()

    items: list[dict] = []
    containers: dict[str, dict] = {}
    if not args.from_containers and not FROM_CACHE[0]:
        try:
            print("① 模板接口 /api/v1/goods/get_goods_template", flush=True)
            items, containers = fetch_template(tok, pages=args.pages)
        except SystemExit as e:
            print(f"   模板接口不可用：{str(e).splitlines()[0]}", flush=True)
            print("   退回公开路径 ……", flush=True)
            items, containers = fetch_via_containers(tok)
    else:
        print("① 公开路径 /api/v1/info/container_data_info + container_detail", flush=True)
        items, containers = fetch_via_containers(tok)

    # 去重（同一 item 可能在多页重复出现）
    by_id: dict[str, dict] = {}
    for row in items:
        t = trim(row)
        # 「普通级」是武器箱箱子本体（如 `幻彩武器箱` 自身作为商品），不是武器皮肤
        if t["item_id"] is None or not t["rarity"] or t["rarity"] == "普通级":
            continue
        prev = by_id.get(str(t["item_id"]))
        if prev is None:
            by_id[str(t["item_id"])] = t
        else:
            prev["containers"] = sorted(set(prev.get("containers") or [])
                                        | set(t.get("containers") or []))
            for k in ("min_float", "max_float", "market_hash_name"):
                if prev.get(k) in (None, "") and t.get(k) not in (None, ""):
                    prev[k] = t[k]

    catalog = sorted(by_id.values(), key=lambda r: r["item_id"])
    (DATA / "catalog.json").write_text(
        json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
    (DATA / "containers.json").write_text(
        json.dumps(containers, ensure_ascii=False, sort_keys=True), encoding="utf-8")

    rows_by_id = {r["item_id"]: r for r in catalog}

    # 特殊物品（刀/手套）不再单独落盘：`catalog.json` 里就在（按 `★` 可筛）
    special = [r for r in catalog if is_knife_or_glove(r)]

    # —— 顺便产出：箱子 → 池（含五合一的 contains_rare）——
    pools: dict[str, dict[str, list[int]]] = {}
    for r in catalog:
        for cid in r.get("containers") or []:
            pools.setdefault(str(cid), {}).setdefault(r["rarity"], []).append(r["item_id"])
    (DATA / "pools.json").write_text(
        json.dumps(pools, ensure_ascii=False, sort_keys=True), encoding="utf-8")

    rare: dict[str, list[int]] = {}
    for cid, per_rarity in pools.items():
        # 刀在「隐秘」桶里、手套在「非凡」桶里，所以**每个稀有度桶都要看**，
        # 再用 ★ 判定是不是刀/手套。
        ids = [i for bucket in per_rarity.values() for i in bucket
               if is_knife_or_glove(rows_by_id.get(i) or {})]
        if ids:
            rare[cid] = sorted(ids)
    rare = {cid: v for cid, v in rare.items() if v}

    missing_float = sum(1 for r in special if r["min_float"] is None
                        or r["max_float"] is None)
    print()
    print(f"物品 {len(catalog)} 条（有磨损区间 "
          f"{sum(1 for r in catalog if r['min_float'] is not None)} 条）")
    print(f"特殊物品 {len(special)} 条，其中缺磨损区间 {missing_float} 条"
          f"  （在 catalog.json 内，按 ★ 可筛）")
    print(f"有刀/手套池的箱子 {len(rare)} 个"
          f"（池合计 {sum(len(v) for v in rare.values())} 项；由 catalog 现算）")
    print(f"收藏品/箱 {len(containers)} 个 → data/containers.json")
    print(f"池（箱/收藏品 → 稀有度 → 物品）→ data/pools.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
