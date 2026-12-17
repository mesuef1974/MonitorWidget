"""اختبار الاستعادة الشهري (restore_test): الموعد والفشل والإعادة والتنبيه بقاعدة وهمية، ثم استعادة حقيقية لنسخة صغيرة
ونسخة تالفة في مجلد مؤقت. لا تُلمس القاعدة الحية ولا نسخها. يحتاج runtime/sqlite (tests/fetch_sqlite.py).

Run: python -X utf8 -B tests/restore_test_check.py
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import restore_test as rt   # noqa: E402

NOW = 1_800_000_000
DAY = 86400


class Job(unittest.TestCase):
    def setUp(self):
        self.meta, self.events = {}, []
        fake = types.SimpleNamespace(get_json=lambda k, d=None: self.meta.get(k, d), set_json=self.meta.__setitem__,
                                     add_event=lambda *a: self.events.append(a))
        self.bad = set()
        self.checked = []

        def check(path, parent=None):
            self.checked.append(path)
            if path in self.bad:
                raise RuntimeError("malformed")
            return {"backup": path, "rto_observed_seconds": 1.0}
        self.src = [("local", "L"), ("external", "X")]
        for p in (mock.patch.dict(sys.modules, {"db": fake}), mock.patch.object(rt, "check", check),
                  mock.patch.object(rt, "sources", lambda: self.src)):
            p.start()
            self.addCleanup(p.stop)

    def test_first_run_tests_both_copies_then_waits_a_month(self):
        self.assertIn("restored local L", rt.job(NOW))
        self.assertEqual(self.checked, ["L", "X"])
        self.assertEqual(rt.job(NOW + 29 * DAY), "not due")
        self.assertEqual(len(self.checked), 2)
        rt.job(NOW + 30 * DAY)
        self.assertEqual(len(self.checked), 4)
        self.assertEqual(self.events, [])

    def test_failure_alerts_raises_and_retries_the_next_day(self):
        rt.job(NOW)
        self.bad = {"X"}
        with self.assertRaises(RuntimeError):
            rt.job(NOW + 30 * DAY)
        st = self.meta[rt.KEY]
        self.assertEqual((st["ok"], st["ok_ts"], list(st["results"])), (False, NOW, ["local"]))
        self.assertEqual(self.events[0][1:3], ("health", "error"))
        self.assertIn("الخارجية", self.events[0][3])
        self.assertNotIn("المحلية", self.events[0][3])
        self.bad = set()
        self.assertIn("restored", rt.job(NOW + 31 * DAY))
        self.assertEqual(self.meta[rt.KEY]["ok_ts"], NOW + 31 * DAY)

    def test_missing_backup_is_a_failure(self):
        self.src = [("local", None)]
        with self.assertRaises(RuntimeError):
            rt.job(NOW)
        self.assertEqual(len(self.events), 1)

    def test_success_dated_in_the_future_does_not_postpone(self):
        self.meta[rt.KEY] = {"ok_ts": NOW + 400 * DAY}
        self.assertIn("restored", rt.job(NOW))


class Sources(unittest.TestCase):
    def test_external_folder_without_a_copy_is_reported(self):
        infra = types.SimpleNamespace(BK_DIR="b", by_age=lambda d: ["old", "new"], external_backup_state=lambda: {"dir": "D", "copy": None})
        with mock.patch.dict(sys.modules, {"infra": infra}):
            self.assertEqual(rt.sources(), [("local", "new"), ("external", None)])
            infra.external_backup_state = lambda: None
            self.assertEqual(rt.sources(), [("local", "new")])


class RealRestore(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mw_rt_")
        self.addCleanup(shutil.rmtree, self.d, ignore_errors=True)
        self.box = os.path.join(self.d, "box")

    def backup(self):
        """نسخة بمخطط التطبيق نفسه وعيّنة واحدة، في عملية منفصلة ومجلد منسوخ."""
        app = os.path.join(self.d, "app")
        os.makedirs(os.path.join(app, "runtime"))
        for n in os.listdir(ROOT):
            if n.endswith(".py"):
                shutil.copyfile(os.path.join(ROOT, n), os.path.join(app, n))
        shutil.copytree(os.path.join(ROOT, "runtime", "sqlite"), os.path.join(app, "runtime", "sqlite"))
        out = os.path.join(self.d, "monitor-20260101.db")
        code = ("import sys;sys.path.insert(0,sys.argv[1])\nfrom sqlite_runtime import ensure_sqlite\nensure_sqlite()\n"
                "import sqlite3,db\nc=db.bootstrap()\nc.execute('INSERT INTO samples(ts) VALUES(1800000000)')\nc.commit()\n"
                "d=sqlite3.connect(sys.argv[2])\nc.backup(d)\nd.close()\n")
        r = subprocess.run([sys.executable, "-I", "-B", "-c", code, app, out], cwd=app, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        return out

    def test_good_backup_restores_and_leaves_nothing_behind(self):
        src = self.backup()
        before = open(src, "rb").read()
        r = rt.check(src, self.box)
        self.assertEqual((r["integrity"], r["last_sample"]), ("ok", 1800000000))
        self.assertGreater(r["tables"], 10)
        self.assertEqual(os.listdir(self.box), [])
        self.assertEqual(open(src, "rb").read(), before)

    def test_damaged_backup_fails_and_leaves_nothing_behind(self):
        src = self.backup()
        with open(src, "r+b") as f:
            f.seek(4096)
            f.write(b"\xff" * 60000)
        with self.assertRaises(RuntimeError):
            rt.check(src, self.box)
        self.assertEqual(os.listdir(self.box), [])


class Wiring(unittest.TestCase):
    def test_agent_registers_it_and_the_sandbox_inherits_the_protected_folder(self):
        src = open(os.path.join(ROOT, "agent.py"), encoding="utf-8").read()
        self.assertRegex(src, r's\.register\("restore_test", restore_test\.job, restore_test\.CHECK_S, timeout_s=restore_test\.TIMEOUT_S')
        self.assertGreaterEqual(rt.TIMEOUT_S, 2 * rt.CHILD_S)
        self.assertEqual(os.path.dirname(rt.SANDBOX), ROOT)
        code = open(os.path.join(ROOT, "restore_test.py"), encoding="utf-8").read()
        self.assertIsNone(re.search(r"mkdtemp|TemporaryDirectory", code))


if __name__ == "__main__":
    unittest.main(verbosity=2)
