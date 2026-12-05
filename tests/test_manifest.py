"""The manifest is a bidirectional contract, not just a list of existing module names."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from tools.check_compliance import check_no_scope_creep, validate_manifest


class ManifestTests(unittest.TestCase):
    def test_repo_and_shared_support(self):
        self.assertTrue(check_no_scope_creep()[0])
        self.assertEqual(validate_manifest('a.py = 可落地重构|示例|服务表：公共支撑', {'a.py'}), [])

    def test_drift_duplicates_bad_table_and_stale_registration(self):
        good = 'a.py = 库存流转闭环|核对单件|服务表：库存单件表、采购清单表'
        for text, files, error in [('', {'a.py'}, '未登记'), (good, set(), '已失效'),
                                   (good + '\n' + good, {'a.py'}, '重复'),
                                   (good.replace('库存单件表', '公共支撑'), {'a.py'}, '服务表'),
                                   (good.replace('库存单件表', '不认识'), {'a.py'}, '服务表'),
                                   (good.replace('库存流转闭环', '其他'), {'a.py'}, '目标'),
                                   (good.replace('|核对单件|', '|'), {'a.py'}, '格式')]:
            with self.subTest(error=error):
                self.assertIn(error, ';'.join(validate_manifest(text, files)))


if __name__ == '__main__':
    unittest.main()
