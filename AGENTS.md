# 给接手项目的 AI Agent

先看 [README](README.md) 跑通合成库存，再读[接手清单](docs/接手.md)和[模块登记](src/MANIFEST.txt)。六张表是业务视图，不是六张必须新建的 SQL 表。

- 默认保留 TUI；没有用户确认，不实施新交易流程、改真实清单/现金、提交 Git 或启动后台监控。
- 测试用合成数据与临时目录，不复制登录态、真实库存或账本。库存测试入口是 `python src/shell.py --inventory`，不是会刷新账本和价格的普通启动。
- 改动后运行 `python src/tools/check_compliance.py`；涉及金额则另用合成采购单核对 `python src/services/kpi.py`。同一事实只维护一处正文，更新接手清单中的状态和下一步。
