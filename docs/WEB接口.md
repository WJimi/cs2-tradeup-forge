# 视图与写操作契约：目前是 Python 函数，不是 HTTP 路由

TUI 是交付入口。未来本机 Web 可直接调用下列函数，不要在客户端重算金额、磨损或概率。

| 读取什么 | 函数 | 使用时要区分 |
| --- | --- | --- |
| 库存 | `services.inventory.inventory_viewmodel(stream)` | `as_of/previous_as_of/total/rows/diff/claims`；只读私有库，不启动浏览器。首次基线不是新增，本次未见不是成交。 |
| 今日 | `services.viewmodels.today_viewmodel(conf)` | `rows` 带 `quoted_cost/paid_cost/cost_source`；`kpi.window_paid_count` 标明实付证据覆盖。 |
| 配方列表 | `list_viewmodel(conf)` | `rows` 含 `detail_id/cost/break_even_pct/head_prob/score`；仅该视图有 30 秒结果缓存。保本率百分数与头号概率小数勿混。 |
| 详情/推荐 | `detail_viewmodel`、`recommendation_viewmodel` | 材料、可能产物、经核价产物与评估分开；推荐理由不是成交记录。 |
| 暂存/清单 | `pending_viewmodel`、`recipe_tables_viewmodel` | 产物编号与清单一致；缺价保留 `null`。 |

后四行函数均在 `services.viewmodels`。金额是数值，不带显示用货币符号。库存账户范围、单件编号和认领仅供本机查看。

**写操作**由 `services.fill` 编排，经采购账本写入：`apply_fill` 回填产物、售出净回款或独立实付（`None` 为不改）；`apply_material_sale` 记录材料直售；`confirm_purchases` / `discard_purchases` 处理待确认清单。它们不是只读端点。库存认领只写独立库存库，不扣现金。

**前端门槛**：先验证同一真实账号的两次完整观察、失败保留旧基线、脱敏显示，以及同一笔钱在 TUI 与视图模型中一致。再考虑只监听回环地址的只读 HTTP 服务；此仓库没有已发布的库存 HTTP API。
