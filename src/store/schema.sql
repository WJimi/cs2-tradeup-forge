-- 账本 schema（重构方案 §2.3 的子集：先落"合同 / 材料 / 产出"三张表）
-- 金额用 REAL（清单里本来就是 2 位小数），磨损用 REAL 但保留清单的全部小数位。

PRAGMA foreign_keys = ON;

-- 一次汰换 = 一份采购清单
CREATE TABLE IF NOT EXISTS contract (
    contract_id    INTEGER PRIMARY KEY,
    list_file      TEXT NOT NULL UNIQUE,     -- 清单文件名（迁移期的天然主键）
    detail_id      INTEGER,                  -- cs2up 配方 id（只对当时那一版有效）
    cs2up_version  TEXT,
    title          TEXT,                     -- 配方（收藏品组合）
    generated_at   TEXT,                     -- 清单生成（下单）时刻
    real_cost      REAL,                     -- 兼容旧报表的记账成本：实付优先，否则清单报价
    quoted_cost    REAL,                     -- 清单挂单合计
    paid_cost      REAL,                     -- 仅本人确认，历史未知为 NULL
    purchase_id    TEXT,
    recipe_version_id TEXT,
    claimed_cost   REAL,                     -- 配方声称成本
    score          REAL,                     -- 下单时的综合分
    note           TEXT,                     -- 当时的评价原文
    outcome_name   TEXT,                     -- 汰换产出（人填）
    sold_amount    REAL,                     -- 售出到手（人填）
    -- 下面两列来自公式，不是清单字段，便于查询
    unlock_at      TEXT,
    settled        INTEGER NOT NULL DEFAULT 0
);

-- 清单所选挂单行（不是库存单件；相同名字和磨损不构成资产主键）。
CREATE TABLE IF NOT EXISTS contract_material (
    material_id  INTEGER PRIMARY KEY,
    contract_id  INTEGER NOT NULL REFERENCES contract(contract_id) ON DELETE CASCADE,
    line_index   INTEGER NOT NULL,           -- 清单里第几条材料（## N.）
    row_index    INTEGER NOT NULL,           -- 该条材料里第几件
    cn_name      TEXT NOT NULL,              -- 名字（含磨损档位）
    skin_name    TEXT NOT NULL,              -- 去掉磨损档位后的皮肤名
    wear         REAL NOT NULL,              -- 逐件精确磨损
    price        REAL,
    UNIQUE (contract_id, line_index, row_index)
);

CREATE INDEX IF NOT EXISTS idx_cm_skin  ON contract_material(skin_name);
CREATE INDEX IF NOT EXISTS idx_cm_wear  ON contract_material(skin_name, wear);
CREATE INDEX IF NOT EXISTS idx_cm_owner ON contract_material(contract_id);

-- 清单里记的「可能产出」（含概率），将来用来做概率交叉校验
CREATE TABLE IF NOT EXISTS contract_outcome (
    outcome_id  INTEGER PRIMARY KEY,
    contract_id INTEGER NOT NULL REFERENCES contract(contract_id) ON DELETE CASCADE,
    cn_name     TEXT NOT NULL,
    probability REAL,
    price_hint  REAL,
    UNIQUE (contract_id, cn_name)
);

-- 实测产出（人填的那一件 + 它的真实磨损）
CREATE TABLE IF NOT EXISTS realization (
    contract_id  INTEGER PRIMARY KEY REFERENCES contract(contract_id) ON DELETE CASCADE,
    outcome_name TEXT,
    outcome_wear REAL,
    sold_amount  REAL,
    source       TEXT                        -- 数据来源（手工 / 校验脚本）
);
