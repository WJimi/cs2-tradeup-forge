# cs2up 历史接口字段：配方，不是成交

据仓库 2026-09-27 的观察整理，**本轮未联网复验**。只用作理解既有适配器的线索；端点、登录要求、权益和可用性以[平台页面](https://cs2up.cn/tradeup.html)为准。库存列表不依赖此接口。

| 当时的读取方式 | 与项目有关的含义 |
| --- | --- |
| `GET /api/recipes` | 候选含 `version/bucket/detail_id`、配比、成本、期望和 ROI；`roi` 以小数表示，例如 `0.2` 为 20%。列表号不是历史采购主键。 |
| `GET /api/recipe-detail` | 查询使用 `mode/id/version/bucket`；把同批次的定位值一起保留，不默认 ID 永久稳定。 |
| 材料 `inputs` | `name/cn/count` 为标识和数量；`bin_lo/hi` 是买入窗口，`min_float/max_float` 是整款区间；`unit_price` 只是源站估价。 |
| 产物 `outputs` | `probability/expected_wear/price/buy_price` 为站方数据；不能代替本地池概率、本人实测磨损或净回款。 |

若对照数据过期，保留「未验证」而不编造价格。参见[计算规则](<CS2 汰换系统底层定义.md>)。
