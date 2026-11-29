#!/usr/bin/env python3
"""领域层的验收测试：三套枚举、概率、磨损、定价仲裁、评估。

这些测试是"炼金概率准确"这句话的证据。跑法：

    python -m unittest discover -s tests/cs2alchemy -v
"""

from __future__ import annotations

import base64
import math
import sys
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from adapters.base import PurchaseTarget, TargetKind   # noqa: E402
from catalog.pools import Pools, finish_key           # noqa: E402
from domain import contract as C                     # noqa: E402
from domain import evaluate as E                     # noqa: E402
from domain import pricing as P                      # noqa: E402
from domain import wear as W                         # noqa: E402
from domain.cylindrical import (                     # noqa: E402
    Point3D,
    PriceRadius,
    deoverlap,
    theta_of,
)
from domain.enums import (                           # noqa: E402
    ContractType,
    ItemKind,
    MaterialSource,
    PriceSource,
    Rarity,
    WearQuality,
    next_rarity,
    parse_kind,
    parse_rarity,
)
from domain.models import (                          # noqa: E402
    Contract,
    ItemDef,
    Material,
    Outcome,
    PricePoint,
)
from catalog import tier_index as TI                     # noqa: E402
from services import tier_prices as TP                   # noqa: E402
from services import smart                                                        # noqa: E402


def item(iid: int, rarity: Rarity, *, coll: int = 1, containers=None,
         mn: float = 0.0, mx: float = 1.0, kind: ItemKind = ItemKind.NORMAL,
         cn: str | None = None, typ: str | None = None,
         marked: bool | None = None) -> ItemDef:
    # 真实数据里，特殊物品的稀有度一律来自 `★` 标记（刀记成「隐秘」、
    # 手套记成「非凡」，但两者都映射成 ExceedinglyRare）——所以默认跟着稀有度走。
    if marked is None:
        marked = rarity is Rarity.EXCEEDINGLY_RARE
    return ItemDef(
        item_id=iid, market_hash_name=f"MK{iid}", cn_name=cn or f"物品{iid}",
        rarity=rarity, kind=kind, min_float=mn, max_float=mx,
        collection_id=coll,
        container_ids=tuple(containers if containers is not None else [coll]),
        item_type=typ, special_marked=marked)


def mat(i: ItemDef, *, wear=None, lo=0.0, hi=1.0, cost=1.0,
        source: MaterialSource = MaterialSource.MARKET) -> Material:
    return Material(item=i, wear=wear, bin_lo=lo, bin_hi=hi, cost=cost, source=source)


class FakePools:
    """`PoolIndex` 的假实现：测试不该依赖真实数据集。"""

    def __init__(self, pools=None, rare=None):
        self._pools = pools or {}          # (collection_id, Rarity) -> [ItemDef]
        self._rare = rare or {}            # container_id -> [ItemDef]

    def next_rarity_pool(self, collection_id, rarity):
        nxt = next_rarity(rarity)
        return tuple(self._pools.get((int(collection_id), nxt), ())) if nxt else ()

    def has_next(self, collection_id, rarity):
        return bool(self.next_rarity_pool(collection_id, rarity))

    def rare_pool(self, container_id):
        return tuple(self._rare.get(int(container_id), ()))

    def has_rare_pool(self, container_id):
        return bool(self.rare_pool(container_id))


class TestEnums(unittest.TestCase):
    def test_three_dimensions_are_separate(self):
        """稀有度 / 类型 / 磨损档位是三件不同的东西（§0 原则 1）。"""
        self.assertIsNot(Rarity, ItemKind)
        self.assertIsNot(Rarity, WearQuality)
        self.assertEqual(len(set(Rarity)), len(list(Rarity)))

    def test_ten_to_one_ladder(self):
        self.assertIs(next_rarity(Rarity.CONSUMER), Rarity.INDUSTRIAL)
        self.assertIs(next_rarity(Rarity.CLASSIFIED), Rarity.COVERT)
        # 隐秘级没有十合一的下一档（走五合一）
        self.assertIsNone(next_rarity(Rarity.COVERT))
        self.assertIsNone(next_rarity(Rarity.EXCEEDINGLY_RARE))

    def test_parse_accepts_long_and_short_chinese(self):
        """CSQAQ 的 rln 用短写法（受限/隐秘/非凡），底层定义用长写法。"""
        self.assertIs(parse_rarity("受限"), Rarity.RESTRICTED)
        self.assertIs(parse_rarity("受限级"), Rarity.RESTRICTED)
        self.assertIs(parse_rarity("隐秘"), Rarity.COVERT)
        self.assertIs(parse_rarity("非凡"), Rarity.EXCEEDINGLY_RARE)
        self.assertIs(parse_rarity("军规级"), Rarity.MIL_SPEC)
        self.assertIsNone(parse_rarity("不知道这是什么"))

    def test_parse_kind(self):
        self.assertIs(parse_kind("★ StatTrak™"), ItemKind.STATTRAK)
        self.assertIs(parse_kind("纪念品"), ItemKind.SOUVENIR)
        self.assertIs(parse_kind("普通"), ItemKind.NORMAL)
        self.assertIs(parse_kind("★"), ItemKind.NORMAL)


class TestWear(unittest.TestCase):
    def test_boundaries_exactly_as_defined(self):
        """§1.3：半开区间；0.07 精确等于属于 MW，不属于 FN。"""
        cases = [
            (0.0, WearQuality.FN), (0.0001, WearQuality.FN),
            (0.0699, WearQuality.FN), (0.069999, WearQuality.FN),
            (0.07, WearQuality.MW),                 # 边界：属于上一档
            (0.070001, WearQuality.MW),
            (0.149999, WearQuality.MW), (0.15, WearQuality.FT),
            (0.379999, WearQuality.FT), (0.38, WearQuality.WW),
            (0.449999, WearQuality.WW), (0.45, WearQuality.BS),
            (1.0, WearQuality.BS),
        ]
        for w, want in cases:
            with self.subTest(wear=w):
                self.assertIs(W.wear_quality(w), want)

    def test_normalize_and_divide_by_zero(self):
        self.assertAlmostEqual(W.normalize(0.5, 0.0, 1.0), 0.5)
        self.assertAlmostEqual(W.normalize(0.1, 0.0, 0.4), 0.25)
        # §6.9：maxWear == minWear 必须特判，不能除零
        self.assertEqual(W.normalize(0.3, 0.3, 0.3), 0.0)
        # 夹到 [0,1]
        self.assertEqual(W.normalize(-1.0, 0.0, 1.0), 0.0)
        self.assertEqual(W.normalize(9.0, 0.0, 1.0), 1.0)

    def test_avg_norm_divides_by_n(self):
        """§6：除以 n，不是乘以 n（早期图里的"+10"是笔误）。"""
        pairs = [(0.5, 0.0, 1.0)] * 10
        self.assertAlmostEqual(W.contract_avg_norm(pairs), 0.5)
        two = [(0.0, 0.0, 1.0), (1.0, 0.0, 1.0)]
        self.assertAlmostEqual(W.contract_avg_norm(two), 0.5)

    def test_project_wear(self):
        self.assertAlmostEqual(W.project_wear(0.5, 0.15, 0.38), 0.265)
        self.assertAlmostEqual(W.project_wear(0.0, 0.06, 0.08), 0.06)


class TestWearDistribution(unittest.TestCase):
    def test_degenerate_material_is_deterministic(self):
        """材料磨损已知（区间退化）→ 产物磨损就是确定值。"""
        u = [W.Uniform(0.5, 0.5)]
        d = W.avg_norm_distribution(u)
        self.assertAlmostEqual(d.mean(), 0.5)
        self.assertAlmostEqual(d.quantile(0.0), 0.5)
        self.assertAlmostEqual(d.quantile(1.0), 0.5)

    def test_mean_matches_uniform_midpoint(self):
        """10 件都买在 [0.15, 0.18] → avg_norm 的均值应为区间中点。"""
        uniforms = [W.Uniform(0.15, 0.18)] * 10
        d = W.avg_norm_distribution(uniforms)
        self.assertAlmostEqual(d.mean(), 0.165, places=3)
        self.assertLess(d.quantile(0.10), d.mean())
        self.assertGreater(d.quantile(0.90), d.mean())
        self.assertAlmostEqual(d.total(), 1.0, places=9)

    def test_forecast_quality_mass_sums_to_one(self):
        uniforms = [W.Uniform(0.15, 0.18)] * 10
        fc = W.forecast_output_wear(uniforms, target_min=0.0, target_max=1.0)
        self.assertAlmostEqual(sum(fc.quality_mass.values()), 1.0, places=9)
        # 磨损落在 [0.15,0.18] → 全部是 FT
        self.assertIs(fc.dominant, WearQuality.FT)
        self.assertAlmostEqual(fc.mass_of(WearQuality.FT), 1.0, places=9)
        self.assertGreaterEqual(fc.p10, 0.15 - 1e-9)
        self.assertLessEqual(fc.p90, 0.18 + 1e-9)

    def test_forecast_uses_output_item_range(self):
        """同一批材料，投影到不同区间 → 不同结果（分布来源之一）。"""
        uniforms = [W.Uniform(0.5, 0.5)] * 10
        narrow = W.forecast_output_wear(uniforms, target_min=0.06, target_max=0.08)
        wide = W.forecast_output_wear(uniforms, target_min=0.0, target_max=1.0)
        self.assertAlmostEqual(narrow.mean, 0.07, places=6)
        self.assertAlmostEqual(wide.mean, 0.5, places=6)

    def test_bins_to_uniforms(self):
        u = W.bins_to_uniforms([(0.15, 0.30, 0.0, 1.0)])
        self.assertAlmostEqual(u[0].lo, 0.15)
        self.assertAlmostEqual(u[0].hi, 0.30)
        # 物品自身区间是归一化的分母
        u2 = W.bins_to_uniforms([(0.15, 0.30, 0.0, 0.60)])
        self.assertAlmostEqual(u2[0].hi, 0.5)


class TestProbabilities(unittest.TestCase):
    def test_ten_to_one_weighted_by_material_count(self):
        """§3.2：按材料数量加权选收藏品，收藏品内均匀。"""
        mats = [mat(item(i, Rarity.CONSUMER, coll=1)) for i in range(1, 8)]      # 7 件
        mats += [mat(item(i, Rarity.CONSUMER, coll=2)) for i in range(20, 23)]   # 3 件
        pools = FakePools(pools={
            (1, Rarity.INDUSTRIAL): [item(101, Rarity.INDUSTRIAL), item(102, Rarity.INDUSTRIAL)],
            (2, Rarity.INDUSTRIAL): [item(201, Rarity.INDUSTRIAL)],
        })
        probs = C.ten_to_one_probabilities(mats, pools)
        self.assertEqual(len(mats), 10)
        self.assertAlmostEqual(probs[101], 0.35)
        self.assertAlmostEqual(probs[102], 0.35)
        self.assertAlmostEqual(probs[201], 0.30)
        self.assertAlmostEqual(sum(probs.values()), 1.0)

    def test_five_to_one_weighted_by_box(self):
        """§3.3：按箱子加权，箱子内均匀。"""
        knives = [item(i, Rarity.EXCEEDINGLY_RARE, coll=10, typ="匕首") for i in range(300, 304)]
        gloves = [item(i, Rarity.EXCEEDINGLY_RARE, coll=20, typ="手套") for i in range(400, 402)]
        mats = [mat(item(i, Rarity.COVERT, coll=10, containers=[10])) for i in range(1, 4)]
        mats += [mat(item(i, Rarity.COVERT, coll=20, containers=[20])) for i in range(5, 7)]
        pools = FakePools(rare={10: knives, 20: gloves})
        probs = C.five_to_one_probabilities(mats, pools)
        self.assertAlmostEqual(sum(probs.values()), 1.0)
        for k in knives:
            self.assertAlmostEqual(probs[k.item_id], 0.15)   # (3/5)/4
        for g in gloves:
            self.assertAlmostEqual(probs[g.item_id], 0.20)   # (2/5)/2

    def test_stat_trak_never_gloves(self):
        """§3.3 / §6.7：CS2 不存在 StatTrak 手套。"""
        knives = [item(i, Rarity.EXCEEDINGLY_RARE, coll=10, typ="匕首") for i in range(300, 303)]
        gloves = [item(400, Rarity.EXCEEDINGLY_RARE, coll=10, typ="手套")]
        mats = [mat(item(i, Rarity.COVERT, coll=10, containers=[10],
                         kind=ItemKind.STATTRAK)) for i in range(1, 6)]
        probs = C.five_to_one_probabilities(mats, FakePools(rare={10: knives + gloves}))
        self.assertNotIn(400, probs)
        self.assertAlmostEqual(sum(probs.values()), 1.0)
        for k in knives:
            self.assertAlmostEqual(probs[k.item_id], 1 / 3)

    def test_missing_pool_raises_not_guesses(self):
        """没有池数据时**报错**，绝不静默用别人的概率。"""
        mats = [mat(item(i, Rarity.CONSUMER, coll=99)) for i in range(10)]
        with self.assertRaises(ValueError):
            C.ten_to_one_probabilities(mats, FakePools())


class TestEligibility(unittest.TestCase):
    def _pools(self):
        return FakePools(pools={
            (1, Rarity.INDUSTRIAL): [item(101, Rarity.INDUSTRIAL)],
            (2, Rarity.INDUSTRIAL): [item(201, Rarity.INDUSTRIAL)],
        }, rare={10: [item(300, Rarity.EXCEEDINGLY_RARE, typ="匕首")]})

    def test_ok(self):
        mats = [mat(item(i, Rarity.CONSUMER, coll=1)) for i in range(1, 11)]
        res = C.eligibility(ContractType.TEN_TO_ONE, mats, self._pools())
        self.assertTrue(res.ok, res.reasons)

    def test_consumer_is_a_valid_input(self):
        """消费级是最低输入档，可以参与十合一（常见误解之一）。"""
        mats = [mat(item(i, Rarity.CONSUMER, coll=1)) for i in range(1, 11)]
        self.assertTrue(C.eligibility(ContractType.TEN_TO_ONE, mats, self._pools()).ok)

    def test_covet_cannot_do_ten_to_one(self):
        mats = [mat(item(i, Rarity.COVERT, coll=1)) for i in range(1, 11)]
        res = C.eligibility(ContractType.TEN_TO_ONE, mats, self._pools())
        self.assertFalse(res.ok)

    def test_contraband_rejected(self):
        mats = [mat(item(i, Rarity.CONSUMER, coll=1)) for i in range(1, 10)]
        mats.append(mat(item(99, Rarity.CONTRABAND, coll=1)))
        res = C.eligibility(ContractType.TEN_TO_ONE, mats, self._pools())
        self.assertFalse(res.ok)
        self.assertTrue(any("违禁" in r for r in res.reasons))

    def test_knife_cannot_be_input(self):
        mats = [mat(item(i, Rarity.CONSUMER, coll=1)) for i in range(1, 10)]
        mats.append(mat(item(98, Rarity.EXCEEDINGLY_RARE, coll=1)))
        res = C.eligibility(ContractType.TEN_TO_ONE, mats, self._pools())
        self.assertFalse(res.ok)

    def test_mixed_stattrak_rejected(self):
        mats = [mat(item(i, Rarity.CONSUMER, coll=1)) for i in range(1, 10)]
        mats.append(mat(item(97, Rarity.CONSUMER, coll=1, kind=ItemKind.STATTRAK)))
        res = C.eligibility(ContractType.TEN_TO_ONE, mats, self._pools())
        self.assertFalse(res.ok)
        self.assertTrue(any("暗金" in r for r in res.reasons))

    def test_souvenir_may_mix_in_ten_to_one(self):
        """纪念品可与普通混合（产物一律普通）—— 不是错误。"""
        mats = [mat(item(i, Rarity.CONSUMER, coll=1)) for i in range(1, 6)]
        mats += [mat(item(i, Rarity.CONSUMER, coll=1, kind=ItemKind.SOUVENIR))
                 for i in range(6, 11)]
        self.assertTrue(C.eligibility(ContractType.TEN_TO_ONE, mats, self._pools()).ok)

    def test_trade_protected_rejected(self):
        mats = [mat(item(i, Rarity.CONSUMER, coll=1)) for i in range(1, 10)]
        m = mat(item(96, Rarity.CONSUMER, coll=1))
        m.trade_protected = True
        mats.append(m)
        res = C.eligibility(ContractType.TEN_TO_ONE, mats, self._pools())
        self.assertFalse(res.ok)
        self.assertTrue(any("交易保护" in r for r in res.reasons))

    def test_cross_collection_allowed(self):
        """十合一不要求同一收藏品（只要每个收藏品都有下一档）。"""
        mats = [mat(item(i, Rarity.CONSUMER, coll=1)) for i in range(1, 8)]
        mats += [mat(item(i, Rarity.CONSUMER, coll=2)) for i in range(20, 23)]
        self.assertTrue(C.eligibility(ContractType.TEN_TO_ONE, mats, self._pools()).ok)


class TestBuildOutcomes(unittest.TestCase):
    def test_probabilities_and_wear_together(self):
        mats = [mat(item(i, Rarity.CONSUMER, coll=1), lo=0.15, hi=0.18)
                for i in range(1, 11)]
        outs = [item(101, Rarity.INDUSTRIAL, mn=0.10, mx=0.70),
                item(102, Rarity.INDUSTRIAL, mn=0.10, mx=0.70)]
        pools = FakePools(pools={(1, Rarity.INDUSTRIAL): outs})
        contract = Contract(ContractType.TEN_TO_ONE, mats)
        res = C.build_outcomes(contract, pools)
        self.assertAlmostEqual(sum(o.probability for o in res), 1.0)
        for o in res:
            self.assertAlmostEqual(o.probability, 0.5)
            self.assertIsNotNone(o.wear_mean)
            self.assertAlmostEqual(sum(o.quality_mass.values()), 1.0, places=9)
            # 产物磨损 ≠ 材料磨损：先把材料磨损归一化再平均，然后投影到
            # **目标物品自己**的区间。材料区间 [0.15,0.18]（物品区间 [0,1]）
            # → 归一化 [0.15,0.18] → 投影到 [0.10,0.70] 得 [0.19,0.208]。
            lo = 0.10 + 0.15 * (0.70 - 0.10)
            hi = 0.10 + 0.18 * (0.70 - 0.10)
            self.assertGreaterEqual(o.wear_mean, lo - 1e-6)
            self.assertLessEqual(o.wear_mean, hi + 1e-6)
            self.assertAlmostEqual(o.wear_mean, (lo + hi) / 2, places=3)

    def test_kind_propagation(self):
        base = [mat(item(i, Rarity.CONSUMER, coll=1)) for i in range(1, 11)]
        self.assertIs(C.propagate_kind(Contract(ContractType.TEN_TO_ONE, base)),
                      ItemKind.NORMAL)
        st = [mat(item(i, Rarity.CONSUMER, coll=1, kind=ItemKind.STATTRAK))
              for i in range(1, 11)]
        self.assertIs(C.propagate_kind(Contract(ContractType.TEN_TO_ONE, st)),
                      ItemKind.STATTRAK)
        mixed = [mat(item(i, Rarity.CONSUMER, coll=1)) for i in range(1, 6)]
        mixed += [mat(item(i, Rarity.CONSUMER, coll=1, kind=ItemKind.SOUVENIR))
                  for i in range(6, 11)]
        # 纪念品属性在汰换后消失 → 产物普通
        self.assertIs(C.propagate_kind(Contract(ContractType.TEN_TO_ONE, mixed)),
                      ItemKind.NORMAL)

    def test_crosscheck_flags_disagreement(self):
        local = {101: 0.5, 102: 0.5}
        names = {101: "A", 102: "B"}
        agree = C.crosscheck_probabilities(local, {"A": 0.5, "B": 0.5}, names)
        self.assertTrue(agree.agrees)
        disagree = C.crosscheck_probabilities(local, {"A": 0.9, "B": 0.1}, names)
        self.assertFalse(disagree.agrees)
        self.assertAlmostEqual(disagree.max_abs_diff, 0.4)


class TestPricing(unittest.TestCase):
    def _pp(self, source, amount, **kw):
        return PricePoint(source=source, amount=amount, **kw)

    def test_steam_is_discounted(self):
        book = P.PriceBook()
        book.add(1, self._pp(PriceSource.STEAM, 100.0))
        c = book.choose(1)
        self.assertIsNotNone(c)
        self.assertAlmostEqual(c.effective, 85.0)

    def test_buff_wins_when_gap_over_25pct(self):
        """§2.1：Steam 与 BUFF 价差超过 25% 时以 BUFF 为准。"""
        book = P.PriceBook()
        book.add(1, self._pp(PriceSource.BUFF, 100.0))
        book.add(1, self._pp(PriceSource.STEAM, 200.0))   # 折算 170，差 70%
        c = book.choose(1)
        self.assertIs(c.source, PriceSource.BUFF)
        self.assertAlmostEqual(c.effective, 100.0)
        self.assertTrue(any("25%" in n for n in c.notes))

    def test_buff_wins_even_when_gap_small(self):
        book = P.PriceBook()
        book.add(1, self._pp(PriceSource.BUFF, 100.0))
        book.add(1, self._pp(PriceSource.STEAM, 110.0))   # 折算 93.5，差 6.5%
        c = book.choose(1)
        self.assertIs(c.source, PriceSource.BUFF)

    def test_tier_aggregate_is_flagged(self):
        """整档聚合价必须能被下游看见（`wear_lo`/`wear_hi` 为空）。"""
        pt = self._pp(PriceSource.BUFF, 50.0)
        self.assertTrue(pt.is_tier_aggregate)
        c = P.arbitrate([pt])
        self.assertTrue(c.is_tier_aggregate)
        self.assertTrue(any("整档" in n for n in c.notes))

    def test_layered_valuation_by_wear_quality(self):
        """按磨损分布在各档位价上加权 —— 这是"整档价当区间价用"的修复。"""
        book = P.PriceBook()
        book.add(1, self._pp(PriceSource.BUFF, 100.0, wear_quality=WearQuality.FN))
        book.add(1, self._pp(PriceSource.BUFF, 20.0, wear_quality=WearQuality.WW))
        out = Outcome(item=item(1, Rarity.INDUSTRIAL), probability=1.0,
                      quality_mass={WearQuality.FN: 0.5, WearQuality.WW: 0.5})
        v = P.value_outcome(out, book, fee_rate=0.0)
        self.assertAlmostEqual(v.net, 60.0)
        self.assertTrue(v.is_precise)

    def test_missing_price_returns_none_not_a_guess(self):
        out = Outcome(item=item(1, Rarity.INDUSTRIAL), probability=1.0,
                      quality_mass={WearQuality.FN: 1.0})
        v = P.value_outcome(out, P.PriceBook())
        self.assertIsNone(v.net)

    def test_aggregate_fallback_is_visible(self):
        book = P.PriceBook()
        book.add(1, self._pp(PriceSource.BUFF, 30.0))     # 只有整档价
        out = Outcome(item=item(1, Rarity.INDUSTRIAL), probability=1.0,
                      quality_mass={WearQuality.FN: 0.4, WearQuality.FT: 0.6})
        v = P.value_outcome(out, book)
        self.assertAlmostEqual(v.net, 30.0)
        self.assertAlmostEqual(v.aggregate_share, 1.0)
        self.assertFalse(v.is_precise)


class TestEvaluate(unittest.TestCase):
    def _setup(self, *, special=False, dirty=True):
        target = [item(101, Rarity.INDUSTRIAL, mn=0.10, mx=0.70),
                  item(102, Rarity.INDUSTRIAL, mn=0.10, mx=0.70)]
        pools = FakePools(pools={(1, Rarity.INDUSTRIAL): target})
        mats = [mat(item(i, Rarity.CONSUMER, coll=1), lo=0.15, hi=0.18, cost=0.1,
                    source=MaterialSource.MARKET if dirty
                    else MaterialSource.INVENTORY) for i in range(1, 11)]
        book = P.PriceBook()
        book.add(101, PricePoint(source=PriceSource.BUFF, amount=1.0))
        book.add(102, PricePoint(source=PriceSource.BUFF, amount=1.0))
        return Contract(ContractType.TEN_TO_ONE, mats), pools, book

    def test_cost_and_fields(self):
        contract, pools, book = self._setup()
        # 项目默认手续费为 0；这条同时钉住“显式传入 0.025 时仍会扣费”。
        self.assertAlmostEqual(contract.fee_rate, 0.0)
        contract.fee_rate = 0.025
        ev = E.evaluate(contract, pools, book, horizon=E.Horizon(sell_days=0.5))
        self.assertAlmostEqual(ev.cost, 1.0)
        self.assertAlmostEqual(ev.expected, 1.0 * 0.975, places=6)
        self.assertIsNotNone(ev.roi_annual)
        self.assertTrue(ev.is_complete)

    def test_dirty_materials_add_seven_day_cooldown(self):
        dirty, pools, book = self._setup(dirty=True)
        clean, _p, _b = self._setup(dirty=False)
        ev_dirty = E.evaluate(dirty, pools, book)
        ev_clean = E.evaluate(clean, pools, book)
        self.assertAlmostEqual(E.output_cooldown_days(dirty), 7.0)
        self.assertAlmostEqual(E.output_cooldown_days(clean), 0.0)
        self.assertGreater(ev_dirty.total_days, ev_clean.total_days)
        # 钱压得更久 → 年化更低（这就是 §5.5 的时间项）
        self.assertLess(ev_dirty.roi_annual, ev_clean.roi_annual)

    def test_five_to_one_cooldown_is_seven_days(self):
        mats = [mat(item(i, Rarity.COVERT, coll=10, containers=[10]))
                for i in range(1, 6)]
        c = Contract(ContractType.FIVE_TO_ONE, mats)
        self.assertAlmostEqual(E.output_cooldown_days(c), 7.0)

    def test_knife_reuse_value_is_zero(self):
        """§5.4：刀/手套是终端产物，复用性为 0。"""
        pools = FakePools(rare={10: [item(300, Rarity.EXCEEDINGLY_RARE, typ="匕首")]})
        book = P.PriceBook()
        book.add(300, PricePoint(source=PriceSource.BUFF, amount=500.0))
        out = Outcome(item=item(300, Rarity.EXCEEDINGLY_RARE, coll=10, typ="匕首"),
                      probability=1.0)
        self.assertEqual(E.reuse_value(out, book, pools), 0.0)

    def test_contraband_reuse_value_is_zero(self):
        pools = FakePools()
        book = P.PriceBook()
        book.add(9, PricePoint(source=PriceSource.BUFF, amount=10.0))
        out = Outcome(item=item(9, Rarity.CONTRABAND), probability=1.0)
        self.assertEqual(E.reuse_value(out, book, pools), 0.0)

    def test_reuse_value_equals_buy_cost_when_reusable(self):
        pools = FakePools(pools={(1, Rarity.MIL_SPEC): [item(500, Rarity.MIL_SPEC)]})
        book = P.PriceBook()
        book.add(400, PricePoint(source=PriceSource.BUFF, amount=2.5))
        out = Outcome(item=item(400, Rarity.RESTRICTED, coll=1), probability=1.0)
        self.assertAlmostEqual(E.reuse_value(out, book, pools), 2.5)

    def test_unpriced_outcome_blocks_completeness(self):
        contract, pools, _book = self._setup()
        ev = E.evaluate(contract, pools, P.PriceBook())
        self.assertFalse(ev.is_complete)
        self.assertEqual(len(ev.unpriced), 2)

    def test_best_recipe_prefers_higher_reuse_on_tie(self):
        """§5.7 第 3 条：同分时复用回收率更高者更优。"""
        contract, pools, book = self._setup()
        ev = E.evaluate(contract, pools, book)
        ev2 = E.Evaluation(
            cost=ev.cost, effective_cost=ev.effective_cost, expected=ev.expected,
            effective_expected=ev.effective_expected, sigma=ev.sigma,
            reuse_rate=ev.reuse_rate + 0.2, roi_eff=ev.roi_eff,
            total_days=ev.total_days, roi_annual=ev.roi_annual, score=ev.score,
            break_even=ev.break_even, drawdown=ev.drawdown)
        pick = E.best_recipe([("a", ev), ("b", ev2)])
        self.assertIsNotNone(pick)
        self.assertEqual(pick[0], "b")

    def test_best_recipe_skips_unpriced_and_losers(self):
        contract, pools, _book = self._setup()
        ev = E.evaluate(contract, pools, P.PriceBook())
        self.assertIsNone(E.best_recipe([("a", ev)]))


class TestWeightFitting(unittest.TestCase):
    def test_needs_enough_samples(self):
        fit = E.fit_weights([((0.1, 0.1, 0.1, 0.1), 0.1)] * 4)
        self.assertIsNone(fit.objective)
        self.assertEqual(fit.weights, E.DEFAULT_WEIGHTS)
        self.assertIn("样本不足", fit.note)

    def test_recovers_that_roi_annual_matters(self):
        """实际收益真的由年化 ROI 驱动时，拟合应把权重压向 w1。"""
        samples = []
        for i in range(20):
            roi = (i - 10) / 20.0
            samples.append(((roi, 0.0, 0.0, 0.0), roi * 3.0))
        fit = E.fit_weights(samples, shrink=0.0)
        self.assertIsNotNone(fit.objective)
        self.assertGreater(fit.objective, 0.9)
        self.assertGreater(fit.weights.w1, fit.weights.w2)

    def test_spearman_and_pearson(self):
        xs = [1.0, 2.0, 3.0, 4.0, 5.0]
        self.assertAlmostEqual(E.pearson(xs, xs), 1.0, places=9)
        self.assertAlmostEqual(E.spearman([1.0, 2.0, 3.0], [10.0, 20.0, 30.0]),
                               1.0, places=9)
        self.assertIsNone(E.pearson([1.0], [1.0]))


class TestReuseChain(unittest.TestCase):
    def test_reuse_chain_iterates_and_reports(self):
        """§5.8：失败产物被复用时会形成下一轮的输入分布。"""
        # 沿阶梯各一档一个物品：材料是 X 档时，产出是 X+1 档
        by_target = {
            (1, Rarity.MIL_SPEC): [item(101, Rarity.MIL_SPEC, mn=0.10, mx=0.70)],
            (1, Rarity.RESTRICTED): [item(102, Rarity.RESTRICTED, mn=0.10, mx=0.70)],
            (1, Rarity.CLASSIFIED): [item(103, Rarity.CLASSIFIED, mn=0.10, mx=0.70)],
            (1, Rarity.COVERT): [item(104, Rarity.COVERT, mn=0.10, mx=0.70)],
        }
        pools = FakePools(pools=by_target)
        book = P.PriceBook()
        for iid in (101, 102, 103, 104):
            # 买价 = 卖价 → 复用（省下买价）总是比卖出（扣费后少一点）更划算
            book.add(iid, PricePoint(source=PriceSource.BUFF, amount=1.0))

        def make_contract(recycled, _wear):
            # 其余 9 个槽位现买，且必须与复用件同稀有度（否则合同不成立）
            same = [mat(item(9000 + i, recycled.rarity, coll=1), lo=0.15, hi=0.18,
                        cost=0.1) for i in range(9)]
            used = same + [mat(recycled, lo=0.15, hi=0.18, cost=0.0)]
            return Contract(ContractType.TEN_TO_ONE, used)

        start = item(100, Rarity.INDUSTRIAL, coll=1)
        # 这条链路靠“卖出要扣费、复用不扣费”成立；项目默认费率为 0，
        # 所以这里显式传入 0.025 来验证复用机制本身。
        res = E.reuse_chain(start, make_contract, pools, book, rounds=6, fee_rate=0.025)
        self.assertGreater(len(res.rounds), 1)
        self.assertGreater(res.total_cost, 0.0)
        self.assertIsNotNone(res.roi)
        # 复用比卖掉划算 → 每一轮都有被留下的产物
        self.assertGreater(res.rounds[0].reuse_mass, 0.0)

    def test_reuse_chain_can_end_with_no_reuse(self):
        """把复用门槛抬到不可能满足时，产物全部卖出，链自然终止。"""
        pools = FakePools(pools={
            (1, Rarity.MIL_SPEC): [item(101, Rarity.MIL_SPEC, mn=0.1, mx=0.7)]})
        book = P.PriceBook()
        book.add(101, PricePoint(source=PriceSource.BUFF, amount=1.0))

        def make_contract(recycled, _wear):
            same = [mat(item(9000 + i, recycled.rarity, coll=1), cost=0.1)
                    for i in range(9)]
            return Contract(ContractType.TEN_TO_ONE,
                            same + [mat(recycled, cost=0.0)])

        res = E.reuse_chain(item(100, Rarity.INDUSTRIAL, coll=1), make_contract,
                            pools, book, rounds=4, reuse_margin=10.0)
        self.assertEqual(res.rounds[0].reuse_mass, 0.0)
        self.assertGreater(res.total_revenue, 0.0)
        self.assertEqual(len(res.rounds), 1)


class TestPools(unittest.TestCase):
    """池索引：十合一的 n_c 与五合一的 contains_rare（底层定义 §6.3）。"""

    def _items(self):
        return [
            item(1, Rarity.CONSUMER, coll=10, containers=[10]),
            item(2, Rarity.INDUSTRIAL, coll=10, containers=[10]),
            item(3, Rarity.COVERT, coll=10, containers=[10]),
            item(4, Rarity.EXCEEDINGLY_RARE, coll=10, containers=[10], typ="匕首"),
        ]

    def test_next_rarity_pool_direction(self):
        pools = Pools.from_items(self._items())
        # 参数是**材料**稀有度，返回的是它的下一档池
        self.assertEqual([i.item_id for i in pools.next_rarity_pool(10, Rarity.CONSUMER)], [2])
        self.assertTrue(pools.has_next(10, Rarity.CONSUMER))
        # 隐秘级没有十合一的下一档（要走五合一）
        self.assertFalse(pools.has_next(10, Rarity.COVERT))

    def test_rare_pool(self):
        pools = Pools.from_items(self._items())
        self.assertEqual([i.item_id for i in pools.rare_pool(10)], [4])
        self.assertTrue(pools.has_rare_pool(10))
        self.assertEqual(pools.containers_with_rare_pool(), [10])
        self.assertEqual(pools.summary()["containers_with_rare_pool"], 1)

    def test_multi_container_membership(self):
        """同一件物品可能挂在多个收藏品/武器箱下（刀、手套尤其如此）。"""
        x = item(7, Rarity.MIL_SPEC, coll=1, containers=[1, 2])
        pools = Pools.from_items([x])
        self.assertEqual([i.item_id for i in pools.pool(1, Rarity.MIL_SPEC)], [7])
        self.assertEqual([i.item_id for i in pools.pool(2, Rarity.MIL_SPEC)], [7])
        self.assertEqual(pools.size, 1)

    def test_unknown_container_is_empty_not_an_error(self):
        pools = Pools.from_items(self._items())
        self.assertEqual(pools.pool(999, Rarity.COVERT), ())
        self.assertFalse(pools.has_next(999, Rarity.CONSUMER))

    def test_pool_counts_skins_not_wear_variants(self):
        """**关键**：`n_c` 数的是皮肤，不是磨损档位变体。

        实测依据：`The Ascent Collection` 真实 n_c = 9，而按变体计数是 45（= 9×5 档位）。
        一件皮肤只占一个名额。
        """
        items = [
            item(1, Rarity.CONSUMER, coll=10, containers=[10]) for _ in range(1)
        ] + [
            # 同一款皮肤（名字去掉档位后一样）的 5 个档位变体
            item(100 + i, Rarity.INDUSTRIAL, coll=10, containers=[10],
                 cn=f"MAC-10 | 风暴迷彩 ({tier})")
            for i, tier in enumerate(("崭新出厂", "略有磨损", "久经沙场",
                                      "破损不堪", "战痕累累"))
        ]
        pools = Pools.from_items(items)
        raw = pools.pool(10, Rarity.INDUSTRIAL)
        self.assertEqual(len(raw), 5)                      # 原始桶里是 5 个变体
        deduped = pools.next_rarity_pool(10, Rarity.CONSUMER)
        self.assertEqual(len(deduped), 1)                  # 池里只有 1 款皮肤
        self.assertEqual(finish_key(deduped[0]), "MAC-10 | 风暴迷彩")

    def test_rare_pool_counts_knives_not_variants(self):
        items = [
            item(200 + i, Rarity.EXCEEDINGLY_RARE, coll=10, containers=[10],
                 typ="匕首", cn=f"爪子刀（★） | 深红之网 ({tier})")
            for i, tier in enumerate(("崭新出厂", "略有磨损", "久经沙场"))
        ]
        pools = Pools.from_items(items)
        self.assertEqual(len(pools.rare_pool(10)), 1)


class TestCylindrical(unittest.TestCase):
    def test_theta_uses_global_wear(self):
        self.assertAlmostEqual(theta_of(0.0), 0.0)
        self.assertLess(theta_of(1.0), 2 * math.pi)      # 留了缺口
        self.assertGreater(theta_of(0.5), 0.0)

    def test_price_radius_is_monotone_and_bounded(self):
        pr = PriceRadius(r_min=1.0, r_max=6.0).fit([1, 2, 3, 4, 5, 1000])
        vals = [pr.map(v) for v in (1, 3, 5, 1000)]
        self.assertEqual(vals, sorted(vals))
        for v in vals:
            self.assertGreaterEqual(v, 1.0)
            self.assertLessEqual(v, 6.0)
        # 分位数映射对异常值稳健：1000 不会把其他点压成 0
        self.assertGreater(pr.map(3), 1.0)

    def test_deoverlap_is_deterministic(self):
        """TODO 1 的最终解必须是确定性的（同一输入 → 同一张图）。"""
        pts = [Point3D(f"k{i}", 1.0, 0.5, 2.0) for i in range(5)]
        a = deoverlap(pts)
        b = deoverlap(pts)
        self.assertEqual([(p.theta, p.r) for p in a], [(p.theta, p.r) for p in b])
        # 第一个点不动，其余被推开
        self.assertAlmostEqual(a[0].theta, 0.5)
        self.assertNotAlmostEqual(a[1].theta, a[0].theta)
        self.assertGreater(a[1].r, a[0].r)

    def test_deoverlap_keeps_distinct_points_untouched(self):
        pts = [Point3D("a", 1.0, 0.1, 1.0), Point3D("b", 1.0, 2.0, 5.0)]
        out = deoverlap(pts)
        self.assertAlmostEqual(out[0].theta, 0.1)
        self.assertAlmostEqual(out[1].theta, 2.0)


class TestCatalogRowMapping(unittest.TestCase):
    """跨源字段映射：把 CSQAQ 的行变成领域对象时最容易搞错的地方。"""

    def test_knife_row_becomes_terminator_rarity(self):
        """刀在 CSQAQ 里记成「隐秘」，但类别是 `★` → 必须映射成特殊物品。

        真实数据里 428 种刀都是这么标的。若按稀有度映射，刀会变成
        "普通的隐秘级武器"，于是被允许当材料（§1.4 明确禁止）。
        """
        row = {"item_id": 7, "cn_name": "爪子刀（★） | 噩梦之夜", "rarity": "隐秘",
               "quality": "★", "min_float": None, "max_float": None,
               "containers": [1, 2]}
        it = ItemDef.from_catalog_row(row)
        self.assertIsNotNone(it)
        self.assertIs(it.rarity, Rarity.EXCEEDINGLY_RARE)
        self.assertTrue(it.is_special)
        self.assertTrue(it.is_knife_like)
        self.assertFalse(it.can_be_material)
        self.assertEqual(it.container_ids, (1, 2))

    def test_glove_row_is_special_but_not_knife(self):
        row = {"item_id": 8, "cn_name": "运动手套（★） | 迈阿密风云", "rarity": "非凡",
               "quality": "★", "containers": [2]}
        it = ItemDef.from_catalog_row(row)
        self.assertIsNotNone(it)
        self.assertTrue(it.is_special)
        self.assertTrue(it.is_glove)
        self.assertFalse(it.is_knife_like)

    def test_gold_sticker_is_not_a_terminator(self):
        """金色印花也是「非凡」，但不是刀/手套 —— 不许进五合一的池。"""
        row = {"item_id": 9, "cn_name": "印花 | AdreN（金色）", "rarity": "非凡",
               "quality": "普通", "containers": [90]}
        it = ItemDef.from_catalog_row(row)
        self.assertIsNotNone(it)
        # 稀有度确实也是「非凡」，但它不是刀/手套 —— 这两件事必须分开
        self.assertFalse(it.is_knife_like)
        self.assertFalse(it.is_glove)
        self.assertFalse(it.special_marked)
        self.assertFalse(it.can_be_material)     # 印花本来也不能当材料
        self.assertEqual(Pools.from_items([it]).rare_pool(90), ())

    def test_stattrak_knife_is_knife_like(self):
        row = {"item_id": 10, "cn_name": "爪子刀（★） | 多普勒 (崭新出厂)",
               "rarity": "隐秘", "quality": "★ StatTrak™", "containers": [1]}
        it = ItemDef.from_catalog_row(row)
        self.assertIsNotNone(it)
        self.assertTrue(it.is_special)
        self.assertIs(it.kind, ItemKind.STATTRAK)
        self.assertTrue(it.is_knife_like)      # StatTrak 产物只能是刀，不能是手套

    def test_unknown_rarity_is_skipped_not_guessed(self):
        """认不出的稀有度（高级 / 卓越 / 奇异 …）→ 返回 None，由调用方记进 skipped。"""
        self.assertIsNone(ItemDef.from_catalog_row(
            {"item_id": 11, "cn_name": "印花 | 某某", "rarity": "卓越",
             "quality": "普通", "containers": [90]}))


from tools._impl.check_probability_model import check_recipe  # noqa: E402


def recipe(rid: int, inputs, outputs, size: int = 10) -> dict:
    """合成一份 cs2up 结构的配方，用来离线校验 `check_recipe`。"""
    return {
        "_id": rid, "recipe": f"配方{rid}", "contract_size": size,
        "inputs": [{"collection": c, "count": k} for c, k in inputs],
        "outputs": [{"collection": c, "probability": p} for c, p in outputs],
    }


from store.ledger_md import (                              # noqa: E402
    read_purchase_list,
    split_wear_suffix,
)
from tools.validate_wear_formula import (            # noqa: E402
    avg_norm,
    predict_output_wear,
)

ROOT = Path(__file__).resolve().parents[2]


def real_list(stem_part: str):
    """在 lists/ 里找一份真实清单；开源仓库/CI 没有 lists/ 时返回 None。

    为什么不写死文件名：清单**填齐之后会被改名**（`…_38445.md` → `…x38445.md`，
    见 `src/store/ledger.py` 的 `normalize_names`），写死路径的测试会在某天突然全红。
    这类用例读的是作者本地账本，缺失时由 `unittest.skipUnless` 跳过，不能拖垮 CI。
    """
    hits = sorted((ROOT / "lists").glob(f"buy_list_*{stem_part}*.md"))
    return hits[0] if hits else None


@unittest.skipUnless(real_list("38445"), "需要作者本地 lists/ 清单")
class TestLedgerMarkdown(unittest.TestCase):
    """读采购清单：连每件材料的磨损一起读出来（校验磨损公式的前提）。"""

    LIST = real_list("38445")

    def test_reads_materials_with_per_unit_wear(self):
        pl = read_purchase_list(self.LIST)
        self.assertEqual(pl.detail_id, 38445)
        self.assertEqual(pl.generated_at, "2026-10-04 11:34")
        self.assertAlmostEqual(pl.claimed_cost, 4.56)
        self.assertAlmostEqual(pl.total, 7.89)
        self.assertIn("2021 Mirage", pl.title)
        # 待填项的**性质**（不钉死"此刻填没填"）：这份清单是活文件，
        # 我随时会回填，填了之后还会被改名（`_38445` → `x38445`）。
        # 要么两样都空，要么两样都有——只填一样就是格式出问题了。
        if pl.output or pl.sold is not None:
            self.assertTrue(pl.output, "填了售出就该有产出名")
            self.assertIsNotNone(pl.sold, "填了产出就该有售出金额")
            self.assertTrue(pl.filled)
        else:
            self.assertFalse(pl.filled)

        # 2 条材料、共 10 件，而且每件的磨损都读到了
        self.assertEqual(len(pl.materials), 2)
        self.assertEqual(pl.material_count, 10)
        aug = pl.materials[0]
        self.assertEqual(aug.cn, "AUG | 特种兵连 (崭新出厂)")
        self.assertEqual([r.wear for r in aug.rows], [0.0315760188, 0.0379694439])
        self.assertAlmostEqual(aug.cost, 0.40, places=2)
        mac = pl.materials[1]
        self.assertEqual(len(mac.rows), 8)
        self.assertEqual(mac.want, 8)
        self.assertEqual(mac.got, 8)
        self.assertEqual(mac.seen_in_range, 10)
        self.assertAlmostEqual(min(mac.wears), 0.0703832209)
        self.assertAlmostEqual(max(mac.wears), 0.0790099651)

    def test_all_rows_are_accounted_for(self):
        pl = read_purchase_list(self.LIST)
        self.assertEqual(len(pl.all_rows()), 10)
        # 价格也要读到（合计能对上清单里的"实付"）
        self.assertAlmostEqual(sum(r.price for _cn, r in pl.all_rows()), 7.89, places=2)

    def test_split_wear_suffix(self):
        self.assertEqual(split_wear_suffix("MP9 | 沙漠虚线 (久经沙场)"),
                         ("MP9 | 沙漠虚线", "久经沙场"))
        self.assertEqual(split_wear_suffix("MAC-10（纪念品） | 赭色大马士革 (略有磨损)"),
                         ("MAC-10（纪念品） | 赭色大马士革", "略有磨损"))
        self.assertEqual(split_wear_suffix("没有档位后缀"), ("没有档位后缀", ""))


class TestWearFormulaMath(unittest.TestCase):
    """磨损投影的计算本体：整款区间 vs 档位区间，差别到底多大。"""

    def test_avg_norm_divides_by_n(self):
        # 两件材料，归一化后分别是 0 和 1 → 平均 0.5
        self.assertAlmostEqual(
            avg_norm([0.0, 1.0], [(0.0, 1.0), (0.0, 1.0)]), 0.5)

    def test_missing_range_is_none_not_a_guess(self):
        self.assertIsNone(avg_norm([0.5, 0.5], [(0.0, 1.0), None]))
        self.assertIsNone(avg_norm([], []))
        self.assertIsNone(avg_norm([0.5], [(0.0, 1.0), (0.0, 1.0)]))  # 长度不匹配

    def test_normalization_uses_the_given_range(self):
        # 同一件磨损 0.20：
        #   整款区间 [0.00, 0.80] → 0.25
        #   档位区间 [0.15, 0.38] → 0.21739...
        # 两种理解差 3.3 个百分点，落到产物上就是可观测的差别 ——
        # 所以必须用实测产出判定哪一种才是真规则。
        finish = avg_norm([0.20], [(0.00, 0.80)])
        tier = avg_norm([0.20], [(0.15, 0.38)])
        self.assertAlmostEqual(finish, 0.25)
        self.assertAlmostEqual(tier, 0.05 / 0.23)
        self.assertGreater(finish - tier, 0.03)

    def test_predict_output_wear(self):
        self.assertAlmostEqual(predict_output_wear(0.5, (0.10, 0.70)), 0.40)
        self.assertAlmostEqual(predict_output_wear(0.0, (0.10, 0.70)), 0.10)
        self.assertIsNone(predict_output_wear(None, (0.10, 0.70)))
        self.assertIsNone(predict_output_wear(0.5, None))
from store.db import open_ledger                      # noqa: E402
from tools.evaluate_recipe import pair_probabilities   # noqa: E402


class TestLocalEvalService(unittest.TestCase):
    """门面（阶段 4）：本地概率对**自动流水线**可用，且算不全时如实标明。

    它的关键约束是"零额外网络开销"——只用已落盘的跨源映射与池索引，
    所以自动筛选一轮不会因为接本地模型而多花时间。
    """

    def _pools(self):
        ds = load_dataset()
        return Pools.from_items(ds.items)

    def test_local_probabilities_for_a_mapped_collection(self):
        from services import evaluate_recipe

        pools = self._pools()
        pool = pools.next_rarity_pool(480, Rarity.CONSUMER)      # Ascent（已映射）
        self.assertTrue(pool, "Ascent 的下一档池应当非空")
        skin = finish_key(pool[0])
        want = 1.0 / len(pool)                                   # 单一收藏品 → 池内均匀
        rec = {"contract_size": 10, "rarity_id": "rarity_common_weapon",
               "inputs": [{"collection": "The Ascent Collection",
                           "count": 10, "name": "irrelevant"}],
               "outputs": [{"cn": f"{skin} (久经沙场)", "probability": want}]}
        ev = evaluate_recipe(rec)
        self.assertEqual(ev.source, "local", ev.notes)
        self.assertAlmostEqual(ev.per_output[0], want)
        self.assertTrue(ev.agree)

    def test_rarity_inference_needs_a_unique_match(self):
        """配方详情不一定带 `rarity_id` —— 用 n_c 反推，**只有唯一命中才认**。

        反推歧义（两个档位的池大小都对得上）时必须返回 None 而不是随便挑一个：
        真实数据里 Ascent 就有两个档位的池大小相同。
        """
        from services.local_eval import _infer_rarity

        class FakePools:
            def __init__(self, sizes):
                self.sizes = sizes

            def next_rarity_pool(self, _cid, rarity):
                return tuple(f"skin{i}" for i in range(self.sizes.get(rarity, 0)))

        rec = {"contract_size": 10,
               "inputs": [{"collection": "C", "count": 10, "name": "x"}],
               "outputs": [{"collection": "C", "probability": 0.25}]}   # → n_c 反推 = 4
        unique = FakePools({Rarity.CONSUMER: 4, Rarity.INDUSTRIAL: 0})
        self.assertIs(_infer_rarity(rec, unique, {"C": [1]}, 10), Rarity.CONSUMER)
        ambiguous = FakePools({Rarity.CONSUMER: 4, Rarity.INDUSTRIAL: 4})
        self.assertIsNone(_infer_rarity(rec, ambiguous, {"C": [1]}, 10))
        none_match = FakePools({})
        self.assertIsNone(_infer_rarity(rec, none_match, {"C": [1]}, 10))

    def test_unmapped_collection_is_reported_not_guessed(self):
        from services import evaluate_recipe

        rec = {"contract_size": 10, "rarity_id": "rarity_common_weapon",
               "inputs": [{"collection": "The 不存在 Collection",
                           "count": 10, "name": "irrelevant"}],
               "outputs": [{"cn": "某 | 皮肤 (久经沙场)", "probability": 1.0}]}
        ev = evaluate_recipe(rec)
        self.assertFalse(ev.complete)
        self.assertEqual(ev.source, "unmapped")
        self.assertIn("The 不存在 Collection", ev.unmapped)
        self.assertIsNone(ev.agree)

    def test_unknown_rarity_without_inference_returns_nothing(self):
        from services import evaluate_recipe

        rec = {"contract_size": 10,
               "inputs": [{"collection": "The 不存在 Collection", "count": 10,
                           "name": "x"}],
               "outputs": [{"cn": "某 | 皮肤 (久经沙场)", "probability": 1.0}]}
        ev = evaluate_recipe(rec)
        self.assertEqual(ev.source, "unknown_rarity")
        self.assertFalse(ev.per_output)


class TestPairingLocalVsThirdParty(unittest.TestCase):
    """双算并行的配对规则（阶段 4 第一步）：两边算同一件事，但"名字"不总一样。"""

    def test_pairs_across_weapon_spelling(self):
        """武器名跨源写法不同（我们 `CZ75`、清单 `CZ75自动型`）也要配上。"""
        local = {("CZ75", "夜半棕榈", False): 0.1}
        theirs = {("CZ75自动型", "夜半棕榈", False): 0.1}
        pairs = pair_probabilities(local, theirs)
        self.assertEqual(len(pairs), 1)
        self.assertAlmostEqual(pairs[0].delta, 0.0)

    def test_ignores_the_souvenir_marker(self):
        """纪念品标记**不是身份**：地图收藏品的皮肤我们这边带「（纪念品）」，
        第三方列产物时一律不带（十合一产物永远是普通品）。当身份会比出假差异。"""
        local = {("P90", "碧绿升藤", True): 0.1}
        theirs = {("P90", "碧绿升藤", False): 0.1}
        pairs = pair_probabilities(local, theirs)
        self.assertEqual(len(pairs), 1)
        self.assertIsNotNone(pairs[0].delta)

    def test_does_not_cross_weapons(self):
        """不同武器的同名皮肤不能配到一起（`夜半棕榈` 在 CZ75 与 M249 上都有）。"""
        local = {("M249", "夜半棕榈", False): 0.1}
        theirs = {("CZ75", "夜半棕榈", False): 0.1}
        pairs = pair_probabilities(local, theirs)
        self.assertEqual(len(pairs), 2)                  # 两边各自未配对
        self.assertTrue(all(p.delta is None for p in pairs))

    def test_reports_one_sided_entries(self):
        local = {("A", "甲", False): 0.5}
        theirs = {("A", "乙", False): 0.5}
        self.assertEqual(len(pair_probabilities(local, theirs)), 2)



from catalog.names import (                          # noqa: E402
    core_parts,
    plain_name,
    souvenir_alias,
    weapon_matches,
)
from catalog.datasets import load_dataset            # noqa: E402
from catalog.resolve import NameResolver             # noqa: E402


class TestRangeCorrectionOutput(unittest.TestCase):
    """区间校正的**产物**（§4.6）：数据集里每个区间都带来源与可信度。

    校正的对象是 CSQAQ 的 good id；这里对真实数据文件做集成校验，
    因为"纪念品必须用同款普通版的区间"这条规则就是靠这两个文件落地的。
    """

    DATA = ROOT / "src" / "data"

    def _load(self, name):
        import json

        return json.loads((self.DATA / name).read_text(encoding="utf-8"))

    def test_souvenir_uses_the_normal_version_range(self):
        ranges = self._load("float_ranges.json")
        sources = self._load("range_sources.json")
        souv = {k: v for k, v in sources.items() if v["finish"].endswith("赭色大马士革")}
        self.assertTrue(souv, "赭色大马士革 应当已被校正")
        for good_id, meta in souv.items():
            # 区间来源现在优先是游戏本体的 wear_remap；没有游戏数据的旧条目才是"普通版并集"
            self.assertIn(meta["source"], ("普通版并集", "游戏 wear_remap（items_game）"))
            self.assertTrue(meta["trusted"])
            # 整款区间是 [0, 0.6]（实测值），不是 CSQAQ 给纪念品报的 [0, 1.0]
            self.assertEqual(ranges[good_id], [0.0, 0.6])

    def test_real_trade_up_targets_are_covered(self):
        """实际产出那两件的区间也必须在数据集里（目标侧同样要算磨损）。"""
        sources = self._load("range_sources.json")
        # 数据集里的 finish 键就是清单里的写法（如 `CZ75自动型 | 夜半棕榈`），
        # 所以按皮肤名做子串匹配
        for skin, want_hi in (("加州迷彩", 0.6), ("夜半棕榈", 0.5)):
            hit = {k: v for k, v in sources.items() if skin in v["finish"]}
            self.assertTrue(hit, f"{skin} 应当已被校正")
            self.assertEqual(len({v["tier"] for v in hit.values()}), 5)
            self.assertTrue(all(v["trusted"] for v in hit.values()))
            for good_id in hit:
                self.assertAlmostEqual(self._load("float_ranges.json")[good_id][1],
                                       want_hi)

    def test_uncorrected_items_are_not_trusted(self):
        """没校正过的一律不可信 —— 缺数据不许猜（§0 原则 20）。"""
        ds = load_dataset()
        trusted = [i for i in ds.items if i.range_trusted]
        self.assertTrue(trusted)
        self.assertLess(len(trusted), len(ds.items))     # catalog 远没校正完
        for i in trusted:
            self.assertTrue(i.has_wear_range)            # 可信的必须有真实区间


class TestNameNormalisation(unittest.TestCase):
    """跨源名字归一：三个坑（武器写法 / 同名多枪 / 纪念品）都在这儿钉死。"""

    def test_weapon_written_differently_across_sources(self):
        """游戏/BUFF 叫 `CZ75自动型`，CSQAQ 叫 `CZ75`。"""
        w, f, sv = core_parts("CZ75自动型 | 夜半棕榈 (崭新出厂)")
        self.assertEqual(w, "CZ75自动型")
        self.assertEqual(f, "夜半棕榈")
        self.assertFalse(sv)
        self.assertTrue(weapon_matches(w, "CZ75"))
        self.assertFalse(weapon_matches(w, "M249"))

    def test_souvenir_flag_and_aliases(self):
        w, f, sv = core_parts("MAC-10（纪念品） | 赭色大马士革 (略有磨损)")
        self.assertEqual(w, "MAC-10")
        self.assertEqual(f, "赭色大马士革")
        self.assertTrue(sv)
        self.assertEqual(plain_name("MAC-10（纪念品） | 赭色大马士革"), "MAC-10 | 赭色大马士革")
        self.assertEqual(souvenir_alias("MAC-10 | 赭色大马士革"),
                         "MAC-10（纪念品） | 赭色大马士革")

    def test_mark_and_space_normalisation(self):
        self.assertEqual(core_parts("★ 爪子刀（★） | 深红之网 (久经沙场)").weapon, "爪子刀")
        self.assertEqual(core_parts("M9 刺刀（★） | 渐变之色 (崭新出厂)").weapon, "M9刺刀")


class TestSkinResolverWithFakes(unittest.TestCase):
    """解析器用假数据测 —— 匹配逻辑不该依赖网络才能验证。"""

    SEARCH = {
        "MAC-10 | 赭色大马士革": [
            {"id": 1, "name": "MAC-10 | 赭色大马士革 (崭新出厂)"},
            {"id": 2, "name": "MAC-10 | 赭色大马士革 (略有磨损)"},
        ],
        "MAC-10（纪念品） | 赭色大马士革": [
            {"id": 11, "name": "MAC-10（纪念品） | 赭色大马士革 (略有磨损)"},
        ],
        "夜半棕榈": [
            {"id": 21, "name": "CZ75 | 夜半棕榈 (崭新出厂)"},
            {"id": 22, "name": "M249 | 夜半棕榈 (崭新出厂)"},
        ],
    }
    INFO = {1: {"min_float": "0.0", "max_float": "0.07"},
            2: {"min_float": "0.07", "max_float": "0.15"},
            11: {"min_float": "0.0", "max_float": "1.0"},   # 纪念品：实测失真的那种值
            21: {"min_float": "0.0", "max_float": "0.5"},
            22: {"min_float": "0.0", "max_float": "0.7"}}

    def _resolver(self, search=None):
        s = search or self.SEARCH
        return NameResolver(lambda q: s.get(q, []), lambda i: self.INFO.get(i, {}))

    def test_normal_item_uses_finish_union(self):
        r = self._resolver().resolve("MAC-10 | 赭色大马士革 (略有磨损)")
        self.assertEqual(r.chosen.good_id, 2)
        self.assertEqual(r.variant_range, (0.07, 0.15))
        # 整款区间 = 同款各档位并集（不是档位区间）
        self.assertEqual(r.finish_range, (0.0, 0.15))
        self.assertTrue(r.range_trusted)

    def test_souvenir_range_comes_from_the_normal_version(self):
        """纪念品的区间失真（报 [0,1]），必须改用同款普通版。"""
        r = self._resolver().resolve("MAC-10（纪念品） | 赭色大马士革 (略有磨损)")
        self.assertEqual(r.chosen.good_id, 11)
        self.assertEqual(r.variant_range, (0.0, 1.0))          # 它自己的（不可信）
        self.assertEqual(r.finish_range, (0.0, 0.15))          # 普通版的并集 ✓
        self.assertEqual(r.range_source, "普通版并集")
        self.assertTrue(r.range_trusted)

    def test_souvenir_without_normal_data_is_marked_untrusted(self):
        s = {"MAC-10（纪念品） | 赭色大马士革": self.SEARCH["MAC-10（纪念品） | 赭色大马士革"]}
        r = self._resolver(search=s).resolve(
            "MAC-10（纪念品） | 赭色大马士革 (略有磨损)")
        self.assertFalse(r.range_trusted)
        self.assertIn("不可信", r.range_source)
        self.assertTrue(r.note)

    def test_does_not_grab_a_same_named_skin_on_another_weapon(self):
        """`夜半棕榈` 在 CZ75 与 M249 上都有 —— 不能混。"""
        r = self._resolver().resolve("CZ75自动型 | 夜半棕榈 (崭新出厂)")
        self.assertEqual([v.good_id for v in r.variants], [21])
        self.assertEqual(r.finish_range, (0.0, 0.5))


@unittest.skipUnless(real_list("38445") and real_list("38446"),
                     "需要作者本地 lists/ 清单")
class TestLedgerStore(unittest.TestCase):
    """账本入库（重构方案阶段 3）：材料身份要精确到"哪一件"。

    动机是真实踩到的：用户手动从库存挑材料，两个方案的清单里有**同款皮肤、磨损只差
    0.0003** 的货，肉眼分不出，结果串了方案。库要能自己把这种件列出来。
    """

    L38445 = real_list("38445")
    L38446 = real_list("38446")

    def _led(self):
        led = open_ledger(":memory:")
        for p in (self.L38445, self.L38446):
            led.upsert(read_purchase_list(p))
        led.commit()
        return led

    def test_keeps_per_item_exact_wear(self):
        led = self._led()
        c = led.counts()
        self.assertEqual(c["contracts"], 2)
        self.assertEqual(c["materials"], 20)
        wears = {round(r["wear"], 10) for r in led.materials()}
        # 清单里的 10 位小数原样保留，一位不丢
        self.assertIn(0.0315760188, wears)
        self.assertIn(0.0795652643, wears)
        for r in led.materials():
            self.assertEqual(r["skin_name"], split_wear_suffix(r["cn_name"])[0])

    def test_upsert_is_idempotent(self):
        """同一份清单重跑只更新、不重复记账（迁移必须可反复执行）。"""
        led = self._led()
        led.upsert(read_purchase_list(self.L38445))
        led.commit()
        self.assertEqual(led.counts()["contracts"], 2)
        self.assertEqual(led.counts()["materials"], 20)

    def test_detects_cross_plan_similar_wear(self):
        """跨方案的同款相近磨损 —— 这就是串方案的高风险件。"""
        led = self._led()
        pairs = led.similar_across_contracts(1e-3)
        self.assertTrue(pairs)
        skins = {p.skin_name for p in pairs}
        self.assertIn("MAC-10（纪念品） | 赭色大马士革", skins)
        worst = min(p.delta for p in pairs
                    if p.skin_name == "MAC-10（纪念品） | 赭色大马士革")
        # 最小差是 3e-5 量级 —— 手工核对绝无可能发现
        self.assertLess(worst, 1e-4)

    def test_detects_the_same_asset_in_two_plans(self):
        """更严重的一种：**磨损完全相同**的件出现在两个方案里（同一批货被记了两次）。"""
        led = open_ledger(":memory:")
        for name in ("buy_list_20260928-1757x50282.md",
                     "buy_list_20260928-2030x10218.md"):
            led.upsert(read_purchase_list(ROOT / "lists" / name))
        led.commit()
        same = [p for p in led.similar_across_contracts(0.0)]
        self.assertTrue(same, "应当能查出磨损完全相同的跨方案件")
        self.assertIn("XM1014 | 蓝钢", {p.skin_name for p in same})
        self.assertTrue(all(p.delta == 0.0 for p in same))

    def test_parses_planned_outcomes_when_present(self):
        """较新的清单里有「可能产出」表，要一起入库（将来做概率交叉校验）。"""
        # 用临时夹具，不依赖我电脑上某一份真实清单——清单会被回填改名/清理，
        # 测试跟着它走就会莫名其妙变红（2026-10-19 就红过一次）。
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "buy_list_20261009-0808_51.md"
            p.write_text(
                "# 采购清单（已关注）\n\n"
                "- 生成时间：2026-10-09 08:08\n"
                "- 配方 id：51　版本：v-test\n"
                "- 合计 ￥1.00，售出 ￥（待填）\n"
                "- 汰换产出：（待填）\n\n"
                "## 可能产出（填「汰换产出」时照抄这里）\n\n"
                "1. A | B (久经沙场)　55.0%　买时报价 ¥2.00\n"
                "2. C | D (略有磨损)　45.0%　买时报价 ¥1.00\n",
                encoding="utf-8")
            led = open_ledger(":memory:")
            pl = read_purchase_list(p)
            self.assertTrue(pl.outcomes)
            # 可能性产出的概率是打印时四舍五入到 1 位的，合计不会精确等于 100
            self.assertGreater(sum(o.probability for o in pl.outcomes), 99.0)
            self.assertLess(sum(o.probability for o in pl.outcomes), 101.0)
            led.upsert(pl)
            led.commit()
            self.assertEqual(led.counts()["outcomes"], len(pl.outcomes))

    def test_score_and_settlement_columns(self):
        led = self._led()
        # 按 **detail_id** 找，不按文件名——文件名会因为我回填而变（`_`→`x`）
        rows = {r["detail_id"]: r for r in led.contracts()}
        # 38445 的"评价"行里有综合分（历史事实，稳定）
        self.assertAlmostEqual(rows[38445]["score"], 0.326)
        self.assertTrue(rows[38445]["unlock_at"])
        # settled 跟着我实际回填走，不钉死数字：只验"填两样才算结算"这条规则
        pl = read_purchase_list(self.L38445)
        self.assertEqual(rows[38445]["settled"], 1 if pl.filled else 0)


@unittest.skipUnless(real_list("38445"), "需要作者本地 lists/ 清单")
class TestWearFormulaVerifiedOnRealTradeUp(unittest.TestCase):
    """磨损投影的**真规则**（2026-10-11 用真实汰换判定）。

    结论两条：

    1. 归一化分母是**皮肤（整款）区间**，不是磨损档位区间；
    2. 纪念品变体的区间数据不可信（CSQAQ 给 [0, 1.0]，实际应按同款普通皮肤 [0, 0.6]）。

    数据：`buy_list_20261004-1134_38445.md` 的真实材料，
    产出「法玛斯 | 加州迷彩 (崭新出厂)」实测磨损 0.06601123511791229。
    """

    LIST = real_list("38445")
    OBSERVED = 0.06601123511791229
    # 皮肤整款区间（来自 CSQAQ：档位区间取并集；纪念品用同款普通版）
    RANGES = {
        "AUG | 特种兵连 (崭新出厂)": (0.0, 0.65),
        "MAC-10（纪念品） | 赭色大马士革 (略有磨损)": (0.0, 0.60),
    }
    TIER_RANGES = {                      # 错误口径：档位区间，用来对照
        "AUG | 特种兵连 (崭新出厂)": (0.0, 0.07),
        "MAC-10（纪念品） | 赭色大马士革 (略有磨损)": (0.07, 0.15),
    }
    TARGET_FINISH = (0.0, 0.60)          # 法玛斯 | 加州迷彩 的整款区间
    TARGET_TIER = (0.0, 0.07)            # 它的崭新出厂档

    def _avg(self, table):
        pl = read_purchase_list(self.LIST)
        wears, rr = [], []
        for m in pl.materials:
            for w in m.wears:
                wears.append(w)
                rr.append(table[m.cn])
        return avg_norm(wears, rr)

    def test_finish_range_reproduces_the_real_output(self):
        a = self._avg(self.RANGES)
        self.assertAlmostEqual(a, 0.11001872, places=7)
        pred = predict_output_wear(a, self.TARGET_FINISH)
        # 与实测的差在 1e-9 量级（就是 float32 的舍入）
        self.assertLess(abs(pred - self.OBSERVED), 1e-6)
        self.assertAlmostEqual(pred, self.OBSERVED, places=7)

    def test_tier_range_does_not_reproduce_it(self):
        """档位区间口径算出来的差着一个数量级 —— 这条就是判定依据。"""
        a = self._avg(self.TIER_RANGES)
        pred = predict_output_wear(a, self.TARGET_TIER)
        self.assertGreater(abs(pred - self.OBSERVED), 0.05)


class TestProbabilityModelCheck(unittest.TestCase):
    """概率模型的实证校验器（底层定义 §3.2 / §3.3 的判据）。"""

    def test_single_collection_consistent(self):
        r = check_recipe(recipe(1, [("A", 10)],
                                [("A", 0.25)] * 4))
        self.assertTrue(r.consistent, r.reasons)
        self.assertAlmostEqual(r.p_total, 1.0)
        self.assertAlmostEqual(r.collections[0].n_implied, 4.0)
        self.assertLess(r.max_prob_diff, 1e-9)

    def test_multi_collection_weighted_by_count(self):
        """7 打 3：A 的产物各 0.35、B 的产物 0.30 —— 按材料数量加权。"""
        r = check_recipe(recipe(2, [("A", 7), ("B", 3)],
                                [("A", 0.35), ("A", 0.35), ("B", 0.30)]))
        self.assertTrue(r.consistent, r.reasons)
        by = {c.collection: c for c in r.collections}
        self.assertEqual(by["A"].k, 7)
        self.assertAlmostEqual(by["A"].shared, 0.7)
        self.assertAlmostEqual(by["A"].n_implied, 2.0)
        self.assertAlmostEqual(by["B"].shared, 0.3)
        self.assertAlmostEqual(by["B"].n_implied, 1.0)

    def test_non_uniform_inside_a_collection_is_flagged(self):
        """同一个收藏品内概率不等 → 违反"收藏品内严格均匀"。"""
        r = check_recipe(recipe(3, [("A", 10)],
                                [("A", 0.5), ("A", 0.25), ("A", 0.25)]))
        self.assertFalse(r.consistent)
        self.assertTrue(any("概率不等" in x for x in r.reasons))

    def test_output_from_collection_without_materials_is_flagged(self):
        r = check_recipe(recipe(4, [("A", 10)], [("A", 0.5), ("B", 0.5)]))
        self.assertFalse(r.consistent)
        self.assertTrue(any("没有材料的收藏品" in x for x in r.reasons))

    def test_material_collection_without_outputs_is_flagged(self):
        r = check_recipe(recipe(5, [("A", 7), ("B", 3)], [("A", 0.5), ("A", 0.5)]))
        self.assertFalse(r.consistent)
        self.assertTrue(any("一件都没有" in x for x in r.reasons))

    def test_probabilities_must_sum_to_one(self):
        r = check_recipe(recipe(6, [("A", 10)], [("A", 0.45), ("A", 0.45)]))
        self.assertFalse(r.consistent)
        self.assertTrue(any("不等于 1" in x for x in r.reasons))

    def test_five_to_one_size(self):
        r = check_recipe(recipe(7, [("box", 5)],
                                [("box", 0.125)] * 8, size=5))
        self.assertTrue(r.consistent, r.reasons)
        self.assertAlmostEqual(r.collections[0].n_implied, 8.0)

    def test_missing_data_is_an_error_not_a_pass(self):
        r = check_recipe({"_id": 8, "contract_size": 10, "inputs": [], "outputs": []})
        self.assertTrue(r.error)
        self.assertFalse(r.consistent)

    def test_rounding_tolerance(self):
        """第三方概率是四舍五入过的，容差内要判为一致。"""
        r = check_recipe(recipe(9, [("A", 10)], [("A", 0.16667)] * 6))
        self.assertTrue(r.consistent, r.reasons)


class TestPurchaseTarget(unittest.TestCase):
    def test_key_distinguishes_wear_bins(self):
        """同一皮肤的**不同磨损区间是两条目标**（账本里那两行同皮肤小节的教训）。"""
        a = PurchaseTarget(platform="buff", item_id=1, market_hash_name="MK1",
                           cn_name="一", wear_lo=0.15, wear_hi=0.18, count=7)
        b = PurchaseTarget(platform="buff", item_id=1, market_hash_name="MK1",
                           cn_name="一", wear_lo=0.18, wear_hi=0.21, count=3,
                           kind=TargetKind.TEN_TO_ONE_MATERIAL)
        self.assertNotEqual(a.key, b.key)
        self.assertEqual(a.key, (a.key[0], 1, 0.15, 0.18))

    def test_platform_is_part_of_identity(self):
        """同一件东西在两个平台上要能被分别跟踪。"""
        kw = dict(item_id=1, market_hash_name="MK1", cn_name="一",
                  wear_lo=0.15, wear_hi=0.18, count=7)
        self.assertNotEqual(PurchaseTarget(platform="buff", **kw).key,
                            PurchaseTarget(platform="other", **kw).key)


class TestTierPricing(unittest.TestCase):
    """分档取价（B 决策层 · 第 ② 块）：档位识别、窗口推导、按分布加权、缺价退回。

    夹具是**真实**的一组档位价（`SG 553 | 废墟丛生` 五档，取自
    `tmp/csqaq_cache.json` 里当初验区间时抓下的记录），不是编的数。
    """

    RECORDS = [
        {"id": 12711, "name": "SG 553 | 废墟丛生 (崭新出厂)",
         "market_hash_name": "SG 553 | Lush Ruins (Factory New)",
         "min_float": 0.0, "max_float": 0.07, "buff_sell_price": 5.94,
         "buff_buy_num": 8, "buff_buy_price": 5.0},
        {"id": 12541, "name": "SG 553 | 废墟丛生 (略有磨损)",
         "market_hash_name": "SG 553 | Lush Ruins (Minimal Wear)",
         "min_float": 0.07, "max_float": 0.15, "buff_sell_price": 2.83,
         "buff_buy_num": 1, "buff_buy_price": 2.4},
        {"id": 12578, "name": "SG 553 | 废墟丛生 (久经沙场)",
         "market_hash_name": "SG 553 | Lush Ruins (Field-Tested)",
         "min_float": 0.15, "max_float": 0.38, "buff_sell_price": 2.06,
         "buff_buy_num": 10, "buff_buy_price": 1.9},
        {"id": 12715, "name": "SG 553 | 废墟丛生 (破损不堪)",
         "market_hash_name": "SG 553 | Lush Ruins (Well-Worn)",
         "min_float": 0.38, "max_float": 0.45, "buff_sell_price": 13.0,
         "buff_buy_num": 1, "buff_buy_price": 11.0},
        {"id": 12760, "name": "SG 553 | 废墟丛生 (战痕累累)",
         "market_hash_name": "SG 553 | Lush Ruins (Battle-Scarred)",
         "min_float": 0.45, "max_float": 0.7, "buff_sell_price": 3.79,
         "buff_buy_num": 5, "buff_buy_price": 3.2},
    ]

    def test_variant_key_keeps_the_mark(self):
        """`StatTrak™` / `纪念品` 是不同商品，键里必须留下。"""
        self.assertEqual(TI.variant_key("MP9（StatTrak™） | 中枢 (久经沙场)").mark,
                         "StatTrak™")
        self.assertEqual(TI.variant_key("MAC-10（纪念品） | 赭色大马士革 (崭新出厂)").mark,
                         "纪念品")
        self.assertEqual(TI.variant_key("AK-47 | 红线 (久经沙场)").mark, "")

    def test_two_spellings_of_the_mark_are_one_variant(self):
        """`MP9（StatTrak™） | 中枢` 与 `StatTrak™ MP9 | 中枢` 是同一件东西。"""
        a = TI.variant_key("MP9（StatTrak™） | 中枢 (久经沙场)")
        b = TI.variant_key("StatTrak™ MP9 | 中枢 (Field-Tested)")
        self.assertEqual(a, b)
        self.assertNotEqual(a, TI.variant_key("MP9 | 中枢 (久经沙场)"))

    def test_tier_reads_both_languages(self):
        self.assertEqual(TI.tier_of("SG 553 | Lush Ruins (Minimal Wear)"),
                         WearQuality.MW)
        self.assertEqual(TI.tier_of("SG 553 | 废墟丛生 (破损不堪)"), WearQuality.WW)
        self.assertIsNone(TI.tier_of("SG 553 | 废墟丛生"))

    def test_tier_window_is_clipped_by_the_skin_range(self):
        """档位窗口 = 全局阈值 ∩ 皮肤整款区间；出不了的档位返回 None。"""
        # P2000 | 豹纹迷彩 整款只到 0.5 → 它的"战痕累累"是 [0.45, 0.5]
        self.assertEqual(TI.tier_window(WearQuality.BS, 0.0, 0.5), (0.45, 0.5))
        # 整款 [0.07, 0.15] 的皮肤根本出不了破损不堪
        self.assertIsNone(TI.tier_window(WearQuality.WW, 0.07, 0.15))

    def test_index_parses_complete_records(self):
        idx = TI.TierIndex.from_records(self.RECORDS)
        key = TI.variant_key("SG 553 | 废墟丛生 (略有磨损)")
        tiers = idx.tiers(key)
        self.assertEqual(len(tiers), 5)
        self.assertAlmostEqual(tiers[WearQuality.FN].sell, 5.94)
        self.assertEqual(tiers[WearQuality.WW].window, (0.38, 0.45))
        self.assertEqual(tiers[WearQuality.MW].buy_num, 1)
        self.assertEqual(tiers[WearQuality.MW].good_id, 12541)

    def test_index_parses_batch_price_records(self):
        """批量查价返回的是另一套字段名（`buffSellPrice` / `buy_num`），也要认。"""
        idx = TI.TierIndex.from_records([{
            "goodId": 999, "name": "AWP | 砷化污染 (略有磨损)",
            "market_hash_name": "AWP | Worm God (Minimal Wear)",
            "buffSellPrice": 2.89, "buffSellNum": 304,
            "buy_num": 10, "buy_price": 2.4}])
        q = idx.tiers(TI.variant_key("AWP | 砷化污染 (略有磨损)")).get(WearQuality.MW)
        self.assertIsNotNone(q)
        self.assertAlmostEqual(q.sell, 2.89)
        self.assertEqual(q.buy_num, 10)
        self.assertAlmostEqual(q.buy, 2.4)
        self.assertIsNone(q.window)          # 批量查价没有区间，不许编一个

    def test_wear_distribution_prices_across_two_tiers(self):
        """材料买在跨档区间上 → 期望是**两档价的加权**，不是那一档的价。

        材料 10 件都买在 0.10~0.20（皮肤整款 [0,1]）→ 归一化磨损
        均值 0.15，正好压在"略有磨损/久经沙场"的分界上：
        mass 对半分。MW 价 10、FT 价 2 → 期望 6，
        而配方站只按"略有磨损 ¥10"算 = 10。
        """
        recipe = {
            "cost": 3.0,
            "inputs": [{"cn": "某材料 (久经沙场)", "count": 10, "bin_lo": 0.10,
                        "bin_hi": 0.20, "min_float": 0.0, "max_float": 1.0}],
            "outputs": [{"cn": "某枪 | 某皮 (略有磨损)", "name": "Some Gun | Skin (Minimal Wear)",
                         "probability": 1.0, "min_float": 0.0, "max_float": 1.0,
                         "price": 10.0}],
        }
        idx = TI.TierIndex.from_records([
            {"name": "某枪 | 某皮 (略有磨损)", "buff_sell_price": 10.0},
            {"name": "某枪 | 某皮 (久经沙场)", "buff_sell_price": 2.0},
        ])
        # 这条测的是「跨档加权」这个机制本身，所以显式要求按**整个买入窗口**分布；
        # 生产路径默认还会把窗口按账本实测的位置分位（便宜货偏上沿）收窄。
        wp = TP.price_recipe(recipe, idx, fee=0.0, cost=3.0, band_span=(0.0, 1.0))
        self.assertTrue(wp.all_covered)
        o = wp.outcomes[0]
        # 各占一半（网格量化留了不到 1 个百分点的余量）
        self.assertAlmostEqual(o.mass[WearQuality.MW], 0.5, delta=0.02)
        self.assertAlmostEqual(o.mass[WearQuality.FT], 0.5, delta=0.02)
        self.assertAlmostEqual(wp.ev_single, 10.0, places=6)
        self.assertAlmostEqual(wp.ev_wear, 6.0, delta=0.15)

    def test_missing_tier_price_falls_back_instead_of_guessing(self):
        """缺一档的价 → 这件退回配方站口径（不许把缺的当 0）。"""
        recipe = {
            "cost": 3.0,
            "inputs": [{"cn": "某材料 (久经沙场)", "count": 10, "bin_lo": 0.10,
                        "bin_hi": 0.20, "min_float": 0.0, "max_float": 1.0}],
            "outputs": [{"cn": "某枪 | 某皮 (略有磨损)", "probability": 1.0,
                         "min_float": 0.0, "max_float": 1.0, "price": 10.0}],
        }
        # 只给 MW 的价，FT（占一半质量）没有 → 不算覆盖
        idx = TI.TierIndex.from_records([{"name": "某枪 | 某皮 (略有磨损)",
                                          "buff_sell_price": 10.0}])
        wp = TP.price_recipe(recipe, idx, fee=0.0, cost=3.0)
        self.assertFalse(wp.all_covered)
        self.assertEqual(wp.covered_prob, 0.0)
        self.assertAlmostEqual(wp.ev_wear, wp.ev_single)     # 退回，不是当 0
        self.assertFalse(wp.outcomes[0].covered)
        self.assertIn("没有价", wp.notes[0])

    def test_head_output_is_the_one_that_carries_the_expectation(self):
        """头号产物 = 概率 × 站价最大的那件（联网成本就靠只补它压下来）。"""
        recipe = {"inputs": [], "outputs": [
            {"cn": "A (略有磨损)", "probability": 0.18, "price": 2.0},
            {"cn": "B (久经沙场)", "probability": 0.05, "price": 24.0},   # 0.18*2 < 0.05*24
            {"cn": "C (略有磨损)", "probability": 0.18, "price": 1.0},
        ]}
        head = TP.head_output(recipe)
        self.assertEqual(head["cn"], "B (久经沙场)")
        trimmed = TP.head_recipe(recipe)
        self.assertEqual(len(trimmed["outputs"]), 1)
        self.assertEqual(recipe["outputs"][1]["cn"], "B (久经沙场)")   # 原配方不被改

    def test_wear_price_head_only_touches_the_head_outcome(self):
        """`wear_price_head` 只算头号产物（其余产物不进结果）。"""
        recipe = {
            "cost": 3.0,
            "inputs": [{"cn": "某材料", "count": 10, "bin_lo": 0.30, "bin_hi": 0.40,
                        "min_float": 0.0, "max_float": 1.0}],
            "outputs": [{"cn": "某枪 | 某皮 (久经沙场)", "probability": 0.6,
                         "min_float": 0.0, "max_float": 1.0, "price": 10.0},
                        {"cn": "某枪 | 某皮 (略有磨损)", "probability": 0.4,
                         "min_float": 0.0, "max_float": 1.0, "price": 1.0}],
        }
        idx = TI.TierIndex.from_records([{"name": "某枪 | 某皮 (久经沙场)",
                                          "buff_sell_price": 10.0}])
        # 只给头号产物那一档的价 → 它就能算出来（另一件不进这次重估）
        wp = TP.price_recipe(TP.head_recipe(recipe), idx, fee=0.0, cost=0.0)
        self.assertEqual(len(wp.outcomes), 1)
        self.assertAlmostEqual(wp.outcomes[0].probability, 0.6)

    def test_fee_applies_to_the_wear_priced_side_too(self):
        recipe = {
            "cost": 3.0,
            "inputs": [{"cn": "某材料 (久经沙场)", "count": 10, "bin_lo": 0.30,
                        "bin_hi": 0.40, "min_float": 0.0, "max_float": 1.0}],
            "outputs": [{"cn": "某枪 | 某皮 (久经沙场)", "probability": 1.0,
                         "min_float": 0.0, "max_float": 1.0, "price": 10.0}],
        }
        idx = TI.TierIndex.from_records([{"name": "某枪 | 某皮 (久经沙场)",
                                          "buff_sell_price": 10.0}])
        wp = TP.price_recipe(recipe, idx, fee=0.025, cost=3.0)
        # 磨损在 [0.30,0.40] 内、紧贴 0.38 分界（尾部有不到 0.1% 溢出到破损不堪，
        # 那一档没有价、质量又低于 MIN_MASS，所以只让期望低一点点）
        self.assertAlmostEqual(wp.ev_wear, 9.75, delta=0.02)
        self.assertAlmostEqual(wp.ev_single, 9.75, places=6)


class TestCostCalibration(unittest.TestCase):
    """校准系数：把配方站的"成本"换成真实盘口成本（35 份清单量出来的 1.18）。"""

    @unittest.skipUnless(real_list("38445"), "需要作者本地 lists/ 账本")
    def test_reads_the_real_ledger(self):
        from services.calibration import cost_ratio

        cal = cost_ratio()
        self.assertGreaterEqual(cal.n, 5, "账本里有 35 份清单，应该量得出来")
        self.assertGreaterEqual(cal.p25, 1.0)          # 真实成本不会低于配方价
        self.assertLessEqual(cal.p25, cal.median)
        self.assertLessEqual(cal.median, cal.p75)
        self.assertLess(cal.p75, 2.0)

    def test_missing_ledger_falls_back_to_default_and_says_so(self):
        from services.calibration import DEFAULT, cost_ratio

        cal = cost_ratio("/nonexistent-lists-dir")
        self.assertEqual(cal.source, "默认值")
        self.assertEqual((cal.median, cal.p25, cal.p75), DEFAULT)
        self.assertIn("样本不够", cal.line())


class TestTwoSidedScreen(unittest.TestCase):
    """开浏览器之前的双边粗筛：只剔"两种必然"，中间地带交实测。"""

    RATIO = type("R", (), {"optimistic": staticmethod(lambda c: c * 1.05),
                           "pessimistic": staticmethod(lambda c: c * 1.30),
                           "median": 1.18,
                           "line": staticmethod(lambda: "×1.18")})()

    def _plan(self, pid, cost, outs):
        return {"id": pid, "recipe": {"cost": cost,
                "outputs": [{"name": n, "probability": p} for n, p in outs]}}

    def test_drops_what_cannot_be_afforded_even_at_the_optimistic_end(self):
        p = self._plan(1, 30.0, [("A (FT)", 1.0)])
        keep, stats = smart.two_sided_screen([p], {"A (FT)": {"buffSellPrice": 60.0}},
                                            self.RATIO, budget=23.25, fee=0.025)
        self.assertEqual(keep, [])
        self.assertEqual(stats["counts"], {"买不起": 1})
        # 乐观端 30×1.05 = 31.5 > 23.25 → 必然买不起
        self.assertGreater(p["_est"]["est_lo"], 23.25)

    def test_drops_what_loses_money_even_at_the_pessimistic_end(self):
        p = self._plan(2, 10.0, [("A (FT)", 1.0)])
        keep, stats = smart.two_sided_screen([p], {"A (FT)": {"buffSellPrice": 10.5}},
                                            self.RATIO, budget=23.25, fee=0.025)
        self.assertEqual(keep, [])
        self.assertEqual(stats["counts"], {"真卖不值": 1})

    def test_keeps_the_middle_band_for_the_browser(self):
        """估计下来压线（亏不到 5%）→ **不判**，交实测（缺数据不许猜）。"""
        p = self._plan(3, 10.0, [("A (FT)", 1.0)])
        # 中位估成本 11.8；到手 11.7×0.975 = 11.41 → 亏 3.3%，在压线区里
        keep, stats = smart.two_sided_screen([p], {"A (FT)": {"buffSellPrice": 11.7}},
                                            self.RATIO, budget=23.25, fee=0.025,
                                            min_profit=0.0)
        self.assertEqual([k["id"] for k in keep], [3])
        self.assertEqual(stats["counts"], {})

    def test_missing_prices_do_not_get_dropped(self):
        """一半以上的产物查不到现价 → 不判（拿半边数据下结论才是不负责）。"""
        p = self._plan(4, 5.0, [("A (FT)", 0.4), ("B (MW)", 0.6)])
        keep, _ = smart.two_sided_screen([p], {"A (FT)": {"buffSellPrice": 9.0}},
                                         self.RATIO, budget=23.25, fee=0.025)
        self.assertEqual([k["id"] for k in keep], [4])

    def test_profit_floor_uses_the_pessimistic_cost(self):
        """赚是赚，但按中位成本算赚不到半条底线 → 剔（省下一次开浏览器）。"""
        p = self._plan(5, 1.0, [("A (FT)", 1.0)])
        keep, stats = smart.two_sided_screen([p], {"A (FT)": {"buffSellPrice": 1.6}},
                                             self.RATIO, budget=23.25, fee=0.025,
                                             min_profit=1.0)
        # 到手 1.56 − 中位成本 1.18 = ¥0.38 < ¥0.5 → 剔
        self.assertEqual(keep, [])
        self.assertEqual(stats["counts"], {"赚太少": 1})

    def test_screen_line_is_two_lines_plus_examples(self):
        a = self._plan(6, 30.0, [("A (FT)", 1.0)])
        b = self._plan(7, 1.0, [("B (FT)", 1.0)])
        _, stats = smart.two_sided_screen([a, b],
                                          {"A (FT)": {"buffSellPrice": 60.0},
                                           "B (FT)": {"buffSellPrice": 0.2}},
                                          self.RATIO, budget=23.25, fee=0.025)
        lines = smart.screen_line(stats, self.RATIO)
        self.assertTrue(lines[0].startswith("共 2 份，双边粗筛后剩 0 份"))
        self.assertEqual(len(lines), 3)           # 一行汇总 + 两个例子


class TestVariantLookup(unittest.TestCase):
    """按皮肤名找全套档位：**空格归一**与**翻页**（用户第一次真跑撞到的两个坑）。

    真机输出：`搜不到全套档位：USP消音版 | 引擎故障灯`（配方站没有空格、CSQAQ 有），
    以及 `截短霰弹枪 | 刹车灯　2 档`（单页条数不够）。
    """

    TIERS = ["崭新出厂", "略有磨损", "久经沙场", "破损不堪", "战痕累累"]

    def _rows(self, skin: str) -> list[dict]:
        return [{"id": 100 + i, "name": f"{skin} ({t})",
                 "market_hash_name": f"USP-S | Engine Failure ({t})"}
                for i, t in enumerate(self.TIERS)]

    class _Fake:
        def __init__(self, pages):
            self.pages = pages
            self.searched: list[tuple[str, int]] = []
            self.priced: list[list[str]] = []

        def search_good_id(self, text, *, page_size=50, page_index=1):
            self.searched.append((text, page_index))
            return self.pages.get(page_index, [])

        def price_batch(self, names):
            self.priced.append(list(names))
            return {n: {"buffSellPrice": 2.0, "buffSellNum": 30,
                        "buy_num": 4, "buy_price": 1.6} for n in names}

    def test_space_difference_still_matches(self):
        """配方站 `USP消音版 | 引擎故障灯` vs CSQAQ `USP 消音版 | 引擎故障灯`。"""
        key = TI.variant_key("USP消音版 | 引擎故障灯 (崭新出厂)")
        fake = self._Fake({1: self._rows("USP 消音版 | 引擎故障灯")})
        quotes = TP.fetch_variants([key], client=fake, log=lambda _m: None)
        self.assertEqual(len(quotes), 5)
        self.assertEqual({q.quality for q in quotes}, set(WearQuality))
        self.assertAlmostEqual(quotes[0].sell, 2.0)

    def test_pages_until_all_five_tiers_are_found(self):
        """第 1 页被别的变体挤满 → 要翻到第 2 页才凑齐 5 档。"""
        key = TI.variant_key("USP消音版 | 引擎故障灯 (崭新出厂)")
        filler = [{"id": 900 + i, "name": f"别的枪 | 别的皮 ({t})",
                   "market_hash_name": f"Other | Skin ({t})"}
                  for i, t in enumerate(self.TIERS)] * 10      # 记满一整页
        fake = self._Fake({1: filler, 2: self._rows("USP 消音版 | 引擎故障灯")})
        quotes = TP.fetch_variants([key], client=fake, log=lambda _m: None)
        self.assertEqual(len(quotes), 5)
        self.assertEqual([p for _t, p in fake.searched], [1, 2])

    def test_other_weapon_is_never_used_as_a_stand_in(self):
        """搜出来的全是别的枪 → 这一款就**不补价**，绝不拿别人的价顶上。"""
        key = TI.variant_key("USP消音版 | 引擎故障灯 (崭新出厂)")
        fake = self._Fake({1: self._rows("P2000 | 别的皮")})
        self.assertEqual(TP.fetch_variants([key], client=fake, log=lambda _m: None), [])


class TestMaterialExpansion(unittest.TestCase):
    """材料磨损必须**按件**展开：`9 + 1` 的分母是 10，不是 2。"""

    RECIPE = {
        "inputs": [{"cn": "MP9 (久经沙场)", "count": 9, "bin_lo": 0.15, "bin_hi": 0.18,
                    "min_float": 0.0, "max_float": 1.0, "wear": 0.174},
                   {"cn": "AUG (久经沙场)", "count": 1, "bin_lo": 0.24, "bin_hi": 0.27,
                    "min_float": 0.0, "max_float": 0.9, "wear": 0.264}],
        "outputs": [{"cn": "某枪 | 某皮 (略有磨损)", "probability": 1.0,
                     "min_float": 0.0, "max_float": 0.7, "price": 9.05}],
    }

    def test_uniforms_expand_by_count(self):
        from services.wear_view import input_uniforms

        uniforms, avg = input_uniforms(self.RECIPE)
        self.assertEqual(len(uniforms), 10)
        # (9 × 0.174 + 1 × 0.264/0.9) / 10 = 0.1859
        # —— 按**行**平均会算成 (0.174 + 0.2933)/2 = 0.2337，产物直接跨档
        self.assertAlmostEqual(avg, 0.1859, places=3)

    def test_wear_forecast_agrees_with_the_recipe_site_on_the_tier(self):
        """展开修好之后，本地档位预判与配方站给的档位一致（这条是交叉校验）。"""
        from services.wear_view import input_uniforms

        uniforms, _ = input_uniforms(self.RECIPE)
        fc = W.forecast_output_wear(uniforms, target_min=0.0, target_max=0.7)
        self.assertEqual(W.wear_quality(fc.mean), WearQuality.MW)


if __name__ == "__main__":
    unittest.main(verbosity=2)
