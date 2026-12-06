-- 业务库 schema v1（B′：数据库优先、可恢复）
--
-- 运行主库在 private-data/forge.sqlite3（私有、忽略、需备份）。
-- 原始文件仍是导入/导出格式：src/data/*.json（静态字典）、tmp/tier-index.json
-- （行情导出）、lists/*.md（采购清单导出）、filters.json（条件导出）。
--
-- P1 先落“饰品数据表”的物理表：静态字典 + 行情快照/报价。
-- 其余逻辑表按 P2–P4 增加；逻辑契约见 src/domain/business_tables.py。

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_version (
    version    INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

-- 收藏品 / 武器箱（containers.json）
CREATE TABLE IF NOT EXISTS container (
    container_id   INTEGER PRIMARY KEY,
    name           TEXT NOT NULL,
    container_type TEXT,
    created_at     TEXT,
    comment        TEXT
);

-- 收藏品名称别名（collection_map.json）
CREATE TABLE IF NOT EXISTS container_alias (
    alias        TEXT NOT NULL,
    container_id INTEGER NOT NULL REFERENCES container(container_id) ON DELETE CASCADE,
    PRIMARY KEY (alias, container_id)
);

-- 饰品档位静态字典（catalog.json + float_ranges.json + range_sources.json）
-- 一行 = 一个 item_id（CSQAQ good_id，档位级）；item_id 不是皮肤编号。
CREATE TABLE IF NOT EXISTS item (
    item_id          INTEGER PRIMARY KEY,
    market_hash_name TEXT,
    cn_name          TEXT NOT NULL,
    short_name       TEXT,
    rarity           TEXT,                 -- 归一化值，如 Mil-Spec
    rarity_raw       TEXT,                 -- 原始中文，如 军规级
    quality          TEXT,                 -- 普通 / ★ / 纪念品
    kind             TEXT,                 -- Normal / Souvenir / StatTrak
    special_marked   INTEGER NOT NULL DEFAULT 0 CHECK(special_marked IN (0, 1)),
    exterior         TEXT,
    type             TEXT,
    def_index        INTEGER,
    paint_index      INTEGER,
    min_float        REAL,
    max_float        REAL,
    range_trusted    INTEGER NOT NULL DEFAULT 0 CHECK(range_trusted IN (0, 1)),
    range_source     TEXT,
    collection_ids   TEXT,                 -- JSON array
    ids_json         TEXT,                 -- JSON object：各平台 id
    source           TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

-- 收藏品 × 稀有度 → item_id（pools.json）
CREATE TABLE IF NOT EXISTS pool (
    container_id INTEGER NOT NULL REFERENCES container(container_id) ON DELETE CASCADE,
    rarity       TEXT NOT NULL,
    item_id      INTEGER NOT NULL REFERENCES item(item_id) ON DELETE CASCADE,
    PRIMARY KEY (container_id, rarity, item_id)
);

-- 游戏本体的磨损映射（game_ranges.json）
CREATE TABLE IF NOT EXISTS game_range (
    paint_index INTEGER PRIMARY KEY,
    name        TEXT,
    min_float   REAL,
    max_float   REAL
);

-- 一次行情刷新/导入
CREATE TABLE IF NOT EXISTS price_snapshot (
    snapshot_id INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,
    fetched_at  TEXT,
    checked_at  TEXT,
    item_count  INTEGER,
    digest      TEXT UNIQUE,              -- 导入文件的 sha256，幂等
    raw_ref     TEXT,
    imported_at TEXT NOT NULL
);

-- 一条报价观察。
-- price 是**可使用价**：no_listing=1 或源价缺失时必须为 NULL；
-- price_raw 保留源文件里的旧价，仅供追溯，估值不得使用。
CREATE TABLE IF NOT EXISTS price_quote (
    quote_id     INTEGER PRIMARY KEY,
    snapshot_id  INTEGER NOT NULL REFERENCES price_snapshot(snapshot_id) ON DELETE CASCADE,
    item_id      INTEGER NOT NULL REFERENCES item(item_id) ON DELETE CASCADE,
    source       TEXT NOT NULL,
    price_kind   TEXT NOT NULL CHECK(price_kind IN ('bin', 'quality', 'item')),
    wear_quality TEXT,
    wear_lo      REAL,
    wear_hi      REAL,
    price        REAL CHECK(price IS NULL OR price > 0),
    price_raw    REAL,
    currency     TEXT NOT NULL DEFAULT 'CNY',
    sell_num     INTEGER,
    buy_num      INTEGER,
    buy_price    REAL,
    no_listing   INTEGER NOT NULL DEFAULT 0 CHECK(no_listing IN (0, 1)),
    observed_at  TEXT,
    raw_ref      TEXT,
    CHECK(no_listing = 0 OR price IS NULL)
);

CREATE INDEX IF NOT EXISTS idx_quote_item ON price_quote(item_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_quote_snapshot ON price_quote(snapshot_id);

-- 配方版本：一份配方结构的稳定指纹；价格/排序不参与。
CREATE TABLE IF NOT EXISTS recipe_version (
    recipe_version_id TEXT PRIMARY KEY,
    contract_type     TEXT,                 -- ten_to_one / five_to_one
    contract_size     INTEGER,              -- 10 / 5
    rarity            TEXT,
    local_id          TEXT,
    detail_id         INTEGER,
    source            TEXT NOT NULL,
    rules_version     TEXT NOT NULL DEFAULT 'forge-rules-1',
    created_at        TEXT NOT NULL
);

-- 一个配方版本需要的一种材料规格（不是某件库存）。
CREATE TABLE IF NOT EXISTS recipe_material_req (
    recipe_version_id TEXT NOT NULL REFERENCES recipe_version(recipe_version_id) ON DELETE CASCADE,
    input_line_id     TEXT NOT NULL,
    line_index        INTEGER,
    item_id           INTEGER REFERENCES item(item_id) ON DELETE SET NULL,
    name              TEXT NOT NULL,
    cn_name           TEXT,
    collection        TEXT,
    rarity            TEXT,
    kind              TEXT,
    count             INTEGER NOT NULL CHECK(count > 0),
    bin_lo            REAL,
    bin_hi            REAL,
    target_lo         REAL,
    target_hi         REAL,
    min_float         REAL,
    max_float         REAL,
    unit_price        REAL,
    seen_in_range     INTEGER,
    PRIMARY KEY (recipe_version_id, input_line_id)
);

-- 一个配方版本的一种可能产物。
CREATE TABLE IF NOT EXISTS recipe_outcome (
    recipe_version_id TEXT NOT NULL REFERENCES recipe_version(recipe_version_id) ON DELETE CASCADE,
    outcome_id        TEXT NOT NULL,
    item_id           INTEGER REFERENCES item(item_id) ON DELETE SET NULL,
    name              TEXT,
    cn_name           TEXT NOT NULL,
    collection        TEXT,
    probability       REAL CHECK(probability IS NULL OR
                                 (probability >= 0 AND probability <= 1)),
    wear_mean         REAL,
    wear_p10          REAL,
    wear_p90          REAL,
    quality_mass      TEXT,
    price_hint        REAL,
    price_source      TEXT,
    price_observed_at TEXT,
    PRIMARY KEY (recipe_version_id, outcome_id)
);

CREATE INDEX IF NOT EXISTS idx_req_item ON recipe_material_req(item_id);
CREATE INDEX IF NOT EXISTS idx_out_item ON recipe_outcome(item_id);

-- 一次采纳：清单头。金额口径：quoted=所选挂单合计，paid=本人实付（可空），real=实付优先、否则报价。
CREATE TABLE IF NOT EXISTS purchase (
    purchase_id       TEXT PRIMARY KEY,
    recipe_version_id TEXT REFERENCES recipe_version(recipe_version_id) ON DELETE SET NULL,
    list_file         TEXT NOT NULL UNIQUE,
    generated_at      TEXT,
    detail_id         INTEGER,
    title             TEXT,
    claimed_cost      REAL,
    quoted_cost       REAL,
    paid_cost         REAL,
    real_cost         REAL,
    unlock_at         TEXT,
    unlock_source     TEXT,
    state             TEXT,
    note              TEXT,
    score             REAL,
    imported_at       TEXT NOT NULL
);

-- 清单里选中的一件材料（不是库存实物；asset_key 不自动填）。
CREATE TABLE IF NOT EXISTS purchase_item (
    purchase_item_id TEXT PRIMARY KEY,
    purchase_id      TEXT NOT NULL REFERENCES purchase(purchase_id) ON DELETE CASCADE,
    input_line_id    TEXT NOT NULL,
    line_index       INTEGER NOT NULL,
    row_index        INTEGER NOT NULL,
    asset_key        TEXT,
    order_ref        TEXT,
    wear             REAL,
    price            REAL,
    UNIQUE(purchase_id, line_index, row_index)
);

CREATE INDEX IF NOT EXISTS idx_pi_purchase ON purchase_item(purchase_id);
CREATE INDEX IF NOT EXISTS idx_pi_line ON purchase_item(purchase_id, input_line_id);

-- 采购时冻结的“可能产出”。
CREATE TABLE IF NOT EXISTS purchase_outcome_snapshot (
    purchase_id TEXT NOT NULL REFERENCES purchase(purchase_id) ON DELETE CASCADE,
    outcome_id  TEXT NOT NULL,
    name        TEXT,
    cn_name     TEXT NOT NULL,
    probability REAL CHECK(probability IS NULL OR
                           (probability >= 0 AND probability <= 1)),
    price_hint  REAL,
    PRIMARY KEY (purchase_id, outcome_id)
);

-- 实际结果：本人填的产出与净回款；没有就不建行。
CREATE TABLE IF NOT EXISTS purchase_result (
    purchase_id  TEXT PRIMARY KEY REFERENCES purchase(purchase_id) ON DELETE CASCADE,
    outcome_name TEXT,
    outcome_wear REAL,
    sold_amount  REAL,
    source       TEXT NOT NULL,
    recorded_at  TEXT
);

-- 条件状态：一份设置一次快照；相同内容不重复写。
CREATE TABLE IF NOT EXISTS condition_state (
    state_id         INTEGER PRIMARY KEY,
    effective_at     TEXT NOT NULL,
    digest           TEXT NOT NULL UNIQUE,
    rarity           TEXT,
    collection       TEXT,
    output_name      TEXT,
    break_even_min   REAL,
    break_even_max   REAL,
    max_multiple_min REAL,
    max_multiple_max REAL,
    cost_min         REAL,
    cost_max         REAL,
    roi_min          REAL,
    roi_max          REAL,
    head_prob_min    REAL,
    head_prob_max    REAL,
    sort_by          TEXT,
    sort_dir         TEXT,
    page_size        INTEGER,
    balance          REAL,
    balance_at       TEXT,
    extra_json       TEXT,
    payload_json     TEXT NOT NULL
);

-- 一次搜索/列表刷新：条件、价格快照、评分版本、展示条数。
CREATE TABLE IF NOT EXISTS search_run (
    search_id          TEXT PRIMARY KEY,
    source             TEXT NOT NULL,
    started_at         TEXT NOT NULL,
    condition_state_id INTEGER REFERENCES condition_state(state_id) ON DELETE SET NULL,
    price_snapshot_id  INTEGER REFERENCES price_snapshot(snapshot_id) ON DELETE SET NULL,
    scoring_version    TEXT,
    shown_count        INTEGER NOT NULL DEFAULT 0 CHECK(shown_count >= 0),
    payload_json       TEXT
);

-- 展示过/采纳过的候选；metrics 依赖 price_snapshot + scoring_version。
CREATE TABLE IF NOT EXISTS candidate (
    search_id           TEXT NOT NULL REFERENCES search_run(search_id) ON DELETE CASCADE,
    candidate_key       TEXT NOT NULL,
    recipe_version_id   TEXT REFERENCES recipe_version(recipe_version_id) ON DELETE SET NULL,
    rank                INTEGER,
    title               TEXT,
    detail_id           INTEGER,
    local_id            TEXT,
    cost                REAL,
    break_even          REAL,
    head_prob           REAL,
    multiple            REAL,
    expected_value      REAL,
    roi                 REAL,
    best_case           REAL,
    worst_case          REAL,
    payload_json        TEXT NOT NULL,
    adopted_purchase_id TEXT REFERENCES purchase(purchase_id) ON DELETE SET NULL,
    PRIMARY KEY (search_id, candidate_key)
);

CREATE INDEX IF NOT EXISTS idx_candidate_recipe ON candidate(recipe_version_id);
CREATE INDEX IF NOT EXISTS idx_candidate_adopt ON candidate(adopted_purchase_id);

-- 逻辑“饰品数据表”：一种饰品 + 最新一条报价。
-- 最新按 observed_at 排；同一时刻再按 quote_id 排，保证结果稳定。
CREATE VIEW IF NOT EXISTS item_current AS
SELECT i.*,
       q.quote_id AS quote_id,
       q.price AS price,
       q.price_raw AS price_raw,
       q.price_kind AS price_kind,
       q.no_listing AS no_listing,
       q.sell_num AS sell_num,
       q.buy_num AS buy_num,
       q.buy_price AS buy_price,
       q.source AS price_source,
       q.observed_at AS price_observed_at
FROM item i
LEFT JOIN price_quote q ON q.quote_id = (
    SELECT q2.quote_id
    FROM price_quote q2
    WHERE q2.item_id = i.item_id
    ORDER BY q2.observed_at DESC, q2.quote_id DESC
    LIMIT 1
);
