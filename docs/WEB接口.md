# Web 接口契约（尚未落地前端）

这一页只冻结**数据契约**：将来做本地 Web 展示层时，后端直接调这些函数，
前端只消费 JSON。**不要在页面里重算任何金额/概率/档位**——那正是 TUI 与 Web
数字不一致的来源。

## 一、只读视图（GET）

| 页面 | 函数 | 返回要点 |
| --- | --- | --- |
| 今日 | `services.viewmodels.today_viewmodel(conf)` | `balance` / `in_flight` / `rows[]`（编号、清单、配方ID、投入、解锁、产出、售出）/ `kpi` |
| 配方列表 | `services.viewmodels.list_viewmodel(conf)` | `rows[]`：`detail_id`、`title`、`cost`、`break_even_pct`、`head_prob`、`multiple`、`score`；**30 秒缓存** |
| 推荐（k 结果） | `services.viewmodels.recommendation_viewmodel(picks, pack_budget=…)` | `picks[]`：真实成本、预计赚、保本率、头号概率、`passed`、`why` |
| 配方详情 | `services.viewmodels.detail_viewmodel(recipe, result=…)` | `materials[]`、`outputs[]`、`priced_outputs[]`、`analysis`（期望/ROI/安全垫/风险标签） |
| 待确认购买 | `services.viewmodels.pending_viewmodel()` | `items[]`（每份带 `tables`：材料表 + 产物表） |
| 清单表格 | `services.viewmodels.recipe_tables_viewmodel(path)` | `materials[]`、`outputs[]`（**编号与文件一致**） |

所有返回体都带 `schema: 1`、`as_of`、`source`；查不到的价是 `null`，
附 `price_reason`（`ok / no_listing / no_mapping / 429 / csqaq_fallback`）。

## 二、写操作（POST）——走 `services.fill`

| 动作 | 函数 | 说明 |
| --- | --- | --- |
| 回填产出/售出 | `services.fill.apply_fill(path, output=…, sold=…)` | `None` = 不改，`""` = 清空；返回更新后的记录 + 表格（写出逻辑在 `services.lists`） |
| 材料直售 | `services.fill.apply_material_sale(path, proceeds=…)` | 产出记 `材料直售（N 件）`（N = 实买件数） |
| 确认购买 | `services.fill.confirm_purchases(paths)` | 把 `tmp/pending/` 移进 `lists/`；返回 `moved`、`total` |
| 放弃购买 | `services.fill.discard_purchases(paths)` | 删除暂存清单，不进账本 |
| 回填输入解析 | `services.viewmodels.resolve_output_choice(raw, outs)` | `0`=直售、数字=序号、名字/唯一片段 |

现金扣减属于**会话**：TUI 存在 `conf` 里、退出时写一次；Web 可以放在自己的
session 中，规则不变（`cash_dirty`、`session_buys`）。

## 三、样式自由度

- 视图形里**没有**颜色、缩进、终端宽度等展示概念；金额是数字（不是 `"¥12.34"`），
  档位是枚举字符串（`崭新出厂`…），前端自己决定样式。
- 需要"标绿/标黄"的判断在前端做：比较 `price` 与 `cost` 即可；后端不返回颜色。
- 列表页冷启动约 7 秒（本地搜索），30 秒内复用；Web 建议启动时预热一次，
  或先返回 `as_of` + 上次缓存，再后台刷新。

## 四、以后落地时（不在本轮）

1. `app/web/server.py`：只读 `127.0.0.1`，校验 `Host`，先只做 GET；
2. 写操作要求自定义头 + `application/json`，不把令牌放进响应；
3. 长任务（k / 守夜）用 SSE 推 `k` 的进度行，而不是轮询。
