"""手动库存 TUI：浏览不联网，只有本人选中的操作才采集或改变认领。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import ui
from domain.inventory import InvalidInventory, fits, require
from paths import INVENTORY_DB, LISTS
from services import inventory as inv
from store.inventory import InventoryStore

PAGE_SIZE = 15


def _pick(items, label):
    raw = input(label + '（回车取消）：').strip()
    require(raw.isascii() and raw.isdigit() and len(raw) <= 8 and 1 <= int(raw) <= len(items),
            '未选择有效的行，未修改')
    return items[int(raw) - 1]


def _paginate(rows, render):
    for i in range(0, len(rows), PAGE_SIZE):
        render(rows[i:i + PAGE_SIZE])
        if i + PAGE_SIZE < len(rows) and input('回车下一页；b 返回：').strip():
            return


def _reconcile(store, view, folder):
    orders = inv.open_purchases(folder)
    if not orders:
        print('没有已确认且尚无产出/售出的采购清单。')
        return
    for i, order in enumerate(orders, 1):
        print(f"{i}. {order['file']}")
    order = _pick(orders, '采购单序号')
    for i, row in enumerate(inv.reconciliation(view, order), 1):
        print(f"{i}. {row['name']}　窗口 {row['lo']}~{row['hi']}　所需 {row['want']} / 已对上 {row['matched']}"
              f" / 尚缺 {row['missing']}　未见 {row['unseen']} / 规格待核 {row['needs_recheck']} / 已确认消耗 {row['consumed']}")
    need = _pick(order['lines'], '选择要认领的材料行')
    occupied = {c['asset'] for c in view['claims']}
    candidates = [r for r in view['rows'] if r['assetid'] not in occupied and fits(r, need)]
    if not candidates:
        print('没有可核对的未占用单件；缺精确磨损不能猜。')
        return
    _paginate(candidates, lambda part: print(ui.table(
        ['单件 ID', '材料', '磨损', '页面状态'],
        [[r['assetid'], r['name'], r['wear'], r['status'] or '—'] for r in part])))
    asset = input('按单件 ID 认领（回车取消）：').strip()
    require(any(r['assetid'] == asset for r in candidates), '未选中候选单件')
    if input(f"确认把 {asset} 对给 {order['file']} / {need['name']}？输入 y：").strip().lower() == 'y':
        print(inv.assign(store, view, order, need, asset, folder))


def _claims(store, view):
    claims = view['claims']
    if not claims:
        print('还没有认领。')
        return
    for i, claim in enumerate(claims, 1):
        label = '已认领' if claim['state'] == 'reserved' else '已确认消耗'
        print(f"{i}. {claim['asset']} → {claim['purchase']}（{label}）")
    claim = _pick(claims, '要处理的认领序号')
    action = input('输入「释放」或「确认已消耗」，回车取消：').strip()
    if action in ('释放', '确认已消耗'):
        print(store.end(view['stream'], claim['id'], 'released' if action == '释放' else 'consumed'))


def _list(view, query, page):
    indexed: dict[str, str] = {str(c['asset']): str(c['state'])
                               for c in view['claims']}
    rows = [r for r in view['rows'] if query.casefold() in
            ' '.join((r['name'], r['assetid'], r['status'] or '')).casefold()]
    pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(pages - 1, page))
    print(f"{view['stream']}　{view['as_of']}　共 {view['total']} 件"
          f"（可汰换 {view['eligible']}，跳过 {view['skipped']}）"
          f"　筛到 {len(rows)} 件　第 {page + 1}/{pages} 页")
    start = page * PAGE_SIZE
    table = []
    for i, r in enumerate(rows[start:start + PAGE_SIZE], start + 1):
        asset_id = str(r.get('assetid') or '')
        state = {'reserved': ui.green('已认领'), 'consumed': ui.dim('已记消耗')}.get(
            indexed.get(asset_id, ''), ui.yellow('待认领'))
        status = ' / '.join(x for x in (r['status'], r['restriction'], r['restricted_until']) if x) or ui.dim('—')
        table.append([str(i), r['assetid'], r['name'], r['tier'] or '—',
                      r['wear'] or ui.dim('—'), status, state])
    print(ui.table(['#', '单件 ID', '名称', '外观档', '精确磨损', '状态/限制', '对单'],
                   table, ['<', '<', '<', '>', '>', '<', '<'], optional=[2]))
    return page


def _diff(view):
    diff = view['diff']
    if diff['baseline']:
        print('首次完整基线；不报全部新增。')
        return
    print(f"{view['previous_as_of']} → {view['as_of']}　"
          f"可汰换 {view['eligible']} / 跳过 {view['skipped']}")
    print(f"两次完整观察（仅可汰换件）：新增 {len(diff['added'])}、本次未见 {len(diff['not_seen'])}、"
          f"字段变化 {len(diff['changed'])}。未见不等于卖出。")
    notes = [f"{label} {r['assetid']} {r['name']}" for key, label in [('added', '新增'), ('not_seen', '本次未见')]
             for r in diff[key]]
    for r in diff['changed']:
        fields = '；'.join(f'{k}: {a if a is not None else "—"} → {b if b is not None else "—"}'
                           for k, (a, b) in r['fields'].items())
        notes.append(f"{r['assetid']} {fields}")
    _paginate(notes, lambda part: print('\n'.join(part)))


def inventory_panel(store=None, folder=LISTS):
    store = store or InventoryStore(INVENTORY_DB)
    stream, query, page = None, '', 0
    try:
        while True:
            try:
                streams = store.streams()
                stream = stream if stream in streams else next(iter(streams), None)
                view = inv.inventory_viewmodel(stream, store) if stream else None
            except (InvalidInventory, OSError, sqlite3.Error) as e:
                print(ui.yellow(f'无法读取本地库存：{e}。请检查私有目录或从备份恢复，原库未重置。'))
                return
            print(ui.bold('\n库存 · 本地完整快照（不代表当前可交易/汰换）'))
            if view:
                page = _list(view, query, page)
            else:
                print('尚无完整快照。导入自己的 JSON 或手动读 BUFF；没有基线不等于空库存。')
            print(ui.para(ui.dim('j 导入 JSON ｜ w 本人读 BUFF ｜ d 看变化 ｜ a 换账号/来源 ｜ '
                                 '/ 筛选 ｜ n/p 翻页 ｜ m 材料对单 ｜ u 管认领 ｜ b 返回')))
            cmd = input(ui.bold('库存 > ')).strip().lower()
            try:
                if cmd in ('b', 'q'):
                    return
                if cmd == 'j':
                    raw = input('本机 JSON 路径：').strip().strip('"')
                    require(raw, '已取消导入')
                    stream, msg = inv.import_file(Path(raw), store)
                    print(msg)
                    query, page = '', 0
                elif cmd == 'w':
                    stream, msg = inv.read_buff(input, store)
                    print(msg)
                    query, page = '', 0
                elif cmd == 'a' and streams:
                    for i, s in enumerate(streams, 1):
                        print(f'{i}. {s}')
                    stream = _pick(streams, '账号/来源')
                    query, page = '', 0
                elif cmd == '/':
                    query = input('关键词、状态或单件 ID（空=全部）：').strip()
                    page = 0
                elif cmd in ('n', 'p'):
                    page += 1 if cmd == 'n' else -1
                elif cmd == 'd' and view:
                    _diff(view)
                elif cmd == 'm' and view:
                    _reconcile(store, view, folder)
                elif cmd == 'u' and view:
                    _claims(store, view)
                elif cmd:
                    print('请按菜单选择；对单、差异需先建立完整基线。')
            except (InvalidInventory, OSError, sqlite3.Error) as e:
                print(ui.yellow(f'库存操作未完成：{e}'))
    except (KeyboardInterrupt, EOFError):
        print('已返回；不会把中断当成空库存。')
