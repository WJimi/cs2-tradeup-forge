"""名字 → CSQAQ 物品（含"整款区间"重建）。查询逻辑，可注入以便测试。

关键点（都不是猜的，是实测得来的）：

* CSQAQ 的 `info/good` 给的是**档位区间**（M9 刺刀多普勒崭新出厂 → [0, 0.07]），
  而磨损公式要的是**皮肤整款区间** —— 必须把同款各档位变体取并集来重建；
* **纪念品的区间数据失真**（MAC-10 | 赭色大马士革 普通版 [0, 0.6]，纪念品版报 [0, 1.0]），
  所以重建整款区间时只用**普通版**变体。

`search` / `info` 是注入进来的可调用对象：真用的时候接 CSQAQ 客户端与缓存，
测试的时候接假数据 —— 于是这套匹配逻辑可以脱离网络被验证。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .names import (core_parts, is_souvenir, num_or_none, search_name,
                    weapon_matches)
from domain.text import split_wear_suffix


@dataclass
class Variant:
    """同一款皮肤的**一个档位变体**（CSQAQ 的一个 good）。"""

    good_id: int
    name: str
    wear_tier: str
    lo: float | None
    hi: float | None
    souvenir: bool = False

    @property
    def ok(self) -> bool:
        return self.lo is not None and self.hi is not None and self.hi > self.lo


@dataclass
class ResolvedSkin:
    """一款皮肤解析出来的结果。"""

    query: str
    finish: str
    wear_tier: str
    variants: list[Variant] = field(default_factory=list)       # 同纪念品属性的变体
    ref_variants: list[Variant] = field(default_factory=list)   # 同款"普通版"变体
    chosen: Variant | None = None
    note: str = ""

    @property
    def variant_range(self) -> tuple[float, float] | None:
        v = self.chosen
        if v is None or not v.ok or v.lo is None or v.hi is None:
            return None
        return (v.lo, v.hi)

    @property
    def finish_range(self) -> tuple[float, float] | None:
        """皮肤整款区间 = **普通版**各档位变体区间的并集。

        没有普通版数据时退回用同属性变体，并如实标出来（`range_trusted=False`）。
        """
        src = self.ref_variants or self.variants
        ranges = [(v.lo, v.hi) for v in src
                  if v.ok and v.lo is not None and v.hi is not None]
        if not ranges:
            return None
        return (min(lo for lo, _ in ranges), max(hi for _, hi in ranges))

    @property
    def range_trusted(self) -> bool:
        """整款区间是否可信 —— 只有"用同款普通版重建"才算可信。"""
        return bool(self.ref_variants)

    @property
    def range_source(self) -> str:
        if self.ref_variants:
            return "普通版并集"
        if any(v.souvenir for v in self.variants):
            return "纪念品自身（不可信）"
        return "同属性并集"


class NameResolver:
    """名字 → 皮肤。`search`/`info` 注入，`on_resolved` 用于刷缓存。"""

    def __init__(self, search: Callable[[str], list[dict]],
                 info: Callable[[int], dict],
                 *, on_resolved: Callable[[], None] | None = None):
        self._search = search
        self._info = info
        self._on_resolved = on_resolved

    def search(self, text: str) -> list[dict]:
        """原始模糊搜索结果（`[{id, name, market_hash_name}]`）。不做匹配，交给调用方。"""
        return self._search(text) or []

    def info(self, good_id: int) -> dict:
        """单件详情（含 `buff_id` / 各平台价 / 档位区间）。"""
        return self._info(int(good_id)) or {}

    def variants_of(self, name: str, *, souvenir: bool | None = None,
                    tier: str | None = None) -> list[Variant]:
        """搜一款皮肤，返回匹配到的全部变体（可按纪念品属性过滤）。"""
        rows = self._search(name)
        if not rows:
            short = name.split("|")[-1].strip()
            if short and short != name:
                rows = self._search(short)
        if not rows:
            return []
        want_w, want_f, want_sv = core_parts(name)
        out: list[Variant] = []
        for row in rows:
            gid = row.get("id")
            if gid is None:
                continue
            full = str(row.get("name") or "")
            base, t_tier = split_wear_suffix(full)
            got_w, got_f, got_sv = core_parts(base)
            if want_f and got_f != want_f:
                continue
            if souvenir is not None and got_sv != souvenir:
                continue
            if tier is not None and t_tier != tier:
                continue
            if not weapon_matches(want_w, got_w):
                continue
            info = self._info(int(gid)) or {}
            out.append(Variant(good_id=int(gid), name=full, wear_tier=t_tier,
                               lo=num_or_none(info.get("min_float")),
                               hi=num_or_none(info.get("max_float")),
                               souvenir=got_sv))
        return out

    def resolve(self, cn: str, *, with_reference: bool = True) -> ResolvedSkin:
        finish, tier = split_wear_suffix(cn)
        res = ResolvedSkin(query=cn, finish=finish, wear_tier=tier)
        sv = is_souvenir(finish)
        # 必须带上纪念品属性过滤：同名同档位的纪念品与普通变体是**两件不同物品**，
        # 混在一起会让 chosen 取错那一个（磨损区间也不一样）。
        res.variants = self.variants_of(finish, souvenir=sv, tier=tier or None)
        if not res.variants:                      # 档位写成别的样子时退回整款搜
            res.variants = self.variants_of(finish, souvenir=sv)
        for v in res.variants:
            if tier and v.wear_tier == tier:
                res.chosen = v
                break
        if res.chosen is None and len(res.variants) == 1:
            res.chosen = res.variants[0]

        if with_reference and (is_souvenir(finish) or not res.range_trusted):
            # 整款区间只信"同款普通版"（纪念品数据实测失真）
            ref = self.variants_of(search_name(finish), souvenir=False)
            if ref:
                res.ref_variants = ref
            elif is_souvenir(finish):
                res.note = "同款普通版查不到 —— 整款区间不可信"
        if res.chosen is None and res.variants:
            res.note = (res.note + "；" if res.note else "") + "没找到对应档位"
        if self._on_resolved:
            self._on_resolved()
        return res


class CachedResolver(NameResolver):
    """带磁盘缓存的解析器：**全项目只此一份**。

    原来 `tools/validate_wear_formula.py` 自己实现了一遍（搜索/详情/缓存/匹配），
    `catalog/resolve.py` 又是一份 —— 同一件事三个实现，改选择器或改匹配规则时
    必然漏改其中一处。现在校验器直接用它。

    缓存格式与其它工具共用（`{"search:<名字>": [...], "good:<id>": {...}}`），
    所以既有缓存继续有效。
    """

    def __init__(self, client=None, *, cache_path, offline: bool = False, log=print,
                 autosave: bool = True):
        self.client = client
        self.cache_path = Path(cache_path)
        self.offline = offline
        self.log = log
        self.data: dict = (json.loads(self.cache_path.read_text(encoding="utf-8"))
                           if self.cache_path.is_file() else {})
        self.dirty = False
        # 批量解析时一轮会碰几十款皮肤，逐次落盘会把缓存文件写几十遍；
        # 调用方可以关掉自动落盘，最后自己 `save()` 一次。
        super().__init__(self._search, self._info,
                         on_resolved=self.save if autosave else None)

    def _get(self, key: str, fetch):
        if key in self.data:
            return self.data[key]
        if self.offline or self.client is None:
            return None
        val = fetch()
        self.data[key] = val
        self.dirty = True
        return val

    def _search(self, text: str) -> list[dict]:
        client = self.client
        if client is None:
            return []
        return self._get(f"search:{text}",
                         lambda: client.search_good_id(text)) or []

    def _info(self, good_id: int) -> dict:
        client = self.client
        if client is None:
            return {}
        return self._get(f"good:{good_id}", lambda: client.good_info(good_id)) or {}

    def save(self) -> None:
        """把缓存落盘 —— 长跑可中断续跑，所以调用方要定期调。"""
        if self.dirty:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(
                json.dumps(self.data, ensure_ascii=False, sort_keys=True),
                encoding="utf-8")
            self.dirty = False


__all__ = ["CachedResolver", "NameResolver", "ResolvedSkin", "Variant"]
