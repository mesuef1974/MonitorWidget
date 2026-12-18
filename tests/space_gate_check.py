"""بوابة المخابئ في التنظيف الساعي (البند 25 من المجلس 19/11): مخبأ Edge وnpm وpip لا يُمسح تلقائيًا والمساحة الحرة في C
عند عتبة تحذير المساحة (alertcfg disk.freeWarnGB) أو فوقها؛ تحتها يُمسح؛ والأنواع الأخرى المفعّلة لا تتأثر؛ وتعذّر القياس لا يمنع.

Run: python -X utf8 -B tests/space_gate_check.py
"""
import contextlib
import os
import sys
import time
import types
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import space

GB = 2**30
AUTO = {"temp": True, "edgecache": True, "npmcache": True, "pipcache": True}


class Gate(unittest.TestCase):
    def _run(self, free_gb, threshold=40, usage_error=False, last_h=7):
        cleaned = []
        cfg = types.SimpleNamespace(get=lambda: {"disk": {"freeWarnGB": threshold, "freeBadGB": 20}})

        def usage(_):
            if usage_error:
                raise OSError("no volume")
            return types.SimpleNamespace(free=free_gb * GB)
        with patch.dict(sys.modules, {"alertcfg": cfg}), \
             patch.object(space.shutil, "disk_usage", usage), \
             patch.object(space, "get_auto", lambda: dict(AUTO)), \
             patch.object(space, "_last_clean", lambda k: time.time() - last_h * 3600), \
             patch.object(space, "swdist_retry", lambda: None), \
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

    def test_temp_runs_every_six_hours_unless_space_is_low(self):
        self.assertEqual(self._run(216, last_h=5)[1], [])
        self.assertEqual(self._run(216, last_h=5.95)[1], ["temp"])      # سماح موعد المهمة الساعي
        self.assertEqual(self._run(216, last_h=-24)[1], ["temp"])       # رجوع الساعة لا يوقفه
        self.assertIn("temp", self._run(30, last_h=1)[1])               # تحت العتبة: كل ساعة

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
        with patch.object(space.dirlist, "entries", refuse), patch.object(space.errlog, "swallowed", lambda: logged.append(1)):
            self.assertEqual(space._size(d, 1e18), (0, 0))
        self.assertEqual(logged, [])

        def other(_p):
            raise OSError(None, "other", None, 1117)   # ERROR_IO_DEVICE: يبقى مسجّلًا
        with patch.object(space.dirlist, "entries", other), patch.object(space.errlog, "swallowed", lambda: logged.append(1)):
            space._size(d, 1e18)
        self.assertEqual(logged, [1])

    def test_1920_on_an_entry_is_not_logged(self):
        # موضع الحادثة الحيّة: المدخل نفسه؛ في المسار الاحتياطي (os.scandir) بعد أن كان os.stat
        import shutil
        import tempfile
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        open(os.path.join(d, "f.bin"), "wb").close()
        logged = []

        def refuse(*_a, **_k):
            raise OSError(None, "The file cannot be accessed by the system", None, 1920)
        entry = types.SimpleNamespace(path=os.path.join(d, "f.bin"), is_symlink=lambda: False, is_dir=refuse, stat=refuse)
        listing = contextlib.nullcontext([entry])
        with patch.object(space.os, "scandir", lambda _p: listing), patch.object(space.errlog, "swallowed", lambda: logged.append(1)):
            self.assertEqual(space._size(d, 1e18, fast=True), (0, 0))
        self.assertEqual(logged, [])


@unittest.skipUnless(os.name == "nt", "فهرس المجلد على ويندوز فقط")
class DirSizes(unittest.TestCase):
    """المسح السريع (18/12): أحجام فهرس المجلد تطابق ما كان يُقاس بفتح كل ملف."""

    def setUp(self):
        import shutil
        import tempfile
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def _file(self, name, size):
        p = os.path.join(self.d, name)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(os.urandom(size))
        return p

    def test_totals_names_and_subfolders(self):
        self._file("a.bin", 300_000); self._file(os.path.join("مجلد", "ملف عربي.bin"), 5_000); self._file("small", 10); self._file("empty", 0)
        b, n = space._size(self.d, 1e18)
        self.assertEqual(n, 4)
        self.assertGreaterEqual(b, 305_010)
        self.assertLess(b, 305_010 + 3 * 65536)

    def test_more_entries_than_one_buffer(self):
        for i in range(120):
            open(os.path.join(self.d, "f%03d_%s" % (i, "x" * 150)), "wb").close()
        with patch.object(space.dirlist, "BUF_BYTES", 4096):
            names = [e[0] for e in space.dirlist.entries(self.d)]
        self.assertEqual((len(names), len(set(names))), (120, 120))

    def test_hard_links_once_only_with_dedupe(self):
        p = self._file("a.bin", 1_000_000)
        os.link(p, os.path.join(self.d, "b.bin"))
        once, twice = space._size(self.d, 1e18, dedupe=True), space._size(self.d, 1e18)
        self.assertEqual((once[1], twice[1]), (2, 2))
        self.assertAlmostEqual(twice[0], 2 * once[0])

    def test_junction_is_not_followed(self):
        import _winapi
        self._file(os.path.join("real", "a.bin"), 100_000)
        j = os.path.join(self.d, "j")
        _winapi.CreateJunction(os.path.join(self.d, "real"), j)
        self.addCleanup(os.rmdir, j)
        self.assertEqual(space._size(self.d, 1e18)[1], 1)

    def test_missing_folder_is_zero_not_an_error(self):
        with patch.object(space.errlog, "swallowed", lambda: None):
            self.assertEqual(space._size(os.path.join(self.d, "none"), 1e18), (0, 0))

    def test_unsupported_volume_falls_back_to_scandir(self):
        self._file("a.bin", 5000)

        def refuse(_p):
            raise OSError(None, "invalid parameter", None, 87)
        with patch.object(space.dirlist, "entries", refuse):
            self.assertEqual(space._size(self.d, 1e18), (5000, 1))


class SwdistRetry(unittest.TestCase):
    """تنظيف تنزيلات التحديث أثناء تحديث جارٍ يؤجَّل ويُعاد، ولا يُسجَّل فشلًا (18/12)."""

    def setUp(self):
        self.kv, self.ran = {}, []
        for name, fn in (("_setting", lambda k, d=None: self.kv.get(k, d)), ("_setting_set", self.kv.__setitem__),
                         ("clean", lambda k, dry=True, src="manual", **kw: self.ran.append((k, dry, src)))):
            p = patch.object(space, name, fn)
            p.start(); self.addCleanup(p.stop)

    def _elevated(self, out, err=None):
        with patch.object(space, "elevated_gate", lambda k: None), patch.object(space, "run_fixed_task", lambda *a: (out, err)):
            return space.elevated_clean("swdist")

    def test_only_the_busy_message_defers(self):
        r = self._elevated({"ok": False, "error": "إعادة تشغيل معلّقة لتحديث ويندوز؛ لم يُحذف شيء"})
        self.assertTrue(r["deferred"])
        self.assertFalse(r["ok"])
        self.assertTrue(r["error"].startswith(space.DEFERRED))
        self.assertNotIn("deferred", self._elevated({"ok": False, "error": "الجذر غير آمن: x"}))
        self.assertNotIn("deferred", self._elevated(None, "انتهت مهلة المهمة بلا نتيجة"))

    def test_message_matches_the_elevated_script(self):
        with open(os.path.join(ROOT, "elevated_clean.ps1"), encoding="utf-8-sig") as f:
            self.assertIn("$busy + '%s'" % space.UPDATE_BUSY_END, f.read())

    def test_retry_lifecycle(self):
        space.swdist_retry()
        self.assertEqual(self.ran, [])                                             # لا شيء بلا طلب سابق
        self.assertFalse(space._note_deferred("swdist", {"ok": False, "deferred": True}))   # الأول يُسجَّل
        self.assertTrue(space._note_deferred("swdist", {"ok": False, "deferred": True}))    # والتالي لا يتكرر
        space.swdist_retry()
        self.assertEqual(self.ran, [])                                             # قبل 3 ساعات
        p = self.kv[space.SWDIST_RETRY]; p["last"] -= 3 * 3600
        space.swdist_retry()
        self.assertEqual(self.ran, [("swdist", False, "auto")])
        space._note_deferred("swdist", {"ok": False, "error": "مهلة"})
        self.assertTrue(self.kv[space.SWDIST_RETRY])
        space._note_deferred("swdist", {"ok": True})
        self.assertIsNone(self.kv[space.SWDIST_RETRY])

    def test_gives_up_after_a_week(self):
        now = int(time.time())
        self.kv[space.SWDIST_RETRY] = {"since": now - 8 * 86400, "last": now - 86400}
        space.swdist_retry()
        self.assertEqual(self.ran, [])
        self.assertIsNone(self.kv[space.SWDIST_RETRY])


if __name__ == "__main__":
    unittest.main(verbosity=1)
