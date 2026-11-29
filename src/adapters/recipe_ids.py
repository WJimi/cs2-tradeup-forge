#!/usr/bin/env python3
"""把一份 cs2up 炼金配方，翻译成 BUFF 上的筛选链接。

它只做三件事，对应链路的前三步：

    ① cs2up 配方              -> 材料的 market_hash_name、磨损区间、数量
    ② CSQAQ 批量价格接口       -> CSQAQ 的 goodId（顺带给 BUFF 参考价）
    ③ CSQAQ 单件详情接口       -> BUFF 的 buff_id
    ④ 拼出 BUFF 商品页的筛选 URL（这一步不联网，纯字符串拼接）

只用 Python 标准库，不需要 pip install。

用法：

    # 只看配方（不联网、不需要令牌）
    python3 recipe_ids.py --recipe 49232 --dry-run

    # 跑完整流程，令牌从环境变量读
    CSQAQ_TOKEN=你的令牌 python3 recipe_ids.py --recipe 49232

    # 不设环境变量也行，会提示你粘贴（输入时不显示）
    python3 recipe_ids.py --recipe 49232

    # 看看 CSQAQ 服务器看到的「本机出口 IP」是哪个（排查白名单用）
    python3 recipe_ids.py --check-ip

    # 令牌写进文件，省得每次输入（把令牌单独一行放进 .csqaq_token）
    python3 recipe_ids.py --recipe 49232 --token-file .csqaq_token

    # 只查一个饰品名字
    python3 recipe_ids.py --name "MAC-10 | Storm Camo (Field-Tested)"
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
import paths

CS2UP = "https://cs2up.cn"
CSQAQ = "https://api.csqaq.com"

# 排序字段的中文名：接口只认英文键，但进度提示和界面上给人看的一律用中文。
# 这里是一处，run_pipeline / smart 都从这里引。
SORT_ZH = {
    "break_even": "保本率",
    "max_output_multiple": "倍数",
    "cost": "成本",
    "expected_profit": "预期利润",
    "roi": "ROI",
    "max_output": "最贵产物",
}
SORT_DIR_ZH = {"desc": "降序", "asc": "升序"}

# CSQAQ 限速 1 次/秒，留点余量
CSQAQ_INTERVAL = 1.2

# 如果你在 cs2up 登录了（将来订阅了也一样），把登录令牌放到这些文件之一，
# 程序就会带上 Authorization: Bearer <token> —— 和网页发出来的是同一个头。
CS2UP_TOKEN_NAMES = ("cs2up_token.txt", ".cs2up_token")

_last_call = 0.0


_QUIET = 0


@contextmanager
def quiet():
    """临时闭嘴：批量拉详情/换 ID 时，内部逐条进度不刷屏。

    只抑制 `say()`；调用方自己的汇总行照打。
    """
    global _QUIET
    _QUIET += 1
    try:
        yield
    finally:
        _QUIET -= 1


def say(msg: str = "") -> None:
    """立刻打印，不等缓冲区——免得看起来像"没反应"。"""
    if _QUIET:
        return
    print(msg, flush=True)


def polite_sleep() -> None:
    """两次 CSQAQ 调用之间至少隔 CSQAQ_INTERVAL 秒。"""
    global _last_call
    wait = CSQAQ_INTERVAL - (time.time() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.time()


def cs2up_token() -> str:
    """cs2up 的登录令牌：先看环境变量 CS2UP_TOKEN，再看同目录的文件。"""
    token = (os.environ.get("CS2UP_TOKEN") or "").strip()
    if token:
        return token
    for name in CS2UP_TOKEN_NAMES:
        for p in (paths.ROOT / name, paths.SRC / name):
            try:
                if p.is_file():
                    t = p.read_text(encoding="utf-8").strip()
                    if t:
                        return t
            except OSError:
                pass
    return ""


def get_json(url: str, headers: dict | None = None, payload: dict | None = None) -> dict:
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    hdrs = dict(headers or {})
    # 对 cs2up 的请求，有令牌就带上——这正是网页发出的那个头
    if "cs2up.cn" in url:
        token = cs2up_token()
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, headers=hdrs)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    # 网络抖动（SSL EOF、连接被重置）在批量跑的时候一定会遇到。
    # 分两件事处理：网络层的错重试两次；HTTP 状态码（4xx）不重试，直接带提示报出来。
    raw = ""
    http_error: urllib.error.HTTPError | None = None
    net_error: Exception | None = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                raw = resp.read().decode("utf-8", "replace")
            break
        except urllib.error.HTTPError as e:
            # 429 是限速，不是"请求错了"：退避后重试，别把整轮 k 打断。
            if e.code == 429 and attempt < 3:
                wait = 15 * (2 ** attempt)
                say(f"  · CSQAQ 429 限速，等 {wait}s 再试（{attempt + 1}/3）")
                time.sleep(wait)
                continue
            http_error = e
            break
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            net_error = e
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))

    if http_error is not None:
        raw = http_error.read().decode("utf-8", "replace")
        e = http_error
        hint = ""
        if e.code in (400, 401, 403) and "csqaq.com" in url:
            hint = ("\n  提示：这个状态码通常意味着「令牌不对」或「本机出口 IP 不在白名单」。\n"
                    "  先跑 python3 recipe_ids.py --check-ip 看看 CSQAQ 会看到的地址是哪个。")
        elif e.code == 403:
            hint = ("\n  提示：cs2up 明确说「当前账号无权查看该配方详情」——"
                    "这是权限问题（会员/订阅档位），不是本机的问题。\n"
                    "  如果有订阅：把登录令牌放进 cs2up_token.txt（见 docs/使用手册.md）。")
        elif e.code == 409:
            hint = ("\n  提示：这是「配方列表过期」——版本变了，编号跟着换了一批。\n"
                    "  重新拉一次列表（或直接重跑这条命令）就会用上新的版本号。")
        elif e.code == 429:
            hint = "\n  提示：请求太快了，CSQAQ 单 IP 限速 1 次/秒。"
        raise SystemExit(f"[HTTP {e.code}] {url}\n{raw[:500]}{hint}") from None

    if net_error is not None:
        raise SystemExit(
            f"[网络错误] {url}\n  {net_error}\n"
            "  提示：连不上时先确认这台机器能上网（比如浏览器能打开 cs2up.cn）。\n"
            "  已经自动重试过 3 次了。"
        ) from None

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise SystemExit(f"[返回不是 JSON] {url}\n{raw[:500]}") from None


# ---------------------------------------------------------------- ① cs2up

def fetch_recipe(detail_id: int, version: str | None = None) -> dict:
    """拉一份配方的详情。

    必须先取到「当前版本」再查详情：配方是按版本整体重算的，
    同一个 detail_id 在不同版本里可能是完全不同的配方。
    version 传了就用它（列表是用那个版本渲染的）；不传就现取当前版本。
    """
    if version:
        say(f"① 用列表那一版的版本号查详情：{version}")
    else:
        say("① 正在读 cs2up 当前版本 ...")
        head = get_json(f"{CS2UP}/api/recipes?mode=spot&page=1&page_size=1")
        version = str(head.get("version") or "")
        say(f"   当前版本 {version}")
    say(f"   正在拉取配方 {detail_id} 的详情 ...")
    url = f"{CS2UP}/api/recipe-detail?mode=spot&id={detail_id}&version={urllib.parse.quote(version)}"
    data = get_json(url)
    if not data.get("ok") or "recipe" not in data:
        raise SystemExit(f"配方拉取失败：{json.dumps(data, ensure_ascii=False)[:400]}")
    data["recipe"]["_version"] = data.get("version", "")
    return data["recipe"]


def current_version() -> str:
    """只问当前版本号——用来判断"列表是不是过期了"。"""
    data = get_json(f"{CS2UP}/api/recipes?mode=spot&page=1&page_size=1")
    return str(data.get("version") or "")


def list_recipes(limit: int, sort_by: str = "roi", sort_dir: str = "desc",
                 extra: dict | None = None) -> tuple[list[dict], str]:
    """按条件列出配方，用来挑一个 detail_id 去跑。

    返回 (配方列表, 版本号)。**版本号要留着**——详情接口必须带同一个版本，
    而且列表页显示的内容只对那一版有效（版本一变，编号指向的东西就换了）。

    extra 放 cs2up 列表接口的其他筛选参数，例如
    {"cost_min": "5", "cost_max": "30", "collection": "...", "output_name": "..."}。
    """
    say(f"正在拉取配方（按 {SORT_ZH.get(sort_by, sort_by)} "
        f"{SORT_DIR_ZH.get(sort_dir, sort_dir)}，取 {limit} 份）...")
    out: list[dict] = []
    version = ""
    page = 1
    while len(out) < limit:
        size = min(20, limit - len(out))
        params = {
            "mode": "spot",
            "page": str(page),
            "page_size": str(size),
            "sort_by": sort_by,
            "sort_dir": sort_dir,
        }
        for k, v in (extra or {}).items():
            if v not in (None, ""):
                params[k] = str(v)
        data = get_json(f"{CS2UP}/api/recipes?{urllib.parse.urlencode(params)}")
        version = str(data.get("version") or version)
        rows = data.get("recipes") or []
        if not rows:
            break
        out.extend(rows)
        page += 1
        if page > 5:
            break
    return out[:limit], version


# --------------------------------------------------------------- ②③ CSQAQ

def csqaq_headers(token: str) -> dict:
    return {"ApiToken": token, "Accept": "application/json"}


_bind_tried = False


def bind_local_ip(token: str) -> None:
    """把「本次请求的出口 IP」绑进白名单。

    官方接口 POST /api/v1/sys/bind_local_ip，限速 30 秒/次，
    说明里写着「适用于非固定 IP 场景」——开 VPN、换网络之后重绑一次就能继续用。
    """
    global _bind_tried
    _bind_tried = True
    say("  · 检测到 401/403，尝试把当前出口 IP 绑进白名单 ...")
    try:
        resp = get_json(f"{CSQAQ}/api/v1/sys/bind_local_ip",
                        headers=csqaq_headers(token), payload={})
        say(f"  · {resp.get('msg')}  {resp.get('data')}")
    except SystemExit as e:
        say(f"  · 绑定没成功：{e}")


def csqaq_request(token: str, url: str, payload: dict | None = None) -> dict:
    """CSQAQ 专用请求：碰到 401/403 就自动重绑一次 IP 再试。"""
    try:
        return get_json(url, headers=csqaq_headers(token), payload=payload)
    except SystemExit as e:
        text = str(e)
        if ("HTTP 401" in text or "HTTP 403" in text) and not _bind_tried:
            bind_local_ip(token)
            return get_json(url, headers=csqaq_headers(token), payload=payload)
        raise


def batch_good_ids(token: str, names: list[str]) -> dict:
    """名字 -> goodId + BUFF/悠悠/Steam 参考价。一次最多 50 个名字。"""
    out: dict[str, dict] = {}
    for i in range(0, len(names), 50):
        chunk = names[i : i + 50]
        polite_sleep()
        try:
            resp = csqaq_request(
                token,
                f"{CSQAQ}/api/v1/goods/getPriceByMarketHashName",
                payload={"marketHashNameList": chunk},
            )
        except SystemExit as e:
            # 某一批失败不该让整条链路退出：这一批记为"没查到"，后面按缺价处理。
            print(f"  ! 批量查价失败（第 {i // 50 + 1} 批）：{str(e).splitlines()[0][:80]}")
            continue
        data = resp.get("data") or {}
        hit = data.get("success") or {}
        out.update(hit)
        missed = [n for n in chunk if n not in hit]
        if missed:
            print(f"  ! 这 {len(missed)} 个名字没查到：")
            for n in missed:
                print(f"      {n}")
        # 返回里除了 success 之外还有别的分组时，原样提示出来
        for key, value in data.items():
            if key != "success" and value:
                print(f"  ! 返回里的 {key}：{json.dumps(value, ensure_ascii=False)[:300]}")
    return out


_STATIC_BUFF_BY_GOOD_ID: dict[int, int] | None = None


def _static_buff_map() -> dict[int, int]:
    """懒加载本地静态字典（`src/data/catalog.json` + `csqaq_cache.json`）里的 `good_id -> buff_id`。

    `buff_id` 是静态身份，固化在本地数据层后不需要每次再去打一次 `/api/v1/info/good`。
    """
    global _STATIC_BUFF_BY_GOOD_ID
    if _STATIC_BUFF_BY_GOOD_ID is not None:
        return _STATIC_BUFF_BY_GOOD_ID
    out: dict[int, int] = {}
    data_dir = paths.SRC / "data"
    cat_path = data_dir / "catalog.json"
    if cat_path.is_file():
        try:
            for r in json.loads(cat_path.read_text(encoding="utf-8")):
                iid = r.get("item_id")
                bid = (r.get("ids") or {}).get("buff")
                if iid is not None and bid is not None:
                    out[int(iid)] = int(bid)
        except Exception:  # noqa: BLE001
            pass
    cache_path = paths.CSQAQ_CACHE
    if cache_path.is_file():
        try:
            for k, v in json.loads(cache_path.read_text(encoding="utf-8")).items():
                if k.startswith("good:") and isinstance(v, dict):
                    iid, bid = v.get("id"), v.get("buff_id")
                    if iid is not None and bid is not None:
                        out.setdefault(int(iid), int(bid))
        except Exception:  # noqa: BLE001
            pass
    _STATIC_BUFF_BY_GOOD_ID = out
    return out


def buff_id_of(token: str, good_id: int) -> tuple[int | None, dict]:
    """CSQAQ 的 goodId -> BUFF 的 buff_id（优先查本地静态数据层，未命中才联网）。"""
    cached_bid = _static_buff_map().get(int(good_id))
    if cached_bid is not None:
        return cached_bid, {"id": int(good_id), "buff_id": cached_bid}
    polite_sleep()
    resp = csqaq_request(
        token,
        f"{CSQAQ}/api/v1/info/good?id={good_id}",
    )
    info = (resp.get("data") or {}).get("goods_info") or {}
    bid = info.get("buff_id")
    if bid is not None:
        _static_buff_map()[int(good_id)] = int(bid)
    return bid, info


# ------------------------------------------------------------------ 出口 IP

def check_ip() -> None:
    """体检：报出 Python 版本、脚本位置、令牌有没有找到、以及出口 IP。"""
    say("—— 体检 ——")
    say(f"  Python {sys.version.split()[0]}（{sys.executable}）")
    say(f"  正在运行的脚本：{Path(__file__).resolve()}")
    say(f"  当前目录：{Path.cwd()}")
    found = [str(p) for p in token_candidates(None) if p.is_file()]
    say(f"  令牌文件：{'找到了 ' + '、'.join(found) if found else '还没找到'}"
        f"{'（环境变量 CSQAQ_TOKEN 也有）' if (os.environ.get('CSQAQ_TOKEN') or '').strip() else ''}")
    say("")
    say("正在查询出口 IP——也就是服务端看到的那个地址 ...")
    for url in ("https://api.ipify.org?format=json",
                "https://ipinfo.io/json",
                "https://api.ip.sb/geoip"):
        try:
            with urllib.request.urlopen(url, timeout=15) as resp:
                body = resp.read().decode("utf-8", "replace")
            say(f"  出口 IP：{body[:200]}")
            say("  白名单要绑的就是这个地址（不是 192.168.x.x 那种设备地址）。")
            return
        except Exception as e:  # noqa: BLE001 - 换下一个源
            say(f"  （{url} 查询失败：{e}）")
    say("  三个查询源都没通。可以直接用浏览器打开 https://ip.sb 看。")


# ------------------------------------------------------------------ 令牌

# 令牌可以放在下面任何一个文件里（一行，不加引号）。带点的那个在 Windows 资源管理器里不好建，
# 所以也认普通名字。
TOKEN_FILE_NAMES = (".csqaq_token", "csqaq_token.txt", "token.txt")


def token_candidates(explicit_file: Path | None) -> list[Path]:
    """按优先级列出可能放着令牌的文件。"""
    out: list[Path] = []
    if explicit_file:
        out.append(explicit_file)
    for name in TOKEN_FILE_NAMES:
        for base in (paths.ROOT, paths.SRC):
            p = base / name
            if p not in out:
                out.append(p)
    return out


def resolve_token(explicit_file: Path | None) -> str:
    """按 文件参数 → 环境变量 → 脚本旁边的令牌文件 → 交互输入 的顺序找令牌。"""
    for p in token_candidates(explicit_file):
        try:
            if p.is_file():
                token = p.read_text(encoding="utf-8").strip()
                if token:
                    say(f"令牌：从文件读到（{p.resolve()}）")
                    return token
        except OSError:
            pass

    token = (os.environ.get("CSQAQ_TOKEN") or "").strip()
    if token:
        say("令牌：从环境变量 CSQAQ_TOKEN 读到")
        return token

    if not sys.stdin.isatty():
        raise SystemExit(
            "没有找到令牌，而且当前不是交互终端，没法提示你输入。\n"
            "  二选一：\n"
            f"    1) 把令牌写成一行放进 {paths.CSQAQ_TOKEN}（别加引号）\n"
            f"    2) 用环境变量：CSQAQ_TOKEN=你的令牌 python3 recipe_ids.py --recipe <id>"
        )

    token = getpass.getpass("粘贴 CSQAQ 的 ApiToken（输入时不显示）：").strip()
    if not token:
        raise SystemExit("没有令牌，退出。")
    return token


# ------------------------------------------------------------------ ④ URL

def buff_url(buff_id: int, item: dict, max_price: float | None = None) -> str:
    params = {
        "min_paintwear": f"{float(item['bin_lo']):g}",
        "max_paintwear": f"{float(item['bin_hi']):g}",
        "page_num": "1",
        "sort_by": "price.asc",
    }
    if max_price is not None:
        params["max_price"] = f"{max_price:g}"
    frag = "&".join(f"{k}={v}" for k, v in params.items())
    return f"https://buff.163.com/goods/{buff_id}?from=market#tab=selling&{frag}"


def main() -> int:
    ap = argparse.ArgumentParser(description="cs2up 配方 -> BUFF 筛选链接")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--recipe", type=int, help="cs2up 配方详情 id（detail_id）")
    src.add_argument("--name", help="只查一个 market_hash_name")
    src.add_argument("--check-ip", action="store_true", help="只查本机出口 IP")
    src.add_argument("--list", type=int, metavar="N", help="列出当前 ROI 最高的 N 份配方")
    ap.add_argument("--dry-run", action="store_true", help="只拉配方，不调 CSQAQ")
    ap.add_argument("--max-price", type=float, default=None, help="给每个材料加价格上限")
    ap.add_argument("--token-file", type=Path, default=None, help="从文件读令牌（一行）")
    ap.add_argument("--out", type=Path, default=None, help="结果写到这里（默认 recipe_<id>.json）")
    args = ap.parse_args()

    if args.check_ip:
        check_ip()
        return 0

    if args.list:
        rows, _version = list_recipes(args.list)
        for r in rows:
            say(f"  {r.get('detail_id'):>8}  ROI {float(r.get('roi', 0)) * 100:6.1f}%  "
                f"成本 {r.get('cost')}  期望 {r.get('expected_value')}  {r.get('display_title')}")
        say("\n挑一个 detail_id，再用 --recipe <id> 继续。注意配方会随版本重算，别跨版本使用。")
        return 0

    # ---- ① 拿到材料的名字、磨损区间、数量
    if args.recipe:
        recipe = fetch_recipe(args.recipe)
        items = recipe.get("inputs") or []
        say(f"配方 {args.recipe}：{recipe.get('recipe')}")
        say(f"  版本 {recipe.get('_version')}  成本 {recipe.get('cost')}  期望 {recipe.get('expected_value')}  ROI {recipe.get('roi')}")
        say(f"  材料 {len(items)} 项，共 {sum(i.get('count', 0) for i in items)} 件")
    else:
        items = [{"name": args.name, "count": 1, "bin_lo": 0, "bin_hi": 0}]
        recipe = {"inputs": items}

    for it in items:
        say(f"    - {it.get('cn') or it['name']}  ×{it.get('count')}  磨损 {it.get('bin_lo')}~{it.get('bin_hi')}  配方单价 {it.get('unit_price')}")

    if args.dry_run:
        say("\n（--dry-run：到此为止，没有调用 CSQAQ，也不需要令牌）")
        return 0

    # ---- 令牌
    token = resolve_token(args.token_file)

    # ---- ② 名字 -> goodId（顺带拿到 BUFF 参考价）
    names = [it["name"] for it in items]
    say(f"\n② 批量查 {len(names)} 个名字的 goodId ...")
    priced = batch_good_ids(token, names)

    # ---- ③ goodId -> buff_id
    say(f"\n③ 逐个查 buff_id（限速 1 次/秒，大约 {len(priced) * 1.2:.0f} 秒）...")
    result = []
    for it in items:
        row = {
            "name": it["name"],
            "cn": it.get("cn"),
            "count": it.get("count"),
            "bin_lo": it.get("bin_lo"),
            "bin_hi": it.get("bin_hi"),
            "recipe_unit_price": it.get("unit_price"),
        }
        p = priced.get(it["name"]) or {}
        row["good_id"] = p.get("goodId")
        row["buff_sell_price"] = p.get("buffSellPrice")
        row["buff_sell_num"] = p.get("buffSellNum")
        row["steam_sell_price"] = p.get("steamSellPrice")
        if row["good_id"]:
            buff_id, info = buff_id_of(token, row["good_id"])
            row["buff_id"] = buff_id
            row["buff_url"] = buff_url(buff_id, it, args.max_price) if buff_id else None
            row["turnover_avg_price"] = info.get("turnover_avg_price")
        result.append(row)

    # ---- 打印结果
    say("\n结果：")
    for r in result:
        say(f"\n  {r['cn'] or r['name']}  ×{r['count']}  磨损 {r['bin_lo']}~{r['bin_hi']}")
        say(f"    CSQAQ goodId {r.get('good_id')}   BUFF buff_id {r.get('buff_id')}")
        say(f"    BUFF 全区间最低价 {r.get('buff_sell_price')}（在售 {r.get('buff_sell_num')}）  配方按单价 {r.get('recipe_unit_price')}")
        if r.get("buff_url"):
            say(f"    {r['buff_url']}")

    out = args.out or Path(f"recipe_{args.recipe or 'single'}.json")
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    say(f"\n已写入 {out.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
