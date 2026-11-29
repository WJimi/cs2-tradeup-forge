"""池索引：实现 `domain.contract.PoolIndex`。

底层定义 §6.3 要求「预计算每个收藏品每个稀有度的物品池」—— 这就是那一步。
两份索引都要：

* `池[收藏品][稀有度]` → 十合一的 `n_c`（"该收藏品下一档有多少件物品"）
* `箱子的刀/手套池`     → 五合一的 `n_b`（`contains_rare`）
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from domain.enums import Rarity, next_rarity
from domain.models import ItemDef
from domain.text import split_wear_suffix


def finish_key(item: ItemDef) -> str:
    """皮肤的"身份"：去掉磨损档位后的名字。

    **汰换池里算的是皮肤，不是磨损档位变体。** 实测依据：`The Ascent Collection`
    的消费级→工业级池，真实 `n_c = 9`，而按我们的变体计数是 45 = 9 × 5 个磨损档位。
    一件皮肤只占一个名额，产物落到哪个档位由磨损投影决定（见底层定义 §4.3/§4.4）。
    """
    return split_wear_suffix(item.cn_name)[0]


def _finish_reps(bucket: list[ItemDef]) -> tuple[ItemDef, ...]:
    """同一款皮肤只留一个代表。代表身上带的是**皮肤整款区间**（区间校正的产物），
    所以后续磨损投影用的就是它。"""
    seen: dict[str, ItemDef] = {}
    for item in bucket:
        seen.setdefault(finish_key(item), item)
    return tuple(seen.values())


@dataclass
class Pools:
    """从物品集合建池。构造是 O(物品数)，之后查询是 O(1)。"""

    _by_container: dict[int, dict[str, list[ItemDef]]] = field(default_factory=dict)
    _items: dict[int, ItemDef] = field(default_factory=dict)

    @classmethod
    def from_items(cls, items) -> Pools:
        by_container: dict[int, dict[str, list[ItemDef]]] = defaultdict(
            lambda: defaultdict(list))
        idx: dict[int, ItemDef] = {}
        for item in items:
            idx[item.item_id] = item
            ids = item.container_ids or ((item.collection_id,)
                                        if item.collection_id is not None else ())
            for cid in ids:
                by_container[int(cid)][item.rarity.value].append(item)
        frozen = {cid: {r: sorted(v, key=lambda i: i.item_id)
                        for r, v in per_rarity.items()}
                  for cid, per_rarity in by_container.items()}
        return cls(_by_container=frozen, _items=idx)

    def next_rarity_pool(self, collection_id: int, rarity: Rarity) -> tuple[ItemDef, ...]:
        """下一档的**皮肤**池（按皮肤去重），它的长度就是 `n_c`。"""
        target = next_rarity(rarity)
        if target is None:
            return ()
        return _finish_reps(self._by_container.get(int(collection_id), {})
                            .get(target.value, []))

    def has_next(self, collection_id: int, rarity: Rarity) -> bool:
        return bool(self.next_rarity_pool(collection_id, rarity))

    def rare_pool(self, container_id: int) -> tuple[ItemDef, ...]:
        """箱子的刀/手套池（即 `contains_rare`）。

        只认来源里带 `★` 的（`special_marked`）：金色印花的稀有度也是「非凡」，
        但它是印花，不是刀/手套 —— 不加这条判断，池里会混进印花。
        同样按**皮肤**去重（一把刀一件，不是每档位一件）。
        """
        bucket = self._by_container.get(int(container_id), {}).get(
            Rarity.EXCEEDINGLY_RARE.value, ())
        return _finish_reps([i for i in bucket if i.special_marked])

    def has_rare_pool(self, container_id: int) -> bool:
        return bool(self.rare_pool(container_id))

    def pool(self, container_id: int, rarity: Rarity) -> tuple[ItemDef, ...]:
        return tuple(self._by_container.get(int(container_id), {}).get(rarity.value, ()))

    def item(self, item_id: int) -> ItemDef | None:
        return self._items.get(int(item_id))

    def rarities_of(self, container_id: int) -> tuple[str, ...]:
        return tuple(sorted(self._by_container.get(int(container_id), {})))

    def container_ids(self) -> tuple[int, ...]:
        """所有挂过物品的收藏品/武器箱 id（升序）。

        候选生成器要从"有哪些来源"开始枚举，不能只依赖上游传进来的 id 列表。
        """
        return tuple(sorted(self._by_container))

    @property
    def size(self) -> int:
        return len(self._items)

    def containers_with_rare_pool(self) -> list[int]:
        return sorted(cid for cid in self._by_container if self.has_rare_pool(cid))

    def summary(self) -> dict[str, int]:
        entries = sum(len(v) for per in self._by_container.values() for v in per.values())
        return {
            "items": len(self._items),
            "containers": len(self._by_container),
            "pool_entries": entries,
            "containers_with_rare_pool": len(self.containers_with_rare_pool()),
        }


__all__ = ["Pools"]
