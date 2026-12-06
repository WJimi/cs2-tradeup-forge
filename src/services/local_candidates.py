r"""本地候选生成的门面：加载数据集 / 池索引，调用 `catalog/candidates.py`。

分工：

* `catalog/candidates.py` —— 纯枚举与计算，不读文件、不联网；
* 本模块 —— 唯一读 `data/*.json` 的地方，把收藏品中文名和 `Pools` 准备好；
* `tools/candidates.py` —— 命令行入口。

缓存策略和 `services/local_eval.py` 一致：模块级懒加载，数据集换盘后调
`reload_context()`。默认只枚举单收藏品（`max_collections=1`）；多收藏品的
组合数是 O(n^k)，要更宽时显式传参。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Sequence

import paths
from adapters.csqaq import CsqaqClient
from catalog.candidates import (
    LocalRecipe,
    iter_recipes,
    input_rarities,
)
from catalog.datasets import load_dataset
from catalog.names import core_parts, is_souvenir, search_name, weapon_matches
from catalog.pools import Pools
from catalog.resolve import CachedResolver
from catalog.tier_index import tier_of
from domain.enums import (
    ContractType,
    Rarity,
    WearQuality,
    parse_rarity,
    parse_wear_quality,
)
from store.ledger_md import split_wear_suffix

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# 低于这个质量份额的档位不参与"缺价"判定（和 services/tier_prices.py 同口径）
MIN_MASS = 0.02


@dataclass(frozen=True)
class CandidateContext:
    """一次加载的全部材料：池索引 + 收藏品中文名。"""

    pools: Pools
    names: dict[int, str]
    item_count: int


_CONTEXTS: dict[Path, CandidateContext] = {}


def load_context(data_dir: Path | None = None) -> CandidateContext:
    """加载（并缓存）目录数据集与池索引。缺数据集会由 `load_dataset` 明确报错。

    缓存按**数据集目录**分开：测试用临时目录时不会把真实数据挤掉。
    """
    key = Path(data_dir or DATA_DIR).resolve()
    if key not in _CONTEXTS:
        ds = load_dataset(key)
        names = {int(k): str(v.get("name") or v.get("container") or k)
                 for k, v in ds.containers.items()}
        _CONTEXTS[key] = CandidateContext(pools=Pools.from_items(ds.items),
                                          names=names, item_count=len(ds.items))
    return _CONTEXTS[key]


def reload_context() -> None:
    """数据集更新后调一次（工具/测试用）。"""
    _CONTEXTS.clear()


def parse_contract(text: str | ContractType) -> ContractType:
    """`ten` / `十合一` / `ten_to_one` → 枚举；认不出就报错，不猜。"""
    if isinstance(text, ContractType):
        return text
    t = (text or "").strip().lower()
    if t in ("ten", "10", "ten_to_one", "十合一", "十合一/十换一"):
        return ContractType.TEN_TO_ONE
    if t in ("five", "5", "five_to_one", "五合一"):
        return ContractType.FIVE_TO_ONE
    raise ValueError(f"认不出合同类型：{text!r}（可用 ten / five）")


def _rarities(rarity, contract_type: ContractType) -> tuple[Rarity, ...]:
    """把 `None | 单个 | 序列` 归一成稀有度元组，并校验它在合同允许的范围内。"""
    allowed = input_rarities(contract_type)
    if rarity is None:
        return allowed
    raw = [rarity] if isinstance(rarity, (str, Rarity)) else list(rarity)
    out: list[Rarity] = []
    for r in raw:
        parsed = r if isinstance(r, Rarity) else parse_rarity(str(r))
        if parsed is None:
            raise ValueError(f"认不出稀有度：{r!r}")
        if parsed not in allowed:
            raise ValueError(
                f"{contract_type.value} 不接受 {parsed.value} 作为材料；"
                f"可用：{'、'.join(x.value for x in allowed)}")
        out.append(parsed)
    return tuple(out)


# 公开别名：本地搜索门面需要和 `generate` 用同一套稀有度归一规则
normalize_rarities = _rarities


def generate(
    *,
    contract_type: str | ContractType = ContractType.TEN_TO_ONE,
    rarity=None,
    max_collections: int = 1,
    band: tuple[float, float] | None = None,
    limit: int | None = None,
    require_trusted_wear: bool = False,
    data_dir: Path | None = None,
) -> list[LocalRecipe]:
    """枚举本地候选配方。

    `band` 是材料要买的具体磨损窗口（绝对 Float Value）。给了它就只保留
    **可信区间覆盖该窗口**的皮肤；`require_trusted_wear=True` 再进一步，
    只留下磨损算得出来的配方（需要 `band`，否则磨损本来就不算）。
    """
    ctx = load_context(data_dir)
    ct = parse_contract(contract_type)
    recipes = list(iter_recipes(
        ctx.pools, contract_type=ct, rarities=_rarities(rarity, ct),
        max_collections=max_collections, band=band, limit=limit))
    if require_trusted_wear:
        recipes = [r for r in recipes if r.wear_status == "computed"]
    return recipes


def as_recipe_dicts(recipes: Sequence[LocalRecipe],
                    context: CandidateContext | None = None) -> list[dict]:
    """把配方转成下游 `smart.metrics()` / `run_pipeline.build_items()` 认的形状。"""
    ctx = context or load_context()
    return [r.to_recipe_dict(ctx.names) for r in recipes]


# ---------------------------------------------------------- 名字 → 盘口身份

def _num(value) -> float | None:
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def _int(value) -> int | None:
    try:
        return None if value in (None, "") else int(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class TierRef:
    """一款皮肤在某个磨损档位的盘口身份（goodId / buff_id / 现价）。"""

    quality: WearQuality
    good_id: int | None
    market_hash_name: str
    buff_id: int | None = None
    sell_price: float | None = None
    sell_num: int | None = None

    @property
    def has_price(self) -> bool:
        return self.sell_price is not None and self.sell_price > 0


@dataclass(frozen=True)
class MarketRef:
    """中文皮肤名解析出来的全部档位。名字里的 `(久经沙场)` 可带可不带。"""

    query: str
    matched_name: str = ""
    souvenir: bool = False
    tiers: dict[WearQuality, TierRef] = field(default_factory=dict)
    note: str = ""

    @property
    def buff_id(self) -> int | None:
        for t in self.tiers.values():
            if t.buff_id is not None:
                return t.buff_id
        return None

    @property
    def min_price(self) -> float | None:
        prices = [t.sell_price for t in self.tiers.values()
                  if t.sell_price is not None and t.sell_price > 0]
        return min(prices) if prices else None

    def price(self, mass: dict[WearQuality, float] | None = None,
              *, min_mass: float = MIN_MASS) -> tuple[float | None, str]:
        """产物价：有磨损分布就按档位加权，否则退回**最低档位**（保守下界）。

        缺任一有质量档位的价时**不拿部分质量冒充**（底层定义 §4.4、AGENTS §3.3），
        退回最低档位并把口径写出来。
        """
        if mass:
            used = {q: m for q, m in mass.items() if m >= min_mass}
            total = sum(used.values())
            if total > 0:
                value = 0.0
                for q, m in used.items():
                    tier = self.tiers.get(q)
                    if tier is None or tier.sell_price is None or tier.sell_price <= 0:
                        break
                    value += m * tier.sell_price
                else:
                    return value / total, "磨损分布加权"
        if self.min_price is not None:
            return self.min_price, "最低档位（保守下界）"
        return None, "缺价"


def _static_catalog_by_skin(data_dir: Path | None = None) -> dict[tuple[str, str, bool], list[dict]]:
    """从 `src/data/catalog.json` 读取已经固化了 `market_hash_name` / `ids.buff` 的行，
    并合并 `tmp/tier-index.json` 的档位价格快照。

    按 `(weapon, finish, souvenir)` 分组：命中的皮肤在 `resolve_market_refs` 里
    不再发 `search_good_id` 和 `good_info` 请求；`offline=True` 时也直接拥有快照现价。
    """
    path = Path(data_dir or DATA_DIR) / "catalog.json"
    if not path.is_file():
        return {}
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    snap_path = paths.TMP / "tier-index.json"
    snap: dict = {}
    if snap_path.is_file():
        try:
            snap = json.loads(snap_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            snap = {}
    out: dict[tuple[str, str, bool], list[dict]] = {}
    for r in rows if isinstance(rows, list) else []:
        mhn = r.get("market_hash_name")
        cn = str(r.get("cn_name") or "")
        if not mhn or "(" not in cn:
            continue
        base, tier = split_wear_suffix(cn)
        if not tier:
            continue
        w, f, sv = core_parts(base)
        if not (w and f):
            continue
        iid = r.get("item_id")
        srec = snap.get(f"tier:{iid}") or {}
        out.setdefault((w, f, sv), []).append({
            "id": iid,
            "name": cn,
            "market_hash_name": mhn,
            "buff_id": (r.get("ids") or {}).get("buff"),
            "buff_sell_price": srec.get("buff_sell_price"),
            "buff_sell_num": srec.get("buff_sell_num"),
            "_tier": tier,
        })
    return out


def resolve_market_refs(
    queries: Sequence[str],
    *,
    token: str | None = None,
    client=None,
    cache_path: Path | None = None,
    offline: bool = False,
    with_buff_id: bool = True,
) -> dict[str, MarketRef]:
    """把中文皮肤名解析成 goodId / market_hash_name / buff_id / 各档位现价。

    优先查 `src/data/catalog.json` 里已固化的静态字典（0 次搜索/详情请求）；
    未固化的退回 `CachedResolver`（搜索与详情落在 `tmp/csqaq_cache.json`）。
    批量查价走 `price_batch`（一次 50 个名字）。

    解析不到就返回带 `note` 的空结果，**不猜**。调用方据此跳过整份配方。
    """
    uniq = [q for q in dict.fromkeys(queries) if q]
    if not uniq:
        return {}
    client = client or CsqaqClient(token)
    resolver = CachedResolver(client,
                              cache_path=Path(cache_path or paths.CSQAQ_CACHE),
                              offline=offline, log=lambda _m: None, autosave=False)
    # 传了自定义 cache_path（例如单测）时不混入全局静态表，保证测试隔离
    static_by_skin = {} if cache_path is not None else _static_catalog_by_skin()

    hits_by_query: dict[str, list[tuple[dict, str]]] = {}
    notes: dict[str, str] = {}
    for q in uniq:
        finish, tier_text = split_wear_suffix(q)
        sv = is_souvenir(finish)
        want_w, want_f, _ = core_parts(finish)
        static_rows = static_by_skin.get((want_w, want_f, sv)) if (want_w and want_f) else None
        if static_rows:
            hits = [(row, str(row.get("_tier") or "")) for row in static_rows]
            if tier_text:
                exact = [h for h in hits if h[1] == tier_text]
                if exact:
                    hits = exact + [h for h in hits if h[1] != tier_text]
            hits_by_query[q] = hits
            continue
        try:
            rows = resolver.search(finish)
            if not rows:
                alt = search_name(finish)
                if alt and alt != finish:
                    rows = resolver.search(alt)
        except Exception as e:                    # noqa: BLE001 —— 单款失败不毁整批
            hits_by_query[q] = []
            notes[q] = f"搜索失败：{type(e).__name__}"
            continue
        hits: list[tuple[dict, str]] = []
        for row in rows:
            full = str(row.get("name") or "")
            base, t = split_wear_suffix(full)
            got_w, got_f, got_sv = core_parts(base)
            if got_f != want_f or got_sv != sv:
                continue
            if not weapon_matches(want_w, got_w):
                continue
            hits.append((row, t))
        if tier_text:                              # 名字里写了档位就优先那一档
            exact = [h for h in hits if h[1] == tier_text]
            if exact:
                hits = exact + [h for h in hits if h[1] != tier_text]
        hits_by_query[q] = hits
        if not hits:
            notes[q] = "搜不到匹配的皮肤"

    mhns = list(dict.fromkeys(
        str(row.get("market_hash_name") or "")
        for hits in hits_by_query.values() for row, _t in hits
        if row.get("market_hash_name")))
    priced: dict = {}
    if mhns and not offline:
        try:
            priced = client.price_batch(mhns) or {}
        except Exception as e:                    # noqa: BLE001 —— 批量查价失败还能退回详情
            notes.setdefault("_batch", f"批量查价失败：{type(e).__name__}")

    refs: dict[str, MarketRef] = {}
    for q in uniq:
        hits = hits_by_query.get(q) or []
        if not hits:
            refs[q] = MarketRef(query=q, note=notes.get(q, "未解析"))
            continue
        tiers: dict[WearQuality, TierRef] = {}
        for row, t in hits:
            quality = tier_of(str(row.get("name") or "")) or parse_wear_quality(t)
            if quality is None or quality in tiers:
                continue
            mhn = str(row.get("market_hash_name") or "")
            rec = priced.get(mhn) or {}
            sell_p = _num(rec.get("buffSellPrice"))
            if sell_p is None:
                sell_p = _num(row.get("buff_sell_price"))
            sell_n = _int(rec.get("buffSellNum"))
            if sell_n is None:
                sell_n = _int(row.get("buff_sell_num"))
            tiers[quality] = TierRef(
                quality=quality, good_id=_int(row.get("id")),
                market_hash_name=mhn,
                buff_id=_int(row.get("buff_id")),
                sell_price=sell_p,
                sell_num=sell_n)
        info: dict = {}
        first_bid = _int(hits[0][0].get("buff_id"))
        if with_buff_id and first_bid is None:
            gid = _int(hits[0][0].get("id"))
            if gid is not None:
                try:
                    info = resolver.info(gid)
                except Exception:                 # noqa: BLE001
                    info = {}
        buff_id = first_bid if first_bid is not None else _int(info.get("buff_id"))
        fallback = _num(info.get("buff_sell_price"))
        first_q = tier_of(str(hits[0][0].get("name") or "")) \
            or parse_wear_quality(hits[0][1])
        if buff_id is not None or fallback is not None:
            tiers = {qq: replace(
                tr, buff_id=tr.buff_id if tr.buff_id is not None else buff_id,
                sell_price=tr.sell_price if tr.sell_price is not None
                else (fallback if qq is first_q else None))
                for qq, tr in tiers.items()}
        refs[q] = MarketRef(query=q, matched_name=str(hits[0][0].get("name") or ""),
                            souvenir=is_souvenir(hits[0][0].get("name") or ""),
                            tiers=tiers,
                            note=notes.get("_batch", "") if not priced else "")

    resolver.save()
    return refs


__all__ = [
    "CandidateContext",
    "MarketRef",
    "TierRef",
    "as_recipe_dicts",
    "generate",
    "load_context",
    "normalize_rarities",
    "parse_contract",
    "reload_context",
    "resolve_market_refs",
]
