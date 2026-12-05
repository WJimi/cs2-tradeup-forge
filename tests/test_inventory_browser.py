"""在真实 Chromium 渲染合成 DOM；全部请求本地 fulfill/abort，不接触网站、登录态或实际库存。"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from adapters.buff_inventory import INVENTORY_URL, canonical_url, collect, page_scope
from domain.inventory import InvalidInventory, validate

try:
    from playwright.sync_api import Error, sync_playwright
except ImportError:
    sync_playwright = None

OWNER = '1' * 17  # synthetic
FRAGMENT = f'#page_num=1&page_size=50&fold=false&search=&steamid={OWNER}&state=all'

# 全部卡片与计数在本地生成；合成卡片使用真实页面的 data-* 结构（不含真实库存）。
HTML = '''<!doctype html><meta charset="utf-8"><div>显示全部</div>
<ul id="cards"></ul><div id="empty"></div><div id="pager"></div>
<script>
const cfg=CONFIG;
function card(i, id) {
  const eligible = i < 38;
  const goods = {goods_id: 1 + i % 31, name: '示例甲 (略有磨损)',
                 tags: {exterior: {localized_name: '略有磨损'}}};
  const asset = eligible ? {paintwear: '0.081234567891234567'} : {};
  const info = {state_text: i < 18 ? '出售中' : null,
                tradable_text: i === 1 ? '5天16小时' : null};
  return `<li class="my_inventory" data-assetid="${id}"
    data-goods-info='${JSON.stringify(goods)}'
    data-asset-info='${JSON.stringify(asset)}'
    data-item-info='${JSON.stringify(info)}'>
    <h3><a href="/goods/${1 + i % 31}">示例甲 (略有磨损)</a></h3>
    ${eligible ? '<div class="wear-value">磨损：0.081234567891234567</div>' : ''}
    <span class="tag tag_csgo_wearcategory1">略有磨损</span></li>`;
}
function render(n) {
  const size=cfg.size, count=cfg.total, first=(n-1)*size, last=n*size>=count;
  const cards=[];
  for (let i=first; i<Math.min(n*size,count); i++) {
    const id=cfg.duplicate && i===first && n>1 ? 2 : i+1;
    cards.push(card(i, id));
  }
  if (!(n>1 && cfg.stale)) document.getElementById('cards').innerHTML=cards.join('');
  document.getElementById('empty').textContent=(!count && cfg.empty) ? '暂无库存' : '';
  const next=new URLSearchParams(location.hash.slice(1)); next.set('page_num',String(n+1));
  if(cfg.other) next.set('steamid','2'.repeat(17));
  if(cfg.filter) next.set('search','some');
  document.getElementById('pager').innerHTML=(!last || cfg.phantom) ? `<a href="#${next}">下一页</a>` :
      (cfg.noEnd ? '' : '<span>下一页</span>');
  if (n>1 && cfg.lateAccount) history.replaceState(null,'',location.hash.replace('1'.repeat(17),'2'.repeat(17)));
}
addEventListener('hashchange',()=>setTimeout(()=>render(Number(new URLSearchParams(location.hash.slice(1)).get('page_num'))),20));
render(1);
</script>'''


class Scope(unittest.TestCase):
    def test_closed_scope(self):
        url = INVENTORY_URL + FRAGMENT
        self.assertEqual(page_scope(url), (OWNER, 1, 50))
        self.assertEqual(page_scope(canonical_url(OWNER)), (OWNER, 1, 50))
        self.assertEqual(page_scope(INVENTORY_URL + '#page_num=1', owner=OWNER), (OWNER, 1, 50))
        with self.assertRaises(InvalidInventory):
            page_scope(INVENTORY_URL + '#page_num=1')
        for invalid in (url.replace('https:', 'http:'), url.replace('buff.163.com', 'other.invalid'),
                        url.replace('csgo', 'other'), url + '&q=extra', url + '&steamid=second',
                        url.replace('page_size=50', 'page_size=0'), url.replace('all', 'selling'),
                        url.replace('false', 'true'), url.replace('search=&', 'search=text&'),
                        url + '&exterior=wearcategory0'):
            with self.subTest(invalid=invalid), self.assertRaises(InvalidInventory):
                page_scope(invalid)


@unittest.skipUnless(sync_playwright, '未安装可选 Playwright；JSON 回归不受影响')
class RenderedInventory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        try:
            cls.browser = pw.chromium.launch(headless=True)
        except Error as e:
            if "Executable doesn't exist" in str(e):
                raise unittest.SkipTest('未安装可选 Chromium') from e
            raise
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.ctx = self.browser.new_context(service_workers='block', offline=True)
        self.addCleanup(self.ctx.close)
        self.page = self.ctx.new_page()
        self.html = ''
        self.documents = []

        def serve(route):
            if route.request.resource_type == 'document' and route.request.url.split('#')[0] == INVENTORY_URL:
                self.documents.append(route.request.url)
                route.fulfill(status=200, content_type='text/html; charset=utf-8', body=self.html)
            else:
                route.abort()

        self.ctx.route('**/*', serve)

    def visit(self, *, size=50, total=66, html=None, **options):
        self.html = HTML.replace('CONFIG', json.dumps({'size': size, 'total': total, **options})) if html is None else html
        self.page.goto('about:blank')
        self.page.goto(INVENTORY_URL + FRAGMENT.replace('page_size=50', f'page_size={size}'))

    def test_visible_cards_and_terminal_controls(self):
        for terminal in ('<span>下一页</span>', '<a href="#" aria-disabled="true">下一页</a>'):
            with self.subTest(terminal=terminal):
                self.visit(noEnd=False)
                raw = collect(self.page, timeout=2000)
                snap = validate(raw)
                self.assertEqual([len(p['items']) for p in raw['pages']], [50, 16])
                self.assertEqual(len({r['assetid'] for r in snap.rows}), 38)
                self.assertEqual(len({r['goods_id'] for r in snap.rows}), 31)
                self.assertEqual(sum(r['wear'] is None for r in snap.rows), 0)
                self.assertEqual(next(r for r in snap.rows if r['assetid'] == '2')['restriction'], '5天16小时')
                self.assertEqual(sum(r['status'] == '出售中' for r in snap.rows), 18)
                self.assertEqual(snap.rows[0]['wear'], '0.081234567891234567')
        # 没有外观档/精确磨损的卡片被领域层过滤，但分页仍按全部卡片计数。
        self.assertEqual(validate(raw).skipped, 28)

    def test_zero_requires_positive_visible_evidence(self):
        self.visit(total=0, empty=True, noEnd=True)
        self.assertEqual(validate(collect(self.page, timeout=800)).rows, ())
        self.visit(total=0)
        with self.assertRaises(InvalidInventory):
            collect(self.page, timeout=250)

    def test_incomplete_or_different_scope_fails_closed(self):
        for flag in ('duplicate', 'stale', 'other', 'filter', 'phantom', 'noEnd', 'lateAccount'):
            with self.subTest(flag=flag):
                self.visit(size=2, total=4, **{flag: True})
                with self.assertRaises(InvalidInventory):
                    collect(self.page, timeout=500)
        self.visit(html='<div>请登录后查看库存</div>')
        with self.assertRaises(InvalidInventory):
            collect(self.page, timeout=250)


if __name__ == '__main__':
    unittest.main()
