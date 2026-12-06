# CS2 Trade-Up Forge

个人 CS2 汰换助手。它找配方、核 BUFF 挂单、记录采购与回款，也能把库存**逐件对回采购单**。付款、汰换、卖出始终由本人完成。当前唯一界面是 TUI；没有托管服务或实时库存订阅。

[![CI](https://github.com/WJimi/cs2-tradeup-forge/actions/workflows/ci.yml/badge.svg)](https://github.com/WJimi/cs2-tradeup-forge/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Status](https://img.shields.io/badge/status-experimental-orange)

[项目缘起(作者自述)](docs/作者自述.md)

## 快速开始

本项目是**本地 TUI**：没有服务器、数据库服务或容器要部署。克隆仓库、准备 Python 环境后直接运行即可。

### 环境要求

- **Python 3.11+**（CI 使用 3.12；Windows 可用 `py -3.11`，Linux/macOS 可用 `python3`）
- Windows 10/11 + PowerShell，或 Linux/macOS 终端；TUI 需要能显示中文的现代终端（Windows Terminal 推荐）
- 核心功能只用 Python 标准库和内置 SQLite；**不需要** Node.js、Docker、数据库服务或 API Key
- 可选：`playwright` + Chromium，仅 `k`/`r`/`w` 等浏览器页面和网页库存测试需要
- 可选：CSQAQ / cs2up 令牌或 BUFF 登录态，仅访问你本人有权使用的真实数据时需要；令牌、Cookie、库存和账本都不要提交

### 安装依赖

```powershell
git clone https://github.com/WJimi/cs2-tradeup-forge.git
cd cs2-tradeup-forge

# Windows PowerShell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
```

```bash
# Linux / macOS
git clone https://github.com/WJimi/cs2-tradeup-forge.git
cd cs2-tradeup-forge
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
```

核心 TUI 不需要额外包；只有浏览器功能需要：

```powershell
python -m pip install playwright
python -m playwright install chromium
```

### 本地运行

```powershell
# 只读冒烟：不刷价格、不刷新账本，适合第一次运行
python src/shell.py --inventory

# 常规采购 TUI；--background 让浏览器窗口最小化
python src/shell.py
python src/shell.py --background
```

Windows 也可以运行 `.\run.ps1`；Linux/macOS 可以运行 `./run.sh`。如果系统里没有 `python` 命令，换成 `python3` 或 `py`。

首次验证：在库存面板按 `j` 导入 `examples/sample-inventory.json`，再按 `j` 导入 `examples/sample-inventory-next.json`，按 `d`。应看到 **新增 1 件、本次未见 0 件、字段变化 0 件**；没有磨损品质的 2 件会自动跳过。`b` 退出，重开仍能看到结果。日常采购面板是 `python src/shell.py`，其中 `i` 打开库存。

### 本地开发与检查

```powershell
# 全量门禁：12 项检查 + tests/ 下所有 test_*.py
python src/tools/check_compliance.py

# 单个测试
python tests/test_inventory.py
python tests/kernel/test_domain.py
```

更新代码后重新运行即可，没有额外的构建或发布步骤。

### 初始化业务库（可选）

```powershell
python src/tools/business_db.py init           # 建库/升级 schema
python src/tools/business_db.py import-static  # src/data 静态字典
python src/tools/business_db.py import-prices  # 需先有 tmp/tier-index.json
python src/tools/business_db.py import-lists   # lists/*.md 采购/配方
python src/tools/business_db.py check
python src/tools/business_db.py audit
python src/tools/business_db.py backup
```

`private-data/forge.sqlite3`（业务库）和 `private-inventory/inventory.sqlite3`（库存原始观察）是私有数据，首次运行时按需创建，需要单独备份；`lists/`、`filters.json`、`tmp/`、`records.jsonl` 是本机运行数据，不进 Git。读源默认 `business`，可用 `CS2_READ_SOURCE=files|dual|business` 切换，校验失败会自动回退文件。更多说明见[业务库版本记录](docs/业务库版本记录.md)。

| 想做什么 | 从哪开始 |
| --- | --- |
| 查看自己的库存、认领材料、备份私有库 | [库存与业务表（含饰品数据表）](docs/库存与业务表.md)；[业务表字段速查](docs/业务表字段.md)；库存里的 `w` 是本人主动读取 BUFF 页面，不是交易 |
| 建业务库、导入静态字典/行情、检查契约 | `python src/tools/business_db.py init` / `import-static` / `import-prices` / `check` |
| 找配方、核价、记实付、回填 | [使用手册](docs/使用手册.md)；部分行情/采购流程另需本人有权使用的数据源 |
| 接手维护（人或 AI） | [Agent 约定](AGENTS.md) → [接手清单](docs/接手.md) → [模块与服务表登记](src/MANIFEST.txt) → [业务库版本记录](docs/业务库版本记录.md) → `python src/tools/check_compliance.py` |
| 核对计算或计划 | [规则与证据](<docs/CS2 汰换系统底层定义.md>)、[只读视图契约](docs/WEB接口.md)、[评分验证与流动性](docs/评分验证与流动性.md) |

浏览器功能只在允许访问的普通页面本人登录。不要提供密码、Cookie、Steam Guard 或为了库存购买开发者 Key。

![历史 TUI 界面示意，按钮及字段以使用手册为准](docs/assets/tui-preview.svg)

## 数据边界

- 条件筛出候选；一个配方有多行材料需求和多种可能产物，可以采纳多次。库存 `assetid` 区分同款实物；商品号与挂单号都不能代替它。
- 挂单核价不是实付，参考价不是变现价。没有观察到的磨损、回款和库存变化原因不作推断。不构成投资建议，不承诺收益；与 Valve 或数据平台无关联。
- 私有原件：`private-data/forge.sqlite3`（业务库；当前为饰品数据表，后续接条件/采购/配方）、`private-inventory/inventory.sqlite3`（库存原始观察与认领）；两者需分别/一起备份。`lists/*.md`、`filters.json`、`tmp/tier-index.json` 是可重建的导出格式，不要把它们当第二真源。`tmp/pending/` 是尚未确认的工作，不应随缓存一并清除。
- `tmp/ledger.db` 是旧派生账本（TUI 已不读，保留兼容/回滚）；`records.jsonl` 可从采购清单派生；两者都不能还原库存认领。登录态、凭据、报告和个人库存不得提交。仓库只提供[合成采购单](examples/sample-purchase-list.md)与[合成库存](examples/sample-inventory.json)。

**已验证与待验证**：库存导入、完整性、分页、差异、认领有离线回归。真实平台长期稳定性、交易资格及盈利能力不由这些测试证明。先验证多次本人主动观察的一致性，再考虑本机只读 Web。

贡献与隐私：[贡献指南](CONTRIBUTING.md) · [安全报告](SECURITY.md) · [行为准则](CODE_OF_CONDUCT.md) · [开源边界](docs/开源方案.md)。
