"""جامع القرص: الاختبار الذاتي للمنطق (توقف، سكون، قفزة ساعة، ثانية فاشلة)، ثم الحلقة والكتابة على قاعدة مؤقتة بمصدر قراءات
مصطنع: التجمّد يُسجَّل توقفًا ولا يلوّث الصفوف، وبايتات كل عملية كل دقيقة، وفشل بدء الجامع لا يُسقط الوكيل.

Run: python -X utf8 -B tests/diskio_collect_check.py
"""
import atexit
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
# المنطق هنا لا يعتمد على إصدار SQLite؛ المكتبة الخاصة تُنزَّل في خطوة CI لاحقة ويختبرها sqlite_runtime_check.py
sys.modules["sqlite_runtime"] = types.SimpleNamespace(ensure_sqlite=lambda: None)
TMP = tempfile.mkdtemp(prefix="mw_diskio_")
atexit.register(shutil.rmtree, TMP, True)
import db

db.DB_PATH = os.path.join(TMP, "monitor.db")
db._conn = None
atexit.register(lambda: db._conn and db._conn.close())
import diskio
import diskio_collect as dc

MB = 1 << 20
CFG = dict(stall_lat_ms=100, stall_min_s=2, freeze_gap_s=4)


def reading(sec, wmb=0, ops=0, lat_ms=0.0, q=1):
    """قراءة تراكمية عند الثانية sec: wmb ميجابايت كُتبت في ops عملية بزمن lat_ms لكل عملية، والقرص خامل تمامًا."""
    return (0, wmb * MB, 0, int(lat_ms * 1e4 * ops), int(sec * dc.T100NS), 0, ops, q, 0, int(sec * dc.T100NS))


class SelfTests(unittest.TestCase):
    def test_modules_selftest(self):
        for mod in (dc, diskio):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                mod._selftest()
            self.assertIn("selftest OK", out.getvalue())


class EngineLogic(unittest.TestCase):
    def test_metrics_need_time_and_operations(self):
        self.assertIsNone(dc.metrics(dc.zero()))
        m = dc.metrics(dict(dc.zero(), dt=2.0, idle=3 * dc.T100NS))
        self.assertEqual((m["busy_pct"], m["lat_w_ms"], m["w_size_kb"]), (0.0, None, None))     # خمول أطول من المدة لا يعطي انشغالًا سالبًا

    def test_freeze_without_disk_reading_is_still_recorded(self):
        e = dc.Engine(CFG)
        e.tick(1000.0, 10.0, {})
        e.tick(1020.0, 30.0, {"C:": reading(20, 5, 5, 1)})      # لا قرص فعلي في القراءة
        s = e.stalls[0]
        self.assertEqual((s["ts_start"], s["ts_end"], s["dev"], s["peak_lat_ms"], s["w_mb"]), (1000, 1020, None, None, None))
        self.assertIn("20 s", s["note"])

    def slow(self, e, seconds):
        for i in range(seconds + 1):
            e.tick(1000.0 + i, 10.0 + i, {"disk0": reading(i, i, i * 10, 400)})

    def test_close_open_keeps_confirmed_stalls_only(self):
        for seconds, n in ((1, 0), (4, 1)):
            e = dc.Engine(CFG)
            self.slow(e, seconds)
            self.assertIn("disk0", e.stall)
            e.close_open(1000.0 + seconds)
            self.assertEqual((len(e.stalls), e.stall), (n, {}))
        self.assertEqual((e.stalls[0]["w_mb"], e.stalls[0]["peak_lat_ms"], e.stalls[0]["top"]), (4.0, 400.0, []))

    def test_broken_process_snapshot_does_not_lose_the_stall(self):
        snaps = iter([{(1, "a"): (0, 0, 0, 0)}])
        e = dc.Engine(CFG, snap_fn=lambda: next(snaps))          # اللقطة الثانية ترمي استثناءً
        self.slow(e, 4)
        e.close_open(1004.0)
        self.assertEqual([s["top"] for s in e.stalls], [[]])

    def test_top_procs_merges_instances_and_ignores_idle(self):
        s0 = {(1, "a.exe"): (10 * MB, 0, 1, 0), (2, "a.exe"): (0, 0, 0, 0), (3, "idle.exe"): (5, 5, 5, 5), (4, "reused"): (9 * MB, 0, 9, 0)}
        s1 = {(1, "a.exe"): (12 * MB, 0, 3, 0), (2, "a.exe"): (0, 3 * MB, 0, 7), (3, "idle.exe"): (5, 5, 9, 9), (4, "reused"): (MB, 0, 1, 0)}
        self.assertEqual(dc.top_procs(s0, s1), [{"name": "a.exe", "r_mb": 2.0, "w_mb": 3.0, "r_ops": 2, "w_ops": 7, "procs": 2}])
        self.assertEqual(dc.top_procs(None, s1), [])            # بلا لقطة سابقة لا يُنسب المجموع التراكمي إلى هذه الدقيقة


class CollectorOnDb(unittest.TestCase):
    def setUp(self):
        with db._lock:
            c = db.conn()
            diskio.init(c)
            for t in ("io_samples", "io_min", "io_procs", "io_stalls", "events", "samples"):
                c.execute("DELETE FROM " + t)
            c.commit()
        self.col = dc.Collector(db, diskio)
        self.col.eng = dc.Engine(self.col._cfg(), window=10)
        self.col.last_proc = self.col.last_cfg = time.monotonic()
        self.col.prev_snap = {}

    def rows(self, q):
        with db._lock:
            return [tuple(r) for r in db.conn().execute(q).fetchall()]

    def drive(self, readings, t0=None, gaps=None):
        """خطوة لكل قراءة، ثانية بين كل اثنتين إلا ما في gaps (رقم الخطوة ← ثوانٍ)."""
        wall, mono = t0 or time.time() - 300, 100.0
        src = types.SimpleNamespace()
        for i, r in enumerate(readings):
            step = (gaps or {}).get(i, 1)
            wall += step
            mono += step
            src.read = lambda r=r: {"disk0": r}
            with mock.patch.object(dc.time, "time", lambda w=wall: w), mock.patch.object(dc, "mono_now", lambda m=mono: m):
                self.col.step(src)
        return wall

    def test_ten_seconds_make_one_row_per_device(self):
        self.drive([reading(i, 50 * i, 200 * i, 3) for i in range(12)])
        got = self.rows("SELECT dev, ROUND(w_bps/1048576.0), ROUND(lat_w_ms,3), busy_pct FROM io_samples ORDER BY dev")
        self.assertEqual(got, [("_total", 50.0, 3.0, 0.0), ("disk0", 50.0, 3.0, 0.0)])
        self.assertEqual((self.col.eng.rows, self.rows("SELECT * FROM io_stalls")), ([], []))

    def test_freeze_is_stored_with_context_and_an_event(self):
        with db._lock:
            db.conn().execute("INSERT INTO samples(ts,source,disk_free_gb,ram_pct) VALUES(1,'live',77.5,61)")
            db.conn().commit()
        wall = self.drive([reading(0), reading(1, 10, 10, 1), reading(31, 5000, 100, 50)], gaps={2: 30})
        s = self.rows("SELECT ts_end, dev, free_gb, ram_pct, top_json, note FROM io_stalls")
        self.assertEqual((len(s), s[0][1:4], json.loads(s[0][4])), (1, (None, 77.5, 61.0), []))
        self.assertIn("30 s", s[0][5])
        self.assertEqual(self.rows("SELECT ts, source, severity, title FROM events"), [(int(wall), "disk", "warn", "توقف القرص")])
        self.assertEqual(self.rows("SELECT * FROM io_samples WHERE w_bps > 1e8"), [])       # الـ5 GB لا تظهر سرعةً كاذبة

    def test_event_failure_keeps_the_stall(self):
        self.col.eng.stalls = [dict(ts_start=1, ts_end=2, dev="disk0", peak_lat_ms=1, peak_q=1, busy_avg=1, r_mb=1, w_mb=1,
                                    top=[{"name": "a.exe", "w_mb": 5}], note="x")]
        with mock.patch.object(db, "add_event", side_effect=OSError("locked")):
            self.col._write(self.col.eng)
        self.assertEqual(self.rows("SELECT dev, free_gb, ram_pct FROM io_stalls"), [("disk0", None, None)])

    def test_process_minute_and_config_reload(self):
        self.col.last_proc -= 61
        self.col.last_cfg -= 301
        with db._lock:
            db.conn().execute("UPDATE io_cfg SET value='250' WHERE key='stall_lat_ms'")
            db.conn().commit()
        self.addCleanup(lambda: diskio.init(db.conn()))
        self.addCleanup(lambda: db.conn().execute("DELETE FROM io_cfg"))
        snap = {(5, "a.exe"): (0, 3 * MB, 0, 4)}
        with mock.patch.object(dc, "proc_io_snapshot", lambda: snap):
            self.drive([reading(0)])
            self.assertEqual(self.rows("SELECT name, w_mb, w_ops, procs FROM io_procs"), [("a.exe", 3.0, 4.0, 1)])
            self.drive([reading(1)])                             # قبل دقيقة أخرى: لا لقطة ثانية
        self.assertEqual((len(self.rows("SELECT * FROM io_procs")), self.col.prev_snap), (1, snap))
        self.assertEqual(self.col.eng.cfg["stall_lat_ms"], 250.0)

    def test_run_ends_quietly_without_drives_or_on_start_failure(self):
        for src in (lambda: types.SimpleNamespace(handles={}), mock.Mock(side_effect=OSError("denied"))):
            col = dc.Collector(db, diskio)
            with mock.patch.object(dc, "WinSource", src), mock.patch.object(dc, "proc_io_snapshot", lambda: {}):
                col.run()                                        # لا استثناء ولا حلقة
            self.assertFalse(hasattr(col, "eng"))

    def test_run_reads_until_stopped(self):
        col = dc.Collector(db, diskio)
        n = []

        def read():
            n.append(1)
            col.stop_ev.set()
            return {}
        src = types.SimpleNamespace(handles={"disk0": 1}, read=read)
        with mock.patch.object(dc, "WinSource", lambda: src), mock.patch.object(dc, "proc_io_snapshot", lambda: {}), \
                mock.patch.object(dc, "mono_now", lambda: 1.0):
            t = threading.Thread(target=col.run, daemon=True)
            t.start()
            t.join(10)
        self.assertFalse(t.is_alive())
        self.assertEqual((len(n), col.eng.window), (1, 10))

    def test_start_once_only(self):
        made = []
        fake = lambda *a: made.append(a) or types.SimpleNamespace(start=lambda: None)   # noqa: E731
        with mock.patch.object(dc, "_collector", None), mock.patch.object(dc, "WIN", True), mock.patch.object(dc, "Collector", fake):
            dc.start(db)
            dc.start(db)
        self.assertEqual(len(made), 1)
        with mock.patch.object(dc, "_collector", None), mock.patch.object(dc, "WIN", False), mock.patch.object(dc, "Collector", fake):
            dc.start(db)
        self.assertEqual(len(made), 1)

    def test_maintenance_job_rolls_up_recent_samples(self):
        now = int(time.time())
        with db._lock:
            diskio.add_samples(db.conn(), [dict(ts=now - 120, dev="disk0", dt=10, r_bps=0, w_bps=MB, busy_pct=5)])
        self.assertEqual(dc.maintenance_job(), "ok")
        self.assertEqual(self.rows("SELECT w_mb FROM io_min"), [(10.0,)])


@unittest.skipUnless(dc.WIN, "ويندوز فقط")
class WindowsAdapters(unittest.TestCase):
    """قراءة حقيقية بلا كتابة: تواقيع ctypes تعمل على هذا النظام."""

    def test_clock_and_own_process(self):
        a = dc.mono_now()
        time.sleep(0.05)
        self.assertGreater(dc.mono_now(), a)
        self.assertIn(os.getpid(), {pid for pid, _ in dc.proc_io_snapshot()})

    def test_source_shape_and_close(self):
        src = dc.WinSource()
        for v in src.read().values():
            self.assertEqual(len(v), 10)
        src.close()
        self.assertEqual((src.handles, src.read()), ({}, {}))


if __name__ == "__main__":
    unittest.main(verbosity=1)
