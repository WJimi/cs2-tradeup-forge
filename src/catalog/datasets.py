r"""数据集加载：`src/data/*.json` → 领域对象。

数据集由 `tools/_impl/fetch_catalog.py` 生成。**找不到就明确报错**，不静默退回空数据
——"没有池数据"和"池是空的"是两件完全不同的事，混起来会让人以为配方不可行。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

from domain.models import ItemDef

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


@dataclass(frozen=True)
class Dataset:
    """一次加载的全部材料。"""

    items: tuple[ItemDef, ...]
    containers: dict[str, dict]
    skipped: tuple[dict, ...] = ()      # 认不出稀有度等被跳过的行（要能看见）

    def by_id(self) -> dict[int, ItemDef]:
        return {i.item_id: i for i in self.items}


def _read(path: Path) -> object:
    if not path.is_file():
        raise FileNotFoundError(
            f"缺少数据集 {path.name}。先跑：\n"
            f"    python src\\tools\\_impl\\fetch_catalog.py")
    return json.loads(path.read_text(encoding="utf-8"))


def load_dataset(data_dir: Path | None = None) -> Dataset:
    """加载 catalog.json + containers.json。"""
    d = data_dir or DATA_DIR
    rows = _read(d / "catalog.json")
    containers = _read(d / "containers.json")
    # 磨损区间由校正结果覆盖（`fix_ranges.py` 产出的**整款区间**；
    # `fetch_catalog.py --floats` 产出的是原始档位区间，供校正参考）。
    ranges: dict[str, list[float]] = {}
    ranges_path = d / "float_ranges.json"
    if ranges_path.is_file():
        ranges = json.loads(ranges_path.read_text(encoding="utf-8"))
    # 区间来源与可信度：**只有明确标记 trusted 的才可信**（§0 原则 20：缺数据不许猜）
    sources: dict[str, dict] = {}
    sources_path = d / "range_sources.json"
    if sources_path.is_file():
        sources = json.loads(sources_path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("catalog.json 应当是数组")
    if not isinstance(containers, dict):
        raise ValueError("containers.json 应当是对象")
    containers_by_id: dict[str, dict] = {}
    for key, value in containers.items():
        if not isinstance(value, dict):
            raise ValueError(f"containers.json 的 {key!r} 应当是对象")
        containers_by_id[str(key)] = value
    items: list[ItemDef] = []
    skipped: list[dict] = []
    for row in rows:
        item = ItemDef.from_catalog_row(row)
        if item is None:
            skipped.append(row)
            continue
        rng = ranges.get(str(item.item_id))
        if rng and len(rng) == 2:
            trusted = bool((sources.get(str(item.item_id)) or {}).get("trusted", False))
            item = replace(item, min_float=float(rng[0]), max_float=float(rng[1]),
                           range_trusted=trusted)
        else:
            item = replace(item, range_trusted=False)   # 没校正过 = 不可信
        items.append(item)
    return Dataset(items=tuple(items),
                   containers=containers_by_id,
                   skipped=tuple(skipped))
