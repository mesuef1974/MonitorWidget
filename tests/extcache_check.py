"""مراجعة 07/12 البند 6: حالة النسخة الخارجية تُفحص مرة كل EXT_TTL لا مع كل طلب /api/mini، والخطأ يُخزَّن قيمةً.
Run: python -X utf8 -B tests/extcache_check.py
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import infra


class ExtCache(unittest.TestCase):
    def setUp(self):
        self.calls = 0
        self.orig = infra.external_backup_state
        infra._ext_cache.update(t=None, v=None)

    def tearDown(self):
        infra.external_backup_state = self.orig
        infra._ext_cache.update(t=None, v=None)

    def _fake(self, value=None, exc=None):
        def f():
            self.calls += 1
            if exc:
                raise exc
            return value
        infra.external_backup_state = f

    def test_cached_within_ttl(self):
        self._fake({"dir": "D:/x", "copy": None, "local": None})
        for _ in range(5):
            self.assertEqual(infra.external_backup_cached()["dir"], "D:/x")
        self.assertEqual(self.calls, 1)

    def test_none_is_cached_too(self):
        self._fake(None)
        infra.external_backup_cached(); infra.external_backup_cached()
        self.assertEqual(self.calls, 1)

    def test_error_cached_as_value(self):
        self._fake(exc=OSError("unplugged"))
        self.assertIn("unplugged", infra.external_backup_cached()["error"])
        infra.external_backup_cached()
        self.assertEqual(self.calls, 1)

    def test_expired_refreshes(self):
        self._fake(None)
        infra.external_backup_cached(ttl=0); infra.external_backup_cached(ttl=0)
        self.assertEqual(self.calls, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
