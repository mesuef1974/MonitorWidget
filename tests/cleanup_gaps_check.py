"""نواقص التنظيف (16/12/2026): تدوير نسخ ميزان يبقي أحدث 7 ولا يمسّ سواها، وأقراص Claude الافتراضية بلا قرص بيانات الجلسات،
وكاشف المجلدات الخاملة: أعلى مجلد خامل وحده، ولا يُعدّ خاملًا ما تعذّرت قراءته أو لم يكتمل فحصه. معزول في مجلدات مؤقتة.

Run: python -X utf8 -B tests/cleanup_gaps_check.py
"""
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sqlite_runtime import ensure_sqlite   # noqa: E402
ensure_sqlite()
import extras   # noqa: E402
import idledirs   # noqa: E402
import space   # noqa: E402

HEAD = b"SQLite format 3\0"


class Box(unittest.TestCase):
    def setUp(self):
        parent = ROOT / "tests" / ".sandboxes"
        parent.mkdir(exist_ok=True)
        self.d = Path(tempfile.mkdtemp(prefix="gaps_", dir=parent))
        self.addCleanup(shutil.rmtree, self.d, True)

    def light(self, kind, dry, roots):
        spec = dict(extras.LIGHT[kind], roots=lambda: [str(r) for r in roots], guard=())
        with mock.patch.dict(extras.LIGHT, {kind: spec}), mock.patch.object(space, "scan", lambda *a, **k: None), \
             mock.patch.object(space, "_c", lambda: types.SimpleNamespace(execute=lambda *a: None, commit=lambda: None)):
            return extras._light(kind, dry, "test")


class Rotation(Box):
    def setUp(self):
        super().setUp()
        self.daily = ["flow_usage_202611%02d_0936%02d.sqlite3" % (n, n) for n in range(1, 13)]
        for n, f in enumerate(self.daily):
            (self.d / f).write_bytes(HEAD + b"x" * 84)
            os.utime(self.d / f, (2e9 - n, 2e9 - n))   # وقت التعديل معكوس: الترتيب بالاسم
        self.others = ["flow_usage_before_purge_20261030_203124.sqlite3", "flow_usage.sqlite3", "flow_usage_20261101_093601.sqlite3.bak", "notes.txt"]
        for f in self.others:
            (self.d / f).write_bytes(HEAD)
        (self.d / "flow_usage_20261130_000000.sqlite3").write_bytes(b"")   # نسخة فارغة: لا تأخذ مكان صالحة ولا تُحذف
        self.others.append("flow_usage_20261130_000000.sqlite3")
        (self.d / "sub").mkdir()
        (self.d / "sub" / self.daily[0]).write_bytes(HEAD)

    def test_keeps_newest_seven_and_everything_else(self):
        before = sorted(os.listdir(self.d))
        dry = self.light("maestrobak", True, [self.d])
        self.assertEqual((dry["files"], dry["mb"]), (5, round(500 / 2**20, 1)))
        self.assertEqual(sorted(os.listdir(self.d)), before)   # المعاينة لا تحذف
        real = self.light("maestrobak", False, [self.d])
        self.assertEqual((real["files"], real["skipped"]), (5, 0))
        self.assertEqual(sorted(os.listdir(self.d)), sorted(self.daily[-7:] + self.others + ["sub"]))
        self.assertEqual(os.listdir(self.d / "sub"), [self.daily[0]])
        self.assertEqual(self.light("maestrobak", False, [self.d])["files"], 0)   # التكرار بلا أثر

    def test_fewer_than_seven_untouched(self):
        for f in self.daily[6:]:
            (self.d / f).unlink()
        self.assertEqual(self.light("maestrobak", False, [self.d])["files"], 0)

    def test_automatic_only_when_owner_switches_it_on(self):
        with mock.patch.object(space, "_setting", lambda k, d=None: {"temp": True} if k == "space.auto" else d):
            self.assertIs(space.get_auto()["maestrobak"], False)
        self.assertNotIn("maestrobak", space.BULK)


class ClaudeVm(Box):
    def test_roots_are_the_bundles_only(self):
        self.assertEqual([os.path.relpath(r, os.path.dirname(os.path.dirname(r))) for r in extras.LIGHT["claudevm"]["roots"]()],
                         [os.path.join("Claude", "vm_bundles"), os.path.join("Claude-3p", "vm_bundles")])

    def test_session_disk_stays(self):
        b = self.d / "vm_bundles" / "claudevm.bundle"
        b.mkdir(parents=True)
        for f in ("rootfs.vhdx", "initrd", "sessiondata.vhdx"):
            (b / f).write_bytes(b"x")
        (self.d / "config.json").write_bytes(b"{}")
        root = self.d / "vm_bundles"
        self.assertEqual(self.light("claudevm", True, [root])["files"], 2)
        self.assertEqual(self.light("claudevm", False, [root])["files"], 2)
        self.assertEqual(os.listdir(b), ["sessiondata.vhdx"])
        self.assertTrue((self.d / "config.json").exists())


class Idle(Box):
    """الإنشاء لا يُزوَّر بـ utime، فيُستبدل _born بوقت التعديل إلا في اختباره."""

    def put(self, rel, days, size=100):
        p = self.d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
        t = time.time() - days * 86400
        os.utime(p, (t, t))

    def find(self, born=lambda st: 0, deadline=1e18, skip=frozenset()):
        with mock.patch.object(idledirs, "_born", born):
            rows, files, full = idledirs.find(str(self.d), time.time() - 30 * 86400, 100, deadline, skip)
        return sorted(os.path.relpath(r["path"], self.d).replace("\\", "/") for r in rows), files, full

    def test_topmost_idle_folder_only(self):
        self.put("old/a/1", 90); self.put("old/b/2", 40)
        self.put("live/new", 1); self.put("live/stale/3", 60)
        self.put("small/4", 90, size=10)
        self.assertEqual(self.find(), (["live/stale", "old"], 5, True))

    def test_recently_copied_old_file_is_not_idle(self):
        self.put("copied/1", 400)
        self.assertEqual(self.find(born=lambda st: time.time())[0], [])

    def test_inner_parts_of_a_live_environment_hidden(self):
        self.put("venv/pyvenv.cfg", 1); self.put("venv/Lib/site-packages/torch/1", 90)
        self.put("dead/Lib/site-packages/torch/1", 90)
        self.assertEqual(self.find()[0], ["dead"])

    def test_skip(self):
        self.put("Programs/app/1", 90)
        self.assertEqual(self.find(skip={os.path.normcase(str(self.d / "Programs"))})[0], [])

    def test_unreadable_folder_is_unknown_not_idle(self):
        self.put("x/1", 90); self.put("x/locked/2", 90); self.put("x/fine/3", 90)
        real = os.scandir

        def scandir(p):
            if os.path.basename(p) == "locked":
                raise PermissionError(13, "denied")
            return real(p)
        with mock.patch.object(idledirs.os, "scandir", scandir):
            self.assertEqual(self.find()[0], ["x/fine"])

    def test_deadline_reports_partial(self):
        self.put("old/1", 90)
        self.assertEqual(self.find(deadline=0), ([], 0, False))

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_junction_not_followed(self):
        import _winapi
        out = self.d / "out"
        self.put("out/1", 90)
        (self.d / "in").mkdir()
        _winapi.CreateJunction(str(out), str(self.d / "in" / "link"))
        self.assertEqual(self.find()[:2], (["out"], 1))

    def test_scan_saves_result_and_clears_busy(self):
        self.put("old/1", 90)
        saved = {}
        with mock.patch.object(idledirs, "roots", lambda: [str(self.d)]), mock.patch.object(idledirs, "MIN_GB", 0), \
             mock.patch.object(idledirs, "_born", lambda st: 0), mock.patch.object(space, "_setting_set", saved.__setitem__):
            self.assertIn("1 مجلدًا", idledirs.scan())
        self.assertEqual((saved[idledirs.KEY]["count"], saved[idledirs.KEY]["partial"]), (1, False))
        self.assertFalse(idledirs._state["busy"] or idledirs._lock.locked())

    def test_no_delete_in_the_module(self):
        src = (ROOT / "idledirs.py").read_text(encoding="utf-8")
        for bad in ("safedel", "shutil", "os.remove", "os.unlink", "os.rmdir", "os.replace"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main(verbosity=1)
