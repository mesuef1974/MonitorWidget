"""بوابة المخابئ في التنظيف الساعي (البند 25 من المجلس 19/11): مخبأ Edge وnpm وpip لا يُمسح تلقائيًا والمساحة الحرة في C
عند عتبة تحذير المساحة (alertcfg disk.freeWarnGB) أو فوقها؛ تحتها يُمسح؛ والأنواع الأخرى المفعّلة لا تتأثر؛ وتعذّر القياس لا يمنع.

Run: python -X utf8 -B tests/space_gate_check.py
"""
import os
import sys
import types
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import space

GB = 2**30
AUTO = {"temp": True, "edgecache": True, "npmcache": True, "pipcache": True}


class Gate(unittest.TestCase):
    def _run(self, free_gb, threshold=40, usage_error=False):
        cleaned = []
        cfg = types.SimpleNamespace(get=lambda: {"disk": {"freeWarnGB": threshold, "freeBadGB": 20}})

        def usage(_):
            if usage_error:
                raise OSError("no volume")
            return types.SimpleNamespace(free=free_gb * GB)
        with patch.dict(sys.modules, {"alertcfg": cfg}), \
             patch.object(space.shutil, "disk_usage", usage), \
             patch.object(space, "get_auto", lambda: dict(AUTO)), \
             patch.object(space, "clean", lambda k, dry=True, src="manual", **kw: cleaned.append((k, dry, src))):
            gate = space.auto_gate()
            space.auto_run()
        return gate, [k for k, _, _ in cleaned]

    def test_plenty_of_space_skips_caches_only(self):
        gate, done = self._run(216)
        self.assertEqual((gate["gated"], gate["freeGB"], gate["thresholdGB"]), (True, 216.0, 40))
        self.assertEqual(done, ["temp"])

    def test_below_threshold_cleans_caches_too(self):
        gate, done = self._run(39.5)
        self.assertFalse(gate["gated"])
        self.assertEqual(done, ["temp", "edgecache", "npmcache", "pipcache"])

    def test_threshold_follows_alert_setting(self):
        self.assertFalse(self._run(80, threshold=100)[0]["gated"])
        self.assertTrue(self._run(100, threshold=100)[0]["gated"])     # عند العتبة نفسها: مكتفٍ

    def test_unmeasurable_disk_does_not_block(self):
        gate, done = self._run(0, usage_error=True)
        self.assertEqual((gate["gated"], gate["freeGB"]), (False, None))
        self.assertIn("edgecache", done)

    def test_cache_kinds_are_known_auto_kinds(self):
        self.assertTrue(set(space.CACHE_KINDS) <= set(space.SAFE + space.AUTO_EXTRA))

    def test_engine_owned_folders_are_not_hourly(self):
        """البند 32: Windows\\Temp وتقارير الأعطال يملكها محرّك التنظيف؛ لا ساعي لهما هنا ولا مفتاح تلقائي ولو بقي في الإعدادات."""
        self.assertNotIn("wintemp", space.AUTO_EXTRA)
        self.assertNotIn("crashdumps", space.AUTO_EXTRA)
        with patch.object(space, "_setting", lambda k, d=None: {"temp": True, "wintemp": True, "crashdumps": True} if k == "space.auto" else d):
            auto = space.get_auto()
        self.assertNotIn("wintemp", auto)
        self.assertNotIn("crashdumps", auto)
        self.assertFalse(space.set_auto("wintemp", True))


class CantAccess(unittest.TestCase):
    """مراجعة 07/12 البند 30: WinError 1920 على ServiceProfiles متوقّع؛ لا يصل إلى errlog تحذيرًا مع كل مدخل."""

    def test_1920_is_counted_not_logged(self):
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: os.rmdir(d))
        logged = []

        def refuse(_p):
            raise OSError(None, "The file cannot be accessed by the system", None, 1920)
        with patch.object(space.os, "scandir", refuse), patch.object(space.errlog, "swallowed", lambda: logged.append(1)):
            self.assertEqual(space._size(d, 1e18), (0, 0))
        self.assertEqual(logged, [])

        def other(_p):
            raise OSError(None, "other", None, 1117)   # ERROR_IO_DEVICE: يبقى مسجّلًا
        with patch.object(space.os, "scandir", other), patch.object(space.errlog, "swallowed", lambda: logged.append(1)):
            space._size(d, 1e18)
        self.assertEqual(logged, [1])

    def test_1920_on_an_entry_is_not_logged(self):
        # موضع الحادثة الحيّة: os.stat للمدخل نفسه (dedupe) لا scandir
        import shutil
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        open(os.path.join(d, "f.bin"), "wb").close()
        logged = []

        def refuse(*_a, **_k):
            raise OSError(None, "The file cannot be accessed by the system", None, 1920)
        with patch.object(space.os, "stat", refuse), patch.object(space.errlog, "swallowed", lambda: logged.append(1)):
            space._size(d, 1e18, dedupe=True)
        self.assertEqual(logged, [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
