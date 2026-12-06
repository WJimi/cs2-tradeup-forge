"""项目里所有路径的唯一来源。

代码在 `src/`，数据文件（lists/、reports/、令牌、账本……）在项目根目录，
也就是 src 的上一层。任何脚本要定位文件都从这里取，不要自己写
`Path(__file__).parent`，也不要依赖「当前工作目录」——
那取决于你从哪儿敲的命令，不是项目结构的一部分。
"""

from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parent          # src/：脚本自己住的地方
ROOT = SRC.parent                              # 项目根：配置、数据、令牌都在这

LISTS = ROOT / "lists"                         # 采购清单，也是账本
REPORTS = ROOT / "reports"                     # 扫描报告
TMP = ROOT / "tmp"                             # 观察/演练的临时产物（不进账本）
PENDING = TMP / "pending"                      # 已关注、还没确认购买的清单（不进账本）
CSQAQ_CACHE = TMP / "csqaq_cache.json"         # CSQAQ 接口缓存（派生数据，可随时删）
LEDGER_DB = TMP / "ledger.db"                  # migrate_lists 生成的 SQLite 账本（派生）
PROFILE = ROOT / ".browser-profile"            # BUFF 登录态（别外传）

FILTERS = ROOT / "filters.json"                # 条件状态表（本地设置）
LEDGER = ROOT / "records.jsonl"                # 结算后的结构化账
CSQAQ_TOKEN = ROOT / "token.txt"               # CSQAQ 的 ApiToken
CS2UP_TOKEN = ROOT / "cs2up_token.txt"         # cs2up 的登录令牌
PRIVATE_DATA = ROOT / "private-data"           # 私有业务库与迁移前备份（不进版本库）
BUSINESS_DB = PRIVATE_DATA / "forge.sqlite3"   # 数据库优先的运行主库；需单独备份
INVENTORY_DB = ROOT / "private-inventory" / "inventory.sqlite3"  # 私人原始观察与认领；备份，不是缓存
