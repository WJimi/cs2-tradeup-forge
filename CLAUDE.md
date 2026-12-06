# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

> 本文件面向接手本仓库的 Claude Code：先读规则，再动代码。

## 先读什么

`AGENTS.md` 是项目的 Agent 契约，优先级高于本文件的概括。要点：

- 默认交付是 TUI。未经用户明确确认，不实施新交易流程、不改真实清单/现金、不提交 Git、不启动后台监控。
- 功能改动先给设计，等用户点头再执行。
- 测试只用合成数据和临时目录；不要复制登录态、真实库存或真实账本。
- 库存专用入口是 `python src/shell.py --inventory`；普通启动会刷新账本、可能后台刷价，不能当只读冒烟。
- 改完运行 `python src/tools/check_compliance.py`；涉及金额另跑 `python src/services/kpi.py`。

## 常用命令

```bash
# 唯一外部依赖
python -m pip install playwright
python -m playwright install chromium

# 普通 TUI；--background 让浏览器最小化
python src/shell.py
python src/shell.py --background

# 库存专用：不刷新账本/价格，不跑普通启动流程
python src/shell.py --inventory

# 全量门禁：12 项检查 + tests/ 下所有 test_*.py
python src/tools/check_compliance.py

# 业务库（数据库优先）：建库、导入静态字典/行情、检查、备份
python src/tools/business_db.py init
python src/tools/business_db.py import-static
python src/tools/business_db.py import-prices
python src/tools/business_db.py import-lists
python src/tools/business_db.py check
python src/tools/business_db.py verify-read
python src/tools/business_db.py audit
python src/tools/business_db.py backup

# 单个测试
python tests/test_inventory.py
python tests/test_inventory_browser.py -v     # 可选 Playwright，可能跳过
python tests/test_smart_reprice.py
python tests/kernel/test_domain.py
python tests/kernel/test_local_search.py

# 经济与账本（只读）
python src/services/kpi.py --no-color
python src/services/scorecard.py
python src/services/settle.py
python src/tools/doctor.py
```

测试不需要网络、令牌或真实 BUFF 登录。`test_inventory_browser.py` 需要 Playwright + Chromium；没有时跳过。**`check_compliance` 绿不代表浏览器页面测试真的跑过**，看输出里的 skipped，或用装了 Playwright 的 Python 运行。

## 架构

```text
src/shell.py             垫片 -> app.shell.main
app/                     主循环 shell + panels_* + session
services/                用例与门面：smart、scan、verify、watch、
                         run_pipeline、budget、settle、kpi、scorecard、
                         business_data（饰品数据表导入/导出）
domain/ catalog/         纯函数：概率、磨损、定价、候选、本地搜索；
                         business_tables（七张逻辑表契约）；不联网、不打印
adapters/                唯一网络/IO 边界：csqaq、recipe_ids、
                         focus_buy（BUY 页面）、buff_inventory（只读库存）
store/                   采购清单、账本、SQLite、私有库存库、
                         business_db（业务库 schema/事务/检查）
```

依赖方向单向：`app → services → domain / catalog / adapters / store`。
`panels_*` 不得反向 import `shell`；共享状态显式传参（`conf`、`rows`、`picks`、回调）。
`src/paths.py` 是路径唯一来源，不依赖当前工作目录。

### 两条数据流

采购/汰换：

```text
本地正偏度搜索 → 价格快照 / BUFF 浏览器实测
  → tmp/pending/ 清单 → 用户 y 确认 → lists/
  → settle → records.jsonl → KPI / scorecard
```

库存（独立原始库，不写交易账）：

```text
库存 JSON 或只读 BUFF 页面（全部页、全部库存）
  → 校验并过滤：只保留有外观档且精确磨损的件
  → private-inventory/inventory.sqlite3
  → 与上一次完整快照做差
  → 人工认领/释放/确认消耗到采购单材料行
```

七张逻辑表（六张记录表 + 饰品数据表）的定义在 `docs/库存与业务表.md`，逐字段字典在 `docs/业务表字段.md`；`src/MANIFEST.txt` 是模块、职责与服务表的机器登记。

## 数据规则

- 概率与磨损必须本地计算；第三方数据只作交叉校验。
- 缺价、缺磨损、缺实付保持未知：返回 `None` / `—`，不填 `0`，不拿别的档位冒充。
- `quoted_cost` 是所选挂单合计；`paid_cost` 只能来自用户，可空。账本成本优先实付，否则用报价。
- 库存快照的 `total` 是全部卡片数，可汰换行只保留有外观档和精确磨损的件；容器、未知磨损件自动跳过。
- `private-data/forge.sqlite3` 是 B′ 的运行主库：原始表只追加，`lists/*.md`、`filters.json`、`tmp/tier-index.json` 是可重建导出/导入格式。写库前先备份；业务库损坏时先恢复备份，不要用空库覆盖。
- 饰品数据表：`price_quote.price` 是**可使用价**，`no_listing=1` 时必须为 NULL；源里的旧价只进 `price_raw`。缺价不填 0，最新价按 `observed_at` 取。
- 采购表从 `lists/*.md` 导入：`quoted_cost` 是所选挂单合计，`paid_cost` 只来自本人、历史为 NULL；`purchase_item.input_line_id` 必须与 `services.inventory.open_purchases` 一致。`asset_key` 不自动填，逐件身份仍在 `private-inventory/`。
- 条件状态按内容 digest 去重；搜索运行/候选只存展示过的行，候选指标要带 `price_snapshot_id` 和 `scoring_version`。当前评分常数没有正式版本，写 `unversioned`，不拿配方指纹冒充。
- TUI 读源 `CS2_READ_SOURCE=files|dual|business`，默认 `business`；校验失败自动回退 files。启动、确认购买、回填后会把 `lists/*.md` 镜像进业务库；测试/临时清单目录不触发真实库同步。`tmp/ledger.db` 已不被读取。
- `private-inventory/` 是原始观察和认领，必须单独备份；`tmp/`、`records.jsonl` 是派生数据。
- 浏览器读数只是观察，不是交易资格；页面变化必须 fail-closed，保留旧基线。

## 浏览器

- `adapters/focus_buy.py` 驱动 `k/r/watch` 的真实 BUFF 页面；`adapters/buff_inventory.py` 只读库存页。
- 两者共用 `.browser-profile/` 登录态；同一时间只开一个浏览器，切换前关闭另一个窗口。
- `k`/扫描复用同一个浏览器会话（`session_page`），只换 URL；`r` 会先关掉这个会话再开自己的。用户手动关闭页面后，下一次扫描会重开。
- 不读取/导出 Cookie 或密码；不自动付款、汰换或卖出。

## 门禁约束

- `domain/ catalog/ adapters/ store/ services/ tools/ app/` 下每个模块都必须登记在 `src/MANIFEST.txt`，并写清目标、职责、服务表。
- 文档/注释里的项目内路径必须能解析；挪文件会触发第 10/11/12 项。
- 七张逻辑表的契约在 `src/domain/business_tables.py`；表名必须与 `check_compliance.BUSINESS_TABLES` 一致，物理 schema 在 `src/store/business_schema.sql`。
- `tests/` 自动发现所有 `test_*.py`；测试不需要登记 MANIFEST。
- `private-inventory/`、令牌、`lists/`、`records.jsonl`、`tmp/`、`reports/`、浏览器配置都不进 Git。未经用户明确要求不提交。

## 工作方式

- 先读 `README.md`、`docs/接手.md`，以及要改的 `panels_*` / service。
- 改动保持小而可回滚；先给设计再实现。
- 旧数字、旧文档只能当历史；重新运行命令并说明数据观测时间。
- `MANIFEST.txt` 是机器契约，保持 `.txt` 与逐行格式；不要改成 Markdown 表格或散文。
