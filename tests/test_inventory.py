"""完整快照、不可交叉的资产身份、人工认领、采购口径及库存 TUI 离线回归。"""
import contextlib
import copy
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from app.panels_inventory import inventory_panel
from app import shell
from domain.inventory import InvalidInventory, validate
from services import fill, inventory as inv, kpi, lists, settle, viewmodels
from store import ledger, ledger_md
from store.db import Ledger
from store.inventory import InventoryStore


def fixture(name='sample-inventory.json'):
    return json.loads((ROOT/'examples'/name).read_text(encoding='utf-8-sig'))


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.home=Path(tmp.name)
        self.db=InventoryStore(self.home/'private'/'data.sqlite3'); self.folder=self.home/'orders'
        self.folder.mkdir(); self.raw=fixture(); self.stream='manual:demo:730:2:all'

    def save(self, raw=None): return inv.ingest(self.raw if raw is None else raw,self.db)
    def view(self): return self.db.view(self.stream)
    def order(self,n=1):
        p=self.folder/f'buy_list_20260101-100{n}_123.md'
        p.write_bytes((ROOT / 'examples/sample-purchase-list.md').read_bytes())
        return p

    def test_first_diff_duplicate_isolation(self):
        self.assertEqual(self.db.streams(),[]); self.assertFalse(self.db.path.exists()); self.save()
        v=self.view();self.assertTrue(v['diff']['baseline']);self.assertFalse(v['diff']['added'])
        self.assertEqual(len(v['rows']),1);self.assertEqual(v['rows'][0]['assetid'],'101')
        self.assertIn('重复',self.save()[1]); self.save(fixture('sample-inventory-next.json')); v=self.view()
        self.assertEqual([r['assetid'] for r in v['diff']['added']],['104']);self.assertEqual(v['diff']['not_seen'],[])
        self.assertEqual(v['diff']['changed'],[])
        for key, val in [('account','elsewhere'),('source','buff_web')]:
            other=fixture('sample-inventory-next.json');other[key]=val
            if key=='source':other['account']='1'*17
            stream,_=self.save(other);self.assertTrue(self.db.view(stream)['diff']['baseline'])
        self.assertEqual(InventoryStore(self.db.path).view(self.stream),v)

    def test_corrupt_partial_filter_login_and_time_never_replace(self):
        self.save(); before=self.view()
        def change_id(x): x['pages'][1]['items'][0]['assetid']='101'
        for change in [lambda x:x.update(complete=False),lambda x:x.update(view='selling'),lambda x:x['pages'].pop(),
                       lambda x:x['pages'][1].update(total=4),lambda x:x['pages'][1].update(number=1),change_id,
                       lambda x:x['pages'][1].update(last=False),lambda x:x['pages'][0]['items'].pop(),
                       lambda x:x.update(observed_at='2026-01-01'),lambda x:x.update(observed_at='2025-01-01T00:00:00Z'),
                       lambda x:x['pages'][0]['items'][0].update(assetid=123),lambda x:x['pages'][0]['items'][0].update(wear='NaN'),
                       lambda x:x['pages'][0]['items'][0].update(name='bad\x1b'),lambda x:x.update(appid='440'),
                       lambda x:x.update(total=False),lambda x:x.update(unknown='cookie'),lambda x:x['pages'][0]['items'][0].update(name='同一时刻冲突')]:
            x=copy.deepcopy(self.raw);change(x)
            with self.subTest(change=change), self.assertRaises(InvalidInventory):self.save(x)
            self.assertEqual(self.view(),before)
        with self.assertRaises(InvalidInventory):self.save({'message':'login required'})

    def test_explicit_zero_and_ordering(self):
        self.save(); x=fixture('sample-inventory-next.json');x.update(total=0,pages=[dict(number=1,total=0,last=True,items=[])])
        with self.assertRaises(InvalidInventory):self.save(x)
        x['empty_confirmed']=True;self.save(x);self.assertEqual(self.view()['total'],0);self.assertEqual(len(self.view()['diff']['not_seen']),1)
        x=fixture();x['observed_at']='2026-01-03T03:00:00Z';self.save(x);self.assertEqual(len(self.view()['diff']['added']),1)
        x['observed_at']='2026-01-03T11:00:00+08:00';self.assertIn('重复',self.save(x)[1])

    def test_file_ingest_bom_large_bad_json_duplicate_keys(self):
        p=self.home/'input.json';p.write_text(json.dumps(self.raw),encoding='utf-8-sig');inv.import_file(p,self.db)
        for data in [b'{',b'{"schema":1,"schema":1}',b' '*((8<<20)+1),b'<html>login</html>']:
            p.write_bytes(data)
            with self.assertRaises(InvalidInventory):inv.import_file(p,self.db)
        self.assertEqual(self.view()['total'],3)

    def test_matching_and_evidence(self):
        p=self.order(); q=self.order(2); old=p.read_bytes();self.save();v=self.view();o,o2=inv.open_purchases(self.folder);line=o['lines'][0]
        ok=lambda:inv.assign(self.db,v,o,line,'101',self.folder)
        ok(); ok(); self.assertEqual(len(self.view()['claims']),1)
        for target,asset in [(o,'102'),(o,'103'),(o2,'101')]:
            with self.assertRaises(InvalidInventory):inv.assign(self.db,v,target,target['lines'][0],asset,self.folder)
        self.assertEqual(inv.reconciliation(self.view(),o)[0]['matched'],1)
        self.assertEqual(p.read_bytes(),old);self.assertEqual(q.read_bytes(),old)
        x=fixture('sample-inventory-next.json'); x['pages'][0]['items'][0]['assetid']='111';self.save(x)
        progress=inv.reconciliation(self.view(),o)[0];self.assertEqual((progress['matched'],progress['unseen'],progress['missing']),(0,1,5))
        with self.assertRaisesRegex(InvalidInventory,'更新'):ok()
        c=self.view()['claims'][0];self.db.end(self.stream,c['id'],'released');self.assertEqual(self.view()['claims'],[])
        v2=self.view();inv.assign(self.db,v2,o2,o2['lines'][0],'104',self.folder);self.db.end(self.stream,self.view()['claims'][0]['id'],'consumed')
        with self.assertRaises(InvalidInventory):inv.assign(self.db,v2,o,line,'104',self.folder)
        self.assertEqual(p.read_bytes(),old)

    def test_single_assignment_concurrent_capacity_and_outdated_order(self):
        self.order();q=self.order(2);self.save();v=self.view();orders=inv.open_purchases(self.folder)
        def attempt(order):
            try:inv.assign(self.db,v,order,order['lines'][0],'101',self.folder);return 1
            except InvalidInventory:return 0
        with ThreadPoolExecutor(max_workers=2) as pool:self.assertEqual(sum(pool.map(attempt,orders)),1)
        c=self.view()['claims'][0];self.db.end(self.stream,c['id'],'released')
        q.write_text(q.read_text(encoding='utf-8').replace('需要 5 件','需要 1 件'),encoding='utf-8')
        with self.assertRaisesRegex(InvalidInventory,'变化'):inv.assign(self.db,v,orders[1],orders[1]['lines'][0],'101',self.folder)
        self.save(fixture('sample-inventory-next.json'));v=self.view();order=inv.open_purchases(self.folder)[1]
        inv.assign(self.db,v,order,order['lines'][0],'101',self.folder)
        with self.assertRaisesRegex(InvalidInventory,'认满'):inv.assign(self.db,v,order,order['lines'][0],'104',self.folder)
        ledger.write_back(q,output='示例已出');self.assertEqual(len(inv.open_purchases(self.folder)),1)

    def test_tui_smoke_and_no_transaction(self):
        p=self.order();original=p.read_bytes(); interactions=['j',str(ROOT/'examples/sample-inventory.json'),'d','j',str(ROOT/'examples/sample-inventory-next.json'),'d','/','示例容器','/','','m','1','1','101','y','m','1','','u','1','释放','b']
        log=io.StringIO()
        with patch('builtins.input',side_effect=interactions), contextlib.redirect_stdout(log):inventory_panel(self.db,self.folder)
        for word in ['完整基线已建立','新增 1、本次未见 0、字段变化 0','已人工认领','已对上 1','已释放']:self.assertIn(word,log.getvalue())
        self.assertEqual(p.read_bytes(),original);self.assertFalse(self.view()['claims'])
        with patch('sys.argv',['shell','--inventory']),patch.object(shell,'inventory_panel') as ui,patch.object(shell,'refresh_ledger') as ledger_refresh,patch.object(shell,'maybe_auto_refresh_prices') as prices:
            self.assertEqual(shell.main(),0);ui.assert_called_once();ledger_refresh.assert_not_called();prices.assert_not_called()

    def test_ids_quotes_actual_cost_and_kpi(self):
        template={'recipe':'demo','contract_size':1,'inputs':[{'cn':'A','count':1,'min_float':0,'max_float':1,'bin_lo':0.1,'bin_hi':0.2}],
                  'outputs':[{'cn':'B','probability':1.,'price':12}],'cost':10}
        quote=[{'title':'A','want':1,'want_total':1,'seen_in_range':1,'bin_lo':0.1,'bin_hi':0.2,'picked':[{'wear':0.14,'price':10,'orderid':'42'}]}]
        with patch.object(lists,'LISTS',self.folder):
            a=lists.write_list(template,13,quote,False); template['outputs'][0]['price']=99;b=lists.write_list(template,13,quote,False)
        x,y=map(ledger_md.read_purchase_list,(a,b));self.assertNotEqual(a,b);self.assertNotEqual(x.purchase_id,y.purchase_id)
        self.assertEqual(x.recipe_version_id,y.recipe_version_id);self.assertEqual(x.materials[0].rows[0].order_ref,'42')
        template['inputs'][0]['bin_hi']=0.18;self.assertNotEqual(lists.recipe_version_id(template),x.recipe_version_id)
        self.assertIsNone(ledger.read_one(a)['paid_cost']);self.assertEqual(ledger.read_one(a)['cost_source'],'报价')
        a=ledger.write_back(a,paid_cost=11,output='B',sold=12);r=ledger.read_one(a)
        self.assertEqual((r['quoted_cost'],r['paid_cost'],r['sold']-r['cost'],r['cost_source']),(10,11,1,'实付'))
        with contextlib.closing(Ledger(':memory:').init_schema()) as db:
            db.upsert(ledger_md.read_purchase_list(a));c=db.contracts()[0];self.assertEqual((c['paid_cost'],c['quoted_cost'],c['real_cost']),(11,10,11))
        with patch.object(ledger,'read_all',return_value=[r]),patch.object(ledger,'pending_lists',return_value=[]),patch.object(kpi,'read_claims',return_value={}):
            k=viewmodels.today_viewmodel()['kpi'];self.assertEqual((k['window_count'],k['window_net'],k['window_paid_count']),(1,1,1));self.assertAlmostEqual(k['window_roi'],1/11)
        b=ledger.write_back(b,output='B',sold=12); r=ledger.read_one(b)
        with patch.object(ledger,'read_all',return_value=[r]),patch.object(ledger,'pending_lists',return_value=[]),patch.object(kpi,'read_claims',return_value={}):
            k=viewmodels.today_viewmodel()['kpi'];self.assertAlmostEqual(k['window_roi'],.2);self.assertEqual(k['window_paid_count'],0)
        self.assertIsNone(viewmodels.detail_viewmodel({})['real_cost'])

    def test_scope_conflict_recheck_and_field_evidence(self):
        p, q = self.order(), self.order(2)
        owner = '1' * 17
        raw = fixture()
        raw['account'] = owner
        stream, _ = self.save(raw)
        first, second = inv.open_purchases(self.folder)
        view = self.db.view(stream)
        inv.assign(self.db, view, first, first['lines'][0], '101', self.folder)
        observed = fixture('sample-inventory-next.json')
        observed['account'] = owner
        observed['pages'][0]['items'][0]['wear'] = None
        self.save(observed)
        progress = inv.reconciliation(self.db.view(stream), first)[0]
        self.assertEqual((progress['matched'], progress['unseen'], progress['needs_recheck']), (0, 1, 0))
        self.assertEqual(len(self.db.view(stream)['claims']), 1)  # no automatic release
        raw['source'] = 'buff_web'
        other, _ = self.save(raw)
        foreign = self.db.view(other)
        with self.assertRaises(InvalidInventory):  # Neither same order on another stream nor another order on this asset.
            inv.assign(self.db, foreign, first, first['lines'][0], '101', self.folder)
        with self.assertRaises(InvalidInventory):
            inv.assign(self.db, foreign, second, second['lines'][0], '101', self.folder)
        bad = fixture()
        bad['pages'][0]['items'][0]['tier'] = '久经沙场'
        with self.assertRaisesRegex(InvalidInventory, '外观档'):
            self.save(bad)
        bad = fixture()
        bad['pages'][0]['items'][0]['wear'] = '0.15'  # exact boundary: not Minimal Wear
        stream, _ = self.save(bad)
        with self.assertRaisesRegex(InvalidInventory, '不能认领'):
            inv.assign(self.db, self.db.view(stream), second, second['lines'][0], '101', self.folder)
        for path in (p, q):
            self.assertEqual(path.read_bytes(), (ROOT/'examples/sample-purchase-list.md').read_bytes())

    def test_failure_paths_do_not_prompt_or_write_a_baseline(self):
        self.save()
        before = self.view()
        with patch('adapters.buff_inventory.read_interactive', side_effect=InvalidInventory('页面读取中断')):
            with self.assertRaises(InvalidInventory):
                inv.read_buff(lambda _: 'y', self.db)
        self.assertEqual(self.view(), before)
        # Simulated damage in the disposable DB: refuse to display an empty inventory or redraw forever.
        with self.db.db(True) as con:
            con.execute("UPDATE observation SET rows_json='[]'")
        with self.assertRaisesRegex(InvalidInventory, '校验失败'):
            self.view()
        out = io.StringIO()
        with patch('builtins.input', side_effect=AssertionError('should not prompt')), contextlib.redirect_stdout(out):
            inventory_panel(self.db, self.folder)
        self.assertIn('原库未重置', out.getvalue())
        with patch.object(self.db, 'streams', side_effect=PermissionError()), contextlib.redirect_stdout(out):
            inventory_panel(self.db, self.folder)

    def test_repeated_confirmation_and_quote_only_is_not_realized(self):
        pending = self.home / 'pending'
        pending.mkdir()
        p = self.order()
        tmp = p.rename(pending / p.name)
        with patch.object(ledger, 'PENDING', pending), patch.object(ledger, 'LISTS', self.folder):
            result = fill.confirm_purchases([tmp, tmp])
            self.assertEqual(result, {'moved': [p.name], 'total': 2.1})
            self.assertEqual(fill.confirm_purchases([tmp]), {'moved': [], 'total': 0})
            with self.assertRaises(ValueError):
                fill.confirm_purchases([p])
        for bad in (-1, 'NaN', '12.345'):
            original = p.read_bytes()
            with self.assertRaises(ValueError):
                ledger.write_back(p, paid_cost=bad)
            with self.assertRaises(ValueError):
                ledger.write_back(p, paid_cost=1, sold=bad)
            self.assertEqual(p.read_bytes(), original)
        for paid, cost, net in [(None, 10, None), (11, 11, 1), (0, 0, 12)]:
            row = {'sold': 12, 'cost': cost, 'paid_cost': paid}
            settle._settlement_amounts(row)
            self.assertEqual(row['realized_net'], net)
            self.assertEqual(row['net'], 12 - cost)
            if not paid:
                self.assertIsNone(row['actual_roi'])
            else:
                self.assertAlmostEqual(row['actual_roi'], 1/11)
        p.write_text(p.read_text(encoding='utf-8').replace('已关注', '演练'), encoding='utf-8')
        self.assertEqual(inv.open_purchases(self.folder), [])

    def test_empty_wear_is_unknown_not_an_error(self):
        from domain.inventory import asset_row, eligible
        row = asset_row({'assetid': '1', 'name': '示例容器', 'wear': ''})
        self.assertIsNone(row['wear'])
        self.assertFalse(eligible(row))

    def test_legacy_schema_keeps_missing_evidence_null(self):
        path = self.home / 'legacy.sqlite3'
        with contextlib.closing(sqlite3.connect(path)) as con:
            con.execute('CREATE TABLE contract (contract_id INTEGER PRIMARY KEY, list_file TEXT UNIQUE, real_cost REAL)')
            con.execute("INSERT INTO contract VALUES(1, 'old', 10)")
            con.commit()
        with contextlib.closing(Ledger(path).init_schema()) as db:
            migrated = db.conn.execute('SELECT quoted_cost,paid_cost,purchase_id FROM contract').fetchone()
            self.assertEqual(tuple(migrated), (10, None, None))
            db.init_schema()
            self.assertEqual(db.conn.execute('SELECT COUNT(*) FROM contract').fetchone()[0], 1)
        order = self.order()
        order.write_text(order.read_text(encoding='utf-8').replace('¥3.00', '—'), encoding='utf-8')
        self.assertIsNone(ledger_md.read_purchase_list(order).outcomes[0].price)


if __name__ == '__main__':
    unittest.main()
