r"""按**磨损分布**给一份配方的产物定价（B 决策层接内核 · 第 ② 块）。

要解决的问题（配方站口径的最后一处偏差）：

配方站把产物写成"一件皮肤 + 一个档位 + 一个价"，隐含假设是**产物一定落在那一档**。
但底层定义 §3.2/§3.3 说产物磨损由 10 件材料的平均归一化磨损投影而来，
所以它是**分布**：同一件皮肤可能落在略有磨损、也可能落在久经沙场，
而这两档的价常常差好几倍。落在哪一档，取决于材料买在区间内的哪一点。

这一层把两件事接起来：

    domain/wear.forecast_output_wear   → 每个档位的概率质量 mass(q)
    catalog/tier_index.TierIndex       → 每个档位的真实价 price(q)
    ────────────────────────────────────────────────────────────
    产物期望到手 = Σ_q mass(q) × price(q) × (1 − 费率)

三条纪律（和项目其它地方一致）：

* **缺一档就不给结论**：只要"有质量、却没价"的档位存在，这一件产物就**不进入**
  重估（退回配方站口径），并记进 `notes` —— 不许把缺的那部分当成 0，也不许
  拿相邻档的价冒充。理由：漏掉一档会同时低估收益和低估风险，两个方向都错。
* **分档价 = 在售最低**（BUFF 口径，跟 `y` 验价同一套），并扣卖出费率；
  求购价另存一栏（那是"立刻脱手"的钱，比在售价低，不能拿来算收益）。
* **零额外网络开销**：优先用手上的索引（磁盘缓存）；要补数据由调用方显式
  `live=True` 触发，且只补**缺的那几款皮肤**。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from catalog.names import core_parts, weapon_matches
from catalog.tier_index import (
    TierIndex,
    TierQuote,
    VariantKey,
    quote_from_record,
    tier_of,
    variant_key,
)
from domain.enums import WearQuality
from domain.wear import (
    WEAR_QUALITY_BOUNDS,
    forecast_output_wear,
    wear_quality_zh,
)
from .wear_view import input_uniforms, trusted_ranges

PKG = Path(__file__).resolve().parent.parent
DATA = PKG / "data"
ROOT = PKG.parent
# 现查的档位表缓存在这里（`tmp/` 是派生数据：删了会自动重建，不进版本库）
LIVE_CACHE = ROOT / "tmp" / "tier-index.json"
CSQAQ_CACHE = ROOT / "tmp" / "csqaq_cache.json"
# 概率质量低于这个数的档位不参与"缺价"判定：它的影响比价差一个数量级
MIN_MASS = 0.02


def _num(value) -> float | None:
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def _mid(q: WearQuality) -> float:
    """档位代表值：只为拿中文名用（`wear_quality_zh` 只认数值）。"""
    for qq, lo, hi in WEAR_QUALITY_BOUNDS:
        if qq is q:
            return (lo + hi) / 2
    return 0.0


# --------------------------------------------------------------- 索引的加载与补数

def _load_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def load_index(*, live_cache: Path | None = None, csqaq_cache: Path | None = None
               ) -> TierIndex:
    """用手上的两份磁盘缓存建索引（**不联网**）。

    两份都要读，因为它们覆盖的东西不同：

    * `tmp/csqaq_cache.json`：历次工具跑过留下的**完整**商品记录
      （带档位窗口、求购深度），是验证脚本的副产品；
    * `tmp/tier-index.json`：本模块补数时写下的档位表（带抓取时间）。
    """
    idx = TierIndex()
    for path in (csqaq_cache or CSQAQ_CACHE, live_cache or LIVE_CACHE):
        for key, record in _load_json(path).items():
            if not (key.startswith("good:") or key.startswith("tier:")):
                continue
            if not isinstance(record, dict):
                continue
            quote = quote_from_record(record)
            if quote is not None:
                idx.add(quote)
    return idx


def save_live(quotes: Sequence[TierQuote], *, path: Path | None = None) -> None:
    """把新抓到的档位报价写进临时缓存（**只写 `tmp/` 那一份**）。

    存的是"够重建索引"的最小字段集。价格会变，所以带抓取时间。
    """
    target = path or LIVE_CACHE
    cache = _load_json(target)
    stamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="minutes")
    for q in quotes:
        if q.good_id is None:
            continue
        lo, hi = q.window or (None, None)
        cache[f"tier:{q.good_id}"] = {
            "id": q.good_id, "name": q.name, "market_hash_name": q.market_hash_name,
            "min_float": lo, "max_float": hi,
            "buff_sell_price": q.sell, "buff_buy_price": q.buy,
            "buff_buy_num": q.buy_num, "buff_sell_num": q.sell_num,
            "fetched_at": stamp,
        }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cache, ensure_ascii=False, sort_keys=True),
                      encoding="utf-8")


def _same_variant(got: str, want: VariantKey) -> bool:
    """搜索结果是否是我们要的那一款。

    先按**规范化后的键**精确比；不中再放宽一次（武器名允许互为前缀，
    处理 `CZ75自动型` / `CZ75` 这类跨源写法）。放宽也不中就丢掉——
    宁可不给这一款补价，也不能把别的枪的价安上来。
    """
    key = variant_key(got)
    if key == want:
        return True
    if key.mark != want.mark or not want.skin or not key.skin:
        return False
    w1, _, f1 = want.skin.partition("|")
    w2, _, f2 = key.skin.partition("|")
    return bool(f1) and f1 == f2 and weapon_matches(w1, w2)


def fetch_variants(keys: Sequence[VariantKey], *, client, log=None,
                   max_failures: int = 1, pages: int = 3) -> list[TierQuote]:
    """按皮肤名去 CSQAQ 找**全套档位**并补价（每款皮肤 1 次搜索 + 1 次批量查价）。

    为什么按皮肤名搜、而不是按商品号：我们手上只有"配方站列出的那一档"的商品号，
    要的却是**同一款皮肤的其它档位**。CSQAQ 的模糊搜索一次就给回全套
    （`id + 中文名 + market_hash_name`），再按 `market_hash_name` 批量查价即可。

    补不上的皮肤直接跳过，不编价（调用方按"没覆盖"处理）。

    **会翻页**：CSQAQ 的模糊搜索单页条数有限，一款皮肤在售的变体（普通/暗金/
    纪念品 × 5 档）常常不止一页。翻页的止损条件是"凑齐 5 个档位"或"这一页没有新东西"。

    `max_failures` 是**连续**失败几次就放弃整批：网络不通时每款皮肤都要等
    一个超时，10 款皮肤就是几分钟——那不是在算数，是在干等。默认失败一次就收手，
    "搜不到这一款"（正常结果）不计入失败。
    """
    log = log or (lambda _m: None)
    out: list[TierQuote] = []
    failures = 0
    for i, key in enumerate(keys, 1):
        term = key.skin if not key.mark else f"{key.mark} {key.skin}"
        hits, seen_ids = [], set()
        for page in range(1, max(1, int(pages)) + 1):
            try:
                rows = client.search_good_id(term, page_size=50, page_index=page)
            except Exception as e:                # noqa: BLE001 —— 联网失败不中断整批
                failures += 1
                log(f"    · 档位搜索失败（{key.skin}）：{type(e).__name__}")
                if failures >= max(1, int(max_failures)):
                    log(f"    · 联网补数不可用（第 {i}/{len(keys)} 款就断了），"
                        f"这一批按手上的数据算")
                    return out
                break
            failures = 0
            fresh = [r for r in rows if str(r.get("name") or "") not in seen_ids]
            for r in rows:
                seen_ids.add(str(r.get("name") or ""))
            hits.extend(r for r in fresh if _same_variant(str(r.get("name") or ""), key))
            if len({tier_of(str(r.get("name") or "")) for r in hits}) >= 5:
                break                             # 五档齐了，不用再翻
            if not fresh or len(rows) < 50:
                break                             # 没有新东西 / 这就是最后一页
        if not hits:
            log(f"    · 搜不到全套档位：{key.skin}"
                f"{('（' + key.mark + '）') if key.mark else ''}")
            continue
        names = [n for n in (str(r.get("market_hash_name") or "") for r in hits) if n]
        try:
            priced = client.price_batch(names)
        except Exception as e:                    # noqa: BLE001
            failures += 1
            log(f"    · 档位查价失败（{key.skin}）：{type(e).__name__}: {e}")
            if failures >= max(1, int(max_failures)):
                log("    · 联网补数不可用，这一批就按手上的数据算")
                break
            continue
        failures = 0
        for r in hits:
            mhn = str(r.get("market_hash_name") or "")
            rec = {**r, **(priced.get(mhn) or {})}
            rec.setdefault("market_hash_name", mhn)
            q = quote_from_record(rec)
            if q is not None and q.good_id is not None:
                out.append(q)
        log(f"    · 补齐档位：{key.skin}{('（' + key.mark + '）') if key.mark else ''}"
            f"　{len(hits)} 档")
    return out


# ------------------------------------------------------------------ 单份配方的估值

@dataclass
class OutcomePricing:
    """一件产物的定价（按磨损分布）。"""

    skin: str
    probability: float
    listed_tier: WearQuality | None
    listed_price: float | None
    mass: dict[WearQuality, float] = field(default_factory=dict)
    tier_price: dict[WearQuality, float] = field(default_factory=dict)
    buy_num: int | None = None
    net_single: float = 0.0               # 配方站口径（那一档的价 × 概率，扣费后）
    net_wear: float | None = None         # 按分布分档取价（扣费后）
    range_source: str = ""
    note: str = ""

    @property
    def covered(self) -> bool:
        return self.net_wear is not None

    def mass_line(self) -> str:
        """`久经沙场 62% / 略有磨损 30%` —— 只列有质量的档位，多的在前。"""
        items = sorted(((q, m) for q, m in self.mass.items() if m >= MIN_MASS),
                       key=lambda kv: -kv[1])
        return " / ".join(f"{wear_quality_zh(_mid(q))} {m * 100:.0f}%" for q, m in items)


@dataclass
class WearPricing:
    """一份配方的产物端估值：**配方站口径** vs **按磨损分布口径**。"""

    outcomes: list[OutcomePricing]
    cost: float
    fee: float
    ev_single: float
    ev_wear: float
    covered_prob: float
    total_prob: float
    notes: list[str] = field(default_factory=list)

    @property
    def all_covered(self) -> bool:
        return self.total_prob > 0 and self.covered_prob >= self.total_prob - 1e-9

    @property
    def roi_single(self) -> float | None:
        return (self.ev_single / self.cost - 1) if self.cost > 0 else None

    @property
    def roi_wear(self) -> float | None:
        return (self.ev_wear / self.cost - 1) if self.cost > 0 else None

    def line(self) -> str:
        """界面上那一行（短、可直接 print）。"""
        if self.cost <= 0 or self.roi_single is None or self.roi_wear is None:
            return (f"按磨损分布重估：期望 ¥{self.ev_single:.2f} → ¥{self.ev_wear:.2f}")
        tail = "" if self.all_covered else f"　覆盖 {self.covered_prob * 100:.0f}%"
        return (f"按磨损分布重估：期望 ¥{self.ev_single:.2f} → ¥{self.ev_wear:.2f}"
                f"（ROI {self.roi_single * 100:+.1f}% → {self.roi_wear * 100:+.1f}%，"
                f"差 {self.ev_wear - self.ev_single:+.2f}）"
                f"{('　' + tail) if tail else ''}")


def _uncovered_mass(mass: dict[WearQuality, float],
                    tiers: dict[WearQuality, TierQuote]) -> list[WearQuality]:
    """有质量（≥ `MIN_MASS`）却没有价的档位。"""
    out: list[WearQuality] = []
    for q, m in mass.items():
        if m < MIN_MASS:
            continue
        quote = tiers.get(q)
        if quote is None or not quote.has_price:
            out.append(q)
    return out


def price_recipe(recipe: dict, index: TierIndex, *, fee: float = 0.0,
                 cost: float | None = None,
                 band_span: tuple[float, float] | None = None) -> WearPricing | None:
    """按磨损分布给一份配方的产物定价。算不了就返回 `None`（不硬凑）。

    `cost` 不传就用配方站给的成本；推荐详情里应当传**真实成本**，
    否则同一份配方会出现两个 ROI（这是以前踩过的坑）。

    `band_span` 是"买到的货在买入窗口里的相对位置分位区间"，默认从账本逐档位量；
    传 `(0.0, 1.0)` 就退回"整窗均匀"的旧口径（只用于交叉验证历史结论）。
    """
    inputs = recipe.get("inputs") or []
    outputs = recipe.get("outputs") or []
    if not inputs or not outputs:
        return None

    # ① 材料 → 归一化磨损的支撑区间（**按件展开**；缺区间就不算，§6.9）
    mats = input_uniforms(recipe, band_span=band_span)
    if mats is None:
        return None
    uniforms, _avg = mats

    keep = 1.0 - float(fee)
    trusted = trusted_ranges()

    # ② 产物按"皮肤 + 版本"分组：同一款皮肤的档位要一起看，才能按分布取价
    groups: dict[VariantKey, list[dict]] = {}
    for o in outputs:
        groups.setdefault(variant_key(str(o.get("cn") or o.get("name") or "")), []).append(o)

    priced: list[OutcomePricing] = []
    notes: list[str] = []
    for key, group in groups.items():
        prob = sum(float(o.get("probability") or 0.0) for o in group)
        if prob <= 0:
            continue
        # 皮肤整款区间：优先用我们校正过的可信区间，其次用配方站给的
        parts = core_parts(str(group[0].get("cn") or group[0].get("name") or ""))
        span = trusted.get((parts[0], parts[1]))
        if span is not None:
            lo, hi, src = float(span[0]), float(span[1]), "本地可信区间"
        else:
            los = [_num(o.get("min_float")) for o in group]
            his = [_num(o.get("max_float")) for o in group]
            nums = [v for v in los + his if v is not None]
            if len(nums) != len(los) + len(his):
                continue                      # 区间不全 → 这一件不算，不猜
            lo, hi, src = min(nums), max(nums), "配方站区间"
        if hi <= lo:
            continue

        fc = forecast_output_wear(uniforms, target_min=lo, target_max=hi)
        tiers = index.tiers(key)
        head = group[0]
        listed_tier = tier_of(str(head.get("cn") or head.get("name") or ""))
        listed_quote = tiers.get(listed_tier) if listed_tier else None
        net_single = sum(float(o.get("probability") or 0.0) * (_num(o.get("price")) or 0.0)
                         for o in group) * keep
        item = OutcomePricing(
            skin=str(head.get("cn") or head.get("name") or ""),
            probability=prob, listed_tier=listed_tier,
            listed_price=_num(head.get("price")),
            mass=dict(fc.quality_mass), range_source=src, net_single=net_single,
            buy_num=(listed_quote.buy_num if listed_quote is not None else None),
        )
        missing = _uncovered_mass(item.mass, tiers)
        if missing:
            names = "、".join(wear_quality_zh(_mid(q)) for q in missing)
            item.note = f"缺这几档的价：{names}"
            notes.append(f"{parts[1]}：{'、'.join(wear_quality_zh(_mid(q)) for q in missing)}"
                         f" 没有价 —— 这件退回配方站口径")
        else:
            # 有价就**全部计入**加权（连概率很小的档也算），但"缺价"只对
            # 质量 ≥ MIN_MASS 的档位报错——否则小概率档会把整件逼成"算不了"。
            # 只收质量大的会系统性低估收益，所以这里不再按 MIN_MASS 过滤。
            item.tier_price = {q: float(tiers[q].sell)          # type: ignore[arg-type]
                               for q in item.mass
                               if q in tiers and tiers[q].has_price}
            item.net_wear = prob * sum(item.mass[q] * p
                                       for q, p in item.tier_price.items()) * keep
        priced.append(item)

    if not priced:
        return None
    return WearPricing(
        outcomes=priced,
        cost=float(cost if cost is not None else recipe.get("cost") or 0.0),
        fee=float(fee),
        ev_single=sum(o.net_single for o in priced),
        ev_wear=sum(o.net_wear if o.net_wear is not None else o.net_single
                    for o in priced),
        covered_prob=sum(o.probability for o in priced if o.covered),
        total_prob=sum(o.probability for o in priced),
        notes=notes)


def _missing_variants(recipe: dict, index: TierIndex) -> list[VariantKey]:
    """这份配方里**手上还没档位价**的皮肤（要去补的那几款）。"""
    out: list[VariantKey] = []
    seen: set[VariantKey] = set()
    for o in recipe.get("outputs") or []:
        key = variant_key(str(o.get("cn") or o.get("name") or ""))
        if key in seen or index.has(key):
            continue
        seen.add(key)
        out.append(key)
    return out


def head_output(recipe: dict) -> dict | None:
    """配方里**期望贡献最大**的那一件产物（概率 × 配方站报价）。

    为什么单独拿出它：按磨损分布重估要按皮肤补档位价（每款 2 次调用）。
    一份配方 8~10 件产物全补要二十来秒；只补头号产物是 2 次调用、几秒内回来，
    而它通常占期望的一大半，也是详情页上"最脆弱的一件"。剩下的产物先用
    手上缓存，补不补由调用方决定。
    """
    outs = recipe.get("outputs") or []
    if not outs:
        return None
    return max(outs, key=lambda o: (float(o.get("probability") or 0.0)
                                    * float(o.get("price") or 0.0)))


def head_recipe(recipe: dict) -> dict | None:
    """把一份配方**裁到只剩头号产物**（材料不动），用于低成本重估。"""
    head = head_output(recipe)
    if head is None:
        return None
    return {**recipe, "outputs": [head]}


def wear_price_head(recipe: dict, *, token: str = "", fee: float = 0.0,
                    cost: float | None = None, live: bool = True,
                    log=None, live_timeout: float = 10.0) -> WearPricing | None:
    """只对**头号产物**做按磨损分布的重估（联网成本 = 2 次调用/份）。"""
    trimmed = head_recipe(recipe)
    if trimmed is None:
        return None
    return wear_price_recipe(trimmed, token=token, fee=fee, cost=cost, live=live,
                             log=log, live_timeout=live_timeout)


def missing_variants(recipe: dict, index: TierIndex) -> list[VariantKey]:
    """公开版：给"先补数再算"的调用方用（比如 `tools/wear_price.py`）。"""
    return _missing_variants(recipe, index)


def wear_price_recipe(recipe: dict, *, token: str = "", fee: float = 0.0,
                      cost: float | None = None, live: bool = False,
                      live_cache: Path | None = None, log=None,
                      live_timeout: float = 10.0,
                      live_interval: float = 1.2) -> WearPricing | None:
    """给一份配方做"按磨损分布"的定价（**旧脚本只经由这个门面调**）。

    `live=True` 时先看手上索引缺哪几款皮肤，再用 CSQAQ 补齐（每款皮肤 2 次调用，
    约 2.4 秒）。补到的档位表写进 `tmp/tier-index.json`，下次直接用。
    任何一步失败都**退回配方站口径**，不让 k 因为联网问题崩掉。
    """
    log = log or (lambda _m: None)
    index = load_index(live_cache=live_cache)
    if live:
        need = _missing_variants(recipe, index)
        if need:
            try:
                from adapters.csqaq import CsqaqClient

                # 超时给短一点：这一步是"顺手补数"，不能让界面等一个 40 秒的默认超时
                quotes = fetch_variants(
                    need, client=CsqaqClient(token or None, timeout=live_timeout,
                                             interval=live_interval), log=log)
                if quotes:
                    save_live(quotes, path=live_cache)
                    for q in quotes:
                        index.add(q)
            except Exception as e:                # noqa: BLE001 —— 没网也要能用
                log(f"    · 档位补数不可用（{type(e).__name__}），按手上数据算")
    return price_recipe(recipe, index, fee=fee, cost=cost)


__all__ = [
    "LIVE_CACHE",
    "MIN_MASS",
    "OutcomePricing",
    "TierIndex",
    "TierQuote",
    "WearPricing",
    "fetch_variants",
    "head_output",
    "head_recipe",
    "load_index",
    "missing_variants",
    "price_recipe",
    "save_live",
    "wear_price_head",
    "wear_price_recipe",
]
