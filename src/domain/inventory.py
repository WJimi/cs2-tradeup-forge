"""库存观察契约：同一来源、账号、CS2 全部视图的完整快照才可比较。"""
from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal

from domain.text import TIER_EN_TO_ZH, TIER_ZH, split_wear_suffix
from domain.wear import WEAR_TIER_ZH

MAX_ITEMS = 10_000
ITEM_FIELDS = ('assetid', 'goods_id', 'name', 'tier', 'wear', 'status', 'restriction', 'restricted_until')
HEADER_FIELDS = {'schema', 'source', 'account', 'appid', 'contextid', 'view', 'complete',
                 'observed_at', 'page_size', 'total', 'pages', 'empty_confirmed'}


class InvalidInventory(ValueError):
    """本次观察或对单条件不足，保留原来的数据。"""


def require(ok, message):
    if not ok:
        raise InvalidInventory(message)


def text(value: object, label: str, size: int = 180) -> str:
    require(isinstance(value, str) and 0 < len(value) <= size, f'{label}无效')
    assert isinstance(value, str)
    require(value.strip() == value and all(c.isprintable() or unicodedata.category(c) == 'Zs'
                                           for c in value), f'{label}有控制符或多余空白')
    return value


def stamp(value: object) -> str:
    try:
        t = dt.datetime.fromisoformat(text(value, '时间', 48))
        require(t.utcoffset() is not None, '时间须带时区')
        return t.astimezone(dt.timezone.utc).isoformat(timespec='microseconds')
    except (ValueError, OverflowError) as e:
        raise InvalidInventory('时间须是带时区的 ISO 日期时间') from e


def integer(v: object, low: int, high: int) -> bool:
    return type(v) is int and low <= v <= high


def asset_row(raw: dict) -> dict[str, object]:
    require(isinstance(raw, dict) and set(raw) <= set(ITEM_FIELDS), '单件字段不符合模板')
    row: dict[str, object] = {k: raw.get(k) for k in ITEM_FIELDS}
    for k in ('assetid', 'goods_id'):
        value = row[k]
        if k == 'goods_id' and value is None:
            continue
        require(isinstance(value, str) and re.fullmatch(r'[1-9][0-9]{0,19}', value),
                f'{k} 必须是正整数字符串')
    name = text(row['name'], '名称')
    _, name_tier = split_wear_suffix(name)
    for k in ('tier', 'status', 'restriction'):
        value = row[k]
        if value is not None:
            text(value, k)
    raw_tier = row['tier']
    require(raw_tier is None or isinstance(raw_tier, str), '外观档须为字符串或 null')
    assert raw_tier is None or isinstance(raw_tier, str)
    explicit = TIER_EN_TO_ZH.get(raw_tier, raw_tier) if raw_tier is not None else None
    require(explicit is None or (explicit in TIER_ZH and (not name_tier or name_tier == explicit)),
            '外观档不认识或与名称矛盾')
    row['tier'] = explicit or name_tier or None
    v = row['wear']
    if v == '':
        v = None                    # 页面没有展示精确磨损：未知，不是非法值
    if v is not None:
        require(isinstance(v, str) and re.fullmatch(r'(?:0(?:\.[0-9]{1,32})?|1(?:\.0{1,32})?)', v),
                '精确磨损须为 0–1 的小数字符串；未知填 null')
        assert isinstance(v, str)
        v = v.rstrip('0').rstrip('.') if '.' in v else v
    row['wear'] = v
    if row['restricted_until'] is not None:
        row['restricted_until'] = stamp(row['restricted_until'])
    return row


def eligible(row: dict) -> bool:
    """只有带外观档且有精确磨损的件才可能参与汰换。"""
    return bool(row.get('tier')) and row.get('wear') is not None


@dataclass(frozen=True)
class Snapshot:
    stream: str
    at: str
    page_size: int
    rows: tuple[dict, ...]          # 只含可汰换件
    observed_total: int = 0         # 页面上的全部件数（含非汰换物品）

    @property
    def skipped(self) -> int:
        return max(0, self.observed_total - len(self.rows))


def validate(raw: dict) -> Snapshot:
    require(isinstance(raw, dict) and set(raw) <= HEADER_FIELDS,
            '不是库存 JSON 模板（不要导入账号会话文件）')
    require(integer(raw.get('schema'), 1, 1), '不支持的快照格式')
    src, account = raw.get('source'), raw.get('account')
    require(src in ('manual', 'buff_web') and isinstance(account, str) and
            re.fullmatch(r'[A-Za-z0-9_-]{1,64}', account), '来源或本地账号标识无效')
    assert isinstance(account, str)
    if src == 'buff_web':
        require(re.fullmatch(r'[0-9]{17}', account), 'BUFF 快照缺账号标识')
    require(raw.get('appid') == '730' and raw.get('contextid') == '2' and raw.get('view') == 'all',
            '只接受 CS2 / 2 / 全部库存，不比较筛选视图')
    require(raw.get('complete') is True, '读取不完整，未替换上次快照')
    at = stamp(raw.get('observed_at'))
    n, size, pages = raw.get('total'), raw.get('page_size'), raw.get('pages')
    require(integer(n, 0, MAX_ITEMS) and integer(size, 1, 1000), '总数或每页件数无效')
    assert isinstance(n, int) and isinstance(size, int)
    require(type(raw.get('empty_confirmed', False)) is bool and
            (raw.get('empty_confirmed', False) == (n == 0)), '没有明确的空库存证据或空标记矛盾')
    count = max(1, (n + size - 1) // size)
    require(isinstance(pages, list) and len(pages) == count, '缺页或页数与总数不符')
    assert isinstance(pages, list)
    rows: dict[str, dict[str, object]] = {}
    for i, page in enumerate(pages, 1):
        require(isinstance(page, dict) and set(page) == {'number', 'total', 'last', 'items'}, '页字段不符')
        assert isinstance(page, dict)
        page_number, page_total = page['number'], page['total']
        require(integer(page_number, i, i) and integer(page_total, n, n)
                and page['last'] is (i == count),
                '重复页、页序/末页标记错误或总数变化')
        items = page['items']
        require(isinstance(items, list) and len(items) == min(size, n - (i - 1) * size),
                '本页数量不符，可能仍在加载')
        assert isinstance(items, list)
        for item in items:
            assert isinstance(item, dict)
            row = asset_row(item)
            assetid = row['assetid']
            assert isinstance(assetid, str)
            require(assetid not in rows, '重复的单件编号；未覆盖基线')
            rows[assetid] = row
    eligible_rows = [row for row in rows.values() if eligible(row)]
    return Snapshot(f'{src}:{account}:730:2:all', at, size,
                    tuple(sorted(eligible_rows, key=lambda r: str(r.get('assetid') or ''))), observed_total=n)


def changes(previous, current):
    """None 代表尚无基线；已确认的空快照用 []，两者不能混淆。"""
    old = {r['assetid']: r for r in (previous or ())}
    new = {r['assetid']: r for r in current}
    changed = []
    for asset in sorted(old.keys() & new.keys()):
        fields = {f: [old[asset][f], new[asset][f]] for f in ITEM_FIELDS if old[asset][f] != new[asset][f]}
        if fields:
            changed.append({'assetid': asset, 'fields': fields})
    return {
        'baseline': previous is None,
        'added': [new[k] for k in sorted(new.keys() - old.keys())] if previous is not None else [],
        'not_seen': [old[k] for k in sorted(old.keys() - new.keys())],
        'changed': changed,
    }


def fits(row, need):
    """只核材料规格，不证明它来自某一挂单或具备汰换资格。"""
    base, tier = split_wear_suffix(need['name'])
    if split_wear_suffix(row['name'])[0] != base or (tier and tier != row.get('tier')):
        return False
    if need['lo'] is None or need['hi'] is None or row['wear'] is None:
        return False
    wear = Decimal(row['wear'])
    # A display label may survive stale page data. Do not discard the observation, but never match conflicting evidence.
    actual_tier = next(name for upper, name in WEAR_TIER_ZH if wear < Decimal(str(upper)))
    if row['tier'] is not None and row['tier'] != actual_tier:
        return False
    return Decimal(str(need['lo'])) <= wear <= Decimal(str(need['hi']))
