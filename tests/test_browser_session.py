"""浏览器复用：k/扫描只开一次，后续只换 URL。"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from adapters import focus_buy as FB


class FakePage:
    def __init__(self):
        self.closed = False

    def is_closed(self):
        return self.closed

    def on(self, *_a, **_k):
        pass

    def remove_listener(self, *_a, **_k):
        pass


class FakeContext:
    def __init__(self, page):
        self.page = page
        self.exited = False

    def __enter__(self):
        return self.page

    def __exit__(self, *_a):
        self.exited = True


class BrowserSessionTests(unittest.TestCase):
    def tearDown(self):
        FB.close_session()

    def test_session_page_is_reused_until_closed(self):
        page = FakePage()
        ctx = FakeContext(page)
        with mock.patch.object(FB, 'browser_page', return_value=ctx):
            self.assertIs(FB.session_page(), page)
            self.assertIs(FB.session_page(), page)
            self.assertFalse(ctx.exited)
            FB.close_session()
            self.assertTrue(ctx.exited)

    def test_bookmark_items_with_page_does_not_launch(self):
        page = FakePage()
        with mock.patch.object(FB, '_bookmark_on_page', return_value=[{'x': 1}]) as work, \
             mock.patch.object(FB, 'browser_page', side_effect=AssertionError('must not launch')):
            out = FB.bookmark_items([], page=page)
        self.assertEqual(out, [{'x': 1}])
        work.assert_called_once()
        self.assertEqual(work.call_args.args[0], page)

    def test_closed_page_is_replaced(self):
        first, second = FakePage(), FakePage()
        first.closed = True
        contexts = [FakeContext(first), FakeContext(second)]
        with mock.patch.object(FB, 'browser_page', side_effect=contexts):
            self.assertIs(FB.session_page(), first)
            self.assertIs(FB.session_page(), second)
        self.assertTrue(contexts[0].exited)


if __name__ == '__main__':
    unittest.main(verbosity=2)
