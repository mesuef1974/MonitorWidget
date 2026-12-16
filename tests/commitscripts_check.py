"""مجموعات سكربتات بايثون (commitscripts): استخراج الملف من سطر الأمر، وجمع العمّال مع سكربتهم، ومعدّل المعالج، وإغلاق المجموعة؛ ثم مسار
POST /api/script-close: لا إغلاق قبل التأكيد، ولا لمجموعة تغيّرت، ورفض الكل إن رُفضت واحدة. وحدات المسار وهمية؛ لا تُغلق عملية حقيقية.

Run: python -X utf8 -B tests/commitscripts_check.py
"""
import os
import sys
import threading
import types
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import commitscripts as cs

T0 = 134000000000000000
SCAN = r"C:\Temp\claude\s\1\scan.py"
SPAWN = 'python.exe "-c" "from multiprocessing.spawn import spawn_main; spawn_main(parent_pid=%d, pipe_handle=5)" "--multiprocessing-fork"'


def row(pid, cmd, mb=300, ppid=0, name="python.exe", age=0, ws=80):
    return {"pid": pid, "ppid": ppid, "name": name, "commitMB": mb, "wsMB": ws, "cmd": cmd, "created": str(T0 + age), "cpuS": 1.0}


def pool(root=1, n=3, start=10):
    return [row(root, "python.exe -I " + SCAN)] + [row(start + i, SPAWN % root, ppid=root, age=5 + i) for i in range(n)]


class Parse(unittest.TestCase):
    def test_script_of(self):
        for cmd, want in [(r'"C:\Py 3\python.exe" -I "C:\a b\x.py" --n 5', r"C:\a b\x.py"), ("python -X utf8 -B run.py", "run.py"), ("python -m http.server 80", "-m http.server"),
                          ("python -c pass", None), ("python", None), ("", None), (None, None), ("python -m", None), ("python -Wignore a.py", "a.py")]:
            self.assertEqual(cs.script_of(cmd), want, cmd)


class Groups(unittest.TestCase):
    def test_pool_is_one_group(self):
        g = cs.groups(pool())
        self.assertEqual([(x["name"], x["n"], x["commitMB"], x["session"], x["closable"]) for x in g], [("scan.py", 4, 1200, True, True)])
        self.assertEqual(g[0]["procs"][0]["pid"], 1)   # الأب أولًا

    def test_session_scratchpad_is_marked(self):
        g = cs.groups([row(1, r"python C:\Users\o\AppData\Local\Temp\claude\s\7\x.py", 900)])
        self.assertTrue(g[0]["session"])

    def test_separate_launches_and_slashes_merge_by_absolute_path(self):
        g = cs.groups([row(1, "python " + SCAN, 400), row(2, "python " + SCAN.replace("\\", "/").upper(), 400)])
        self.assertEqual([x["n"] for x in g], [2])

    def test_relative_name_does_not_merge_two_projects(self):
        g = cs.groups([row(1, "python manage.py runserver", 600), row(2, "python manage.py worker", 700)])
        self.assertEqual([(x["n"], x["commitMB"]) for x in g], [(1, 700), (1, 600)])

    def test_orphan_workers_of_one_parent_stay_together(self):
        g = cs.groups(pool()[1:] + [row(50, SPAWN % 999, 900)])
        self.assertEqual([(x["key"], x["n"]) for x in g], [("#spawn:1", 3), ("#spawn:999", 1)])

    def test_reused_parent_pid_is_not_a_parent(self):
        rows = [row(1, "python " + SCAN, 600, age=100), row(2, "python -c pass", 600, ppid=1, age=0)]
        self.assertEqual(len(cs.groups(rows)), 2)

    def test_small_skipped_and_background_not_closable(self):
        self.assertEqual(cs.groups([row(1, "python a.py", 100)]), [])
        self.assertEqual(cs.groups(pool(), owner={1: "monitor", 10: "monitor", 11: "monitor", 12: "monitor"}, skip={"monitor"}), [])
        self.assertFalse(cs.groups([row(1, "pythonw " + SCAN, 900, name="pythonw.exe")])[0]["closable"])
        self.assertEqual(cs.groups(pool(), owner={1: "monitor"}, skip={"monitor"}), [])   # العمّال بلا تصنيف، وأبوهم المرصد
        self.assertEqual(cs.groups([row(1, "node " + SCAN, 900, name="node.exe")]), [])

    def test_busy(self):
        self.assertTrue(cs.groups(pool(), {1: 0.0, 10: 0.9})[0]["busy"])
        self.assertFalse(cs.groups(pool(), {1: 0.0})[0]["busy"])
        self.assertIsNone(cs.groups(pool())[0]["cores"])


class Rates(unittest.TestCase):
    def test_lifetime_then_recent_then_cached(self):
        prev, born = {}, T0 / 1e7 - cs._EPOCH
        r = {"pid": 1, "created": str(T0), "cpuS": 50.0}
        self.assertAlmostEqual(cs.rates([r], prev, 100, born + 100)[1], 0.5)
        self.assertAlmostEqual(cs.rates([{**r, "cpuS": 60.0}], prev, 110, born + 110)[1], 1.0)
        self.assertAlmostEqual(cs.rates([{**r, "cpuS": 60.1}], prev, 111, born + 111)[1], 1.0)   # قياس قريب: آخر معدّل
        self.assertEqual(cs.rates([{"pid": 2}], prev, 120, born), {})
        self.assertEqual(prev, {})


class Close(unittest.TestCase):
    def test_parents_first_and_second_pass_catches_respawned(self):
        g, order = cs.groups(pool())[0], []
        late = {**g, "procs": [{"pid": 77, "name": "python.exe", "created": "9"}], "n": 1}
        scans = [late, None]
        r = cs.close_group(g, lambda pid, n, c: (order.append(pid), {"ok": True, "exited": True, "commitMB": 300})[1], lambda: scans.pop(0))
        self.assertEqual(order, [1, 10, 11, 12, 77])
        self.assertEqual((r["ok"], r["closed"], r["freedMB"], r["remaining"]), (True, 5, 1500, 0))

    def test_already_gone_is_fine_and_survivors_are_reported(self):
        g = cs.groups(pool())[0]
        self.assertTrue(cs.close_group(g, lambda *a: {"ok": False, "error": "not_found"}, lambda: None)["ok"])
        r = cs.close_group(g, lambda *a: {"ok": False, "error": "access_denied"}, lambda: g)
        self.assertEqual((r["ok"], r["remaining"], r["error"]), (False, 4, "access_denied"))

    def test_orphans_born_during_close_are_found(self):
        g = cs.groups(pool())[0]
        left = cs.remaining(cs.groups([row(60, SPAWN % 1, 5), row(61, SPAWN % 2, 5)], min_mb=0), g)
        self.assertEqual([p["pid"] for p in left["procs"]], [60])
        self.assertIsNone(cs.remaining([], g))


class Route(unittest.TestCase):
    def setUp(self):
        self.rows, self.killed, self.logged, self.deny = pool(), [], [], set()
        fakes = {n: types.SimpleNamespace() for n in ("db", "errlog", "insight", "procclose", "secure", "space", "winguard", "commitmap", "paths")}
        fakes["errlog"].swallowed = lambda: None
        fakes["secure"].is_admin = lambda: False
        fakes["db"]._lock = threading.Lock()
        fakes["db"].conn = lambda: types.SimpleNamespace(execute=lambda *a: self.logged.append(a[1]), commit=lambda: None)
        fakes["paths"].__dict__.update(CNW=0, ENGINE="", MCCFG="", POLICY="", PROT_ENGINE_DIR="", PWSH="", TIER_TASK="", TIERS={})
        fakes["commitmap"].scripts_live = lambda min_mb=cs.MIN_MB: cs.groups(self.rows, min_mb=min_mb)
        fakes["procclose"].check = lambda pid, name, created: (False, "not_owner") if pid in self.deny else (True, "ok")
        fakes["procclose"].close = self.close
        p = patch.dict(sys.modules, fakes)
        p.start()
        self.addCleanup(p.stop)
        sys.modules.pop("routes_destructive", None)
        import routes_destructive
        self.rd = routes_destructive
        self.addCleanup(sys.modules.pop, "routes_destructive", None)
        self.body = {"key": SCAN.lower(), "seen": [{"pid": 1, "created": str(T0)}]}

    def close(self, pid, name, created, wait=3.0):
        self.killed.append(pid)
        self.rows = [r for r in self.rows if r["pid"] != pid]
        return {"ok": True, "exited": True, "commitMB": 300}

    def test_confirm_then_close_all(self):
        code, rep = self.rd.post("/api/script-close", self.body)
        self.assertEqual((code, self.killed), (428, []))
        code, out = self.rd.post("/api/script-close", {**self.body, "confirm": rep["confirm"]})
        self.assertEqual((code, out["ok"], out["closed"], out["freedMB"]), (200, True, 4, 1200))
        self.assertEqual(self.killed, [1, 10, 11, 12])
        self.assertEqual(self.logged[0][1:4], ("scriptclose", "page", 1))

    def test_bad_params_changed_group_and_refusal(self):
        for bad in ({}, {"key": "", "seen": self.body["seen"]}, {**self.body, "seen": []}, {**self.body, "seen": [{"pid": True, "created": "1"}]}, {**self.body, "seen": [{"pid": 1}]}, {**self.body, "key": 5}):
            self.assertEqual(self.rd.post("/api/script-close", bad)[0], 400, bad)
        self.assertEqual(self.rd.post("/api/script-close", {**self.body, "key": "c:\\other.py"})[0], 409)
        self.assertEqual(self.rd.post("/api/script-close", {**self.body, "seen": [{"pid": 1, "created": "5"}]})[0], 409)   # أُعيد تشغيله: ليس ما رآه
        self.deny = {11}
        self.assertEqual(self.rd.post("/api/script-close", self.body), (409, {"error": "not_owner"}))
        self.assertEqual(self.killed, [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
