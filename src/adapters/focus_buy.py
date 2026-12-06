#!/usr/bin/env python3
"""在 BUFF 页面上把符合磨损区间的最便宜几件「关注」掉。

这是「执行端」：给一份采购清单（recipe_*.json，由 recipe_ids.py 生成），
它打开浏览器，逐行核对磨损，只点真正落在区间里的，然后回头确认状态真的翻了。

它**只点关注，不碰付款**——付款由人在收藏页手动完成，这是设计上的边界。

## 如果以后要接第二个平台（悠悠有品、Steam 市场……）

这个文件是程序里**唯一**跟"某个平台长什么样"绑在一起的地方。换个平台，只需要在这里
多写一个适配器，别的模块（筛选、核价、记账、界面）都不用动。适配器其实只有四件事：

    ① 拼筛选链接   search_url(item, wear_lo, wear_hi) → URL
       现在：recipe_ids.buff_url（BUFF 的筛选参数在 URL 的 `#` 后面）
    ② 读在售行     read_rows(page) → [{orderid, paintwear, price, ...}]
       现在：READ_ROWS_JS + read_rows（BUFF 把磨损写在每行的 data-asset-info 里）
    ③ 点关注       click_bookmark(page, orderid) → (成功?, 原因)
       现在：点 `span.add-bookmark[data-target-type="3"]`，再回读状态确认
    ④ 报价         price_of(item) → 现价 / 求购
       现在走 CSQAQ——那已经是 BUFF 的盘口数据了

这四件事之外的逻辑（怎么挑候选、怎么排序、怎么记账、怎么显示）都在别的文件里、
和平台无关，所以接新平台的工作量是"写一个适配器"，不是重写项目。

但有一条现在还没抽象：**数据源**。CSQAQ 给的是 BUFF 的现价和求购，
换平台时 `recipe_ids` / `verify` 那两层的价格来源也要换——那是下一步的事。

为什么不用"筛选 URL 里的磨损区间"来省事：
地址栏里的 min_paintwear / max_paintwear 要页面带着 hash 加载才生效，
中途一次登录跳转就会把 hash 丢掉。所以这里采取更笨但可靠的做法——
把页面上每一行读出来，自己判断磨损。慢一点，结果一定对。

页面上每一行本来就带着结构化数据，不需要"看图"：

    <tr id="sell_order_<订单ID>" class="selling"
        data-orderid="<订单ID>"
        data-asset-info='{"paintwear":"0.3461...","has_tradable_cooldown":false,...}'
        data-order-info='{"price":"0.03","bookmarked":false,...}'>
      <span class="add-bookmark"    data-target-type="3" data-target-id="<订单ID>">…</span>
      <span class="delete-bookmark" data-target-type="3" data-target-id="<订单ID>">…</span>

    data-target-type 3 = 关注「这一件在售」；2 = 收藏整个商品（不是我们要的）

单独用法（Windows PowerShell）：

    python focus_buy.py recipe_45972.json --dry-run
    python focus_buy.py recipe_45972.json --limit 1
    python focus_buy.py recipe_45972.json

也可以被 run_pipeline.py 调用（那里已经解析好清单，不用中间的 json）。
"""

from __future__ import annotations

import argparse
import atexit
import json
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:                                            # 装了 playwright 才有浏览器能力
    from playwright.sync_api import Error as PWError  # pyright: ignore[reportMissingImports]
    from playwright.sync_api import TimeoutError as PWTimeout  # pyright: ignore[reportMissingImports]
    from playwright.sync_api import sync_playwright  # pyright: ignore[reportMissingImports]
    HAS_PLAYWRIGHT = True
except ImportError:                             # 没装也能**导入本模块**（单测/离线逻辑）
    HAS_PLAYWRIGHT = False

    class PWError(Exception):
        pass

    class PWTimeout(PWError):
        pass

    def sync_playwright() -> Any:               # noqa: D401 - 运行到浏览器时才报错
        raise SystemExit(
            "要打开浏览器需要 playwright：\n"
            "  python -m pip install playwright\n"
            "  python -m playwright install chromium")

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
from paths import PROFILE as PROFILE_DIR

# 读所有在售行：订单ID、磨损、价格、是否带冷却、是否已关注
READ_ROWS_JS = """
() => {
  const out = [];
  for (const tr of document.querySelectorAll('tr.selling[data-orderid]')) {
    let asset = {}, order = {};
    try { asset = JSON.parse(tr.getAttribute('data-asset-info') || '{}'); } catch (e) {}
    try { order = JSON.parse(tr.getAttribute('data-order-info') || '{}'); } catch (e) {}
    const addSpan = tr.querySelector('span.add-bookmark[data-target-type="3"]');
    out.push({
      orderid: tr.getAttribute('data-orderid'),
      // wear_text 原样保留 BUFF 给的字符串（页面里是 ~17 位有效数字），
      // wear 只是解析后的 double：写清单时用前者，避免小数被截断。
      wear_text: asset.paintwear != null ? String(asset.paintwear) : null,
      wear: asset.paintwear ? parseFloat(asset.paintwear) : null,
      price: order.price != null ? parseFloat(order.price) : null,
      cooldown: asset.has_tradable_cooldown === true,
      unfrozen: asset.tradable_unfrozen_time || null,
      bookmarked: order.bookmarked === true || (addSpan ? addSpan.offsetParent === null : false)
    });
  }
  return out;
}
"""

# 看某一行现在是什么状态
BOOKMARK_STATE_JS = """
(id) => {
  const tr = document.querySelector('tr[data-orderid="' + id + '"]');
  if (!tr) return null;
  const a = tr.querySelector('span.add-bookmark[data-target-type="3"]');
  const d = tr.querySelector('span.delete-bookmark[data-target-type="3"]');
  return {
    addVisible: a ? a.offsetParent !== null : null,
    delVisible: d ? d.offsetParent !== null : null
  };
}
"""


# 浏览器怎么开：False = 正常窗口（会抢一下焦点）；True = **最小化**打开。
#
# 为什么不 headless：BUFF 有反爬，无头浏览器更容易被拦，而这个配置里存着登录态，
# 必须当成真实浏览器用。
# 为什么不挪到屏幕外：试过了——挪出去的窗口在任务栏里点不开（只能看见预览），
# 你既看不到它也关不掉它，它还占着登录配置，害得后面每一批都起不来浏览器。
# 最小化就不会：任务栏有图标、点一下正常打开、右键能关，而且不挡你正在做的事。
BACKGROUND = False


def window_args() -> list[str]:
    """给 Chromium 的启动参数。"""
    return ["--disable-blink-features=AutomationControlled"]


def minimize(page) -> None:
    """把窗口最小化——任务栏里留着，点一下能打开，也能右键关闭。"""
    try:
        cdp = page.context.new_cdp_session(page)
        wid = cdp.send("Browser.getWindowForTarget")["windowId"]
        cdp.send("Browser.setWindowBounds",
                 {"windowId": wid, "bounds": {"windowState": "minimized"}})
    except Exception:                     # noqa: BLE001 - 老浏览器不支持就算了
        pass


@contextmanager
def browser_page(channel: str | None = None):
    """打开一次本项目浏览器；yield 一个可反复换 URL 的 page，退出时关闭。"""
    with sync_playwright() as p:
        launch = {
            "user_data_dir": str(PROFILE_DIR),
            "headless": False,
            "viewport": {"width": 1440, "height": 900},
            "args": window_args(),
        }
        if channel:
            launch["channel"] = channel
        try:
            ctx = p.chromium.launch_persistent_context(**launch)
        except PWError as e:
            raise SystemExit(
                f"打不开浏览器：{str(e).splitlines()[0][:120]}\n"
                f"  最常见的原因是「上一次的浏览器窗口还开着」——它占着登录配置。\n"
                f"  去任务栏找那个浏览器图标（可能在缩略图里），关掉它，再跑一次。\n"
                f"  还不行就注销/重启一次，然后重新执行本命令。"
            ) from None
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if BACKGROUND:
            minimize(page)
        try:
            yield page
        finally:
            ctx.close()


_SESSION = None          # 进程内复用的浏览器上下文
_SESSION_PAGE = None


def session_page(channel: str | None = None):
    """k/扫描用：同一进程只开一次浏览器，后续只换 page 的 URL。"""
    global _SESSION, _SESSION_PAGE
    if _SESSION_PAGE is not None:
        try:
            if not _SESSION_PAGE.is_closed():
                return _SESSION_PAGE
        except Exception:                     # noqa: BLE001 - 页面被手动关闭
            pass
    close_session()
    _SESSION = browser_page(channel)
    _SESSION_PAGE = _SESSION.__enter__()
    return _SESSION_PAGE


def close_session() -> None:
    """关闭 k/扫描共用的浏览器；重复调用安全。"""
    global _SESSION, _SESSION_PAGE
    ctx, _SESSION, _SESSION_PAGE = _SESSION, None, None
    if ctx is not None:
        try:
            ctx.__exit__(None, None, None)
        except Exception:                     # noqa: BLE001 - 退出失败不阻塞
            pass


atexit.register(close_session)


def read_rows(page, settle: float = 1.2) -> list[dict]:
    page.wait_for_timeout(int(settle * 1000))
    return page.evaluate(READ_ROWS_JS)


def diagnose_page(page) -> tuple[str, str]:
    """页面没给出在售列表时，猜猜为什么。返回 (原因, 页面开头)。

    为什么要专门认 429：BUFF 限速时返回的不是空白页，是一个
    "429 Too Many Requests" 的 nginx 页面——有内容、但一行在售都没有。
    以前这种情况被报成"没登录？筛选下没有在售？"，**把限速说成了别的问题**，
    照着那句提示去查登录态纯属浪费时间。
    """
    try:
        body = page.inner_text("body")[:200].replace("\n", " ")
    except PWError:
        body = ""
    low = body.lower()
    if "429" in body or "too many requests" in low:
        return "被限速了（HTTP 429）", body
    if "登录" in body and "注册" in body:
        return "没登录（或登录态过期）", body
    return "这个筛选下没有在售", body


def open_listing(page, url: str, tries: int = 4, throttle: float = 2.5) -> tuple[int, str, str]:
    """打开一个在售列表页，返回 (行数, 原因, 页面开头)。

    三件事一起做，因为它们是同一件事的不同部分：
      ① 每次打开之前先歇一下（throttle）——**页面加载本身也会触发限速**，
         以前只管了点击间隔，没管翻页/换材料的节奏；
      ② 打不开就重试；
      ③ 打开了但一行都没有，区分"被限速 / 没登录 / 真的没货"，限速就等更久再试。
    """
    for attempt in range(1, tries + 1):
        if attempt > 1:
            # 限速的退避要比网络抖动狠得多
            wait = min(throttle * (3 ** (attempt - 1)), 30.0)
            print(f"  · 等 {wait:.0f} 秒再试（第 {attempt}/{tries} 次）")
            page.wait_for_timeout(int(wait * 1000))
        else:
            page.wait_for_timeout(int(throttle * 1000))

        if not safe_goto(page, url, tries=2):
            if attempt >= tries:
                return 0, "页面打不开（网络抖动）", ""
            continue

        try:
            page.wait_for_selector("tr.selling[data-orderid]", timeout=20000)
            return page.locator("tr.selling[data-orderid]").count(), "", ""
        except PWTimeout:
            why, head = diagnose_page(page)
            if "限速" in why and attempt < tries:
                print(f"  · {why}，等一下再来")
                continue
            return 0, why, head
    return 0, "试了几次都没打开", ""


def safe_goto(page, url: str, tries: int = 3, pause: float = 3.0) -> bool:
    """打开页面，失败就等一下重试。

    批处理时最常见的死因不是逻辑错，是这种一次性的网络抖动：
        Page.goto: net::ERR_CONNECTION_CLOSED
    一次抖动不该让跑了十几分钟的扫描全废，所以这里吞掉异常、重试。
    """
    for attempt in range(1, tries + 1):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            return True
        except (PWError, PWTimeout) as e:
            msg = str(e).splitlines()[0][:90]
            if attempt >= tries:
                print(f"  ! 打不开这个页面（试了 {tries} 次）：{msg}")
                return False
            wait = pause * attempt
            print(f"  · 打开失败（{msg}），{wait:.0f} 秒后重试 {attempt}/{tries - 1}")
            page.wait_for_timeout(int(wait * 1000))
    return False


BLOCKER_JS = """
() => {
  const out = [];
  for (const sel of ['.modal', '.ant-modal', '.dialog', '[class*="modal"]',
                     '[class*="dialog"]', '[class*="login"]']) {
    for (const el of document.querySelectorAll(sel)) {
      if (el.offsetParent !== null) {
        const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
        if (t) out.push(t.slice(0, 80));
      }
    }
  }
  return Array.from(new Set(out)).slice(0, 2);
}
"""


def page_blocker(page) -> str:
    """页面有没有挡住点击的浮层（登录框 / 频繁操作提示 / 验证弹窗）。空串 = 没有。"""
    try:
        texts = page.evaluate(BLOCKER_JS) or []
    except Exception:                         # noqa: BLE001
        return ""
    return " ｜ ".join(texts)


def click_bookmark(page, orderid: str, seen: list, timeout: float = 5.0) -> tuple[bool, str]:
    """点这一行的关注按钮并确认状态真的翻了。返回 (是否成功, 说明)。

    点不动的原因（订单已被买走？重复关注？被限速？）都在服务端响应里，
    所以失败时把原文带回去——失败要有原因，不能只有结论。
    """
    row_sel = f'tr[data-orderid="{orderid}"]'
    sel = f'{row_sel} span.add-bookmark[data-target-type="3"]'
    # 行没了 = 已下架或页面被刷新（BUFF 的关注会触发局部重渲染）。
    # 这不是"点失败"，调用方会刷新列表后继续，不该算进失败计数。
    try:
        if page.locator(row_sel).count() == 0:
            return False, "row_gone"
    except Exception:                         # noqa: BLE001 - 读不到就照常尝试
        pass
    el = page.locator(sel).first
    seen.clear()
    blocker = page_blocker(page)
    if blocker:
        return False, f"页面浮层挡住点击：{blocker}"

    try:
        el.click(timeout=5000)
    except PWTimeout:
        # 第一次超时：可能被浮层/滚动动画挡住。按 Esc 关浮层，再强制点一次。
        try:
            page.keyboard.press("Escape")
            el.click(timeout=3000, force=True)
        except (PWTimeout, PWError) as e:
            why = page_blocker(page)
            tail = f"（浮层：{why}）" if why else ""
            return False, f"点击超时{tail}"
    except PWError as e:
        return False, f"点击失败：{str(e).splitlines()[0][:80]}"

    deadline = time.time() + timeout
    while time.time() < deadline:
        state = page.evaluate(BOOKMARK_STATE_JS, orderid)
        if state and (state.get("delVisible") or state.get("addVisible") is False):
            return True, "ok"
        page.wait_for_timeout(300)

    # 没等到状态翻转，先别急着判失败：请求可能没被截到（service worker / 页面缓存），
    # 但点其实已经生效——这里判错过一次，结果"多买了两个"。
    # 回到页面把这一行重新读一遍，以「是否已关注」为准。
    for _ in range(3):
        try:
            rows = read_rows(page, settle=0.8)
        except Exception:                     # noqa: BLE001 - 复核失败就退回下面的结论
            break
        if any(row.get("orderid") == orderid and row.get("bookmarked") for row in rows):
            return True, "页面复核：已关注"
        page.wait_for_timeout(400)

    if seen:
        status, url, body = seen[-1]
        return False, f"服务端 HTTP {status}：{body[:220]}"
    return False, "点完没有确认到状态变化（页面复核也没看到已关注）"


def _buy_one(page, r: dict, res: dict, *, dry: bool, pause: float, retries: int,
             seen: list) -> tuple[bool, str]:
    """关注一行（或演练时直接记账）。返回 (是否拿到这一件, 原因)。

    原因里 `row_gone` 有特殊含义：这一行已经从页面上消失（下架 / 页面重渲染），
    调用方应当刷新列表继续，而不是把它记成"点失败"。
    """
    if r["bookmarked"]:
        return False, "already"
    if dry:
        print(f"      （演练）会点  磨损 {r['wear']:.10f}  ¥{r['price']}  {r['orderid']}")
        res["picked"].append(r)
        return True, "ok"
    # 点之前先复核一眼：上一次"没截到请求"的点击可能其实已经关注上了，
    # 再点一次就是多买一件——这是真实踩过的坑。
    try:
        st = page.evaluate(BOOKMARK_STATE_JS, r["orderid"])
    except Exception:                         # noqa: BLE001 - 读不到就按原计划点
        st = None
    if st and (st.get("delVisible") or st.get("addVisible") is False):
        print(f"      ✓ 已关注（复核）  磨损 {r['wear']:.10f}  ¥{r['price']}  {r['orderid']}")
        if r["orderid"] not in {p.get("orderid") for p in res["picked"]}:
            res["picked"].append(r)
        return True, "ok"

    done = False
    why = ""
    for attempt in range(retries + 1):
        try:
            ok, why = click_bookmark(page, r["orderid"], seen)
        except Exception as e:                    # noqa: BLE001 —— 单件异常不许毁整轮
            ok, why = False, f"{type(e).__name__}: {str(e).splitlines()[0][:80]}"
        if ok:
            print(f"      ✓ 已关注  磨损 {r['wear']:.10f}  ¥{r['price']}  {r['orderid']}")
            res["picked"].append(r)
            done = True
            break
        if "429" in why or "Too Many Requests" in why:
            # 点太快被限速了。等一会儿再来，别把它当成"这件点不了"。
            wait = pause * (2 ** (attempt + 1))
            print(f"      被限速了（429），等 {wait:.0f} 秒重试（第 {attempt + 1}/{retries} 次）")
            page.wait_for_timeout(int(wait * 1000))
            continue
        break
    if not done and why != "row_gone":
        # 失败日志封顶 6 条：一次 27 条同样的超时会把屏幕刷没，而且没用
        if len(res["failed"]) < 6:
            print(f"      ✗ 没点上  {r['orderid']}  ← {why}")
        elif len(res["failed"]) == 6:
            print("      ✗ ……（后续同类失败不再逐条打印，汇总里给数量）")
        res["failed"].append({"orderid": r["orderid"], "why": why})
    # 每次点击之后都歇一下——429 就是这么来的
    page.wait_for_timeout(int(pause * 1000))
    return done, why


def _in_window(r: dict, lo: float, hi: float) -> bool:
    return r.get("wear") is not None and lo <= float(r["wear"]) <= hi


def rank_candidates(rows: list[dict], t_lo: float, t_hi: float) -> list[dict]:
    """按"先便宜"排序；同价时才优先预测窗口内，再按磨损升序。

    价格是唯一硬指标：预测窗口只影响产物磨损估计，不能为了让每件都落在窗口内
    去多付几倍的钱（2026-11-29 实报：窗口优先把 ¥18.02 的材料买成 ¥139.98）。
    """
    def key(r: dict) -> tuple:
        price = r["price"] if r["price"] is not None else 9e9
        in_target = 0 if _in_window(r, t_lo, t_hi) else 1
        wear = r["wear"] if r["wear"] is not None else 9e9
        return (price, in_target, wear)

    return sorted(rows, key=key)


def run_material(page, item: dict, want: int, dry: bool, max_pages: int, seen: list,
                 pause: float = 2.5, retries: int = 3, throttle: float = 2.5) -> dict:
    title = item.get("cn") or item.get("name")
    url = item.get("buff_url")
    lo, hi = item.get("bin_lo"), item.get("bin_hi")
    # 预测窗口（target_lo~target_hi）：只用于估算产物磨损与提示，**不再决定买哪件**。
    # 产物磨损取决于 10 件材料的平均位置；逐件钉窗口会让窗口内的贵货挤掉窗口外的
    # 便宜货（2026-11-29 实报：10 件 ¥139.98，按最低价只要 ¥18.02）。
    t_lo, t_hi = item.get("target_lo"), item.get("target_hi")
    res = {"title": title, "want": want, "want_total": int(item.get("count") or 0),
           "picked": [], "failed": [], "seen_in_range": 0, "url": url,
           "bin_lo": lo, "bin_hi": hi,
           "target_lo": t_lo, "target_hi": t_hi,
           "picked_avg_wear": None, "avg_in_target": None}
    if not url or lo is None or hi is None:
        print(f"  ! {title} 缺链接或缺磨损区间，跳过")
        return res
    if t_lo is None or t_hi is None:
        t_lo, t_hi = lo, hi          # 老数据没有预测窗口：退化成整个买入窗口

    print(f"\n—— {title}   需要 {want} 件，磨损 {lo}~{hi}"
          f"（预测窗口 {t_lo:.4f}~{t_hi:.4f}）")
    n_rows, why, head = open_listing(page, url, throttle=throttle)
    if n_rows == 0:
        print(f"  ! 一行都没读到：{why}")
        if head:
            print(f"    页面开头：{head[:120]}")
        res["failed"].append({"orderid": "-", "why": why})
        return res

    seen_ids: set[str] = set()
    state = {"consecutive_fail": 0, "aborted": ""}

    def take(rows) -> None:
        """逐行关注。连续失败会退避 + 刷新页面；判定被浮层/限频挡住就整体停。"""
        for r in rows:
            if len(res["picked"]) >= want or state["aborted"]:
                return
            if r["orderid"] in seen_ids:
                continue
            seen_ids.add(r["orderid"])
            ok, why = _buy_one(page, r, res, dry=dry, pause=pause,
                               retries=retries, seen=seen)
            if ok:
                state["consecutive_fail"] = 0
                continue
            if why == "already":
                continue                  # 已经关注过：既不是成功也不是失败
            if why == "row_gone":
                # 行消失了（下架/页面重渲染）：刷新列表后继续，不算失败
                state["row_gone"] = state.get("row_gone", 0) + 1
                continue
            state["consecutive_fail"] += 1
            if state["consecutive_fail"] >= 3:
                blocker = page_blocker(page)
                if blocker:
                    state["aborted"] = f"页面浮层：{blocker}"
                    res["aborted"] = state["aborted"]
                    print(f"  ! 连续点击被挡住：{blocker}——停止本材料，"
                          f"请在浏览器里处理该弹窗后重试")
                    return
                page.wait_for_timeout(3000)
            if state["consecutive_fail"] >= 8:
                state["aborted"] = "连续 8 次点击超时（疑似限频或页面异常）"
                res["aborted"] = state["aborted"]
                print(f"  ! {state['aborted']}——停止本材料，已关注的 {len(res['picked'])} 件保留")
                return

    for page_no in range(1, max_pages + 1):
        rows = read_rows(page)
        in_range = [r for r in rows if _in_window(r, lo, hi)]
        in_target = [r for r in in_range if _in_window(r, t_lo, t_hi)]
        res["seen_in_range"] += len([r for r in in_range if not r["bookmarked"]])

        with_cd = [r for r in in_range if r["cooldown"]]
        print(f"   第 {page_no} 页：共 {len(rows)} 行，区间内 {len(in_range)} 件"
              f"（预测窗口内 {len(in_target)} 件，窗口外 {len(in_range) - len(in_target)} 件；"
              f"带冷却 {len(with_cd)} 件）")
        for r in in_range[:12]:
            cd = "冷却" if r["cooldown"] else "可交易"
            mark = "已关注" if r["bookmarked"] else "可点"
            tag = "窗口内" if _in_window(r, t_lo, t_hi) else "窗口外"
            print(f"      磨损 {r['wear']:.10f}  ¥{r['price']}  {cd}  {tag}  {mark}"
                  f"  {r['orderid']}")

        take(rank_candidates(in_range, t_lo, t_hi))
        if len(res["picked"]) >= want or state["aborted"]:
            break
        nxt = page.locator(".pager .next").first
        if nxt.count() == 0:
            print("      没有下一页了")
            break
        first_before = rows[0]["orderid"] if rows else None
        page.wait_for_timeout(int(throttle * 1000))   # 翻页同样是请求，也要歇
        nxt.click()
        try:
            page.wait_for_function(
                "before => { const t = document.querySelector('tr.selling[data-orderid]');"
                " return t && t.getAttribute('data-orderid') !== before; }",
                arg=first_before, timeout=15000)
        except PWTimeout:
            print("      翻页后内容没变化，停")
            break

    # 页面重渲染会让旧 orderid 失效（row_gone）。重读一次页面，用新行再补一轮，
    # 否则"明明有货"却因为旧行消失而少买（2026-11 评审发现的漏记）。
    if (len(res["picked"]) < want and state.get("row_gone")
            and not state["aborted"]):
        try:
            fresh = read_rows(page)
        except Exception:                     # noqa: BLE001
            fresh = []
        keep = [r for r in fresh
                if r["orderid"] not in seen_ids and _in_window(r, lo, hi)]
        keep = rank_candidates(keep, t_lo, t_hi)
        if keep:
            print(f"   · 页面刷新后补 {len(keep)} 行候选")
            take(keep)

    # 预测窗口只看**均值**：产物磨损由 10 件的平均位置决定，个别件在窗口外不是问题。
    wears = [float(p["wear"]) for p in res["picked"] if p.get("wear") is not None]
    if wears:
        avg = sum(wears) / len(wears)
        res["picked_avg_wear"] = round(avg, 6)
        res["avg_in_target"] = bool(t_lo <= avg <= t_hi)
        where = "在窗口内" if res["avg_in_target"] else "在窗口外"
        print(f"   · 实买 {len(wears)} 件平均磨损 {avg:.6f}"
              f"（预测窗口 {t_lo:.4f}~{t_hi:.4f}，{where}）")
    return res


def _bookmark_on_page(page, items: list[dict], *, dry: bool, limit: int | None,
                      max_pages: int, pause: float, retries: int,
                      throttle: float) -> list[dict]:
    summary: list[dict] = []
    seen: list = []

    def on_response(resp):
        if "bookmark" in resp.url or "focus" in resp.url:
            try:
                body = resp.text()
            except Exception:  # noqa: BLE001
                body = ""
            seen.append((resp.status, resp.url, body))

    page.on("response", on_response)
    try:
        for item in items:
            want = int(item.get("count") or 0)
            if limit is not None:
                want = min(want, limit)
            summary.append(run_material(page, item, want, dry, max_pages, seen,
                                        pause=pause, retries=retries, throttle=throttle))

        print("\n—— 汇总 ——")
        for r in summary:
            cost = sum(x["price"] or 0 for x in r["picked"])
            print(f"  {r['title']}：{'演练' if dry else '已关注'} {len(r['picked'])}/{r['want']} 件"
                  f"，合计 ¥{cost:.2f}"
                  f"{'，失败 ' + str(len(r['failed'])) + ' 件' if r['failed'] else ''}"
                  f"（区间内共见到 {r['seen_in_range']} 件）")
            if r.get("aborted"):
                print(f"      ! 本材料中断：{r['aborted']}")
            for f in r["failed"][:5]:
                print(f"      ! {f['orderid']}：{f['why']}")
            if len(r["failed"]) > 5:
                print(f"      ! ……另有 {len(r['failed']) - 5} 件失败（同类原因）")
        return summary
    finally:
        try:
            page.remove_listener("response", on_response)
        except Exception:                     # noqa: BLE001
            pass


def bookmark_items(items: list[dict], *, dry: bool = False, limit: int | None = None,
                   max_pages: int = 3, channel: str | None = None,
                   keep_open: bool = True, pause: float = 2.5,
                   retries: int = 3, throttle: float = 2.5,
                   page=None) -> list[dict]:
    """打开（或复用）浏览器，把清单里的材料逐项关注掉。返回每一项的结果。

    传入 `page` 时复用调用方的浏览器，不在这里关闭；`keep_open` 由调用方决定。
    throttle 是**每次打开新页面前**的等待（秒）。点击之间有 pause，
    但翻页和换材料同样是请求，也会触发 BUFF 的限速——两个都要管。
    """
    if page is not None:
        return _bookmark_on_page(page, items, dry=dry, limit=limit,
                                 max_pages=max_pages, pause=pause,
                                 retries=retries, throttle=throttle)
    close_session()                 # 释放 k 可能留下的后台浏览器
    with browser_page(channel) as page:
        summary = _bookmark_on_page(page, items, dry=dry, limit=limit,
                                    max_pages=max_pages, pause=pause,
                                    retries=retries, throttle=throttle)
        if keep_open:
            print("\n窗口先留着方便你自己核对/付款。按回车结束 ...")
            try:
                input()
            except EOFError:
                page.wait_for_timeout(5000)
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="按配方清单在 BUFF 上点关注（会核对磨损）")
    ap.add_argument("recipe_json", type=Path, help="recipe_ids.py 生成的 recipe_*.json")
    ap.add_argument("--limit", type=int, default=None, help="每项材料最多点几件")
    ap.add_argument("--max-pages", type=int, default=3, help="每项材料最多翻几页（默认 3）")
    ap.add_argument("--dry-run", action="store_true", help="只看会点哪些，不真的点")
    ap.add_argument("--channel", default=None, help="用系统浏览器：msedge / chrome")
    ap.add_argument("--pause", type=float, default=2.5,
                    help="每次点击之后歇几秒（默认 2.5；被限速就调大）")
    ap.add_argument("--retries", type=int, default=3, help="遇到 429 重试几次（默认 3）")
    args = ap.parse_args()

    items = json.loads(args.recipe_json.read_text(encoding="utf-8"))
    if not isinstance(items, list):
        items = items.get("items", [])
    print(f"清单 {args.recipe_json}：{len(items)} 项材料，"
          f"合计 {sum(int(i.get('count') or 0) for i in items)} 件"
          f"{'（演练，不会真的点）' if args.dry_run else ''}")

    bookmark_items(items, dry=args.dry_run, limit=args.limit,
                   max_pages=args.max_pages, channel=args.channel,
                   pause=args.pause, retries=args.retries)
    return 0


if __name__ == "__main__":
    sys.exit(main())
