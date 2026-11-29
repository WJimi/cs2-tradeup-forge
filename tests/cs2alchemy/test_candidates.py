#!/usr/bin/env python3
"""本地候选生成器的验收测试：结构枚举、概率、磨损口径、配方字典形状。

不依赖真实数据集：用一小组合成物品把边界钉住，跑法：

    python -X utf8 tests/cs2alchemy/test_candidates.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from catalog import candidates as CAN                # noqa: E402
from catalog.pools import Pools                       # noqa: E402
from domain import contract as C                      # noqa: E402
from domain.enums import (                            # noqa: E402
    ContractType,
    ItemKind,
    Rarity,
)
from domain.models import ItemDef, Material           # noqa: E402
from services import local_candidates as LC           # noqa: E402


def item(iid: int, rarity: Rarity, coll: int, cn: str,
         mn: float = 0.0, mx: float = 1.0, *,
         trusted: bool = False, kind: ItemKind = ItemKind.NORMAL,
         marked: bool = False) -> ItemDef:
    return ItemDef(item_id=iid, market_hash_name=cn, cn_name=cn,
                   rarity=rarity, kind=kind, min_float=mn, max_float=mx,
                   range_trusted=trusted, collection_id=coll,
                   container_ids=(coll,), special_marked=marked)


ITEMS = (
    # 收藏品 1：消费级材料 + 工业级产物
    item(1, Rarity.CONSUMER, 1, "C1", 0.0, 0.5, trusted=True),
    item(2, Rarity.CONSUMER, 1, "C2", 0.0, 0.6, trusted=True),
    item(11, Rarity.INDUSTRIAL, 1, "I1", 0.0, 0.7, trusted=True),
    item(12, Rarity.INDUSTRIAL, 1, "I2", 0.0, 0.8, trusted=False),
    # 收藏品 2
    item(3, Rarity.CONSUMER, 2, "C3", 0.0, 0.7, trusted=True),
    item(13, Rarity.INDUSTRIAL, 2, "I3", 0.1, 0.9, trusted=True),
    # 收藏品 3：只有未校正区间（不能用来算磨损）
    item(4, Rarity.CONSUMER, 3, "C4", 0.0, 1.0, trusted=False),
    item(14, Rarity.INDUSTRIAL, 3, "I4", 0.0, 1.0, trusted=False),
    # 收藏品 10：五合一
    item(21, Rarity.COVERT, 10, "V1", 0.0, 1.0, trusted=True),
    item(22, Rarity.COVERT, 10, "V2（纪念品）", 0.0, 1.0, trusted=True,
         kind=ItemKind.SOUVENIR),
    item(23, Rarity.COVERT, 10, "V3", 0.0, 1.0, trusted=True,
         kind=ItemKind.STATTRAK),
    item(31, Rarity.EXCEEDINGLY_RARE, 10, "K1", 0.0, 1.0,
         trusted=True, marked=True),
    item(32, Rarity.EXCEEDINGLY_RARE, 10, "K2", 0.0, 1.0,
         trusted=True, marked=True),
)


def pools() -> Pools:
    return Pools.from_items(ITEMS)


class CompositionTests(unittest.TestCase):
    def test_compositions_are_ordered_and_cover_both_directions(self):
        two = list(CAN.compositions(10, 2))
        self.assertEqual(len(two), 9)
        self.assertIn((9, 1), two)
        self.assertIn((1, 9), two)          # 有序：9+1 与 1+9 是两份不同的配方
        self.assertTrue(all(sum(c) == 10 and min(c) >= 1 for c in two))
        self.assertEqual(len(list(CAN.compositions(10, 3))), 36)
        self.assertEqual(list(CAN.compositions(10, 1)), [(10,)])

    def test_input_rarities(self):
        self.assertEqual(CAN.input_rarities(ContractType.TEN_TO_ONE)[0],
                         Rarity.CONSUMER)
        self.assertNotIn(Rarity.COVERT,
                         CAN.input_rarities(ContractType.TEN_TO_ONE))
        self.assertEqual(CAN.input_rarities(ContractType.FIVE_TO_ONE),
                         (Rarity.COVERT,))


class ProbabilityTests(unittest.TestCase):
    def test_from_counts_matches_material_path(self):
        p = pools()
        mats = [Material(item=next(i for i in ITEMS if i.item_id == 1)),
                Material(item=next(i for i in ITEMS if i.item_id == 3))]
        # 7 件 C1 + 3 件 C3 展开成 10 件
        mats = ([mats[0]] * 7) + ([mats[1]] * 3)
        by_material = C.ten_to_one_probabilities(mats, p)
        by_counts = C.probabilities_from_counts({1: 7, 2: 3},
                                                Rarity.CONSUMER, p)
        self.assertEqual(by_material, by_counts)
        self.assertAlmostEqual(sum(by_counts.values()), 1.0, places=12)
        # 收藏品 1 的工业池有 2 件，收藏品 2 有 1 件
        self.assertAlmostEqual(by_counts[11], 0.35)
        self.assertAlmostEqual(by_counts[12], 0.35)
        self.assertAlmostEqual(by_counts[13], 0.30)

    def test_from_counts_rejects_wrong_total(self):
        with self.assertRaises(ValueError):
            C.probabilities_from_counts({1: 4}, Rarity.CONSUMER, pools())

    def test_five_to_one_uses_rare_pool(self):
        p = pools()
        mats = [Material(item=next(i for i in ITEMS if i.item_id == 21))] * 5
        by_material = C.five_to_one_probabilities(mats, p)
        by_counts = C.probabilities_from_counts(
            {10: 5}, Rarity.COVERT, p, ContractType.FIVE_TO_ONE)
        self.assertEqual(by_material, by_counts)
        self.assertAlmostEqual(by_counts[31], 0.5)
        self.assertAlmostEqual(by_counts[32], 0.5)


class SkeletonTests(unittest.TestCase):
    def test_single_collection_enumeration(self):
        sk = list(CAN.iter_skeletons(pools(), max_collections=1))
        consumer = [s for s in sk if s.rarity is Rarity.CONSUMER]
        self.assertEqual([s.collections for s in consumer],
                         [((1, 10),), ((2, 10),), ((3, 10),)])
        self.assertTrue(all(s.size == 10 for s in sk))

    def test_pair_enumeration_has_all_compositions(self):
        sk = [s for s in CAN.iter_skeletons(pools(), max_collections=2)
              if s.rarity is Rarity.CONSUMER]
        pairs = [s for s in sk if len(s.collections) == 2]
        self.assertEqual(len(pairs), 3 * 9)     # C(3,2) 对 × 9 种分拆
        self.assertTrue(all(sum(k for _c, k in s.collections) == 10 for s in sk))

    def test_material_options_excludes_special_and_stattrak(self):
        # 十合一：普通 + 纪念品可以混用，暗金不枚举（必须全暗金，是另一组候选）
        opts = CAN.material_options(pools(), 10, Rarity.COVERT)
        self.assertEqual([i.item_id for i in opts], [21, 22])
        # 五合一：不接受纪念品
        opts5 = CAN.material_options(pools(), 10, Rarity.COVERT,
                                     contract_type=ContractType.FIVE_TO_ONE)
        self.assertEqual([i.item_id for i in opts5], [21])


class BuildRecipeTests(unittest.TestCase):
    def test_band_recipe_probability_and_wear(self):
        p = pools()
        sk = CAN.Skeleton(ContractType.TEN_TO_ONE, Rarity.CONSUMER,
                          ((1, 7), (2, 3)))
        r = CAN.build_recipe(sk, p, band=(0.15, 0.18))
        self.assertIsNotNone(r)
        self.assertEqual(r.wear_status, "partial")   # I2 缺可信区间
        self.assertAlmostEqual(r.probability_total, 1.0, places=12)
        self.assertEqual([k for _c, k in r.collections], [7, 3])
        self.assertEqual(len(r.slots), 2)
        # 材料都是可信区间，买的窗口被夹到 [0.15, 0.18]
        for s in r.slots:
            self.assertEqual((round(s.bin_lo, 6), round(s.bin_hi, 6)), (0.15, 0.18))
            self.assertTrue(s.range_trusted)
        by_id = {o.item.item_id: o for o in r.outcomes}
        self.assertIsNotNone(by_id[11].wear_mean)    # 产物 I1 可信
        self.assertIsNone(by_id[12].wear_mean)       # 产物 I2 未校正
        self.assertFalse(by_id[12].item.range_trusted)

    def test_band_without_trusted_cover_is_skipped(self):
        p = pools()
        sk = CAN.Skeleton(ContractType.TEN_TO_ONE, Rarity.CONSUMER,
                          ((3, 10),))
        self.assertIsNone(CAN.build_recipe(sk, p, band=(0.15, 0.18)))
        self.assertIsNone(CAN.build_recipe(sk, p, band=(0.52, 0.55)))
        # 不给窗口时仍然能出结构，但磨损不算
        r = CAN.build_recipe(sk, p)
        self.assertIsNotNone(r)
        self.assertEqual(r.wear_status, "no_band")
        self.assertTrue(all(o.wear_mean is None for o in r.outcomes))

    def test_wear_untrusted_materials(self):
        p = pools()
        sk = CAN.Skeleton(ContractType.TEN_TO_ONE, Rarity.CONSUMER,
                          ((3, 10),))
        # 用一个自定义 picker 强行选中未校正的皮肤，确认磨损不会被算出来
        r = CAN.build_recipe(sk, p, picker=lambda opts, band: opts[0])
        self.assertEqual(r.wear_status, "no_band")
        r = CAN.build_recipe(sk, p, band=(0.15, 0.18),
                             picker=lambda opts, band: opts[0])
        # 自定义 picker 绕过了"必须可信覆盖"的筛子，但磨损仍然不算
        self.assertEqual(r.wear_status, "untrusted_materials")
        self.assertTrue(all(o.wear_mean is None for o in r.outcomes))

    def test_five_to_one_recipe(self):
        p = pools()
        sk = CAN.Skeleton(ContractType.FIVE_TO_ONE, Rarity.COVERT,
                          ((10, 5),))
        r = CAN.build_recipe(sk, p)
        self.assertIsNotNone(r)
        self.assertEqual(len(r.outcomes), 2)
        self.assertEqual([o.item.item_id for o in r.outcomes], [31, 32])
        self.assertAlmostEqual(r.probability_total, 1.0, places=12)
        self.assertEqual(r.wear_status, "no_band")


class RecipeDictTests(unittest.TestCase):
    def test_shape_and_no_guessed_prices(self):
        r = CAN.build_recipe(
            CAN.Skeleton(ContractType.TEN_TO_ONE, Rarity.CONSUMER,
                         ((1, 7), (2, 3))), pools(), band=(0.15, 0.18))
        d = r.to_recipe_dict({1: "收藏品一", 2: "收藏品二"})
        self.assertEqual(d["source"], "local")
        self.assertIsNone(d["cost"])
        self.assertIsNone(d["expected_value"])
        self.assertEqual(d["contract_size"], 10)
        self.assertEqual(sum(i["count"] for i in d["inputs"]), 10)
        self.assertAlmostEqual(sum(o["probability"] for o in d["outputs"]), 1.0,
                               places=12)
        self.assertTrue(all(o["price"] is None for o in d["outputs"]))
        self.assertTrue(all(i["unit_price"] is None for i in d["inputs"]))
        self.assertIn("收藏品一", d["display_title"])
        self.assertEqual(d["_local_key"], [[1, 7], [2, 3]])
        self.assertEqual(d["local_id"], "ten_to_one:Consumer:1x7+2x3")
        self.assertEqual(d["local_id"], r.stable_id)

    def test_key_is_stable_across_runs(self):
        p = pools()
        a = list(CAN.iter_recipes(p, limit=3))
        b = list(CAN.iter_recipes(p, limit=3))
        self.assertEqual([r.key for r in a], [r.key for r in b])
        self.assertEqual(len({r.key for r in a}), 3)
        self.assertEqual([r.key for r in a],
                         [r.key for r in CAN.iter_recipes(p, limit=3)])


class ServiceTests(unittest.TestCase):
    """用临时数据集走一遍 I/O 门面（不碰真实数据）。"""

    def setUp(self):
        LC.reload_context()
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        catalog = [
            {"item_id": 1, "cn_name": "C1", "short_name": "C1",
             "rarity": "消费级", "quality": "普通",
             "min_float": 0.0, "max_float": 0.5, "containers": [1]},
            {"item_id": 2, "cn_name": "C2", "short_name": "C2",
             "rarity": "消费级", "quality": "普通",
             "min_float": 0.0, "max_float": 0.6, "containers": [1]},
            {"item_id": 11, "cn_name": "I1", "short_name": "I1",
             "rarity": "工业级", "quality": "普通",
             "min_float": 0.0, "max_float": 0.7, "containers": [1]},
        ]
        (d / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False),
                                        encoding="utf-8")
        (d / "containers.json").write_text(json.dumps(
            {"1": {"name": "合成收藏品"}}, ensure_ascii=False), encoding="utf-8")
        self.dir = d

    def tearDown(self):
        self.tmp.cleanup()
        LC.reload_context()

    def test_generate_and_convert(self):
        recipes = LC.generate(data_dir=self.dir, rarity="消费级", limit=1)
        self.assertEqual(len(recipes), 1)
        self.assertEqual(recipes[0].collections, ((1, 10),))
        ctx = LC.load_context(self.dir)
        d = LC.as_recipe_dicts(recipes, ctx)[0]
        self.assertEqual(d["recipe"], "合成收藏品")
        self.assertAlmostEqual(sum(o["probability"] for o in d["outputs"]), 1.0)

    def test_parse_contract(self):
        self.assertIs(LC.parse_contract("ten"), ContractType.TEN_TO_ONE)
        self.assertIs(LC.parse_contract("五合一"), ContractType.FIVE_TO_ONE)
        with self.assertRaises(ValueError):
            LC.parse_contract("七合一")


if __name__ == "__main__":
    unittest.main(verbosity=2)
