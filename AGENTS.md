# 给接手项目的 AI Agent

先看 [README](README.md) 跑通合成库存，再读[接手清单](docs/接手.md)和[模块登记](src/MANIFEST.txt)。六张业务表是逻辑契约；`private-data/forge.sqlite3` 是数据库优先的运行主库（B′：可恢复），`lists/*.md`、`filters.json`、`tmp/tier-index.json` 是可重建的导出/导入格式。第七张「饰品数据表」负责静态字典与动态行情。

- 默认保留 TUI；没有用户确认，不实施新交易流程、改真实清单/现金、提交 Git 或启动后台监控。
- 测试用合成数据与临时目录，不复制登录态、真实库存或账本。库存测试入口是 `python src/shell.py --inventory`，不是会刷新账本和价格的普通启动。
- 业务库是运行主库：原始表只追加，写库前先备份，导出失败记脏并重试；不要让 Markdown/JSON 变成第二真源，也不要让业务库成为无法导出的唯一副本。
- 改功能先说明影响哪张业务表、一行是什么、主键/外键、来源与时间、缺值口径；再改代码。
- 改动后运行 `python src/tools/check_compliance.py`；涉及金额则另用合成采购单核对 `python src/services/kpi.py`。同一事实只维护一处正文，更新接手清单中的状态和下一步。
