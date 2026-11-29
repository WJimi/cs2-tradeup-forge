#!/usr/bin/env python3
"""离线自测：买料排序（价格优先，同价才看预测窗口）。

2026-11-29 实报：预测窗口被当成硬优先级，窗口内有 11 件时只买窗口内，
10 件材料从按最低价的 ¥18.02 涨到 ¥139.98（9.4 倍）。这里用那次真实的
29 行挂单钉住排序规则。

跑法：python tests\\test_focus_buy_selection.py     不需要网络和 playwright
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from adapters.focus_buy import rank_candidates          # noqa: E402

# 2026-11-29 实报的 29 行在售：(磨损, 单价)
ROWS = [
    (0.4893364012, 1.49), (0.4689069390, 1.49), (0.4505247176, 1.49),
    (0.4556256235, 1.50), (0.4527581334, 1.50),
    (0.4691821337, 1.73), (0.4611489773, 1.73), (0.4588494301, 1.94),
    (0.4821416736, 2.00), (0.4911704063, 3.15),
    (0.4539488852, 3.15), (0.4513276219, 3.20), (0.4717909694, 6.78),
    (0.4528481066, 7.10), (0.4779182374, 11.48), (0.4860817790, 18.38),
    (0.4794165194, 20.00), (0.4792730212, 23.00), (0.4957081079, 24.59),
    (0.4675364196, 24.59), (0.4572845399, 24.59), (0.4581611753, 24.59),
    (0.4594265819, 24.59), (0.4616609216, 24.59), (0.4734709859, 24.59),
    (0.4797054231, 24.59), (0.4924180508, 24.59), (0.4818394780, 38.80),
    (0.4710488915, 40.00),
]
T_LO, T_HI = 0.4604, 0.4809


def rows() -> list[dict]:
    return [{"wear": w, "price": p, "orderid": str(i)}
            for i, (w, p) in enumerate(ROWS, 1)]


class RankCandidatesTests(unittest.TestCase):
    def test_cheapest_ten_stay_under_the_quote(self):
        picked = rank_candidates(rows(), T_LO, T_HI)[:10]
        total = sum(r["price"] for r in picked)
        avg = sum(r["wear"] for r in picked) / len(picked)
        self.assertAlmostEqual(total, 18.02, places=2)
        self.assertAlmostEqual(avg, 0.464242, places=6)
        self.assertTrue(T_LO <= avg <= T_HI)
        # 只要还有 ¥1.49~¥3.15 的货，就不该出现 ¥6.78 以上的一件
        self.assertLessEqual(max(r["price"] for r in picked), 3.15)

    def test_equal_price_prefers_forecast_window(self):
        outside = {"wear": 0.4500, "price": 2.0, "orderid": "out"}
        inside = {"wear": 0.4700, "price": 2.0, "orderid": "in"}
        got = rank_candidates([outside, inside], T_LO, T_HI)
        self.assertEqual([r["orderid"] for r in got], ["in", "out"])

    def test_missing_price_sorts_last(self):
        no_price = {"wear": 0.4700, "price": None, "orderid": "x"}
        priced = {"wear": 0.4900, "price": 9.0, "orderid": "y"}
        got = rank_candidates([no_price, priced], T_LO, T_HI)
        self.assertEqual([r["orderid"] for r in got], ["y", "x"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
