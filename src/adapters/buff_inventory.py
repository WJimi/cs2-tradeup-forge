"""只读 BUFF 普通库存页面：等待已渲染卡片，仅使用已核对的「下一页」控件。"""
from __future__ import annotations

import datetime as dt
import re
from urllib.parse import parse_qs, urljoin, urlsplit

from domain.inventory import MAX_ITEMS, InvalidInventory, require, validate
from paths import INVENTORY_DB

INVENTORY_URL = 'https://buff.163.com/market/steam_inventory?game=csgo'

# 同一次 DOM 读取取得视图、计数、分页与卡片。只接受可见文字，不取响应、脚本状态或会话。
PAGE = r'''() => {
  const visible = el => !!el && el.getClientRects().length > 0 &&
                        getComputedStyle(el).visibility === 'visible';
  const body = document.body.innerText;
  const lines = body.split(/\n/).map(s => s.trim());
  const totals = [...body.matchAll(/已选\s*\d+\s*\/\s*([\d,]+)/g)];
  const controls = [...document.querySelectorAll('a,span,li')]
    .filter(el => visible(el) && el.innerText.trim() === '下一页');
  const disabled = el => !!el.closest('[disabled],[aria-disabled="true"],.disabled');
  const next = controls.filter(el => el.matches('a[href]') && !disabled(el));
  const items = [...document.querySelectorAll('li.my_inventory')].filter(visible).map(li => {
    const name = li.querySelector('h3 a');
    const wear = li.querySelector('.wear-value');
    const w = visible(wear) && wear.innerText.trim().match(/^(?:磨损\s*[:：]\s*)?(\d+(?:\.\d+)?)\s*$/);
    const labels = li.innerText.split(/\n/).map(s => s.trim());
    const states = labels.filter(s => ['出售中','预售后自动下架'].includes(s));
    const restrictions = labels.filter(s => /^(?:\d+天)?\d+小时$|^\d+天$/.test(s));
    const goods = visible(name) && name.origin === location.origin && name.pathname.match(/^\/goods\/(\d+)\/?$/);
    return {assetid:li.getAttribute('data-assetid'), goods_id:goods ? goods[1] : null,
            name:visible(name) ? name.innerText.trim() : null, wear:w ? w[1] : null,
            status:states.join(' / ') || null, restriction:restrictions.join(' / ') || null};
  });
  return {url:location.href, all:lines.includes('显示全部'), items,
          total:totals.length === 1 ? Number(totals[0][1].replaceAll(',','')) : null,
          next:next.length, nextHref:next.length === 1 ? next[0].getAttribute('href') : null,
          terminal:controls.length > 0 && !next.length,
          empty:lines.some(s => /^(?:暂无(?:库存|饰品|物品)|库存为空|没有库存物品)[。！!]?$/.test(s))};
}'''


def page_scope(url):
    u = urlsplit(url)
    q = parse_qs(u.fragment, keep_blank_values=True)
    require(u.scheme == 'https' and u.netloc == 'buff.163.com' and u.path == '/market/steam_inventory'
            and parse_qs(u.query, keep_blank_values=True) == {'game': ['csgo']},
            '请在普通 BUFF 的 CS2 Steam 库存页操作（非登录页）')
    require(set(q) == {'page_num', 'page_size', 'fold', 'search', 'steamid', 'state'} and
            all(len(v) == 1 for v in q.values()), '分页参数或筛选范围无法核实')
    require(q['fold'] == ['false'] and q['search'] == [''] and q['state'] == ['all'],
            '请选择显示全部、关闭折叠并清空搜索')
    owner, number, size = (q[k][0] for k in ('steamid', 'page_num', 'page_size'))
    require(re.fullmatch(r'[0-9]{17}', owner) and re.fullmatch(r'[1-9][0-9]{0,4}', number) and
            re.fullmatch(r'[1-9][0-9]{0,3}', size) and int(size) <= 1000, '账号或分页标记无效')
    return owner, int(number), int(size)


def _read(page, owner, number, size, total, previous_first, timeout):
    # URL 通常先于卡片更新。未达到渲染条件就等待；新旧页重叠或伪末页都不能落库。
    script = '''arg => { const s = (%s)();
      const q = new URLSearchParams(new URL(s.url).hash.slice(1));
      if(q.get('page_num') !== String(arg.n) || !s.all || s.total === null) return false;
      if(!Number.isSafeInteger(s.total) || s.total < 0 || s.total > arg.max) return s;
      if(arg.total !== null && s.total !== arg.total) return s;
      const count = Math.min(arg.size, Math.max(0, s.total - (arg.n - 1) * arg.size));
      if(s.items.length !== count || (!count && !s.empty)) return false;
      if(arg.prev && s.items.some(x => x.assetid === arg.prev)) return false;
      const final = arg.n >= Math.max(1, Math.ceil(s.total / arg.size));
      if(final ? (s.next || (arg.n > 1 && !s.terminal)) : s.next !== 1) return false;
      return s;
    }''' % PAGE
    handle = page.wait_for_function(script, arg={'n': number, 'size': size, 'total': total,
                                                 'max': MAX_ITEMS, 'prev': previous_first}, timeout=timeout)
    try:
        data = handle.json_value()
    finally:
        handle.dispose()
    require(page_scope(data['url']) == (owner, number, size), '读取中账号、分页或过滤器发生变化')
    require(0 <= data['total'] <= MAX_ITEMS and (total is None or total == data['total']),
            '读取中总数变化或超出范围')
    return data


def collect(page, *, timeout=12000):
    """本人已确认的普通库存页 → 完整观察；不写文件，也不重复请求失败页。"""
    owner, n, size = page_scope(page.url)
    require(n == 1, '请从第 1 页开始')
    pages, ids = [], set()
    previous = total = None
    try:
        while True:
            data = _read(page, owner, n, size, total, previous, timeout)
            total, items = data['total'], data['items']
            last = n == max(1, (total + size - 1) // size)
            for item in items:
                require(item['assetid'] not in ids, '重复页或分页期间有物品移动，请稍后重试')
                ids.add(item['assetid'])
            pages.append({'number': n, 'total': total, 'last': last, 'items': items})
            if last:
                break
            href = data['nextHref']
            if href not in ('#', '', 'javascript:;', 'javascript:void(0)', 'javascript:void(0);'):
                require(page_scope(urljoin(data['url'], href)) == (owner, n + 1, size),
                        '下一页链接的账号、页码或范围不符')
            previous = items[0]['assetid']
            page.get_by_role('link', name='下一页', exact=True, disabled=False).click(timeout=timeout)
            n += 1
    except InvalidInventory:
        raise
    except Exception as e:
        raise InvalidInventory('页面未就绪、读取超时或结构已变；未保存，不报物品丢失') from e
    raw = {'schema': 1, 'source': 'buff_web', 'account': owner, 'appid': '730', 'contextid': '2',
           'view': 'all', 'complete': True, 'observed_at': dt.datetime.now(dt.timezone.utc).isoformat(),
           'page_size': size, 'total': total, 'empty_confirmed': total == 0 and data['empty'], 'pages': pages}
    validate(raw)
    return raw


def read_interactive(confirm):
    """项目独立可见的浏览器。本人操作登录，不导入其它浏览器的登录态。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise InvalidInventory('未安装 Playwright，也可直接导入库存 JSON') from e
    try:
        with sync_playwright() as pw:
            with pw.chromium.launch_persistent_context(str(INVENTORY_DB.parent / 'browser-profile'),
                                                       headless=False) as ctx:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(INVENTORY_URL, wait_until='domcontentloaded')
                consent = confirm('请本人登录并打开自己的 CS2 库存第 1 页：全部、无搜索、无折叠。本人同意读取后输入 y：')
                require(consent.strip().lower() == 'y', '已取消读取')
                pages = [p for p in ctx.pages if urlsplit(p.url).path == '/market/steam_inventory'
                         and urlsplit(p.url).netloc == 'buff.163.com']
                require(len(pages) == 1, '请只保留一张库存页，再试一次')
                return collect(pages[0])
    except (InvalidInventory, KeyboardInterrupt, EOFError):
        raise
    except Exception as e:
        raise InvalidInventory('未能打开项目库存浏览器；检查 Chromium、网络或配置目录占用，也可离线导入') from e
