#!/usr/bin/env python3
"""验价：产物的报价到底是真的，还是停在半年前的旧价。

为什么需要它：扫描报告里出现过"期望产出 ¥26.82 里 ¥20 来自一件 2.5% 概率、
报价 ¥800 的产物"。那份配方的 89% ROI 全押在这个报价上——
**如果它实际卖不到 800，整份配方的账就是假的。**

买料端的比价（shell.py 里的 b）解决不了这件事，它只看材料。
这个脚本看的是另一端：**产出**。

数据来自 CSQAQ 的 `/api/v1/info/good`：当前 BUFF 买卖价与在售/求购数、
各周期涨跌、成交量与成交均价。

字段口径（核过原始值，很容易看错）：
    sell_price_N      = 相对 N 天前的**涨跌额**，不是 N 天前的价格
    sell_price_rate_N = 涨跌幅
    所以「N 天前价格 = 现价 − 涨跌额」

用法（Windows PowerShell）：

    python verify.py 9689

也可以从 shell.py 里直接按 `y` 调起来（那边会复用同一个函数）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

from pathlib import Path
_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
from adapters import recipe_ids
import ui

CSQAQ = "https://api.csqaq.com"


_BACKOFF = 0.0          # 被 429 之后，后续每个请求之间额外等多久（秒）
_INTERVAL = 1.2         # 正常请求间隔


def _clean(text: str, limit: int = 120) -> str:
    """把服务端返回洗成一行：429 的响应是整页 nginx HTML，直接打到屏幕上很吓人。"""
    import re as _re
    t = _re.sub(r"<[^>]+>", " ", str(text or ""))
    t = _re.sub(r"\s+", " ", t).strip()
    return t[:limit]


def _sleep_between_calls() -> None:
    wait = _INTERVAL + _BACKOFF
    if wait > 0:
        time.sleep(wait)


def csqaq(url: str, payload: dict | None = None, token: str = "") -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    hdrs = {"ApiToken": token, "Accept": "application/json"}
    if data:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        body = _clean(e.read().decode("utf-8", "replace"))
        raise SystemExit(f"[HTTP {e.code}] {url.split('?')[0]}　{body}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise SystemExit(f"[网络错误] {url.split('?')[0]}　{_clean(e)}") from None


def call_retry(url: str, payload: dict | None, token: str, tries: int = 4) -> dict:
    """失败就重试。**重试期间不刷屏**——只有最终失败才报，报的时候把最后那个错带上。

    429（限速）与普通网络抖动分开处理：
      * 429：指数退避（15 / 30 / 60 秒），并把 `_BACKOFF` 抬高，
        让后续请求自动放慢——否则下一份配方马上又撞 429；
      * 其它：2 / 4 / 6 秒短退避。
    """
    global _BACKOFF
    last: Exception | None = None
    for i in range(tries):
        try:
            resp = csqaq(url, payload, token)
            _BACKOFF = 0.0                 # 成功一次就把节奏恢复正常
            return resp
        except SystemExit as e:
            last = e
            msg = str(e)
            if "429" in msg:
                _BACKOFF = min(30.0, max(6.0, _BACKOFF * 2))
                wait = min(60.0, 15.0 * (2 ** i))
                time.sleep(wait)
            else:
                if i < tries - 1:
                    time.sleep(2 + 2 * i)
            if i == tries - 1:
                raise
    return {}


def prices_of(token: str, names: list[str]) -> dict:
    """一批 market_hash_name → CSQAQ 的价格记录（每 50 个一次请求）。"""
    out: dict = {}
    for i in range(0, len(names), 50):
        resp = call_retry(f"{CSQAQ}/api/v1/goods/getPriceByMarketHashName",
                          {"marketHashNameList": names[i:i + 50]}, token)
        out.update((resp.get("data") or {}).get("success") or {})
        _sleep_between_calls()
    return out


def collect_rows(outs: list[dict], priced: dict, token: str) -> list[dict]:
    """把配方的产物逐个查成一行核价记录（每个产物一次 CSQAQ 调用）。

    查不到的字段就留空——表里宁可显示「—」，也不拿别的价冒充这个价。
    """
    rows = []
    for o in outs:
        name = str(o.get("name") or "")
        cn = str(o.get("cn") or name)
        gid = (priced.get(name) or {}).get("goodId")
        info = {}
        info_error = ""
        reason = "ok"
        now = None
        sell_num_live = None

        # ① 先直查 BUFF 公开在售价（最准、与页面一致）
        bid = None
        try:
            from services.local_search import buff_id_by_tier
            bid = int(o.get("buff_id") or 0) or buff_id_by_tier(cn)
        except Exception:                        # noqa: BLE001
            bid = int(o.get("buff_id") or 0) or None
        if bid:
            from adapters.buff import sell_order_lowest
            live = sell_order_lowest(bid)
            if live and live.get("price"):
                now = float(live["price"])
                sell_num_live = live.get("count")
            else:
                reason = (live or {}).get("reason") or "no_listing"
            time.sleep(1.2)
        else:
            reason = "no_mapping"

        # ② BUFF 直查没拿到 → 退回 CSQAQ 详情 / 批量价（标降级）
        if now is None and gid:
            try:
                info = ((call_retry(f"{CSQAQ}/api/v1/info/good?id={gid}", None, token)
                         .get("data") or {}).get("goods_info") or {})
                _sleep_between_calls()
            except SystemExit as e:
                info_error = _clean(str(e).splitlines()[0], 80)
        rec = priced.get(name) or {}
        fallback_from = reason
        if now is None:
            now = (float(info.get("buff_sell_price") or 0)
                   or float(rec.get("buffSellPrice") or 0) or None)
            if now is not None and fallback_from != "ok":
                reason = "csqaq_fallback"
        rows.append({
            "cn": str(o.get("cn") or name), "prob": float(o.get("probability") or 0),
            # 「参考价」那一列：cs2up 配方就是配方站报价；本地配方是生成器的估价，
            # 由 `price_source` 带上口径，界面据此改列名。
            "cs2up": float(o.get("price") or 0),
            "price_source": str(o.get("price_source") or "cs2up"),
            "now": now,
            "price_error": info_error,
            "price_reason": reason,
            "price_note": (fallback_from if reason == "csqaq_fallback" else ""),
            "sell_num": sell_num_live if sell_num_live is not None else info.get("buff_sell_num"),
            "chg15": info.get("sell_price_15"),
            "chg30": info.get("sell_price_30"),
            "chg90": info.get("sell_price_90"),
            "rate30": info.get("sell_price_rate_30"),
            "buy_num": info.get("buff_buy_num"),
            "buy_price": float(info.get("buff_buy_price") or 0) or None,
            # 注意：turnover 是 **Steam** 的成交量，而且数据很旧（见 period_at）。
            # 判断"BUFF 上能不能卖掉"要靠求购（buy_num/buy_price），不是这个。
            "turnover": info.get("turnover_number"),
            "period_at": str(info.get("period_at") or "")[:10],
        })
    return rows


def analyse(rows: list[dict], cost: float, fee: float = 0.0) -> dict:
    """这份配方的产出端结论：期望、扣费后 ROI、安全垫、风险标签。**不打印**。

    render_prices（命令行验价）和推荐详情（shell 里的 kv）都调用它，
    这样两边一定是同一套算法、同一个基准，不会各说一套数。
    """
    if not rows or cost <= 0 or not any(r["now"] for r in rows):
        return {}
    ev_cs2up = sum(r["prob"] * r["cs2up"] for r in rows)
    ev_now = sum(r["prob"] * (r["now"] or r["cs2up"]) for r in rows)
    keep = 1 - fee                      # 按当前费率折算到手价（fee=0 时就是现价）
    top = max(rows, key=lambda r: r["prob"] * r["cs2up"])
    others = sum(r["prob"] * (r["now"] or r["cs2up"]) for r in rows if r is not top)
    breakeven = (cost - others) / top["prob"] if top["prob"] else float("inf")
    top_now = top["now"] or 0

    flags = []
    if top_now and breakeven > top_now:
        flags.append(("已经倒挂",
                      f"它得卖到 {ui.money(breakeven)} 才保本，但现价只有 {ui.money(top_now)}"))
    if top["cs2up"] and top_now:
        gap = top_now / top["cs2up"] - 1
        if abs(gap) > 0.20:
            flags.append(("报价对不上", f"cs2up 说 {ui.money(top['cs2up'])}，"
                                        f"BUFF 现价 {ui.money(top_now)}（差 {gap * 100:+.0f}%）"))
    # 价格趋势只看 30 天口径：这是 7 天半一轮的玩法，拿半年趋势吓人是用错时间尺度。
    old30 = (top["now"] - float(top["chg30"])) if (top_now and top.get("chg30") is not None) else None
    if old30 and top_now and old30 > top_now * 1.2:
        flags.append(("近一个月在跌", f"30 天前 {ui.money(old30)} → 现在 {ui.money(top_now)}"
                                      f"（跌 {100 - top_now / old30 * 100:.0f}%）"))
    # 「卖不卖得掉」看 BUFF 的求购：有人挂买单，你就能立刻脱手。
    # 注意：`buy_num is None` 代表**未查求购字段**（如本地快照模式只存了在售价），
    # 不能当成 `buy_num == 0` 虚报“没人接盘”（缺数据不许猜）。
    if "buy_num" in top and top.get("buy_num") is not None:
        if not top.get("buy_num"):
            flags.append(("没人接盘", "头号产物在 BUFF 上没有求购单——只能挂着等买家"))
        elif top.get("buy_price") and top_now and top["buy_price"] < top_now * 0.8:
            flags.append(("求购价低", f"要立刻卖只能卖 {ui.money(top['buy_price'])}，"
                                      f"比现价 {ui.money(top_now)} 低 "
                                      f"{100 - top['buy_price'] / top_now * 100:.0f}%"))
    checked_bids = [r for r in rows if r.get("buy_num") is not None]
    dead = [r for r in checked_bids if not r.get("buy_num")]
    if checked_bids and len(dead) >= max(2, len(checked_bids) // 3):
        flags.append(("整体没人接盘",
                      f"{len(checked_bids)} 个产物里有 {len(dead)} 个在 BUFF 上没有求购单——"
                      f"抽到它们只能挂着等（不是卖不掉，是卖得慢）"))

    return {
        "ev_cs2up": ev_cs2up, "ev_now": ev_now,
        "all_now": all(r["now"] for r in rows),
        "roi_cs2up_net": ev_cs2up * keep / cost - 1,
        "roi_net": ev_now * keep / cost - 1,
        "real_roi": ev_now / cost - 1,
        "top": top, "top_now": top_now, "breakeven": breakeven,
        "cushion": (1 - cost / ev_now) if ev_now > cost else None,
        "flags": flags, "fee": fee,
    }


def render_prices(rows: list[dict], cost: float, *, name_width: int = 26,
                  cost_label: str = "成本", fee: float = 0.0) -> dict:
    """把一张核价表画出来，并给出期望、安全垫、风险标签。

    单独拿出来是因为：智能搜在第 ⑤ 步已经查过这些产物了，推荐详情要显示的是
    **同一份数据**。再联网查一遍会得到两张时间点不同、数字略有差别的表，
    看起来就像两个结论——那正是"kv 和 y 冗余"的来源。

    cost 是拿来做基准的成本：命令行里是配方价，推荐详情里必须传**真实成本**，
    否则同一份配方会出现两个 ROI（配方价算一遍、真实成本再算一遍）。
    fee > 0 时 ROI 按扣费后算，和推荐表的数保持一致。
    """
    if not rows:
        print(ui.yellow("没有核价数据，验不了。"))
        return {}
    print()
    table = []
    # 产物表统一按**展示价**（BUFF 现价，缺则回退报价）降序。
    for i, r in enumerate(sorted(rows,
                                 key=lambda x: -(x.get("now") or x.get("cs2up") or 0)), 1):
        def cell(v):
            return ui.money(v) if v else ui.dim("—")

        def before(chg):
            if r["now"] is None or chg is None:
                return ui.dim("—")
            return ui.money(r["now"] - float(chg))

        diff = ""
        if r["now"] and r["cs2up"]:
            gap = r["now"] / r["cs2up"] - 1
            diff = ui.green(f"{gap * 100:+.0f}%") if gap > 0.02 else (
                ui.yellow(f"{gap * 100:+.0f}%") if gap > -0.05 else ui.red(f"{gap * 100:+.0f}%"))
        rate = r.get("rate30")
        rate_s = ui.dim("—") if rate is None else (
            ui.green(f"{float(rate):+.1f}%") if float(rate) > 0 else ui.red(f"{float(rate):+.1f}%"))
        # 求购 = 有人挂着买单 → 你能立刻卖给他。这才是"卖不卖得掉"的直接证据。
        bn, bp = r.get("buy_num"), r.get("buy_price")
        if bn:
            bid = f"{bn} 单" + (f" @{ui.money(bp)}" if bp else "")
            bid = ui.green(bid)
        elif bn == 0:
            bid = ui.red("无人求购")
        else:
            # None = 这次没查求购（BUFF 直查不给求购字段），不能报成"没人要"
            bid = ui.dim("未查")
        table.append([str(i), r["cn"][:name_width], f"{r['prob'] * 100:.1f}%",
                      cell(r["cs2up"]),
                      ui.price(r["now"], over=cost) if r["now"] else ui.dim("—"), diff,
                      bid,
                      str(r["sell_num"] if r["sell_num"] is not None else "—"),
                      before(r.get("chg15")), before(r.get("chg30")), rate_s])
    # 本地配方没有配方站报价；那一列是生成器按磨损档位估出来的，列名要说清。
    ref_label = ("参考价" if any(str(r.get("price_source") or "cs2up") != "cs2up"
                                 for r in rows) else "cs2up")
    print(ui.table(["#", "产物", "概率", ref_label, "BUFF现价", "价差",
                    "BUFF求购", "在售", "15天前", "30天前", "30天涨跌"],
                   table, [">", "<", ">", ">", ">", ">", "<", ">", ">", ">", ">"]))
    if ref_label == "cs2up":
        print(ui.dim("  价差 = BUFF现价 vs cs2up 报价。差得远 = cs2up 的价源不新鲜。"))
    else:
        print(ui.dim("  价差 = BUFF现价 vs 本地生成器估价（参考价列的口径见配方）。"))
    print(ui.dim("  求购 = 挂在那里的买家。有求购价，你就能按那个价立刻卖出去，不用等。"))
    old_period = next((r["period_at"] for r in rows if r.get("period_at")), "")
    if old_period:
        print(ui.dim(f"  （CSQAQ 还返回一个 Steam 成交量，但它的所属时段是 {old_period}——"
                     f"不是最近的，所以这里不再拿它判断流动性。见 docs/使用手册.md。）"))

    info = analyse(rows, cost, fee)
    if not info:
        print(ui.yellow("\n  一个现价都没查到，验不了。"))
        return {}
    ev_cs2up, ev_now = info["ev_cs2up"], info["ev_now"]
    roi_label = "扣费后 ROI" if fee else "ROI"
    print()
    print(f"  期望产出：cs2up 算 {ui.money(ev_cs2up)}　→　用真实价重算 "
          f"{ui.bold(ui.money(ev_now))}"
          f"（{'全部用 BUFF 现价' if info['all_now'] else '缺的用 cs2up 价补'}）")
    roi_now = ui.bold(f"{info['roi_net'] * 100:+.1f}%")
    print(f"  {roi_label}（对 {cost_label} {ui.money(cost)}）："
          f"{info['roi_cs2up_net'] * 100:+.1f}%　→　{roi_now}")

    top, breakeven, top_now = info["top"], info["breakeven"], info["top_now"]

    print()
    # 归零点有两种说法，「统一跌幅」那种更稳，所以放在前面：
    #   「所有产物价格一起跌 X%，整份配方才归零」——一个数，永远有意义
    # 单件那种（只动头号产物）只在它确实构成"地板"时才有意义：
    #   算出来是负数，说明别的产物自己就够本了，这件白送也不亏——
    #   那是好事，不是"跌到 -0.46"。
    if cost > 0:
        if info["cushion"] is not None:
            drop = ui.bold(f"{info['cushion'] * 100:.0f}%")
            print(f"  {ui.dim('安全垫')}：所有产物价格一起跌 {drop} 才归零"
                  f"（现在 {ui.money(ev_now)}，{cost_label} {ui.money(cost)}）")
        else:
            print(ui.red(f"  已经是亏的：真实期望 {ui.money(ev_now)} 低于成本 {ui.money(cost)}"))

    if breakeven > 0:
        print(f"  {ui.dim('最脆弱的一件')}：{top['cn']}（期望的 "
              f"{top['prob'] * top['cs2up'] / ev_cs2up * 100:.0f}% 靠它）单独跌到 "
              f"{ui.money(breakeven)} 才会让配方归零")
        if top_now:
            line = f"          现价 {ui.money(top_now)}"
            if breakeven > 0 and top_now > breakeven:
                line += f"，还有 {top_now / breakeven:.1f} 倍的距离"
            print(line)
    else:
        print(ui.dim(f"  最脆弱的一件：{top['cn']} 之外的其他产物已经盖住成本——"
                     f"这件就算跌到 0 也不会让配方归零"))

    for tag, f in info["flags"]:
        print(ui.red(f"          ← [{tag}] {f}"))

    return info


def verify_recipe(recipe: dict, token: str, *, name_width: int = 26) -> dict:
    """现查一遍并打印：命令行 `python src\\services\\verify.py <id>` 走的就是这条路。

    推荐详情（`kv`）不走这里——它用第 ⑤ 步已经查好的数据，见 render_prices。
    """
    cost = float(recipe.get("cost") or 0)
    outs = recipe.get("outputs") or []
    if not outs:
        print(ui.yellow("这份配方没有产物数据，验不了。"))
        return {}
    print(ui.dim(f"① 把 {len(outs)} 个产物名字换成 goodId ..."))
    priced = prices_of(token, [str(o.get("name") or "") for o in outs])
    return render_prices(collect_rows(outs, priced, token), cost, name_width=name_width)


def main() -> int:
    ap = argparse.ArgumentParser(description="验产物的报价是不是真的")
    ap.add_argument("detail_id", type=int, help="cs2up 配方 id")
    ap.add_argument("--no-color", action="store_true")
    args = ap.parse_args()
    if args.no_color:
        ui.set_color(False)

    token = recipe_ids.resolve_token(None)
    recipe = recipe_ids.fetch_recipe(args.detail_id)
    print()
    print(ui.bold(str(recipe.get("recipe"))))
    print(f"  成本 {ui.money(recipe.get('cost'))}   产物 {len(recipe.get('outputs') or [])} 种")
    verify_recipe(recipe, token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
