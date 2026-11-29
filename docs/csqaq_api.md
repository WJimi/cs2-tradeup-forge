# CSQAQ 数据开放 API（docs.csqaq.com，2026-09-27 实测）

文档站是 Apifox 托管的，接口清单内嵌在页面里。下面是从 `doc-4588851`（首页）、
`doc-4588854`（接入指南）和几个接口页里挖出来的。

## 接入方式

```text
base url   https://api.csqaq.com/api/v1
鉴权       请求头 ApiToken: <你的令牌>
           注册账号时自动生成，登录后在用户头像下取
额外要求   绑定本机 IP 白名单（有接口可以自动绑定当前出口 IP）
限速       不限总次数，单 IP 1 次/秒
返回格式   { code, msg, data }
```

状态码：400 用户不存在 / 401 Token 验证未通过 / 429 请求过多 / 503 网关异常。

## 完整接口清单（从页面里提取到 37 个）

### 快速开始

| 接口 | 方法 | 路径 |
| --- | --- | --- |
| 绑定本机白名单 IP | POST | （见接入指南） |

### 饰品指数

| 接口 | 方法 | 路径 |
| --- | --- | --- |
| 获取首页相关数据 | GET | — |
| 获取指数详情数据 | GET | `/api/v1/sub_data` |
| 获取指数 K 线图 | GET | `/api/v1/sub/kline` |

### 饰品详情

| 接口 | 方法 | 路径 |
| --- | --- | --- |
| 获取全量站内饰品 ID | POST | `/api/v1/goods/get_all_goods_id` |
| 获取全量饰品价格数据 | POST | `/api/v1/goods/get_all_goods_info` |
| 获取全量饰品排行榜数据 | POST | `/api/v1/goods/get_all_goods_rank` |
| 获取单件饰品 k 线数据 | POST | `/api/v1/info/simple/chartAll` |
| 获取全量饰品热度排名 | POST | `/api/v1/info/get_popular_goods` |
| 获取饰品模板数据 | POST | `/api/v1/goods/get_goods_template` |
| **获取饰品的 ID 信息** | POST | `/api/v1/info/get_good_id` |
| **联想查询饰品的 ID 信息** | GET | `/api/v1/search/suggest` |
| **获取单件饰品详情** | GET | `/api/v1/info/good` |
| 获取单件饰品存世量走势 | GET | `/api/v1/info/good/statistic` |
| **批量获取饰品出售价格数据** | POST | `/api/v1/goods/getPriceByMarketHashName` |
| 获取单件饰品图表数据 | POST | `/api/v1/info/chart` |

标 **粗体** 的几个是普通用户接口；`获取全量站内饰品ID` 等带「企业合作」的要求联系站长，
它另有一个**静态 JSON 下载**（蓝奏云，见页面）。

### 其余分组

涨跌/热门排行（`/info/get_rank_list`、`/info/get_page_list`、`/info/get_series_list`、
`/info/get_series_detail`）、挂刀行情（`/info/exchange_detail`）、
库存监控（`/monitor/*`、`/task/*`）、武器箱（`/stat/case`、`/info/roi`、`/info/roi_detail`、
`/stat/case/chart`、`/info/container_data_info`、`/info/good/container_detail`）、
成交量与 Banana 两组页面标注「暂停更新」。

## 两个对我们有用的接口（详细）

### 1. 批量按 market_hash_name 查价格

```text
POST /api/v1/goods/getPriceByMarketHashName
Content-Type: application/json

{ "marketHashNameList": ["★ Bowie Knife", "AWP | Snake Camo (Factory New)"] }
```

单次最多 50 个名字。返回：

```json
{ "code": 200, "data": { "success": {
  "AWP | Snake Camo (Factory New)": {
    "goodId": 301,
    "name": "AWP | 蝮蛇迷彩 (崭新出厂)",
    "marketHashName": "AWP | Snake Camo (Factory New)",
    "buffSellPrice": 1479.0,
    "buffSellNum": 43,
    "yyypSellPrice": ..., "yyypSellNum": ...,
    "steamSellPrice": ..., "steamSellNum": ...
  }
}}}
```

一次调用同时给：**CSQAQ 自己的 goodId**、中文名、以及 **BUFF / 悠悠有品 / Steam 的在售最低价和在售数量**。

> 注意 `buffSellPrice` 是**该饰品全磨损区间的最低价**。配方要的是「磨损 0.15–0.18 的最低」，
> 两者不是一回事——用它评估配方收益会偏乐观。

### 2. 单件饰品详情（能拿到 BUFF 的 ID）

```text
GET /api/v1/info/good?id=<CSQAQ的goodId>
```

返回 `data.goods_info`，其中：

```json
{ "id": 7310, "buff_id": 43091, "turnover_number": 12, "turnover_avg_price": 1293.65 }
```

**`buff_id` 就是 BUFF 商品页 URL 里的那个数字**（`https://buff.163.com/goods/<buff_id>`）。
页面还说这个接口覆盖多个饰品市场；项目当前只使用其中的 BUFF 数据。

## 于是缺的那一环补上了

```text
cs2up 配方
  └─ market_hash_name  ──csqaq /goods/getPriceByMarketHashName──> goodId (+ BUFF 参考价)
                          └─csqaq /info/good?id=goodId──────────> buff_id
                                                                   └─> /goods/<buff_id>#tab=selling&...
```
