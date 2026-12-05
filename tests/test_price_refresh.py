"""价格快照：无挂单要标记，不能继续当现价。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from services import local_search as LS
from tools import refresh_prices as RP


TARGET = {"item_id": 1, "name": "示例 (崭新出厂)",
          "market_hash_name": "Example (Factory New)",
          "tier": "崭新出厂", "min_float": 0.0, "max_float": 0.07}


class FakeClient:
    def __init__(self, *_a, **_k):
        pass

    def price_batch(self, names):
        return {name: {"buffSellPrice": None} for name in names}


class PriceRefreshTests(unittest.TestCase):
    def test_no_listing_is_marked_and_old_price_is_not_a_price(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "tier-index.json"
            path.write_text(json.dumps({"tier:1": {
                "id": 1, "name": TARGET["name"],
                "market_hash_name": TARGET["market_hash_name"],
                "buff_sell_price": 5.0, "buff_sell_num": 3,
                "fetched_at": "2026-01-01T00:00:00+00:00"}}), encoding="utf-8")
            with mock.patch.object(RP, "collect_targets", return_value=[TARGET]), \
                 mock.patch.object(RP, "CsqaqClient", FakeClient), \
                 mock.patch.object(RP, "LIVE_CACHE", path):
                RP.refresh(force=True, log=lambda _m: None)
            rec = json.loads(path.read_text(encoding="utf-8"))["tier:1"]
            self.assertTrue(rec["no_listing"])
            self.assertEqual(rec["buff_sell_price"], 5.0)   # 仅供追溯
            self.assertIn("checked_at", rec)
            self.assertTrue(RP._needs_refresh(rec, force=False) is False)
            old = dict(rec, checked_at="2020-01-01T00:00:00+00:00")
            self.assertTrue(RP._needs_refresh(old, force=False))

    def test_freshness_does_not_count_no_listing_as_stale_price(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "tier-index.json"
            path.write_text(json.dumps({"tier:1": {
                "id": 1, "buff_sell_price": 5.0, "buff_sell_num": 3,
                "fetched_at": "2026-01-01T00:00:00+00:00",
                "checked_at": "2099-01-01T00:00:00+00:00",
                "no_listing": True}}), encoding="utf-8")
            f = LS.freshness(path)
            self.assertEqual(f["no_listing"], 1)
            self.assertEqual(f["stale_records"], 0)
            self.assertIn("无挂单", LS.freshness_line(path))


if __name__ == "__main__":
    unittest.main(verbosity=2)
