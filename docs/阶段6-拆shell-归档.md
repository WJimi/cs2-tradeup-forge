# 阶段 6（已归档）：拆 `app/shell.py`

> **状态：已完成并归档（2026-11-29）。** 本文原为执行方案，现保留作记录。
> 结果：`shell.py` 2,261 → 581 行；6 个 `panels_*.py` 与 `session.py` 全部 ≤600；
> `check_compliance` 11 项 PASS、212 项测试全绿；`kpi.py` 输出逐字不变。
> 与原方案的偏差、未完成项见文末「六、执行记录」。

> 目标：把 2,261 行的交互入口按**界面块**拆开，不改任何计算逻辑与提示文案。
> 验收标准：`check_compliance` 11 项 PASS、209 项测试全绿、`l`/`w` 冒烟一致、KPI 不变。

## 一、目标结构

```text
app/
├── shell.py           入口与主循环：状态、视图切换、按键分发（目标 ≤ 600 行）
├── session.py         会话状态：conf 读写、现金脏标记、退出收尾（finish）
├── panels_conditions.py  9 项条件：显示、解析、问答（to_namespace/edit_condition/apply_edit）
├── panels_today.py    今日面板：采购清单表、现金/在途、KPI 行、自动刷价
├── panels_list.py     配方列表：渲染与行操作（v/r）
├── panels_detail.py   详情两张表：render_pick + 磨损/分布说明
├── panels_picks.py    推荐：k 主流程、评分前 5、采纳、守夜缓存验收
└── panels_fill.py     回填与确认：w 回填、y 确认、材料直售、表格模板
```

**依赖方向**：`shell → panels_* → services / store / ui / paths`；**panels 不得 import shell**。
共享状态显式传参（`conf`、`rows`、`picks`），不再通过模块全局隐式共享。

## 二、迁移步骤（一步一提交）

| 步 | 内容 | 验证 |
| --- | --- | --- |
| 1 | 新建 `app/session.py`：`load_conf`/`save_conf`/`_stamp_balance`/`finish`/`_mark_cash_clean`；把 `_CASH_DIRTY`、`_SESSION_BUYS` 收进 `Session` 对象 | `test_shell_session`（改用 `app.session` 打桩）；`python src\shell.py` 冒烟 |
| 2 | 新建 `app/panels_detail.py`：`render_pick`、`_print_local_wear`、`_print_wear_pricing`、`split_wear` | `test_smart_reprice` 的 ⑤⑥ 两段；`l → v1` 冒烟 |
| 3 | 新建 `app/panels_fill.py`：`_accept_pending`、`confirm_pending_*`、`render_recipe_tables`、`fill_lists`、`resolve_output_choice`；连同 `_short_list`、`render_purchase_table`（`fill_lists`/确认页共用）。`fill_lists(rows, sel)` 的 rows 由 shell 现读后传入 | `test_shell_session`（打桩改到 `app.panels_fill`）；`test_local_search` 的 FillChoice/ValidateAndReprice；`w` 冒烟 |
| 4 | 新建 `app/panels_picks.py`：`smart_search`、`_local_args`、`render_recommendation`、`show_pick`、`_stage_pick`、`bookmark_pick`、`bookmark_all_picks`、`accept_cached_picks`、`pick_note`、`_score_note`、`_local_wear_cell`。`smart_search` 显式收 `economy`/`price_refreshing`，`show_pick` 收 `help_fn`/`pause_fn`，避免反向 import shell | `test_smart_reprice`（输入打桩改到 `app.panels_picks`）；`_local_args` 旧引用由 shell re-export 兜底；`k` 不便离线冒烟，用测试兜底 |
| 5 | 新建 `app/panels_conditions.py`：`sort_name`/`range_text`/`to_namespace`/`conditions_text`/`parse_value`/`apply_edit`/`edit_condition`，连同菜单数据 `CONDITIONS`/`DEFAULTS`；`conditions_text(..., cash=...)` 的现金行由 shell 传入 | `test_conditions_menu`（输入打桩改到 `app.panels_conditions`）；`shell.CONDITIONS`/`DEFAULTS` re-export 兜底 |
| 6 | 新建 `app/panels_today.py`：`cash_line`/`economy_line`/`refresh_ledger`/`maybe_auto_refresh_prices`/`list_rows`/`purchase_rows`/`render_today`，连同 `_STATUS_ORDER`/`PRICE_AUTO_REFRESH_HOURS`/`_PRICE_REFRESHING`（`_short_list`/`render_purchase_table` 已在第 3 步随 `panels_fill` 迁移） | `test_shell_session`（打桩改到 `app.panels_today`）；启动冒烟 |
| 7 | 新建 `app/panels_list.py`：`fetch_rows`、`render_list_screen`、`adopt_recipe`、`show_recipe_detail`、`handle_list_key`（`EXIT` 哨兵表示详情页要求退出） | `l → v1 → 回车 → q` 冒烟；`test_local_search` / `test_smart_reprice` 兜底 |
| 8 | 清理：`shell.py` 只留 `main()` 与视图切换；删除临时 re-export；`_local_wear_cell` 移到 `panels_detail` 以满足 `panels_picks ≤ 600`；README/接手文档同步 `app/` 新结构 | 全套 + `kpi.py` 逐字对比 |

**兼容期**：每步在 `shell.py` 保留 `from app.panels_x import name` 的 re-export，旧测试与调用点不用一次改完；
第 8 步统一删掉，并把测试打桩改到新模块。

## 三、关键风险与对策

| 风险 | 对策 |
| --- | --- |
| 全局态（`_CASH_DIRTY`）拆开后测试打桩失效 | 第 1 步就把测试改到 `app.session`；`shell` 不再持有现金状态 |
| panels 反向 import shell 造成环 | panels 只收参数；需要 `load_conf` 时从 `app.session` 取 |
| 提示文案被改动 | 只搬函数，不改字符串；diff 里应只有 import/缩进变化 |
| 主循环 500 行、按键分支难抽 | 按 `key` 名称抽 `handle_*` 函数，分支体原样搬入 |
| 文档引用漂移 | 每步跑 `check_compliance`（第 11 项会报死链） |

## 四、完成标准

- `app/shell.py` ≤ 600 行；每个 `panels_*.py` ≤ 600 行；
- 新文件全部登记 `src/MANIFEST.txt`（`app/` 在内核登记范围内）；
- `check_compliance` 11 项 PASS，209 项测试全绿；
- `l`、`v1`、`w`、`y`、`q` 输入序列冒烟与改前输出一致；
- `python src\services\kpi.py` 结果逐字不变（本轮不动计算）。

## 五、附带项（低风险）

- `tests/cs2alchemy/` → `tests/kernel/`（同步 README 引用；合规第 11 项兜底）。
- `README.md` §九/§十目录与代码地图同步 `app/` 新文件。

## 六、执行记录（2026-11-29）

### 提交

| 步 | 提交 | 内容 |
| --- | --- | --- |
| 1 | `0518e11` | `app/session.py`；会话状态与现金收尾（同提交含买料修复、`y/x`、删 `d`） |
| 2 | `17c7ed3` | `app/panels_detail.py` |
| 3 | `ba38638` | `app/panels_fill.py` |
| 4 | `442e3e3` | `app/panels_picks.py` |
| 5 | `ff7e59a` | `app/panels_conditions.py` |
| 6 | `4dd328d` | `app/panels_today.py` |
| 7 | `a87139e` | `app/panels_list.py` |
| 8 | `713c167` | 删除 re-export、文档同步、`panels_picks` 降到 594 行 |

### 最终行数

```text
shell.py 581      panels_picks.py 594      panels_fill.py 339
panels_conditions.py 278   panels_detail.py 235
panels_today.py 164        panels_list.py 153       session.py 118
```

### 与原方案的偏差

- 第 1 步的 `Session` 除 `_CASH_DIRTY`/`_SESSION_BUYS` 外，还收了 `conf_path`；`finish` 用 `app.session.input` 打桩。
- 第 3 步提前把 `_short_list`、`render_purchase_table` 迁入 `panels_fill`（`fill_lists` 与确认页共用）；`fill_lists(rows, sel)` 显式收 `purchase_rows()`。
- 第 4 步 `smart_search` 显式收 `economy`/`price_refreshing`，`show_pick` 收 `help_fn`/`pause_fn`，避免 panels 反向 import shell；测试输入打桩改到 `app.panels_picks`。
- 第 5 步把 `CONDITIONS`/`DEFAULTS` 一并迁入；`conditions_text(conf, *, cash="")` 的现金行由调用方传入。
- 第 6 步把 `_STATUS_ORDER`/`PRICE_AUTO_REFRESH_HOURS`/`_PRICE_REFRESHING` 随今日面板迁入。
- 第 7 步用 `EXIT` 哨兵承接详情页 Ctrl+C/EOF；`r` 的采纳逻辑合并为 `adopt_recipe`。
- 第 8 步把 `_local_wear_cell` 从 `panels_picks` 移到 `panels_detail`（`panels_picks` 612 → 594）。

### 未完成的附带项

- `tests/cs2alchemy/` 尚未改名为 `tests/kernel/`；README 自测命令仍用旧路径。
- `services/watch.py` / `probe.py` 仍反向 import `app.shell`（文档既有例外）。
- `services/run_pipeline.print_list` 仍是服务层里的表格渲染（TUI/Web 共用，暂留）。

### 验收证据

```text
check_compliance       11 项 PASS，11 个测试文件、212 项全绿
kpi.py                 重构前后输出逐字一致
l → v1 → 回车 → q      EXIT=0，两张表正常
w → q → q              EXIT=0，采购清单正常
y → 回车 → q           EXIT=0
panels 依赖             均不 import shell（grep 验证）
```
