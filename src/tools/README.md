# tools/ 一览：每个脚本什么时候用

日常不需要碰这里。这一层只在三种时候用：**补数据、验收算法、收尾自检**。
入口都在这层；被合并的实现件在 `_impl/`，不要直接跑它们（入口会代传参数）。

## 入口（16 个）

| 入口 | 什么时候用 | 一句话 |
| --- | --- | --- |
| `check_compliance.py` | 每轮收尾，必须 PASS | 仓库规则自检：保密 / 概率本地算 / 模块登记 / 引用不漂移 / 测试全绿 |
| `candidates.py` | 想不依赖配方站枚举候选时 | 本地枚举合同结构 + 产物概率；价格留空，核价仍走 scan / verify |
| `verify_probability.py` | 改了概率或池数据之后 | `--mode pools`（默认）验本地池；`--mode formula` 用真实配方反推 `n_c` |
| `validate_wear_formula.py` | 改了磨损投影之后 | 用真实汰换产出一致性验"整款区间"口径 |
| `evaluate_recipe.py` | 想知道本地算法与配方站差多少 | 双算并行，只报告不替换 |
| `catalog_data.py` | 需要补目录 / 修区间 | `--mode fetch` 抓数据集；`--mode fix` 校正整款区间 |
| `migrate_lists.py` | 清单填完产出/售出之后 | 把 `lists/*.md` 幂等迁进 SQLite 账本 |
| `wear_price.py` | 想离线看"配方站价 vs 按磨损分布价" | 不联网、不写文件，纯展示 |
| `doctor.py` | 迁移/交接/换机之后 | 只读体检：路径、Python、playwright、令牌/登录态/清单 |
| `cs2up_login.py` | 订阅 cs2up 之后一次 | 把 cs2up 登录令牌取出来给程序用 |
| `peek.py` | 页面结构疑似变了 | 打开页面存 HTML + 截图，查真实 DOM 结构 |
| `extract_openapi.py` | 基本不再用 | 一次性：从离线网页抽 BUFF OpenAPI 规范 |
| `refresh_prices.py` | 跑本地搜索之前 / 每天开盘 | 批量刷新「皮肤 × 磨损档」现价快照（`tmp/tier-index.json`） |
| `fetch_game_ranges.py` | 换游戏版本 / 发现产物档位整体偏一档 | 用游戏 `items_game.txt` 的 `wear_remap` 校正皮肤整款区间（权威源） |
| `sort_lists.py` | 想让历史清单也按磨损升序 | 重排 `lists/` 材料明细行（只动顺序；先备份到 `tmp/`） |
| `fill_missing_tiers.py` | doctor 报「缺档位行」时 | 按皮肤名去 CSQAQ 补缺失档位；无商品的档补不了（保留缺价） |

## 实现件（`_impl/`，4 个）

| 文件 | 被谁调用 |
| --- | --- |
| `check_probability_model.py` | `verify_probability.py --mode formula` |
| `verify_pool_index.py` | `verify_probability.py --mode pools` |
| `fetch_catalog.py` | `catalog_data.py --mode fetch` |
| `fix_ranges.py` | `catalog_data.py --mode fix` |

## 与日常脚本的分工

日常脚本（`src/app/shell.py`、`src/services/` 下的 smart / scan / watch …）是
**每天用**的；这一层是**证明它们算得对**的。所以改完算法，顺序固定：

```text
python src\tools\check_compliance.py
python tests\cs2alchemy\test_domain.py
python tests\test_smart_reprice.py
python tests\cs2alchemy\test_local_search.py
```

都过，才算这一轮没把项目改坏。

## 关于缓存

`tmp/catalog-cache/container_<id>.json`（抓取缓存）、`tmp/csqaq_cache.json`
（接口缓存）、`tmp/tier-index.json`（价格快照）都是**派生数据**：
存在的唯一理由是"抓一半中断也能续跑"，删了只是下次重抓，不进版本库。
数据集（`catalog.json` / `float_ranges.json` / `range_sources.json` …）才需要看 diff。
