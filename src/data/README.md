# `src/data/` 数据集

这里只放**可复现的数据集**。缓存、价格快照、SQLite 账本都在项目根的 `tmp/`
（派生数据，可随时删，不进版本库）。

## 文件

| 文件 | 一行是什么 | 生成方式 |
| --- | --- | --- |
| `catalog.json` | 一件「皮肤 × 磨损档」：`item_id`（CSQAQ good_id）、中文名、英文名、`ids.buff`、档位区间、所属收藏品 | `tools/catalog_data.py --mode fetch` 抓取；`--mode fix` 补区间/ID |
| `containers.json` | 一个收藏品/武器箱：id、名字、`container_type`（`weapon_case` / `map_collection` / `souvenir_package` / `other` / `duplicate`） | 同上 |
| `pools.json` | `收藏品 id → 稀有度 → [item_id]`（由 catalog 派生，验收用） | 同上 |
| `game_ranges.json` | `paint_index → {name, min, max}`：**游戏本体的磨损映射**（权威） | `tools/fetch_game_ranges.py` |
| `float_ranges.json` | `item_id → [min_float, max_float]`（**皮肤整款区间**，不是档位区间；优先取 `game_ranges`） | `fetch_game_ranges.py` / `catalog_data.py --mode fix` |
| `range_sources.json` | `item_id → {source, trusted, finish, tier}`；只有 `trusted=true` 才可用于磨损计算 | 同上 |
| `collection_map.json` | cs2up/BUFF 收藏品名（中/英/俗称）→ 容器 id | `verify_pool_index.py` 自然增长 |
| `cs2up_nc_baseline.json` | 按收藏品记录的 `n_c` 验收基线 | `verify_probability.py` 产出 |

**权威集合**：`container_type` 为 `weapon_case` 或 `map_collection` 的 91 个
（44 武器箱 + 47 地图/系列收藏品）。`catalog.json` 只保留这 91 个里的物品；
`18` 与 `140` 是同一套猎杀者皮肤（140 是子集），`132` 只有违禁品「咆哮」。

## 约定

- **`item_id` = CSQAQ 的 good_id，是档位级的**：同一皮肤 5 个磨损档 = 5 个 id。
- **`buff_id` 也逐档独立**：拿一个 `buff_id` 套全皮肤会指错商品页。
- **整款区间的权威来源是游戏 `items_game.txt` 的 `wear_remap_min/max`**（`game_ranges.json`）。
  CSQAQ 并集只能兜底：它会把某些皮肤的战痕档报成 `[0.45, 1.0]`，把整款区间放大一倍。
- **整款区间只用同款普通版变体重建**：纪念品版数据失真（实测 [0,1] vs ≈[0,0.6]）。
- 缺数据的字段留 `null`，**不要填估计值**；下游会标「不可信 / 缺价」并排除。

## 常用检查

```powershell
# 有多少物品、多少带可信区间
python -c "import json;c=json.load(open('src/data/catalog.json'));print(len(c))"

# 看某个收藏品里有什么
python -c "import json;p=json.load(open('src/data/pools.json'));print(p['479'])"

# 只看可信区间
python -c "import json;s=json.load(open('src/data/range_sources.json'));print(sum(1 for v in s.values() if v['trusted']))"
```

改动数据集必须能说清来源与命令（见根目录 `README.md` 的「完成标准」）。
