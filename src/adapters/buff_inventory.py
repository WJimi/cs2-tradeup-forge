"""只读 BUFF 普通库存页面：等待已渲染卡片，仅使用已核对的「下一页」控件。"""
from __future__ import annotations

import datetime as dt
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from domain.inventory import MAX_ITEMS, InvalidInventory, require, validate
from paths import PROFILE

INVENTORY_URL = 'https://buff.163.com/market/steam_inventory?game=csgo'

# 同一次 DOM 读取取得视图、卡片和分页控件。只接受可见文字与卡片自带的 JSON，
# 不取响应、脚本状态或会话。没有外观档/精确磨损的卡片会被领域层过滤。
PAGE = r'''() => {
  const visible = el => !!el && el.getClientRects().length > 0 &&
                        getComputedStyle(el).visibility === 'visible';
  const parse = (el, attr) => { try { return JSON.parse(el.getAttribute(attr) || '{}'); } catch (e) { return {}; } };
  const body = document.body.innerText;
  const lines = body.split(/\n/).map(s => s.trim());
  const controls = [...document.querySelectorAll('a,span,li')]
    .filter(el => visible(el) && el.innerText.trim() === '下一页');
  const disabled = el => !!el.closest('[disabled],[aria-disabled="true"],.disabled');
  const next = controls.filter(el => el.matches('a[href]') && !disabled(el));
  const items = [...document.querySelectorAll('li.my_inventory')].filter(visible).map(li => {
    const goods = parse(li, 'data-goods-info');
    const asset = parse(li, 'data-asset-info');
    const info = parse(li, 'data-item-info');
    const nameEl = li.querySelector('h3 a');
    const href = nameEl ? nameEl.getAttribute('href') || '' : '';
    const goodsMatch = href.match(/^\/goods\/([0-9]+)\/?$/);
    const wearEl = li.querySelector('.wear-value');
    const wearMatch = visible(wearEl) && wearEl.innerText.trim().match(/^(?:磨损\s*[:：]\s*)?([0-9]+(?:\.[0-9]+)?)\s*$/);
    const tierEl = li.querySelector('[class*="tag_csgo_wearcategory"]');
    const exterior = goods.tags && goods.tags.exterior;
    return {
      assetid: li.getAttribute('data-assetid'),
      goods_id: goods.goods_id != null ? String(goods.goods_id) : (goodsMatch ? goodsMatch[1] : null),
      name: goods.name || (nameEl ? nameEl.innerText.trim() : null),
      wear: (asset.paintwear != null && String(asset.paintwear).trim())
            ? String(asset.paintwear).trim()
            : (wearMatch ? wearMatch[1] : null),
      tier: (exterior && exterior.localized_name) || (tierEl ? tierEl.innerText.trim() : null),
      status: info.state_text || null,
      restriction: info.tradable_text || null
    };
  });
  return {url:location.href, all:lines.includes('显示全部'), items,
          next:next.length, nextHref:next.length === 1 ? next[0].getAttribute('href') : null,
          terminal:controls.length > 0 && !next.length,
          empty:lines.some(s => /^(?:暂无(?:库存|饰品|物品)|库存为空|没有库存物品)[。！!]?$/.test(s))};
}'''


def page_scope(url, *, owner=None, size=50):
    """解析库存页范围。

    BUFF 通常只把 page_num 留在 fragment 里，page_size/steamid/state 会被页面收起；
    因此这里允许最小 fragment，账号由调用方从页面状态补上。出现 exterior 就拒绝，
    避免把磨损筛选视图当全量。
    """
    u = urlsplit(url)
    q = parse_qs(u.fragment, keep_blank_values=True)
    require(u.scheme == 'https' and u.netloc == 'buff.163.com' and u.path == '/market/steam_inventory'
            and parse_qs(u.query, keep_blank_values=True) == {'game': ['csgo']},
            '请在普通 BUFF 的 CS2 Steam 库存页操作（非登录页）')
    if 'exterior' in q:
        raise InvalidInventory('请在库存页清除磨损品质筛选，选择「全部」后再读取')
    allowed = {'page_num', 'page_size', 'fold', 'search', 'steamid', 'state'}
    require(set(q) <= allowed and 'page_num' in q and all(len(v) == 1 for v in q.values()),
            '分页参数无法核实（当前参数：' + '、'.join(sorted(q)) + '）')
    if 'fold' in q:
        require(q['fold'] == ['false'], '请选择显示全部（关闭折叠）')
    if 'search' in q:
        require(q['search'] == [''], '请清空库存搜索')
    if 'state' in q:
        require(q['state'] == ['all'], '请选择全部库存状态')
    if 'steamid' in q:
        owner = q['steamid'][0]
    require(re.fullmatch(r'[0-9]{17}', str(owner or '')), '当前库存页缺少账号标识；请登录后打开库存第 1 页')
    number = q['page_num'][0]
    if 'page_size' in q:
        size = q['page_size'][0]
    require(re.fullmatch(r'[1-9][0-9]{0,4}', number) and
            re.fullmatch(r'[1-9][0-9]{0,3}', str(size)) and int(size) <= 1000,
            '账号或分页标记无效')
    return str(owner), int(number), int(size)


def _read(page, owner, number, size, previous_first, timeout):
    # URL 通常先于卡片更新。未达到渲染条件就等待；新旧页重叠不能落库。
    script = '''arg => { const s = (%s)();
      const q = new URLSearchParams(new URL(s.url).hash.slice(1));
      if(q.get('page_num') !== String(arg.n) || !s.all) return false;
      if(arg.prev && s.items.some(x => x.assetid === arg.prev)) return false;
      if(s.items.length === 0 && !s.empty) return false;
      return s;
    }''' % PAGE
    handle = page.wait_for_function(script, arg={'n': number, 'prev': previous_first}, timeout=timeout)
    try:
        data = handle.json_value()
    finally:
        handle.dispose()
    # 留一点时间让服务端渲染完整一页；调用方仍会核对件数。
    page.wait_for_timeout(400)
    require(page_scope(data['url'], owner=owner, size=size) == (owner, number, size),
            '读取中账号、分页或过滤器发生变化')
    return data


def collect(page, *, owner=None, size=50, timeout=12000):
    """本人已确认的普通库存页 → 完整观察；不写文件，也不重复请求失败页。"""
    owner, n, size = page_scope(page.url, owner=owner, size=size)
    require(n == 1, '请从第 1 页开始')
    pages, ids = [], set()
    previous = None
    try:
        while True:
            data = _read(page, owner, n, size, previous, timeout)
            items = data['items']
            has_next = bool(data['next'])
            if has_next:
                require(len(items) == size, '本页件数不足，可能仍在加载或页面结构已变')
            else:
                require(data['terminal'] or data['empty'], '缺少明确的末页标记；未保存')
                require(len(items) <= size, '末页件数超过每页上限；未保存')
            if not items and not data['empty']:
                raise InvalidInventory('页面没有可见库存卡片；未保存')
            for item in items:
                require(item['assetid'] not in ids, '重复页或分页期间有物品移动，请稍后重试')
                ids.add(item['assetid'])
            pages.append({'number': n, 'items': items, 'last': not has_next})
            if not has_next:
                break
            href = data['nextHref']
            if href not in ('#', '', 'javascript:;', 'javascript:void(0)', 'javascript:void(0);'):
                require(page_scope(urljoin(data['url'], href), owner=owner, size=size) == (owner, n + 1, size),
                        '下一页链接的账号、页码或范围不符')
            previous = items[0]['assetid']
            page.get_by_role('link', name='下一页', exact=True).click(timeout=timeout)
            n += 1
    except InvalidInventory:
        raise
    except Exception as e:
        raise InvalidInventory('页面未就绪、读取超时或结构已变；未保存，不报物品丢失') from e
    total = sum(len(p['items']) for p in pages)
    for p in pages:
        p['total'] = total
    raw = {'schema': 1, 'source': 'buff_web', 'account': owner, 'appid': '730', 'contextid': '2',
           'view': 'all', 'complete': True, 'observed_at': dt.datetime.now(dt.timezone.utc).isoformat(),
           'page_size': size, 'total': total, 'empty_confirmed': total == 0 and data['empty'], 'pages': pages}
    validate(raw)
    return raw


def canonical_url(steamid: str) -> str:
    """全部库存第 1 页的规范地址；不保留磨损筛选。"""
    require(re.fullmatch(r'[0-9]{17}', str(steamid or '')), '库存账号标识无效')
    return (INVENTORY_URL + '#page_num=1&page_size=50&fold=false&search='
            f'&steamid={steamid}&state=all')


def _steamid(page) -> str | None:
    """从当前 URL 或页面状态里找 17 位库存账号标识；找不到返回 None。"""
    q = parse_qs(urlsplit(page.url).fragment, keep_blank_values=True)
    sid = (q.get('steamid') or [None])[0]
    if re.fullmatch(r'[0-9]{17}', str(sid or '')):
        return str(sid)
    try:
        sid = page.evaluate(r'''() => {
          const m = document.documentElement.innerHTML.match(/"steamid"\s*:\s*"([0-9]{17})"/);
          return m ? m[1] : null;
        }''')
    except Exception:                         # noqa: BLE001
        sid = None
    return str(sid) if re.fullmatch(r'[0-9]{17}', str(sid or '')) else None


def read_interactive(confirm):
    """项目独立可见的浏览器，与 k/r 共用 .browser-profile 登录态。"""
    try:
        from playwright.sync_api import sync_playwright  # pyright: ignore[reportMissingImports]
    except ImportError as e:
        raise InvalidInventory('未安装 Playwright，也可直接导入库存 JSON') from e
    try:
        with sync_playwright() as pw:
            with pw.chromium.launch_persistent_context(str(PROFILE), headless=False) as ctx:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(INVENTORY_URL, wait_until='domcontentloaded')
                consent = confirm('请本人登录并打开自己的 CS2 库存第 1 页：全部、无搜索、无折叠。本人同意读取后输入 y：')
                require(consent.strip().lower() == 'y', '已取消读取')
                pages = [p for p in ctx.pages if urlsplit(p.url).path == '/market/steam_inventory'
                         and urlsplit(p.url).netloc == 'buff.163.com']
                require(len(pages) == 1, '请只保留一张库存页，再试一次')
                target = pages[0]
                sid = _steamid(target)
                try:
                    page_scope(target.url, owner=sid)
                except InvalidInventory:
                    # BUFF 首页通常没有分页 fragment：登录后补成“全部库存第 1 页”。
                    require(sid, '当前库存页缺少分页参数或账号标识；请在库存页选择第 1 页/显示全部后重试')
                    assert sid is not None
                    target.goto(canonical_url(sid), wait_until='domcontentloaded')
                return collect(target, owner=sid)
    except (InvalidInventory, KeyboardInterrupt, EOFError):
        raise
    except Exception as e:
        raise InvalidInventory('未能打开项目库存浏览器；检查 Chromium、网络或配置目录占用，也可离线导入') from e
