"""库存用例。只在本人确认后认领，不把未见、挂单、限制到期推成交易。"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from domain.inventory import InvalidInventory, fits, require, validate
from paths import INVENTORY_DB, LISTS
from store.inventory import InventoryStore
from store.ledger_md import read_purchase_list

MAX_BYTES = 8 * 1024 * 1024


def _json_pairs(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'JSON 字段重复')
    return obj


def import_file(path, store=None):
    p = Path(path)
    require(p.suffix.lower() == '.json' and p.is_file(), '请选择本机库存快照 .json 文件')
    with p.open('rb') as f:
        data = f.read(MAX_BYTES + 1)
    require(len(data) <= MAX_BYTES, '快照超过 8 MiB')
    try:
        raw = json.loads(data.decode('utf-8-sig'), object_pairs_hook=_json_pairs)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as e:
        raise InvalidInventory('不是有效的 UTF-8 库存 JSON') from e
    except InvalidInventory:
        raise
    except ValueError as e:
        raise InvalidInventory('库存 JSON 数值无效') from e
    return ingest(raw, store)


def ingest(raw, store=None):
    snapshot = validate(raw)
    return snapshot.stream, (store or InventoryStore(INVENTORY_DB)).save(snapshot)


def read_buff(confirm, store=None):
    from adapters.buff_inventory import read_interactive
    return ingest(read_interactive(confirm), store)


def inventory_viewmodel(stream, store=None):
    """只读本机最近两次完整观察，不隐式采集，不创建库。"""
    return (store or InventoryStore(INVENTORY_DB)).view(stream)


def open_purchases(folder=LISTS):
    """只读已确认、尚无产物和售出的单；旧单 _ / x 改名不改身份。"""
    purchases = []
    for path in sorted(Path(folder).glob('buy_list_*.md')):
        try:
            order = read_purchase_list(path)
        except (ValueError, OSError):
            continue
        if order.output or order.sold is not None or not order.materials or not order.generated_at:
            continue
        legacy = re.sub(r'^(buy_list_\d{8}-\d{4})x(?=\d)', r'\1_', path.stem)
        key = order.purchase_id or 'legacy:' + legacy
        lines = []
        for i, mat in enumerate(order.materials, 1):
            signature = json.dumps([i, mat.cn, mat.want, mat.bin_lo, mat.bin_hi], ensure_ascii=False)
            lines.append({'line': hashlib.sha256(signature.encode()).hexdigest(), 'name': mat.cn,
                          'want': mat.want, 'lo': mat.bin_lo, 'hi': mat.bin_hi})
        purchases.append({'purchase': key, 'file': path.name, 'lines': lines})
    return purchases


def reconciliation(view, purchase):
    """已认领不一定能按最新证据对齐；失踪或规格不明的件仍保留占用。"""
    present = {r['assetid']: r for r in view['rows']}
    active = [c for c in view['claims'] if c['purchase'] == purchase['purchase']]
    result = []
    for need in purchase['lines']:
        claims = [c for c in active if c['line'] == need['line']]
        reserved = [c['asset'] for c in claims if c['state'] == 'reserved']
        seen = [present[a] for a in reserved if a in present]
        matched = sum(fits(r, need) for r in seen)
        result.append({**need, 'matched': matched, 'missing': max(0, need['want'] - matched),
                       'unseen': len(reserved) - len(seen), 'needs_recheck': len(seen) - matched,
                       'consumed': len(claims) - len(reserved)})
    return result


def assign(store, view, purchase, need, asset, folder=LISTS):
    live = [p for p in open_purchases(folder) if p['purchase'] == purchase['purchase']]
    require(len(live) == 1 and need in live[0]['lines'], '采购单已变化、已结束或编号有歧义，请重新选择')
    # 不信任显示层传来的单件字段；事务内用快照 ID 复核原始单件。
    return store.reserve(view['stream'], view['snapshot_id'], asset, purchase['purchase'], need)
