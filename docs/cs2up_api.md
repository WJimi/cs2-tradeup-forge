# cs2up.cn 炼金配方接口（2026-09-27 实测）

页面 `https://cs2up.cn/tradeup.html` 是 Alpine.js 前端，数据来自两个公开 JSON 接口。
两个都不需要登录（返回体里有 `"premium": false`，说明付费功能另算）。

## 1. 配方列表

```text
GET https://cs2up.cn/api/recipes
```

参数（大部分可省，来自页面 `js/pages/app_v2.js` 的拼装逻辑）：

| 参数 | 含义 |
| --- | --- |
| `mode` | `spot`（现货） |
| `page` / `page_size` | 分页，默认 8～20 条视屏宽而定 |
| `sort_by` / `sort_dir` | 默认 `roi` / `desc` |
| `output_name` / `output_wear` | 按产物名 / 产物磨损筛 |
| `rarity` | 多值用 `\|` 分隔 |
| `roi_min` / `roi_max` | **小数**（页面上的 20 会传成 0.2） |
| `cost_min` / `cost_max` | 成本区间（元） |
| `collection` / `exclude_collection` | 收藏品多值用 `\|` 分隔 |
| `max_bid_gap` | 页面值除以 100 后传 |

返回：

```json
{
  "ok": true, "mode": "spot", "version": "1790515217191-base-all",
  "premium": false, "count": 5409, "page": 1, "page_size": 2,
  "recipes": [{
    "bucket": "two", "detail_id": 49232, "mode": "dual",
    "recipe": "The Dust 2 Collection X The Ascent Collection",
    "display_title": "攀升武器箱 X 炙热沙城 II 武器箱",
    "rarity_id": "rarity_common_weapon", "stattrak": false,
    "wear": "avg_norm=0.249501",
    "cost": 0.2, "expected_value": 0.36813, "roi": 0.84067,
    "collection_matchup": "7打3", "contract_size": 10,
    "break_even_rate": 0.60444, "max_output": 1.06
  }]
}
```

要点：`version` 要留着，详情接口要用；`detail_id` 是配方的主键；
`roi` 是小数（0.84 = 84%）。

## 2. 配方详情

```text
GET https://cs2up.cn/api/recipe-detail?mode=spot&id=<detail_id>&version=<version>&bucket=<bucket>
```

返回 `{ recipe: { inputs: [...], outputs: [...] } }`。

### inputs[] —— 这就是要在 BUFF 上买的东西

```json
{
  "name": "MAC-10 | Storm Camo (Field-Tested)",
  "cn": "MAC-10 | 风暴迷彩 (久经沙场)",
  "collection": "The Ascent Collection",
  "count": 7,
  "unit_price": 0.02,
  "total_price": 0.14,
  "wear": 0.174,
  "bin_lo": 0.15,
  "bin_hi": 0.18,
  "min_float": 0.0,
  "max_float": 0.637288,
  "image": "https://community.akamai.steamstatic.com/economy/image/..."
}
```

| 字段 | 用途 |
| --- | --- |
| `name` | 英文 market_hash_name，**可以直接拿去 BUFF 匹配商品** |
| `cn` | 中文名（BUFF 界面上显示的就是这种写法） |
| `count` | 这一项要买几件 |
| `bin_lo` / `bin_hi` | **要求的磨损区间**，这是配方能不能落地的核心字段 |
| `wear` | 目标磨损（区间内的代表值，用于估算产物磨损） |
| `min_float` / `max_float` | 这个皮肤自身的磨损范围（用来判断区间是否可达） |
| `unit_price` | 数据源未确认，**不要假定它等于 BUFF 价格** |

### outputs[]

每项含 `name`、`cn`、`collection`、`probability`、`expected_wear`、
`price_bin_lo` / `price_bin_hi`、`price`、`buy_price`。
`probability` 是这件产物被抽中的概率，加起来是 1。

## 一个真实样例（detail_id=49232，2026-09-27 拉取）

配方：炙热沙城 II 武器箱 × 攀升武器箱，普通品质 → 工业级，7 打 3，成本 0.2 元，ROI 84%。

| 材料 | 数量 | 磨损区间 | 单价 |
| --- | --- | --- | --- |
| MAC-10 \| 风暴迷彩 (久经沙场) | 7 | 0.15 – 0.18 | 0.02 |
| MP9 \| 沙漠虚线 (久经沙场) | 3 | 0.18 – 0.21 | 0.02 |

翻译成 BUFF 的采购条件就是：找 7 件磨损在 0.15～0.18 之间的「MAC-10 \| 风暴迷彩 (久经沙场)」。

> 注意：这个例子里 `unit_price` 是 0.02 元。这个数字是从哪来的还没查（Steam 报价？第三方报价？），
> 但它**不一定等于 BUFF 上的盘口价**。所以配方上的 ROI 不能直接当成在 BUFF 上执行时的收益预期——
> 这件事要等拿到 BUFF 的实际价格才能验证。
