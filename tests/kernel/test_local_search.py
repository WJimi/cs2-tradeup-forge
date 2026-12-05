#!/usr/bin/env python3
"""本地正偏度搜索的离线测试：结构评分、地板/赔率、硬排除与「永远出结果」。

用合成数据（两个收藏品、两个稀有度档），不联网、不读真实数据集：

    python -X utf8 tests/kernel/test_local_search.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

SRC = Path(__file__).resolve().parents[2] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from catalog.candidates import forecast_band                           # noqa: E402
from catalog.local_search import (                                        # noqa: E402
    band_of,
    build_offers,
    fast_eval,
    search,
)
from catalog.pools import Pools                                           # noqa: E402
from domain.enums import ItemKind, Rarity, WearQuality                    # noqa: E402
from domain.models import ItemDef                                         # noqa: E402
from app import panels_detail                                             # noqa: E402


def item(iid: int, cn: str, rarity: Rarity, lo: float, hi: float, *,
         cid: int = 1, trusted: bool = True) -> ItemDef:
    return ItemDef(
        item_id=iid, market_hash_name=cn, cn_name=cn, rarity=rarity,
        kind=ItemKind.NORMAL, min_float=lo, max_float=hi,
        range_trusted=trusted, collection_id=cid, container_ids=(cid,))


def prices(cid1_jackpot: float = 30.0, cid2_out: float = 4.0,
           cid1_other: float = 6.0):
    """五档价都给：精确评估需要覆盖产物可能落到的每个档位。"""
    tiers = (WearQuality.FN, WearQuality.MW, WearQuality.FT,
             WearQuality.WW, WearQuality.BS)

    def spread(mid: float) -> dict[WearQuality, float]:
        return {q: mid * f for q, f in zip(tiers, (0.85, 0.95, 1.0, 0.97, 0.9))}

    return {
        "AK-47 | 甲": spread(1.0),
        "M4A4 | 乙": spread(0.5),
        "AWP | 丙": spread(cid1_other),
        "AWP | 丁": spread(cid1_jackpot),
        "SSG 08 | 戊": spread(cid2_out),
    }


def make_pools() -> Pools:
    items = [
        # 材料：两个收藏品的消费级
        item(1, "AK-47 | 甲 (久经沙场)", Rarity.CONSUMER, 0.0, 1.0, cid=1),
        item(2, "M4A4 | 乙 (久经沙场)", Rarity.CONSUMER, 0.0, 1.0, cid=2),
        # 产物：cid1 的工业级池里有一件大奖；cid2 只有一件平庸产物
        item(11, "AWP | 丙 (久经沙场)", Rarity.INDUSTRIAL, 0.0, 1.0, cid=1),
        item(12, "AWP | 丁 (久经沙场)", Rarity.INDUSTRIAL, 0.0, 1.0, cid=1),
        item(21, "SSG 08 | 戊 (久经沙场)", Rarity.INDUSTRIAL, 0.0, 1.0, cid=2),
    ]
    return Pools.from_items(items)


class BandTests(unittest.TestCase):
    def test_band_of_matches_global_thresholds(self):
        self.assertEqual(band_of(WearQuality.FT), (0.15, 0.38))
        self.assertEqual(band_of(WearQuality.MW), (0.07, 0.15))
        self.assertEqual(band_of(WearQuality.FN), (0.0, 0.07))


class OfferTests(unittest.TestCase):
    def test_picks_cheapest_covering_skin(self):
        pools = make_pools()
        offers = build_offers(pools, Rarity.CONSUMER, WearQuality.FT, prices())
        # cid1 只有一件材料；价格取 FT 档
        self.assertIn(1, offers)
        self.assertAlmostEqual(offers[1].price, 1.0)
        self.assertAlmostEqual(offers[1].bin_lo, 0.15)
        self.assertAlmostEqual(offers[1].bin_hi, 0.38)

    def test_untrusted_range_is_not_used(self):
        pools = Pools.from_items([
            item(1, "AK-47 | 甲 (久经沙场)", Rarity.CONSUMER, 0.0, 1.0,
                 cid=1, trusted=False),
        ])
        self.assertEqual(
            build_offers(pools, Rarity.CONSUMER, WearQuality.FT, prices()), {})

    def test_budget_excludes_expensive_collection(self):
        pools = make_pools()
        # 单件材料价 > budget 的收藏品不会进 offers；能当 1~9 件辅料的先保留，
        # 具体 k 件总成本是否超 budget 在 fast_eval 里卡死。
        offers = build_offers(pools, Rarity.CONSUMER, WearQuality.FT, prices(),
                              budget=0.8)          # 单件 ¥1.0 > ¥0.8
        self.assertNotIn(1, offers)
        self.assertIn(2, offers)                 # 单件 ¥0.5 <= ¥0.8

    def test_depth_filters_illiquid_materials(self):
        pools = make_pools()
        depths = {"AK-47 | 甲": {WearQuality.FT: 3}, "M4A4 | 乙": {WearQuality.FT: 20}}
        offers = build_offers(pools, Rarity.CONSUMER, WearQuality.FT, prices(),
                              depths_by_skin=depths)
        # cid1 在售只有 3 件：不能做 10 件纯单箱，但可作 <=3 件辅料
        self.assertIsNone(fast_eval(Rarity.CONSUMER, WearQuality.FT, {1: 10},
                                    offers, pools, prices(), budget=30.0))
        self.assertIsNotNone(fast_eval(Rarity.CONSUMER, WearQuality.FT, {1: 3, 2: 7},
                                       offers, pools, prices(), budget=30.0))


class FastEvalTests(unittest.TestCase):
    def test_positive_skew_structure(self):
        pools = make_pools()
        offers = build_offers(pools, Rarity.CONSUMER, WearQuality.FT, prices())
        c = fast_eval(Rarity.CONSUMER, WearQuality.FT, {1: 10}, offers, pools,
                      prices(), budget=30.0)
        self.assertIsNotNone(c)
        self.assertAlmostEqual(c.cost, 10.0)
        # 两件产物各 50%：¥6 与 ¥30 → 期望 18
        self.assertAlmostEqual(c.ev, 18.0)
        self.assertAlmostEqual(c.win, 0.5)
        self.assertAlmostEqual(c.floor, 6.0)
        self.assertAlmostEqual(c.ceiling, 30.0)
        self.assertGreater(c.score, 0)
        self.assertEqual(c.labels, ())

    def test_no_upside_is_excluded(self):
        pools = make_pools()
        offers = build_offers(pools, Rarity.CONSUMER, WearQuality.FT, prices())
        # cid2 的唯一产物 ¥4，成本 ¥5 → 连最好结果都不够本
        self.assertIsNone(fast_eval(Rarity.CONSUMER, WearQuality.FT, {2: 10},
                                    offers, pools, prices(), budget=30.0))

    def test_zero_floor_lottery_is_labelled_and_ranks_lower(self):
        pools = make_pools()
        cheap = prices(cid1_jackpot=30.0, cid2_out=4.0)
        lottery = prices(cid1_jackpot=300.0, cid2_out=4.0, cid1_other=2.0)
        offers_c = build_offers(pools, Rarity.CONSUMER, WearQuality.FT, cheap)
        offers_l = build_offers(pools, Rarity.CONSUMER, WearQuality.FT, lottery)
        good = fast_eval(Rarity.CONSUMER, WearQuality.FT, {1: 10}, offers_c,
                         pools, cheap, budget=30.0)
        # 大奖拉高期望、但另一半产物只有 ¥2（地板 20%）→ 必须带「地板低」标签
        lot = fast_eval(Rarity.CONSUMER, WearQuality.FT, {1: 10}, offers_l,
                        pools, lottery, budget=30.0)
        self.assertIn("地板低", lot.labels)
        self.assertGreater(lot.score, 0)          # 仍然给出结果，不枪毙
        self.assertGreater(lot.score / lot.cost, good.score / good.cost * 0.5)


class SearchTests(unittest.TestCase):
    def test_returns_ranked_candidates_and_excludes(self):
        pools = make_pools()
        out = search(pools, prices(), budget=30.0,
                     rarities=[Rarity.CONSUMER],
                     tiers=[WearQuality.FT],
                     max_collections=2, top=5, detail=10)
        self.assertTrue(out)
        # 纯 cid1 的正偏度结构应排第一
        self.assertEqual(out[0].collections, ((1, 10),))
        self.assertTrue(out[0].exact)
        self.assertIsNotNone(out[0].recipe)
        # 排除第一份后不再出现
        again = search(pools, prices(), budget=30.0,
                       rarities=[Rarity.CONSUMER],
                       tiers=[WearQuality.FT],
                       max_collections=2, top=5, detail=10,
                       exclude={out[0].key})
        self.assertNotIn(out[0].key, [c.key for c in again])
        self.assertTrue(again)

    def test_never_returns_empty_when_upside_exists(self):
        # 即使所有候选都是负期望，也要按结构分给出前 N（不报「筛子太严」）
        pools = make_pools()
        bad = prices(cid1_jackpot=12.0, cid2_out=4.0)
        out = search(pools, bad, budget=30.0,
                     rarities=[Rarity.CONSUMER],
                     tiers=[WearQuality.FT],
                     max_collections=1, top=3, detail=10)
        self.assertTrue(out)
        self.assertTrue(any("负期望" in c.labels for c in out)
                        or all(c.ev >= 0 for c in out))

    def test_missing_price_never_guessed(self):
        pools = make_pools()
        partial = prices()
        partial["AWP | 丁"] = {}                  # 大奖没价 → 不拿别的档冒充
        out = search(pools, partial, budget=30.0,
                     rarities=[Rarity.CONSUMER],
                     tiers=[WearQuality.FT],
                     max_collections=1, top=3, detail=10)
        self.assertFalse(any(("1" in str(c.key)) for c in out if c.key[2] == ((1, 10),)))

    def test_positive_net_always_outscores_negative_net_regardless_of_cost(self):
        from catalog.local_search import score_of
        # 成本 ¥20 净赚 +¥5 的正期望单，分数必须远高于 成本 ¥700 净亏 -¥20 的高额负期望单
        s_pos = score_of(ev=25.0, win=0.4, avg_win=15.0, avg_loss=1.6, floor=18.0, cost=20.0)
        s_neg = score_of(ev=680.0, win=0.4, avg_win=80.0, avg_loss=86.0, floor=550.0, cost=700.0)
        self.assertGreater(s_pos, s_neg * 50)


class ViewModelAndScanCacheTests(unittest.TestCase):
    def test_viewmodels_schema_and_list(self):
        from services import viewmodels as VM
        vm_today = VM.today_viewmodel({"balance": 1000.0})
        self.assertEqual(vm_today["schema"], 1)
        self.assertEqual(vm_today["balance"], 1000.0)
        self.assertIn("kpi", vm_today)
        vm_list = VM.list_viewmodel({"balance": 100.0, "page_size": 5})
        self.assertEqual(vm_list["schema"], 1)
        self.assertEqual(vm_list["source"], "local")
        self.assertLessEqual(len(vm_list["rows"]), 5)
        if vm_list["rows"]:
            r0 = vm_list["rows"][0]
            self.assertIn("detail_id", r0)
            self.assertEqual(r0["price_precision"], "quality")

    def test_scan_plans_reuses_item_cache_within_batch(self):
        import types
        from unittest import mock
        from services import scan
        item_a = {"cn": "AK-47 | 甲 (久经沙场)", "name": "AK-47 | A (Field-Tested)",
                  "buff_id": 1001, "buff_url": "https://buff.163.com/goods/1001",
                  "bin_lo": 0.15, "bin_hi": 0.25, "count": 5}
        item_a2 = {**item_a, "count": 3}
        recipe = {"recipe": "测试", "cost": 5.0, "expected_value": 8.0, "roi": 0.6,
                  "outputs": [{"cn": "AWP | 丙", "probability": 1.0, "price": 8.0}]}
        plans = [
            {"id": 1, "title": "P1", "recipe": recipe, "items": [item_a]},
            {"id": 2, "title": "P2", "recipe": recipe, "items": [item_a2]},
        ]
        calls = []

        def fake_bookmark(items, **kw):
            calls.append([it["count"] for it in items])
            return [{
                "title": it["cn"], "want": it["count"], "want_total": it["count"],
                "picked": [{"wear": 0.16 + i * 0.001, "price": 1.0, "orderid": f"o{i}"}
                           for i in range(it["count"])],
                "failed": [], "seen_in_range": 10, "url": it["buff_url"],
                "bin_lo": it["bin_lo"], "bin_hi": it["bin_hi"],
            } for it in items]

        fake_mod = types.SimpleNamespace(bookmark_items=fake_bookmark,
                                          session_page=lambda **kw: object())
        with mock.patch.dict(sys.modules, {"adapters.focus_buy": fake_mod}):
            res = scan.scan_plans(plans, max_pages=1)
        # 两个计划共用同一款材料，浏览器只该被调用 1 次（按最大需求 5 件取），第 2 份直接切片取 3 件
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], [5])
        self.assertEqual(res[0]["got"], 5)
        self.assertAlmostEqual(res[0]["real_cost"], 5.0)
        self.assertEqual(res[1]["got"], 3)
        self.assertAlmostEqual(res[1]["real_cost"], 3.0)


class BandPositionTests(unittest.TestCase):
    """「按最低价买到的货在窗口哪个位置」——2026-11-17 真实事故的修复。"""

    def test_forecast_band_narrows_to_the_measured_span(self):
        lo, hi = forecast_band(0.0, 0.07, (0.55, 0.83))
        self.assertAlmostEqual(lo, 0.0385, places=6)
        self.assertAlmostEqual(hi, 0.0581, places=6)

    def test_degenerate_span_keeps_a_distribution(self):
        lo, hi = forecast_band(0.0, 0.07, (0.5, 0.5))
        self.assertLess(lo, hi)              # 不塌成一个点

    def test_band_position_falls_back_when_samples_are_few(self):
        import tempfile
        from services.calibration import BAND_POS_DEFAULT, band_position
        with tempfile.TemporaryDirectory() as d:
            bp = band_position(d)
        self.assertIn("默认值", bp.source)
        self.assertAlmostEqual(bp.position, BAND_POS_DEFAULT)

    def test_band_position_measures_actual_purchases(self):
        import tempfile
        from pathlib import Path as P
        from services.calibration import band_position
        rows = "".join(f"| {i + 1} | {0.055 + i * 0.0001:.10f} | ¥0.50 |\n" for i in range(10))
        sections = "".join(
            f"## {n}. FN57 | 午夜喷涂 (崭新出厂)\n\n"
            f"需要 10 件，本单 10 件，小计 ¥5.00（区间内共见到 10 件，磨损 0.0~0.07）\n\n"
            f"| # | 磨损(0.0-0.07) | 价格 |\n| --- | --- | --- |\n" + rows + "\n"
            for n in range(1, 5))          # 4 组 × 10 件 = 40 个样本，过 MIN_SAMPLES 门槛
        text = ("# 采购清单（已关注）\n\n- 生成时间：2026-11-17 16:26\n"
                "- 配方 id：1234567　版本：local\n"
                "- 配方：甲 X 乙\n- 合计 ￥5.00，售出 ￥（待填）\n- 汰换产出：（待填）\n\n"
                + sections)
        with tempfile.TemporaryDirectory() as d:
            (P(d) / "buy_list_20261117-1626_1234567.md").write_text(text, encoding="utf-8")
            bp = band_position(d)
        # 0.055/0.07 ≈ 0.79（每一件都在区间上沿）→ 绝不能量出 0.5
        self.assertAlmostEqual(bp.mean_of("FN"), 0.79, delta=0.02)
        self.assertEqual(bp.n, 40)


class RealiseWearTests(unittest.TestCase):
    """买完之后用**实际磨损**重算产物档位（2026-11-17：预估全崭新，实际全略磨）。"""

    def _recipe(self):
        return {
            "inputs": [
                {"cn": "FN57 | 午夜喷涂 (崭新出厂)", "count": 6,
                 "bin_lo": 0.0, "bin_hi": 0.07, "min_float": 0.0, "max_float": 1.0},
                {"cn": "P250 | 建构主义者 (崭新出厂)", "count": 4,
                 "bin_lo": 0.0, "bin_hi": 0.07, "min_float": 0.0, "max_float": 0.35},
            ],
            "outputs": [
                {"cn": "MAC-10 | 鼠鼠我呀 (崭新出厂)", "probability": 0.5,
                 "min_float": 0.0, "max_float": 0.9, "price": 13.4},
                {"cn": "格洛克 18 型 | 凫色涂鸦 (崭新出厂)", "probability": 0.5,
                 "min_float": 0.0, "max_float": 0.5, "price": 2.33},
            ],
        }

    def _summary(self):
        a = [0.0538056865, 0.0577558279, 0.0634231120, 0.0697723851, 0.0699076280, 0.0659041628]
        b = [0.0419071056, 0.0434575491, 0.0435515493, 0.0457256623]
        return [{"picked": [{"wear": w, "price": 0.59} for w in a]},
                {"picked": [{"wear": w, "price": 0.70} for w in b]}]

    def test_recomputes_tier_from_real_floats(self):
        from services.run_pipeline import realise_wear
        res = realise_wear(self._recipe(), self._summary())
        self.assertIsNotNone(res)
        self.assertAlmostEqual(res["avg_u"], 0.087955, places=5)
        tiers = {o["cn"]: o["tier"] for o in res["outputs"]}
        # 0.9 区间的产物：0.088*0.9 = 0.079 → 略有磨损（旧口径会算成崭新出厂）
        self.assertEqual(tiers["MAC-10 | 鼠鼠我呀 (崭新出厂)"], "略有磨损")
        # 0.5 区间的产物仍落在崭新出厂 —— 声明的是"逐件重算"，不是一刀切
        self.assertEqual(tiers["格洛克 18 型 | 凫色涂鸦 (崭新出厂)"], "崭新出厂")

    def test_missing_range_returns_none(self):
        from services.run_pipeline import realise_wear
        recipe = self._recipe()
        recipe["inputs"][0].pop("max_float")
        self.assertIsNone(realise_wear(recipe, self._summary()))

    def test_local_plans_sets_stable_recipe_id(self):
        """清单文件名里的 id 曾写成 0（`buy_list_..._0.md`）——本地配方必须带 id。"""
        from unittest import mock
        from services import scan
        slot = SimpleNamespace(item=SimpleNamespace(cn_name="AK-47 | 甲"), count=10)
        recipe = SimpleNamespace(slots=[slot], stable_id="ten_to_one:Mil-Spec:1x10",
                                 wear_status="computed")
        d = {
            "recipe": "甲", "display_title": "甲", "rarity_id": "rarity_rare_weapon",
            "contract_size": 10,
            "inputs": [{"cn": "AK-47 | 甲", "name": "AK-47 | 甲", "count": 10,
                        "bin_lo": 0.15, "bin_hi": 0.18,
                        "min_float": 0.0, "max_float": 1.0}],
            "outputs": [{"cn": "AWP | 丙 (久经沙场)", "name": "AWP | 丙 (久经沙场)",
                         "probability": 1.0, "price": None}],
        }
        from services.local_candidates import MarketRef, TierRef
        refs = {
            "AK-47 | 甲": MarketRef(query="AK-47 | 甲", tiers={
                WearQuality.FT: TierRef(WearQuality.FT, 1, "AK-47 | A (Field-Tested)",
                                        buff_id=111, sell_price=0.5)}),
            "AWP | 丙 (久经沙场)": MarketRef(query="AWP | 丙 (久经沙场)", tiers={
                WearQuality.FT: TierRef(WearQuality.FT, 2, "AWP | C (Field-Tested)",
                                        buff_id=222, sell_price=2.0)}),
        }
        cand = SimpleNamespace(key=("Mil-Spec", "FT", ((1, 10),)), recipe=recipe)
        # 先确保 services.local_search 已导入：否则下面的 load_context 替身会被它
        # 在 `with` 块内首次 import 时绑走，污染其它测试。
        import services.local_search  # noqa: F401
        with mock.patch.object(scan.LC, "load_context", return_value=None), \
             mock.patch.object(scan.LC, "as_recipe_dicts", return_value=[d]), \
             mock.patch.object(scan.LC, "resolve_market_refs", return_value=refs), \
             mock.patch("services.local_search.search", return_value=[cand]):
            from app import shell
            args = shell._local_args(top=1, offset=0, budget=30.0)
            plans, _skipped, _v = scan.local_plans("token", args)
        self.assertTrue(plans)
        self.assertGreater(int(plans[0]["recipe"]["_id"] or 0), 0)
        self.assertEqual(plans[0]["recipe"]["_id"], plans[0]["id"])


class ValidateAndRepriceTests(unittest.TestCase):
    """入口/出口自检 + 档位变化后重新报价（2026-11-18 用户报告）。"""

    def _recipe(self, *, price=11.0, prob=0.2):
        return {
            "recipe": "甲", "_id": 1, "_version": "local", "cost": 5.0,
            "inputs": [{"cn": "Tec-9 | 苏丹 (略有磨损)", "count": 10,
                        "bin_lo": 0.07, "bin_hi": 0.15,
                        "min_float": 0.0, "max_float": 1.0}],
            "outputs": [{"cn": "Tec-9 | 苏丹 (略有磨损)", "probability": prob,
                         "price": price, "min_float": 0.0, "max_float": 1.0}],
        }

    def test_validate_catches_missing_price_and_wrong_count(self):
        from services.run_pipeline import validate_recipe
        r = self._recipe(price=None)
        r["inputs"][0]["count"] = 9
        issues = validate_recipe(r)
        self.assertTrue(any("缺价" in x for x in issues))
        self.assertTrue(any("9 件" in x for x in issues))

    def test_validate_clean_recipe_has_no_issues(self):
        from services.run_pipeline import validate_recipe
        self.assertEqual(validate_recipe(self._recipe()), [])

    def test_list_recomputes_price_at_realised_tier(self):
        """档位从略有磨损掉到久经沙场时，价格必须换成该档的价，不能沿用旧档。"""
        import tempfile
        from services import lists as list_io
        r = self._recipe()
        summary = [{"title": "Tec-9 | 苏丹", "want": 10, "want_total": 10,
                    "bin_lo": 0.07, "bin_hi": 0.15, "seen_in_range": 30,
                    "failed": [], "picked": [{"wear": 0.16, "price": 0.3}] * 10}]
        from services import local_search as LS
        from domain.enums import WearQuality
        # 不依赖本机 tmp/tier-index.json：注入一份合成快照，CI/开源仓库也能跑。
        saved = (LS._PRICES, LS._DEPTHS, LS._GOOD_META, LS._CACHE_KEY)
        LS._PRICES = {"Tec-9 | 苏丹": {WearQuality.FT: 4.70, WearQuality.MW: 11.00}}
        LS._DEPTHS = {}
        LS._GOOD_META = {}
        LS._CACHE_KEY = LS._cache_key(None)
        try:
            with tempfile.TemporaryDirectory() as d:
                old = list_io.TMP
                list_io.TMP = Path(d)
                try:
                    out = list_io.write_list(r, 1, summary, dry=True)
                    text = Path(out).read_text(encoding="utf-8")
                finally:
                    list_io.TMP = old
        finally:
            LS._PRICES, LS._DEPTHS, LS._GOOD_META, LS._CACHE_KEY = saved
        row = next(l for l in text.splitlines() if "苏丹" in l and l.startswith("| 1 |"))
        self.assertIn("久经沙场 ⚠（原估 略有磨损）", row)
        self.assertIn("¥4.70", row)                # 久经沙场档的合成快照价
        self.assertIn("原估档 ¥11.00", row)         # 旧价只作为对照出现


class TargetWindowTests(unittest.TestCase):
    """买料窗口必须和预测窗口一致（2026-11：预测档位与实际档位对不上的根因之一）。"""

    def test_recipe_dict_carries_forecast_window_inside_buy_window(self):
        pools = make_pools()
        out = search(pools, prices(), budget=30.0, rarities=[Rarity.CONSUMER],
                     tiers=[WearQuality.FT], max_collections=2, top=1, detail=5)
        self.assertTrue(out)
        d = out[0].recipe.to_recipe_dict()
        for it in d["inputs"]:
            self.assertLessEqual(it["bin_lo"], it["target_lo"] + 1e-12)
            self.assertLessEqual(it["target_lo"], it["target_hi"] + 1e-12)
            self.assertLessEqual(it["target_hi"], it["bin_hi"] + 1e-12)

    def test_target_window_narrows_with_the_measured_span(self):
        from catalog.candidates import forecast_band
        lo, hi = forecast_band(0.45, 0.60, (0.4, 0.8))
        self.assertAlmostEqual(lo, 0.51, places=6)
        self.assertAlmostEqual(hi, 0.57, places=6)


class VerifyRateLimitTests(unittest.TestCase):
    """429 不能让整轮 k 崩掉：单产物详情失败要用批量价兜底（2026-11 实报）。"""

    def test_collect_rows_falls_back_to_batch_price_on_429(self):
        from unittest import mock
        from services import verify
        outs = [{"cn": "AK-47 | 甲 (久经沙场)", "name": "AK-47 | A (Field-Tested)",
                 "probability": 0.5, "price": 9.9}]
        priced = {"AK-47 | A (Field-Tested)": {
            "goodId": 123, "buffSellPrice": 4.2, "buffSellNum": 7}}
        with mock.patch.object(verify, "call_retry",
                               side_effect=SystemExit("[HTTP 429] x　Too Many Requests")):
            rows = verify.collect_rows(outs, priced, "token")
        self.assertAlmostEqual(rows[0]["now"], 4.2)      # 批量价兜底
        self.assertTrue(rows[0]["price_error"])          # 但明确记下详情缺失

    def test_collect_rows_never_raises_when_everything_fails(self):
        from unittest import mock
        from services import verify
        outs = [{"cn": "A", "name": "A", "probability": 1.0, "price": 1.0}]
        priced = {"A": {"goodId": 1}}          # 有 goodId，但批量价也没有
        with mock.patch.object(verify, "call_retry",
                               side_effect=SystemExit("[HTTP 429] x")):
            rows = verify.collect_rows(outs, priced, "token")
        self.assertIsNone(rows[0]["now"])
        self.assertTrue(rows[0]["price_error"])


class OutputPriceChainTests(unittest.TestCase):
    """产物取价链：BUFF 直查 → CSQAQ 兜底 → 缺价，且必须带原因。"""

    def test_buff_direct_price_wins(self):
        from unittest import mock
        from services import verify
        outs = [{"cn": "Tec-9 | 苏丹 (久经沙场)", "name": "Tec-9 | Sudan (Field-Tested)",
                 "probability": 1.0, "price": 11.0, "buff_id": 999}]
        with mock.patch("adapters.buff.sell_order_lowest",
                        return_value={"price": 4.70, "count": 12, "reason": "ok"}), \
             mock.patch.object(verify, "call_retry") as csqaq:
            rows = verify.collect_rows(outs, {}, "token")
        self.assertAlmostEqual(rows[0]["now"], 4.70)
        self.assertEqual(rows[0]["sell_num"], 12)
        self.assertEqual(rows[0]["price_reason"], "ok")
        csqaq.assert_not_called()          # 直查成功就不再打 CSQAQ

    def test_buff_failure_falls_back_to_batch_price(self):
        from unittest import mock
        from services import verify
        outs = [{"cn": "A (久经沙场)", "name": "A", "probability": 1.0,
                 "price": 9.9, "buff_id": 1}]
        priced = {"A": {"goodId": 2, "buffSellPrice": 3.3, "buffSellNum": 5}}
        with mock.patch("adapters.buff.sell_order_lowest",
                        return_value={"reason": "429"}), \
             mock.patch.object(verify, "call_retry",
                               side_effect=SystemExit("[HTTP 429] x")):
            rows = verify.collect_rows(outs, priced, "token")
        self.assertAlmostEqual(rows[0]["now"], 3.3)
        self.assertEqual(rows[0]["price_reason"], "csqaq_fallback")

    def test_no_mapping_is_marked_not_guessed(self):
        from unittest import mock
        from services import verify
        outs = [{"cn": "不存在的皮肤 (久经沙场)", "name": "X", "probability": 1.0,
                 "price": 1.0}]
        with mock.patch.object(verify, "call_retry", side_effect=SystemExit("[HTTP 429]")):
            rows = verify.collect_rows(outs, {}, "token")
        self.assertIsNone(rows[0]["now"])
        self.assertIn(rows[0]["price_reason"], ("no_mapping", "429"))

    def test_buff_id_by_tier_resolves_realised_tier(self):
        from services.local_search import buff_id_by_tier
        bid = buff_id_by_tier("Tec-9 | 苏丹 (久经沙场)")
        self.assertIsInstance(bid, int)
        self.assertGreater(bid, 0)


class RenderPickFallbackTests(unittest.TestCase):
    """实时价缺失时，产物表仍要画（磨损品质 + 概率 + — 价格）。"""

    def test_table_rendered_without_buff_out(self):
        import io
        from contextlib import redirect_stdout
        from app import shell
        recipe = {
            "recipe": "甲 X 乙", "display_title": "甲 X 乙", "_version": "local",
            "cost": 1.36, "rarity_id": "rarity_industrial_weapon",
            "next_rarity_label": "军规级",
            "inputs": [{"cn": "法玛斯 | 半袖式 (破损不堪)", "count": 10,
                        "bin_lo": 0.38, "bin_hi": 0.45,
                        "min_float": 0.0, "max_float": 0.5}],
            "outputs": [
                {"cn": "MP9 | 某皮 (破损不堪)", "probability": 0.5, "price": 0,
                 "quality_mass": {"WW": 1.0}},
                {"cn": "AWP | 另一皮 (略有磨损)", "probability": 0.5, "price": 0,
                 "quality_mass": {"MW": 1.0}},
            ],
        }
        buf = io.StringIO()
        with redirect_stdout(buf):
            panels_detail.render_pick({"real_cost": 1.36, "buff_out": [], "_fee": 0.0},
                              recipe, {"items": recipe["inputs"]})
        out = buf.getvalue()
        self.assertIn("可能产出", out)
        self.assertIn("破损不堪", out)
        self.assertIn("略有磨损", out)
        self.assertIn("50.0%", out)
        self.assertIn("—", out)


class ListWearOrderTests(unittest.TestCase):
    """清单材料行按磨损升序（2026-11-25 用户要求）。"""

    def test_sort_section_sorts_and_renumbers(self):
        from tools.sort_lists import sort_section
        text = ("## 1. A (久经沙场)\n\n需要 3 件，本单 3 件，小计 ¥3.00"
                "（区间内共见到 3 件，磨损 0.15~0.38）\n\n"
                "| # | 磨损(0.15-0.38) | 价格 |\n| --- | --- | --- |\n"
                "| 1 | 0.3000000000 | ¥1.00 |\n"
                "| 2 | 0.1600000000 | ¥1.00 |\n"
                "| 3 | 0.2000000000 | ¥1.00 |\n")
        new, changed = sort_section(text)
        self.assertTrue(changed)
        rows = [l for l in new.splitlines() if l.startswith("| ") and l[2].isdigit()]
        self.assertIn("0.1600000000", rows[0])
        self.assertIn("0.2000000000", rows[1])
        self.assertIn("0.3000000000", rows[2])
        self.assertTrue(rows[0].startswith("| 1 |"))
        self.assertTrue(rows[2].startswith("| 3 |"))

    def test_write_list_writes_materials_in_wear_order(self):
        import tempfile
        from services import lists as list_io
        recipe = {
            "recipe": "甲", "_id": 1, "_version": "local", "cost": 2.0,
            "inputs": [{"cn": "A (久经沙场)", "count": 3, "bin_lo": 0.15,
                        "bin_hi": 0.38, "min_float": 0.0, "max_float": 1.0}],
            "outputs": [{"cn": "B (久经沙场)", "probability": 1.0, "price": 5.0,
                         "min_float": 0.0, "max_float": 1.0}],
        }
        summary = [{"title": "A", "want": 3, "want_total": 3, "bin_lo": 0.15,
                    "bin_hi": 0.38, "seen_in_range": 10, "failed": [],
                    "picked": [{"wear": 0.30, "price": 0.5},
                               {"wear": 0.16, "price": 0.5},
                               {"wear": 0.20, "price": 0.5}]}]
        with tempfile.TemporaryDirectory() as d:
            old = list_io.TMP
            list_io.TMP = Path(d)
            try:
                out = list_io.write_list(recipe, 1, summary, dry=True)
                text = Path(out).read_text(encoding="utf-8")
            finally:
                list_io.TMP = old
        vals = []
        for line in text.splitlines():
            if not line.startswith("| "):
                continue
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) != 3:
                continue
            try:
                vals.append(float(cells[1]))
            except ValueError:
                continue
        self.assertEqual(vals, [0.16, 0.20, 0.30])


class RealizedRepriceTests(unittest.TestCase):
    """按实测磨损重写产物档位，再定价（2026-11-25：预测窗口 0.043~0.055，货全在 0.060+）。"""

    def test_realized_avg_from_picked_floats(self):
        from services.smart import _realized_avg_u
        plan = {"items": [{"min_float": 0.0, "max_float": 0.5}]}
        result = {"materials": [{"picked": [{"wear": 0.25}, {"wear": 0.35}]}]}
        self.assertAlmostEqual(_realized_avg_u(plan, result), 0.6, places=9)

    def test_outputs_retyped_and_repriced_by_real_wear(self):
        from services.smart import _apply_realized_tiers
        recipe = {"outputs": [{
            "cn": "Tec-9 | 苏丹 (略有磨损)", "name": "Tec-9 | Sudan (Minimal Wear)",
            "probability": 1.0, "price": 11.0, "buff_id": 1,
            "min_float": 0.0, "max_float": 1.0}]}
        changes = _apply_realized_tiers(recipe, 0.16)
        o = recipe["outputs"][0]
        self.assertEqual(o["cn"], "Tec-9 | 苏丹 (久经沙场)")
        self.assertIn("(Field-Tested)", o["name"])
        self.assertNotEqual(o["buff_id"], 1)          # 换到久经沙场档的商品号
        self.assertEqual(changes[0][2], "久经沙场")


class FillChoiceTests(unittest.TestCase):
    """回填时“输编号/名字/0”的解析（2026-11-26：序号错位 + 材料直售）。"""

    OUTS = [{"cn": "A (久经沙场)"}, {"cn": "B (略有磨损)"}, {"cn": "C (崭新出厂)"}]

    def test_number_maps_to_screen_order(self):
        from app.panels_fill import resolve_output_choice
        self.assertEqual(resolve_output_choice("1", self.OUTS), "A (久经沙场)")
        self.assertEqual(resolve_output_choice("3", self.OUTS), "C (崭新出厂)")
        self.assertEqual(resolve_output_choice("9", self.OUTS), "9")   # 越界按原文记录

    def test_zero_means_material_direct_sale(self):
        from app.panels_fill import resolve_output_choice
        self.assertEqual(resolve_output_choice("0", self.OUTS), "材料直售")

    def test_name_fragment_matches_uniquely(self):
        from app.panels_fill import resolve_output_choice
        self.assertEqual(resolve_output_choice("略磨", self.OUTS), "略磨")  # 片段不命中 → 原文
        self.assertEqual(resolve_output_choice("B", self.OUTS), "B (略有磨损)")

    def test_ambiguous_fragment_is_kept_verbatim(self):
        from app.panels_fill import resolve_output_choice
        outs = [{"cn": "AK-47 | 甲 (久经沙场)"}, {"cn": "AK-47 | 乙 (久经沙场)"}]
        self.assertEqual(resolve_output_choice("AK-47", outs), "AK-47")

    def test_empty_returns_none(self):
        from app.panels_fill import resolve_output_choice
        self.assertIsNone(resolve_output_choice("  ", self.OUTS))

    def test_direct_sale_record_is_settled(self):
        import tempfile
        from pathlib import Path as P
        from store import ledger
        text = ("# 采购清单（已关注）\n\n- 生成时间：2026-11-26 10:00\n"
                "- 配方 id：1　版本：local\n- 配方：甲\n"
                "- 合计 ￥5.00，售出 ￥（待填）\n- 汰换产出：（待填）\n")
        with tempfile.TemporaryDirectory() as d:
            f = P(d) / "buy_list_20261126-1000_1.md"
            f.write_text(text, encoding="utf-8")
            new = ledger.write_back(f, output="材料直售（10 件）", sold=5.4)
            rec = ledger.read_one(new)
        self.assertEqual(rec["output"], "材料直售（10 件）")
        self.assertAlmostEqual(rec["sold"], 5.4)
        self.assertTrue(ledger.is_filled(rec))


class OutputTableOrderTests(unittest.TestCase):
    """产物表按表里记录的报价降序（2026-11-26 用户要求）。"""

    def test_sort_output_table_by_recorded_price(self):
        from tools.sort_lists import sort_output_table
        text = ("| # | 产物 | 磨损品质 | 概率 | 参考价 |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| 1 | A | 崭新出厂 | 15.0% | ¥2.00 |\n"
                "| 2 | B | 略有磨损 | 10.0% | ¥9.00 |\n"
                "| 3 | C | 崭新出厂 | 15.0% | —（该档无在售） |\n"
                "| 4 | D | 久经沙场 | 10.0% | ¥5.00 |\n")
        new, changed = sort_output_table(text)
        self.assertTrue(changed)
        rows = [l for l in new.splitlines() if l.startswith("| ") and l[2].isdigit()]
        names = [l.split("|")[2].strip() for l in rows]
        self.assertEqual(names, ["B", "D", "A", "C"])   # 缺价排最后
        self.assertTrue(rows[0].startswith("| 1 |"))
        self.assertTrue(rows[3].startswith("| 4 |"))


class BrowserClickRecoveryTests(unittest.TestCase):
    """连续点击失败要能自己停下来，不能把整轮 k 拖死（2026-11-26 实报）。"""

    class FakePage:
        def __init__(self):
            self.waits = 0

        def wait_for_timeout(self, ms):
            self.waits += 1

        def keyboard(self):
            return self

        def press(self, _key):
            pass

        def locator(self, _sel):
            class L:
                first = None

                def count(self):
                    return 0
            L.first = L()
            return L()

    def _item(self):
        return {"cn": "M4A4 | 主机 (久经沙场)", "buff_url": "https://buff.1688/x",
                "bin_lo": 0.15, "bin_hi": 0.38, "target_lo": 0.15, "target_hi": 0.38,
                "count": 8}

    def test_aborts_after_consecutive_failures(self):
        from unittest import mock
        from adapters import focus_buy as FB
        rows = [{"orderid": f"o{i}", "wear": 0.2 + i * 0.001, "price": 0.5,
                 "cooldown": False, "bookmarked": False} for i in range(12)]
        page = self.FakePage()
        with mock.patch.object(FB, "open_listing", return_value=(10, "", "")), \
             mock.patch.object(FB, "read_rows", return_value=rows), \
             mock.patch.object(FB, "click_bookmark",
                               return_value=(False, "点击超时")), \
             mock.patch.object(FB, "page_blocker", return_value=""):
            res = FB.run_material(page, self._item(), 8, False, 1, [])
        self.assertIn("连续 8 次", res.get("aborted", ""))
        self.assertLessEqual(len(res["failed"]), 12)

    def test_row_gone_is_not_counted_as_failure(self):
        from unittest import mock
        from adapters import focus_buy as FB
        rows = [{"orderid": f"o{i}", "wear": 0.2, "price": 0.5,
                 "cooldown": False, "bookmarked": False} for i in range(3)]
        page = self.FakePage()
        with mock.patch.object(FB, "open_listing", return_value=(3, "", "")), \
             mock.patch.object(FB, "read_rows", return_value=rows), \
             mock.patch.object(FB, "click_bookmark",
                               return_value=(False, "row_gone")), \
             mock.patch.object(FB, "page_blocker", return_value=""):
            res = FB.run_material(page, self._item(), 8, False, 1, [])
        self.assertEqual(res["failed"], [])
        self.assertFalse(res.get("aborted"))

    def test_overlay_aborts_immediately(self):
        from unittest import mock
        from adapters import focus_buy as FB
        rows = [{"orderid": f"o{i}", "wear": 0.2, "price": 0.5,
                 "cooldown": False, "bookmarked": False} for i in range(6)]
        page = self.FakePage()
        with mock.patch.object(FB, "open_listing", return_value=(6, "", "")), \
             mock.patch.object(FB, "read_rows", return_value=rows), \
             mock.patch.object(FB, "click_bookmark",
                               return_value=(False, "点击超时")), \
             mock.patch.object(FB, "page_blocker", return_value="请先登录"):
            res = FB.run_material(page, self._item(), 8, False, 1, [])
        self.assertIn("请先登录", res.get("aborted", ""))


class DefaultNoteTests(unittest.TestCase):
    """l 采纳的清单也要有和 k 同格式的一行评价。"""

    def test_note_format_and_numbers(self):
        from services.run_pipeline import default_note
        recipe = {"cost": 2.0, "outputs": [
            {"probability": 0.6, "price": 3.0}, {"probability": 0.4, "price": 1.0}]}
        note = default_note(recipe)
        self.assertIn("综合分", note)
        self.assertIn("保本率 60%", note)
        self.assertIn("平均赚 ¥0.20", note)
        self.assertIn("最差亏 ¥1.00", note)
        self.assertNotIn("十次里", note)

    def test_list_has_no_short_lived_line(self):
        import tempfile
        from services import lists as list_io
        recipe = {"recipe": "甲", "_id": 1, "_version": "local", "cost": 2.0,
                  "inputs": [{"cn": "A (久经沙场)", "count": 10, "bin_lo": 0.15,
                              "bin_hi": 0.38, "min_float": 0.0, "max_float": 1.0}],
                  "outputs": [{"cn": "B (久经沙场)", "probability": 1.0, "price": 3.0,
                               "min_float": 0.0, "max_float": 1.0}]}
        summary = [{"title": "A", "want": 10, "want_total": 10, "bin_lo": 0.15,
                    "bin_hi": 0.38, "seen_in_range": 10, "failed": [],
                    "picked": [{"wear": 0.2, "price": 0.2}] * 10}]
        with tempfile.TemporaryDirectory() as d:
            old = list_io.TMP
            list_io.TMP = Path(d)
            try:
                out = list_io.write_list(recipe, 1, summary, dry=True)
                text = Path(out).read_text(encoding="utf-8")
            finally:
                list_io.TMP = old
        self.assertNotIn("短时效", text)
        self.assertIn("- 综合评价：综合分", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
