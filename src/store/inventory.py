"""本机库存专库：不可变完整观察 + 手工认领。与采购账本不共享写事务。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from domain.inventory import InvalidInventory, changes, eligible, fits, require

_SCHEMA = '''
CREATE TABLE IF NOT EXISTS observation (
  id INTEGER PRIMARY KEY, stream TEXT NOT NULL, at TEXT NOT NULL, digest TEXT NOT NULL,
  total INTEGER NOT NULL, page_size INTEGER NOT NULL, rows_json TEXT NOT NULL,
  UNIQUE(stream, at));
CREATE TABLE IF NOT EXISTS claim (
  id INTEGER PRIMARY KEY, stream TEXT NOT NULL, asset TEXT NOT NULL, purchase TEXT NOT NULL,
  line TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('reserved','released','consumed')),
  observed INTEGER NOT NULL REFERENCES observation(id), created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  ended TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS one_owner ON claim(stream,asset) WHERE state != 'released';
-- Scope after the first colon is account:appid:contextid:view. Same literal account and asset
-- cannot be double-allocated through manual and browser observations; the observations stay separate.
CREATE UNIQUE INDEX IF NOT EXISTS one_asset_claim ON claim(substr(stream,instr(stream,':')+1),asset)
  WHERE state != 'released';
CREATE INDEX IF NOT EXISTS by_purchase ON claim(purchase,line,state);
'''


def _stored_rows(observation):
    data = observation['rows_json']
    try:
        require(isinstance(data, str) and hashlib.sha256(data.encode()).hexdigest() == observation['digest'],
                '已存快照校验失败，请从私有备份恢复')
        rows = json.loads(data)
        require(isinstance(rows, list) and len(rows) <= observation['total'], '已存快照件数不符')
        return rows
    except (UnicodeError, json.JSONDecodeError, RecursionError) as e:
        raise InvalidInventory('已存快照不可解析，请从私有备份恢复') from e


class InventoryStore:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def db(self, write=False):
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        target = self.path if write else self.path.resolve().as_uri() + '?mode=ro'
        con = sqlite3.connect(target, uri=not write, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            con.execute('PRAGMA foreign_keys=ON')
            if write:
                con.executescript(_SCHEMA)
            con.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield con
            con.commit()
        finally:
            con.close()  # Rolls back on failure; every read sees one consistent revision.

    def streams(self):
        if not self.path.exists():
            return []
        with self.db() as db:
            return [r[0] for r in db.execute('SELECT stream FROM observation GROUP BY stream '
                                             'ORDER BY MAX(at) DESC, stream')]

    def save(self, snap):
        data = json.dumps(snap.rows, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        digest = hashlib.sha256(data.encode()).hexdigest()
        with self.db(True) as db:
            same = db.execute('SELECT digest FROM observation WHERE stream=? AND at=?',
                              (snap.stream, snap.at)).fetchone()
            if same:
                require(same['digest'] == digest, '同一时刻已有不同快照；未覆盖')
                return '重复导入，未新增快照'
            last = db.execute('SELECT MAX(at) FROM observation WHERE stream=?', (snap.stream,)).fetchone()[0]
            require(last is None or snap.at > last, '旧快照不能覆盖新基线')
            db.execute('INSERT INTO observation(stream,at,digest,total,page_size,rows_json) VALUES(?,?,?,?,?,?)',
                       (snap.stream, snap.at, digest, snap.observed_total, snap.page_size, data))
            return '完整基线已建立' if last is None else '完整快照已保存'

    def view(self, stream):
        with self.db() as db:
            obs = db.execute('SELECT * FROM observation WHERE stream=? ORDER BY at DESC LIMIT 2',
                             (stream,)).fetchall()
            require(obs, '无此库存的完整基线')
            latest = obs[0]
            rows = [r for r in _stored_rows(latest) if eligible(r)]
            previous = [r for r in _stored_rows(obs[1]) if eligible(r)] if len(obs) > 1 else None
            diff = changes(previous, rows)
            claims = [dict(r) for r in db.execute(
                "SELECT id,asset,purchase,line,state FROM claim WHERE stream=? AND state!='released' ORDER BY id",
                (stream,))]
            return {'schema': 1, 'source': stream.split(':')[0], 'stream': stream, 'as_of': latest['at'],
                    'previous_as_of': obs[1]['at'] if len(obs) > 1 else None, 'snapshot_id': latest['id'],
                    'total': latest['total'], 'eligible': len(rows), 'skipped': max(0, latest['total'] - len(rows)),
                    'rows': rows, 'diff': diff, 'claims': claims}

    def latest_items(self, stream=None):
        """跨来源最新完整快照里的可区分单件；只读，不建库、不复制私有数据。"""
        if not self.path.exists():
            return []
        with self.db() as db:
            if stream:
                obs = db.execute(
                    'SELECT id,stream,at,rows_json,digest,total FROM observation'
                    ' WHERE stream=? ORDER BY at DESC LIMIT 1', (stream,)).fetchall()
            else:
                obs = db.execute(
                    'SELECT o.id,o.stream,o.at,o.rows_json,o.digest,o.total'
                    ' FROM observation o JOIN ('
                    '   SELECT stream, MAX(at) AS at FROM observation GROUP BY stream'
                    ' ) m ON m.stream=o.stream AND m.at=o.at').fetchall()
            out = []
            for o in obs:
                for row in _stored_rows(o):
                    if eligible(row):
                        out.append({'stream': o['stream'], 'snapshot_id': o['id'],
                                    'observed_at': o['at'], **row})
            return sorted(out, key=lambda r: (r['stream'], str(r.get('assetid') or '')))

    def active_claims(self):
        """有效认领（reserved/consumed）；released 不再返回。"""
        if not self.path.exists():
            return []
        with self.db() as db:
            return [dict(r) for r in db.execute(
                "SELECT id,stream,asset,purchase,line,state,observed,created,ended"
                " FROM claim WHERE state!='released' ORDER BY id")]

    def reserve(self, stream, observed, asset, purchase, need):
        line = need['line']
        with self.db(True) as db:
            last = db.execute('SELECT id,rows_json,digest,total FROM observation WHERE stream=? ORDER BY at DESC LIMIT 1',
                              (stream,)).fetchone()
            require(last and last['id'] == observed, '库存已更新，请重新核对')
            row = next((r for r in _stored_rows(last) if r['assetid'] == asset), None)
            require(row is not None and fits(row, need), '名称、外观档或精确磨损窗口无法核实，不能认领')
            foreign = db.execute("SELECT 1 FROM claim WHERE purchase=? AND state!='released' AND stream<>? LIMIT 1",
                                 (purchase, stream)).fetchone()
            require(not foreign, '这张清单已使用另一个账号或来源，不能混用')
            old = db.execute("SELECT stream,purchase,line,state FROM claim WHERE substr(stream,instr(stream,':')+1)=? "
                             "AND asset=? AND state!='released'", (stream.split(':', 1)[1], asset)).fetchone()
            if old:
                require(tuple(old) == (stream, purchase, line, 'reserved'), '此件已被占用或已确认消耗')
                return '此件已对上（未重复计数）'
            n = db.execute("SELECT COUNT(*) FROM claim WHERE purchase=? AND line=? AND state!='released'",
                           (purchase, line)).fetchone()[0]
            require(n < need['want'], '此材料行已经认满')
            db.execute("INSERT INTO claim(stream,asset,purchase,line,state,observed) VALUES(?,?,?,?,'reserved',?)",
                       (stream, asset, purchase, line, observed))
            return '已人工认领；没有修改采购单或现金'

    def end(self, stream, claim_id, action):
        require(action in ('released', 'consumed'), '未知的对单动作')
        with self.db(True) as db:
            updated = db.execute("UPDATE claim SET state=?,ended=CURRENT_TIMESTAMP "
                                 "WHERE id=? AND stream=? AND state='reserved'", (action, claim_id, stream))
            require(updated.rowcount == 1, '这条认领已结束或不存在')
            return '已释放，可以重新分配' if action == 'released' else '已记本人确认消耗，不再分配（未写交易账）'
