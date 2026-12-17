"""health.py: القراءة والكتابة والتحليل على قاعدة مؤقتة ومدخلات ثابتة: عدّادات GPU وتمييز المدمج، التسريبات، توقّع امتلاء القرص،
أسوأ درجة في اليوم، وما تأخذه الدرجة من كل مصدر. لا عملية فرعية ولا مسبار حي ولا خيط تحديثات.

Run: python -X utf8 -B tests/health_data_check.py
"""
import atexit
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="mw_health_")
atexit.register(shutil.rmtree, TMP, True)
import db

db.DB_PATH = os.path.join(TMP, "monitor.db")
db._conn = None
atexit.register(lambda: db._conn and db._conn.close())
import health

health.start_updates_worker = lambda: None          # الخيط يسأل Windows Update بعد 20 ثانية
health.ADMIN_PROBE = os.path.join(TMP, "admin_probe.json")

IGPU, NV = "0x0_0x1", "0x0_0x2"
DAY = 86400
TABLES = ("procs", "gpu", "gpu_procs", "igpu", "hw", "score_daily", "samples", "cleanup_runs", "events")


def no_process(*a, **k):
    raise AssertionError("عملية فرعية غير متوقعة: %r" % (a,))


def sql(q, args=()):
    with db._lock:
        c = db.conn()
        rows = c.execute(q, args).fetchall()
        c.commit()
    return rows


class Base(unittest.TestCase):
    def setUp(self):
        health.init()
        for t in TABLES:
            sql("DELETE FROM " + t)
        p = mock.patch.object(health.subprocess, "run", no_process)
        p.start()
        self.addCleanup(p.stop)


class GpuCounters(Base):
    HDR = ["t", rf"\\PC\GPU Engine(pid_10_luid_{IGPU}_phys_0_eng_0_engtype_3D)\Utilization Percentage",
           rf"\\PC\GPU Engine(pid_11_luid_{IGPU}_phys_0_eng_1_engtype_3D)\Utilization Percentage",
           rf"\\PC\GPU Engine(pid_10_luid_{IGPU}_phys_0_eng_2_engtype_VideoDecode)\Utilization Percentage",
           rf"\\PC\GPU Adapter Memory(luid_{IGPU}_phys_0)\Dedicated Usage", rf"\\PC\GPU Adapter Memory(luid_{IGPU}_phys_0)\Shared Usage",
           rf"\\PC\GPU Adapter Memory(luid_{NV}_phys_0)\Dedicated Usage",
           rf"\\PC\GPU Process Memory(pid_20_luid_{NV}_phys_0)\Dedicated Usage", rf"\\PC\GPU Process Memory(pid_20_luid_{NV}_phys_1)\Dedicated Usage",
           rf"\\PC\GPU Process Memory(pid_10_luid_{IGPU}_phys_0)\Dedicated Usage"]
    MB = 1048576
    ROW = ["t", "70", "45", "12.34", str(100 * MB), str(900 * MB), str(4000 * MB), str(300 * MB), str(200 * MB), " "]
    PIDS = {10: "chrome", 11: "dwm", 20: "python"}

    def test_parse_separates_adapters_engines_and_process_memory(self):
        luids, pmem = health.parse_gpu_counters(self.HDR, self.ROW, self.PIDS)
        self.assertEqual(luids[IGPU], {"eng": {"3d": 115.0, "videodecode": 12.34}, "procs": {"chrome": 82.34, "dwm": 45.0}, "ded": 100, "sh": 900})
        self.assertEqual(luids[NV]["ded"], 4000)
        self.assertEqual(pmem, {(20, NV): 500})      # مثيلان للعملية يُجمعان، والخانة الفارغة تُهمل

    def test_nvidia_is_the_adapter_closest_to_smi(self):
        luids, _ = health.parse_gpu_counters(self.HDR, self.ROW, self.PIDS)
        self.assertEqual(health.nvidia_luid(luids, 3900), NV)
        self.assertIsNone(health.nvidia_luid(luids, None))
        self.assertIsNone(health.nvidia_luid({}, 3900))

    def test_igpu_reading_is_capped_and_needs_a_known_nvidia(self):
        luids, _ = health.parse_gpu_counters(self.HDR, self.ROW, self.PIDS)
        g = health._igpu_from(luids, NV, {"forcedDiscrete": ["game.exe"]})
        self.assertEqual((g["util3d"], g["video"], g["shared_mb"], g["ded_mb"]), (100.0, 12.3, 900, 100))
        self.assertEqual((g["procs"], g["forcedDiscrete"]), ([("chrome", 82.3), ("dwm", 45.0)], ["game.exe"]))
        self.assertIsNone(health._igpu_from(luids, None, None))
        self.assertIsNone(health._igpu_from({NV: luids[NV]}, NV, None))

    def test_gpu_process_list_filters(self):
        pmem = {(1, NV): 500, (2, NV): 300, (3, NV): 20, (4, NV): 9000, (5, IGPU): 800, (6, NV): 400, (99, NV): 700}
        names = {1: "a", 2: "a", 3: "tiny", 4: "liar", 5: "other", 6: "dwm"}
        self.assertEqual(health.gpu_procs_from(pmem, names, NV, 4000), [("a", 800)])
        self.assertEqual(health.gpu_procs_from(pmem, names, NV, None), [])
        many = {(i, NV): 100 + i for i in range(12)}
        top = health.gpu_procs_from(many, {i: "p%d" % i for i in range(12)}, NV, 4000)
        self.assertEqual([n for n, _ in top], ["p%d" % i for i in range(11, 3, -1)])

    def read(self, topo, vram, stdout=None):
        csv = "\n".join(",".join('"%s"' % x for x in r) for r in (self.HDR, self.ROW, self.ROW)) if stdout is None else stdout
        calls = []

        def run(args, **k):
            calls.append(args[0])
            return types.SimpleNamespace(stdout=csv.encode())
        with mock.patch.object(health.subprocess, "run", run), mock.patch.object(health, "igpu_topology_cached", lambda: topo), \
                mock.patch.object(health, "_pid_names", lambda: self.PIDS), mock.patch.object(health, "_read_igpu_ps", lambda v: "fallback"):
            return health.read_gpu_counters(vram), calls

    def test_read_gpu_counters_paths(self):
        on, off = {"present": True, "forcedDiscrete": []}, {"present": False}
        (ig, procs), calls = self.read(on, 3900)
        self.assertEqual((ig["util3d"], procs, calls), (100.0, [("python", 500)], ["typeperf"]))
        self.assertEqual(self.read(off, 3900)[0], (off, [("python", 500)]))     # المدمج معطّل: ذاكرة العمليات وحدها
        self.assertEqual(self.read(off, None), ((off, []), []))                # لا شيء يُقاس فلا تشغيل
        self.assertEqual(self.read(on, 3900, stdout="")[0], ("fallback", []))  # فشل typeperf: الاحتياط
        self.assertEqual(self.read(off, 3900, stdout="")[0], (off, []))

    def test_pid_names_strip_exe(self):
        out = b'"chrome.exe","10","Console","1","9 K"\r\n"System","4","Services","0","1 K"\r\nbad line\r\n'
        with mock.patch.object(health.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=out)):
            self.assertEqual(health._pid_names(), {10: "chrome", 4: "System"})


class Storage(Base):
    def test_hw_roundtrip_and_missing_key(self):
        self.assertEqual(health.get_hw("probe"), (0, None))
        health.set_hw("probe", {"س": [1, 2]})
        ts, obj = health.get_hw("probe")
        self.assertEqual(obj, {"س": [1, 2]})
        self.assertLess(abs(time.time() - ts), 5)

    def test_latest_vram_rejects_old_rows(self):
        self.assertIsNone(health.latest_gpu_vram())
        now = time.time()
        health.add_gpu(now - 600, {"vram": 1000}, [])
        self.assertIsNone(health.latest_gpu_vram())
        health.add_gpu(now, {"vram": 2000, "temp": 60}, [("python", 500)])
        self.assertEqual(health.latest_gpu_vram(), 2000)

    def test_add_igpu_absent_clears_the_flag_without_a_row(self):
        health.add_igpu(100, None)
        self.assertEqual(health.get_hw("igpu"), (0, None))
        health.add_igpu(100, {"present": False, "installed": []})
        self.assertEqual(health.get_hw("igpu")[1], {"present": False, "installed": []})
        self.assertEqual(sql("SELECT COUNT(*) FROM igpu")[0][0], 0)
        health.add_igpu(200, {"present": True, "util3d": [10, 5], "video": None, "shared_mb": "x", "ded_mb": 7, "procs": [("a", 1)]})
        r = sql("SELECT util3d,video,shared_mb,ded_mb FROM igpu")[0]
        self.assertEqual(tuple(r), (15.0, 0.0, 0.0, 7.0))        # قيم شاذة لا تُسقط الكتابة

    def test_gpu_info_hides_a_row_left_by_a_disabled_igpu(self):
        now = int(time.time())
        self.assertEqual(health.gpu_info()["igpu"], None)
        health.add_gpu(now - 60, {"temp": 80, "vram": 100}, [])
        health.add_gpu(now, {"temp": 60, "vram": 200}, [("small", 30), ("big", 900)])
        health.add_gpu_procs(now, [])                            # قائمة فارغة لا تمحو شيئًا
        g = {"present": True, "installed": ["Intel"], "util3d": 20, "video": 1, "shared_mb": 5, "ded_mb": 6, "procs": [["a", 1]]}
        health.add_igpu(now, g)
        info = health.gpu_info()
        self.assertEqual((info["now"]["temp"], info["max24"], [p["name"] for p in info["procs"]]), (60, 80, ["big", "small"]))
        self.assertEqual((info["igpu"]["present"], info["igpu"]["util3d"], info["igpu"]["max24"], len(info["hist"])), (True, 20, 20, 2))
        health.add_igpu(now, {"present": False, "installed": ["Intel"], "forcedDiscrete": ["x.exe"]})
        self.assertEqual(health.gpu_info()["igpu"], {"present": False, "installed": ["Intel"], "forcedDiscrete": ["x.exe"]})

    def test_top_procs_uses_the_last_snapshot_only(self):
        health.add_procs(100, [("gone", 1, 9000, 9000)])
        health.add_procs(200, [("a", 1, 100, 1), ("b", 2, 300, 1)])
        self.assertEqual([p["name"] for p in health.top_procs()], ["b", "a"])

    def test_admin_probe_freshness(self):
        self.addCleanup(lambda: os.path.exists(health.ADMIN_PROBE) and os.unlink(health.ADMIN_PROBE))
        self.assertIsNone(health._admin_probe_fresh())
        for text, want in (('{"a": 1}', {"a": 1}), ("[1]", None), ("{", None)):
            with open(health.ADMIN_PROBE, "w", encoding="utf-8-sig") as fh:
                fh.write(text)
            self.assertEqual(health._admin_probe_fresh(), want, text)
        with open(health.ADMIN_PROBE, "w", encoding="utf-8") as fh:
            fh.write('{"a": 1}')
        old = time.time() - 46 * 60
        os.utime(health.ADMIN_PROBE, (old, old))
        self.assertIsNone(health._admin_probe_fresh())


class Analytics(Base):
    def grow(self, name, per_hour, hours=4, start=1000, n=1, end_ago=0):
        now = int(time.time()) - end_ago
        for i in range(hours * 12 + 1):
            ts = now - hours * 3600 + i * 300 + 1
            health.add_procs(ts, [(name, n, (start + per_hour * i / 12) * n, 1)])

    def test_leak_needs_growth_per_instance_and_a_live_process(self):
        self.grow("leaky", 200)
        self.grow("steady", 0)
        self.grow("slow", 50)                       # 200 MB في 4 ساعات: دون الحدّ
        self.grow("dead", 400, hours=3, end_ago=2400)
        out = health.leaks()
        self.assertEqual([x["name"] for x in out], ["leaky"])
        self.assertEqual((out[0]["growthMB"], out[0]["slopeMBh"]), (767, 200))      # وسيط أول 3 قراءات وآخر 3

    def test_more_windows_is_not_a_leak(self):
        now = int(time.time())
        for i in range(48):                          # الذاكرة الكلية تتضاعف لأن العدد يتضاعف
            health.add_procs(now - 4 * 3600 + i * 300 + 1, [("chrome", 1 + i, 300.0 * (1 + i), 1)])
        self.assertEqual(health.leaks(), [])

    def samples(self, values):
        noon = time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d")) - DAY // 2
        for i, v in enumerate(reversed(values)):
            sql("INSERT INTO samples(ts,source,disk_free_gb) VALUES(?,'live',?)", (int(noon - i * DAY), v))

    def test_forecast_states(self):
        for values, state, left in (([100, 100, 100, 100, 100], "مستقر", None), ([80, 70, 60, 50, 40], "حرج", 4),
                                    ([105, 104, 103, 102, 30], "تنبيه", None), ([130, 129, 128, 127, 126], "جيد", 126)):
            sql("DELETE FROM samples")
            self.samples(values)
            f = health.disk_forecast()
            self.assertEqual((f["state"], f["points"], f["basis"], f["freeGB"]), (state, 5, "قياسات", values[-1]), f)
            if left:
                self.assertEqual(f["daysLeft"], left)

    def test_forecast_one_bad_day_does_not_swing_the_slope(self):
        self.samples([100, 100, 20, 100, 100, 100, 100])     # يوم شاذ: الميل وسيط لا متوسط
        self.assertEqual(health.disk_forecast()["state"], "مستقر")

    def test_forecast_falls_back_to_cleanup_runs_then_waits(self):
        self.assertEqual((health.disk_forecast()["state"], health.disk_forecast()["freeGB"]), ("جمع", None))
        now = int(time.time())
        for i in range(5):
            sql("INSERT INTO cleanup_runs(run_id,ts,free_after) VALUES(?,?,?)", (str(i), now - i * DAY, 50 + i))
        f = health.disk_forecast()
        self.assertEqual((f["basis"], f["points"], f["freeGB"], f["slopeGBday"]), ("تشغيلات التنظيف", 5, 50, -1.0))


class Score(Base):
    def test_daily_score_keeps_the_worst_complete_reading(self):
        for sc in ({"status": "complete", "score": 90, "parts": []}, {"status": "complete", "score": 95, "parts": []},
                   {"status": "partial", "score": 10, "parts": []}, {"status": "complete", "score": None, "parts": []}):
            health.save_daily(sc)
        self.assertEqual([x["score"] for x in health.score_history()], [90])
        health.save_daily({"status": "complete", "score": 70, "parts": [1]})
        self.assertEqual([x["score"] for x in health.score_history()], [70])

    def test_history_is_oldest_first_and_limited(self):
        for i in range(1, 6):
            sql("INSERT INTO score_daily VALUES(?,?,?,'[]')", ("2026-12-0%d" % i, i, i))
        self.assertEqual([x["score"] for x in health.score_history(3)], [3, 4, 5])

    def test_score_reads_every_source(self):
        import infra
        import reliab
        now = time.time()
        health.set_hw("probe", {"disks": [{"health": "Healthy"}], "defender": {"realtime": True, "sigAgeDays": 0}, "updates": {"n": 9}})
        health.set_hw("updates", {"n": 0})
        health.add_gpu(now, {"temp": 60}, [])
        db.set_json("boot_audit", {"state": "bad", "violations": 2})
        self.addCleanup(lambda: db.set_json("boot_audit", None))
        rel = {"ok": True, "at": now, "counts": {}, "labels": {}, "failed": []}
        m = {"commitPct": 50, "availGB": 8, "diskFreeGB": 200}
        tasks = [{"enabled": True, "result": 0, "group": "cpu", "last": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now))}]
        with mock.patch.object(infra, "external_backup_cached", lambda: {"error": "مفصول"}), mock.patch.object(reliab, "snapshot", lambda _db: rel):
            sc = health.score(m, tasks)
            pts = {p["key"]: p["pts"] for p in sc["parts"]}
            self.assertEqual(pts, {"mem": 30, "disk": 20, "tasks": 15, "backup": 0, "hw": 10, "sec": 5, "therm": 5, "rel": 15})
            over = health.overview(m, tasks)
            self.assertEqual((over["hw"]["updates"], over["score"]["score"]), ({"n": 0}, sc["score"]))   # القيمة الحية لا نسخة المسبار
        with mock.patch.object(infra, "external_backup_cached", lambda: None), mock.patch.object(reliab, "snapshot", side_effect=OSError("x")):
            rel_part = next(p for p in health.score(m, tasks)["parts"] if p["key"] == "rel")
            self.assertEqual((rel_part["pts"], rel_part["status"]), (None, "missing"))                 # تعذّر القراءة ليس «بلا حوادث»

    def test_probe_prefers_the_admin_file_and_records_boots(self):
        self.addCleanup(lambda: os.path.exists(health.ADMIN_PROBE) and os.unlink(health.ADMIN_PROBE))
        import boothist
        health.set_hw("updates", {"n": 3})
        with open(health.ADMIN_PROBE, "w", encoding="utf-8") as fh:
            json.dump({"boots": [{"ts": 1000, "bootSec": 42}], "updates": {"n": 99}, "RunspaceId": "x"}, fh)
        with mock.patch.object(boothist, "service_kinds", lambda: {}):
            obj = health.run_probe()
        self.assertEqual((obj["elevated"], obj["updates"], "RunspaceId" in obj), (True, {"n": 3}, False))
        self.assertEqual(sql("SELECT detail FROM events WHERE title='إقلاع الجهاز'")[0][0], "زمن الإقلاع 42 ث")
        os.unlink(health.ADMIN_PROBE)
        with mock.patch.object(health.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=b'{"disks": []}')), \
                mock.patch.object(boothist, "service_kinds", lambda: {}):
            self.assertFalse(health.run_probe()["elevated"])

    def test_updates_probe_failure_is_none_not_zero(self):
        for out, want in ((b'{"updates": {"n": 2, "titles": ["KB"], "extra": 1}}', {"n": 2, "titles": ["KB"], "optional": None, "optionalTitles": None}),
                          (b'{"updates": null}', None), (b"", None)):
            with mock.patch.object(health.subprocess, "run", lambda *a, **k: types.SimpleNamespace(stdout=out)):
                self.assertEqual(health._updates_probe(), want)


if __name__ == "__main__":
    unittest.main(verbosity=1)
