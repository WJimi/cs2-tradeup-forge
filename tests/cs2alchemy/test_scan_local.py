#!/usr/bin/env python3
"""scan.py 的本地候选适配器测试：名字解析、产物定价、计划形状。

不联网：用假客户端 + 临时缓存目录。跑法：

    python -X utf8 tests/cs2alchemy/test_scan_local.py
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SRC = Path(__file__).resolve().parents[2] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from services import scan                                                        # noqa: E402
from app import shell                                                       # noqa: E402
from domain.enums import WearQuality                    # noqa: E402
from services import local_candidates as LC             # noqa: E402
from services.local_candidates import MarketRef, TierRef  # noqa: E402


class FakeClient:
    """只实现解析链路用到的三个方法。"""

    def __init__(self):
        self.searches: list[str] = []
        self.rows = {
            "MP9 | 暴风呼啸": [
                {"id": 1, "name": "MP9 | 暴风呼啸 (久经沙场)",
                 "market_hash_name": "MP9 | Storm Camo (Field-Tested)"},
                {"id": 2, "name": "MP9 | 暴风呼啸 (略有磨损)",
                 "market_hash_name": "MP9 | Storm Camo (Minimal Wear)"},
            ],
            "格洛克 18 型 | 城里的月光": [
                {"id": 3, "name": "格洛克 18 型 | 城里的月光 (久经沙场)",
                 "market_hash_name": "Glock-18 | Moonrise (Field-Tested)"},
            ],
        }
        self.infos = {1: {"buff_id": 111, "buff_sell_price": 0.44}}
        self.prices = {
            "MP9 | Storm Camo (Field-Tested)": {
                "goodId": 1, "buffSellPrice": 0.50, "buffSellNum": 9},
            "MP9 | Storm Camo (Minimal Wear)": {
                "goodId": 2, "buffSellPrice": 0.90, "buffSellNum": 3},
            "Glock-18 | Moonrise (Field-Tested)": {
                "goodId": 3, "buffSellPrice": 2.00, "buffSellNum": 5},
        }
        self.fail_search = False

    def search_good_id(self, text, *, page_size=50, page_index=1):
        self.searches.append(text)
        if self.fail_search:
            raise RuntimeError("network down")
        return self.rows.get(text, [])

    def good_info(self, good_id):
        return self.infos.get(good_id, {})

    def price_batch(self, names):
        return {n: self.prices[n] for n in names if n in self.prices}


class MarketRefTests(unittest.TestCase):
    def test_resolve_variants_prices_and_buff_id(self):
        client = FakeClient()
        with tempfile.TemporaryDirectory() as d:
            refs = LC.resolve_market_refs(
                ["MP9 | 暴风呼啸"], client=client,
                cache_path=Path(d) / "cache.json")
        ref = refs["MP9 | 暴风呼啸"]
        self.assertEqual(set(ref.tiers), {WearQuality.FT, WearQuality.MW})
        self.assertEqual(ref.buff_id, 111)
        self.assertAlmostEqual(ref.tiers[WearQuality.FT].sell_price, 0.50)
        self.assertAlmostEqual(ref.tiers[WearQuality.MW].sell_price, 0.90)
        self.assertAlmostEqual(ref.min_price, 0.50)

    def test_second_resolve_uses_cache(self):
        client = FakeClient()
        with tempfile.TemporaryDirectory() as d:
            cache = Path(d) / "cache.json"
            LC.resolve_market_refs(["MP9 | 暴风呼啸"], client=client,
                                   cache_path=cache)
            client.fail_search = True
            refs = LC.resolve_market_refs(["MP9 | 暴风呼啸"], client=client,
                                          cache_path=cache)
        self.assertIn("MP9 | 暴风呼啸", refs)
        self.assertEqual(refs["MP9 | 暴风呼啸"].buff_id, 111)

    def test_price_weighted_and_fallback(self):
        ref = MarketRef(query="x", tiers={
            WearQuality.FT: TierRef(WearQuality.FT, 1, "a", sell_price=1.00),
            WearQuality.MW: TierRef(WearQuality.MW, 2, "b", sell_price=2.00),
        })
        price, basis = ref.price({WearQuality.FT: 0.75, WearQuality.MW: 0.25})
        self.assertAlmostEqual(price, 1.25)
        self.assertEqual(basis, "磨损分布加权")
        # 缺一档价 → 不拿部分质量冒充，退回最低档
        ref2 = MarketRef(query="x", tiers={
            WearQuality.FT: TierRef(WearQuality.FT, 1, "a", sell_price=1.00),
        })
        price, basis = ref2.price({WearQuality.FT: 0.75, WearQuality.MW: 0.25})
        self.assertAlmostEqual(price, 1.00)
        self.assertEqual(basis, "最低档位（保守下界）")

    def test_unresolved_is_empty_not_guessed(self):
        client = FakeClient()
        with tempfile.TemporaryDirectory() as d:
            refs = LC.resolve_market_refs(["查无此皮"], client=client,
                                          cache_path=Path(d) / "cache.json")
        self.assertEqual(refs["查无此皮"].tiers, {})
        self.assertIsNone(refs["查无此皮"].min_price)
        self.assertTrue(refs["查无此皮"].note)


def _args(**kw):
    base = dict(top=5, local_contract="ten", local_rarity=None,
                local_max_collections=1, local_band=(0.15, 0.18),
                local_offline=False)
    base.update(kw)
    return SimpleNamespace(**base)


def _recipe_and_dict(*, output_mass=True):
    slot = SimpleNamespace(item=SimpleNamespace(cn_name="MP9 | 暴风呼啸"), count=10)
    recipe = SimpleNamespace(slots=[slot], stable_id="ten_to_one:Mil-Spec:1x10",
                             wear_status="computed")
    d = {
        "recipe": "甲 X 乙", "display_title": "甲 X 乙",
        "rarity_id": "rarity_rare_weapon", "contract_size": 10,
        "inputs": [{"cn": "MP9 | 暴风呼啸", "name": "MP9 | 暴风呼啸",
                    "count": 10, "bin_lo": 0.15, "bin_hi": 0.18,
                    "min_float": 0.0, "max_float": 0.6}],
        "outputs": [{"cn": "格洛克 18 型 | 城里的月光", "name": "格洛克 18 型 | 城里的月光",
                     "probability": 1.0, "price": None,
                     **({"quality_mass": {"FT": 1.0}} if output_mass else {})}],
    }
    return recipe, d


def _refs(output_price=2.0):
    return {
        "MP9 | 暴风呼啸": MarketRef(query="MP9 | 暴风呼啸", tiers={
            # 略有磨损更便宜，但材料买在 0.15~0.18（久经沙场），必须用 FT 的价
            WearQuality.FT: TierRef(WearQuality.FT, 1, "MP9 | Storm Camo (Field-Tested)",
                                    buff_id=111, sell_price=0.50),
            WearQuality.MW: TierRef(WearQuality.MW, 2, "MP9 | Storm Camo (Minimal Wear)",
                                    buff_id=111, sell_price=0.10),
        }),
        "格洛克 18 型 | 城里的月光": MarketRef(query="格洛克 18 型 | 城里的月光", tiers={
            WearQuality.FT: TierRef(WearQuality.FT, 3, "Glock-18 | Moonrise (Field-Tested)",
                                    buff_id=333, sell_price=output_price),
        }),
    }


class LocalPlansTests(unittest.TestCase):
    def _run(self, refs, args_kw=None, **kw):
        recipe, d = _recipe_and_dict(**kw)
        with mock.patch.object(scan.LC, "generate", return_value=[recipe]), \
             mock.patch.object(scan.LC, "load_context", return_value=None), \
             mock.patch.object(scan.LC, "as_recipe_dicts", return_value=[d]), \
             mock.patch.object(scan.LC, "resolve_market_refs", return_value=refs):
            return scan.local_plans("token", _args(**(args_kw or {})))

    def test_plan_shape_cost_and_buff_url(self):
        plans, skipped, version = self._run(_refs())
        self.assertEqual(skipped, [])
        self.assertEqual(version, "local")
        p = plans[0]
        self.assertEqual(p["id"], scan._stable_id("ten_to_one:Mil-Spec:1x10"))
        self.assertAlmostEqual(p["recipe"]["cost"], 5.0)      # 10 × ¥0.50
        self.assertAlmostEqual(p["recipe"]["expected_value"], 2.0)
        self.assertAlmostEqual(p["recipe"]["roi"], -0.6)
        self.assertIn("buff.163.com/goods/111", p["items"][0]["buff_url"])
        self.assertEqual(p["items"][0]["buff_id"], 111)
        # 窗口在久经沙场，就不能拿更便宜的略有磨损价来充数
        self.assertIn("Field-Tested", p["items"][0]["name"])
        # 产物也要落真实档位名，下游 attach_buff_prices 才能按 market_hash_name 核价
        self.assertEqual(p["recipe"]["outputs"][0]["name"],
                         "Glock-18 | Moonrise (Field-Tested)")
        self.assertEqual(p["recipe"]["outputs"][0]["price_basis"], "磨损分布加权")
        self.assertEqual(p["_key"], ("local", "ten_to_one:Mil-Spec:1x10"))

    def test_offset_advances_to_next_batch(self):
        r0, d0 = _recipe_and_dict()
        r1, d1 = _recipe_and_dict()
        d1["display_title"] = d1["recipe"] = "第二份"
        with mock.patch.object(scan.LC, "generate", return_value=[r0, r1]) as gen, \
             mock.patch.object(scan.LC, "load_context", return_value=None), \
             mock.patch.object(scan.LC, "as_recipe_dicts", return_value=[d1]), \
             mock.patch.object(scan.LC, "resolve_market_refs", return_value=_refs()):
            plans, _skipped, _v = scan.local_plans(
                "token", _args(top=1, local_offset=1))
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["title"], "第二份")
        self.assertEqual(gen.call_args.kwargs["limit"], 2)

    def test_missing_material_price_skips_whole_recipe(self):
        refs = _refs()
        refs["MP9 | 暴风呼啸"] = MarketRef(query="MP9 | 暴风呼啸", tiers={})
        plans, skipped, _v = self._run(refs)
        self.assertEqual(plans, [])
        self.assertIn("缺 buff_id/价", skipped[0]["why"])

    def test_missing_output_price_skips_whole_recipe(self):
        plans, skipped, _v = self._run(_refs(output_price=None))
        self.assertEqual(plans, [])
        self.assertIn("产物缺价", skipped[0]["why"])

    def test_no_mass_uses_conservative_tier(self):
        plans, _skipped, _v = self._run(_refs(), output_mass=False)
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["recipe"]["outputs"][0]["price_basis"],
                         "最低档位（保守下界）")

    def test_no_band_uses_global_min_material_price(self):
        # 没给磨损窗口时无法判断该买哪一档，只能取全皮肤最低价（乐观口径，
        # 和配方站的算法一致）；真实成本仍要由 BUFF 实测纠正。
        plans, _skipped, _v = self._run(
            _refs(), args_kw={"local_band": None}, output_mass=False)
        self.assertEqual(len(plans), 1)
        self.assertAlmostEqual(plans[0]["recipe"]["cost"], 1.0)   # 10 × ¥0.10
        self.assertIn("Minimal Wear", plans[0]["items"][0]["name"])


class ShellLocalArgsTests(unittest.TestCase):
    def test_env_overrides(self):
        env = {"CS2_LOCAL_BAND": "0.15,0.18",
               "CS2_LOCAL_RARITY": "军规级,受限级",
               "CS2_LOCAL_COLLECTIONS": "2",
               "CS2_LOCAL_CONTRACT": "five"}
        with mock.patch.dict(os.environ, env, clear=False):
            a = shell._local_args(10, 5)
        self.assertEqual(a.top, 10)
        self.assertEqual(a.local_offset, 5)
        self.assertEqual(a.local_band, (0.15, 0.18))
        self.assertEqual(a.local_rarity, ["军规级", "受限级"])
        self.assertEqual(a.local_max_collections, 2)
        self.assertEqual(a.local_contract, "five")


if __name__ == "__main__":
    unittest.main(verbosity=2)


class RankedLocalPlansTests(unittest.TestCase):
    """排名模式（正偏度搜索）的接线：候选来自 local_search，材料按各自窗口取档位价。"""

    def test_ranked_uses_search_and_per_slot_tier(self):
        recipe, d = _recipe_and_dict()
        cand = SimpleNamespace(key=("Mil-Spec", "FT", ((1, 10),)), recipe=recipe)
        with mock.patch.object(scan.LC, "load_context", return_value=None), \
             mock.patch.object(scan.LC, "as_recipe_dicts", return_value=[d]), \
             mock.patch.object(scan.LC, "resolve_market_refs", return_value=_refs()), \
             mock.patch("services.local_search.search", return_value=[cand]) as srch:
            plans, skipped, version = scan.local_plans(
                "token", _args(top=1, local_ranked=True, local_budget=30.0))
        self.assertEqual(version, "local")
        self.assertEqual(skipped, [])
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["_search_key"], cand.key)
        # 窗口在久经沙场（0.15），必须取 FT 的 ¥0.50，而不是更便宜的 MW ¥0.10
        self.assertAlmostEqual(plans[0]["recipe"]["cost"], 5.0)
        self.assertIn("Field-Tested", plans[0]["items"][0]["name"])
        self.assertEqual(srch.call_args.args[0], 30.0)

    def test_ranked_without_budget_returns_reason(self):
        with mock.patch("services.local_search.search") as srch:
            plans, skipped, _v = scan.local_plans(
                "token", _args(top=1, local_ranked=True, local_budget=0.0))
        self.assertEqual(plans, [])
        self.assertIn("现金", skipped[0]["why"])
        srch.assert_not_called()
