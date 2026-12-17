"""Coverage and freshness tests; pure inputs, no live database or probes."""
import copy
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from health_score import build_score, reliability_part

LABELS = {"unexpected": "إغلاق أو إعادة تشغيل مفاجئة", "freeze": "تجمّد النظام"}


class ScoreTests(unittest.TestCase):
    def setUp(self):
        self.now = 1792920000
        self.args = dict(metrics={"commitPct": 60, "availGB": 5, "diskFreeGB": 120},
                         tasks=[{"enabled": True, "result": 0, "group": "backup", "last": datetime.fromtimestamp(self.now, timezone.utc).isoformat()}],
                         probe_ts=self.now, hardware={"disks": [{"health": "Healthy"}],
                                                    "defender": {"realtime": True, "sigAgeDays": 1}},
                         updates_ts=self.now, updates={"n": 0}, gpu={"ts": self.now, "temp": 65}, now=self.now,
                         reliability=self.rel())

    def rel(self, **d7):
        return {"ok": True, "at": self.now, "counts": {k: {"d7": n, "d30": n} for k, n in d7.items()}, "labels": LABELS, "failed": [], "coveredFrom": None}

    def run_score(self, **changes):
        args = copy.deepcopy(self.args); args.update(changes)
        return build_score(**args)

    def test_complete(self):
        r = self.run_score()
        self.assertEqual((r["score"], r["coveragePct"], r["status"]), (100, 100, "complete"))

    def test_boot_audit_violation_costs_security_points(self):
        sec = lambda r: next(p for p in r["parts"] if p["key"] == "sec")   # noqa: E731
        for audit in (None, {"state": "ok", "violations": 0}, {"state": "skipped", "violations": 0}):
            self.assertEqual(sec(self.run_score(audit=audit))["pts"], 10, audit)
        for n in (1, 4669):   # خصم ثابت لا لكل ملف
            r = self.run_score(audit={"state": "bad", "violations": n})
            self.assertEqual((sec(r)["pts"], sec(r)["status"], r["coveragePct"], r["status"]), (5, "measured", 100, "complete"))
            self.assertIn("المخالفات: %d" % n, sec(r)["why"])
        r = self.run_score(audit={"state": "bad", "violations": 1}, updates={})
        self.assertIsNone(sec(r)["pts"])   # بقية القياسات الناقصة تبقى ناقصة

    def test_unknowns_not_healthy(self):
        r = self.run_score(hardware={}, updates={}, gpu={})
        self.assertEqual(r["coveragePct"], 78)      # 90 من 115
        self.assertEqual(r["status"], "partial")
        for p in r["parts"]:
            if p["key"] in ("hw", "sec", "therm"):
                self.assertIsNone(p["pts"]); self.assertEqual(p["status"], "missing")

    def test_stale_sources_excluded(self):
        r = self.run_score(probe_ts=self.now - 8 * 3600 - 1, gpu={"ts": self.now - 181, "temp": 65})
        self.assertEqual(r["coveragePct"], 78)
        self.assertTrue(all(p["status"] == "stale" for p in r["parts"] if p["key"] in ("hw", "sec", "therm")))

    def test_cleanup_lock_skip_is_not_failure(self):
        last = datetime.fromtimestamp(self.now, timezone.utc).isoformat()
        clean = {"enabled": True, "result": 3, "group": "clean", "label": "تنظيف ربع سنوي", "last": last}
        r = self.run_score(tasks=self.args["tasks"] + [clean])
        tasks = next(p for p in r["parts"] if p["key"] == "tasks")
        self.assertEqual((tasks["pts"], tasks["why"]), (15, "كلها سليمة"))

    def test_future_last_run_failure_not_counted(self):
        # نتيجة سُجّلت بساعة قافزة إلى المستقبل (14/11/2026) لا تُخصم، وتُذكر في السبب؛ وفشل حقيقي حديث يبقى محسوبًا
        future = datetime.fromtimestamp(self.now + 40 * 86400, timezone.utc).isoformat()
        jump = {"enabled": True, "result": 1, "group": "clean", "label": "تنظيف شهري", "last": future}
        r = self.run_score(tasks=self.args["tasks"] + [jump])
        tasks = next(p for p in r["parts"] if p["key"] == "tasks")
        self.assertEqual(tasks["pts"], 15)
        self.assertIn("كلها سليمة", tasks["why"]); self.assertIn("تنظيف شهري", tasks["why"])
        last = datetime.fromtimestamp(self.now - 3600, timezone.utc).isoformat()
        real = {"enabled": True, "result": 1, "group": "clean", "label": "تنظيف يومي", "last": last}
        r = self.run_score(tasks=self.args["tasks"] + [jump, real])
        tasks = next(p for p in r["parts"] if p["key"] == "tasks")
        self.assertEqual(tasks["pts"], 10)
        self.assertTrue(tasks["why"].startswith("فشلت: تنظيف يومي"))
        # ضمن هامش الساعة (أقل من 10 دقائق) يبقى فشلًا عاديًا
        near = dict(jump, last=datetime.fromtimestamp(self.now + 300, timezone.utc).isoformat())
        tasks = next(p for p in self.run_score(tasks=self.args["tasks"] + [near])["parts"] if p["key"] == "tasks")
        self.assertEqual(tasks["pts"], 10)

    def test_exit_3_outside_cleanup_still_fails(self):
        last = datetime.fromtimestamp(self.now, timezone.utc).isoformat()
        other = {"enabled": True, "result": 3, "group": "backup", "label": "نسخ", "last": last}
        r = self.run_score(tasks=[other])
        tasks = next(p for p in r["parts"] if p["key"] == "tasks")
        self.assertLess(tasks["pts"], 15)

    def test_reliability_lowers_the_score(self):
        # مراجعة 16/12 البند 7: كانت الدرجة 100 مع 5 إغلاقات مفاجئة و11 تجمّدًا في 7 أيام
        r = self.run_score(reliability=self.rel(unexpected=5, freeze=11))
        part = next(p for p in r["parts"] if p["key"] == "rel")
        self.assertEqual((part["pts"], part["max"], r["score"], r["status"]), (0, 15, 87, "complete"))
        self.assertEqual(part["why"], "في 7 أيام: إغلاق أو إعادة تشغيل مفاجئة: 5، تجمّد النظام: 11")
        self.assertEqual(reliability_part(self.rel(unexpected=1, freeze=2), self.now)[0], 10)
        self.assertEqual(reliability_part(self.rel(crash=7, hang=3), self.now)[0], 15)      # انهيار تطبيق ليس عطل جهاز

    def test_unproven_reliability_is_not_clean(self):
        old = dict(self.rel(), at=self.now - 7 * 3600)
        for rel, status in ((None, "missing"), ({"ok": False, "pending": True}, "missing"), (dict(self.rel(), failed=["System:EventLog"]), "missing"),
                            (dict(self.rel(), coveredFrom=self.now - 3 * 86400), "missing"), (old, "stale"), (dict(self.rel(), at=self.now + 3600), "stale")):
            r = self.run_score(reliability=rel)
            part = next(p for p in r["parts"] if p["key"] == "rel")
            self.assertEqual((part["pts"], part["status"], r["status"], r["coveragePct"]), (None, status, "partial", 87), rel)
        self.assertEqual(reliability_part(dict(self.rel(), coveredFrom=self.now - 20 * 86400), self.now)[0], 15)

    def part(self, key, **changes):
        return next(p for p in self.run_score(**changes)["parts"] if p["key"] == key)

    def test_part_order_and_version(self):
        r = self.run_score()
        self.assertEqual([(p["key"], p["max"]) for p in r["parts"]],
                         [("mem", 30), ("disk", 20), ("tasks", 15), ("backup", 10), ("hw", 10), ("sec", 10), ("therm", 5), ("rel", 15)])
        self.assertEqual((r["scoringVersion"], r["freshness"]), (4, {"probeTs": self.now, "updatesTs": self.now, "gpuTs": self.now}))

    def test_hardware_deductions(self):
        healthy = {"health": "Healthy"}
        for disks, battery, pts, why in (
                ([{"health": "Warning"}], None, 4, "قرص Warning"),
                ([dict(healthy, wearPct=80)], None, 6, "تآكل القرص 80%"),
                ([dict(healthy, wearPct=79, readErr=0, writeErr=None)], None, 10, "سليم وفق القياسات المتاحة"),
                ([dict(healthy, readErr=1)], {"healthPct": 69}, 6, "أخطاء قراءة/كتابة؛ سعة البطارية 69%"),
                ([healthy, {"health": "Unhealthy", "wearPct": 95, "writeErr": 3}], None, 0, "قرص Unhealthy؛ تآكل القرص 95%؛ أخطاء قراءة/كتابة")):
            p = self.part("hw", hardware={"disks": disks, "battery": battery})
            self.assertEqual((p["pts"], p["why"], p["status"], p["measuredAt"]), (pts, why, "measured", self.now))
        for disks in ([], [{"health": "Unknown"}], [healthy, {"health": None}]):      # قرص واحد مجهول يكفي: لا حكم
            p = self.part("hw", hardware={"disks": disks})
            self.assertEqual((p["pts"], p["why"], p["status"]), (None, "العتاد غير مقاس", "missing"))

    def test_security_deductions(self):
        base = {"disks": [{"health": "Healthy"}], "defender": {"realtime": True, "sigAgeDays": 7}}
        self.assertEqual(self.part("sec", hardware=base)["pts"], 10)
        p = self.part("sec", hardware=dict(base, pendingReboot=True, defender={"realtime": False, "sigAgeDays": 8}), updates={"n": 9},
                      audit={"state": "bad", "violations": 1})
        self.assertEqual(p["pts"], 0)
        self.assertEqual(p["why"].split("؛ ")[1:], ["الحماية الفورية متوقفة", "تعريفات ديفندر قديمة", "إعادة تشغيل معلّقة", "9 تحديث معلّق"])
        self.assertTrue(p["why"].startswith("فحص الإقلاع: "))
        self.assertEqual(self.part("sec", hardware=base, updates={"n": 2})["pts"], 8)
        self.assertEqual(self.part("sec", hardware=base, updates={"n": 50})["pts"], 7)      # سقف خصم التحديثات 3
        old = self.part("sec", updates_ts=self.now - 36 * 3600 - 1)
        self.assertEqual((old["pts"], old["status"], old["measuredAt"]), (None, "stale", self.now - 36 * 3600 - 1))
        self.assertIsNone(self.part("sec", probe_ts=None)["measuredAt"])

    def test_linear_parts_are_clamped(self):
        for commit, avail, pts in ((97, .4, 0), (99, 0, 0), (70, 3, 30), (83.5, 1.7, 15), (10, 60, 30)):
            self.assertEqual(self.part("mem", metrics={"commitPct": commit, "availGB": avail})["pts"], pts)
        for free, pts in ((12, 0), (3, 0), (56, 10), (100, 20)):
            self.assertEqual(self.part("disk", metrics={"diskFreeGB": free})["pts"], pts)
        for temp, pts in ((75, 5), (82.5, 2.5), (90, 0), (101, 0)):
            self.assertEqual(self.part("therm", gpu={"ts": self.now, "temp": temp})["pts"], pts)

    def test_old_task_failure_costs_less(self):
        at = lambda days: datetime.fromtimestamp(self.now - days * 86400, timezone.utc).isoformat()   # noqa: E731
        bad = lambda days: {"enabled": True, "result": 1, "group": "cpu", "label": "م%s" % days, "last": at(days)}   # noqa: E731
        self.assertEqual(self.part("tasks", tasks=[bad(1)])["pts"], 10)
        self.assertEqual(self.part("tasks", tasks=[bad(8)])["pts"], 13)
        p = self.part("tasks", tasks=[bad(1), bad(2), bad(3), bad(8)])
        self.assertEqual((p["pts"], p["why"]), (0, "فشلت: م1، م2، م3"))      # ثلاثة أسماء على الأكثر
        self.assertEqual(self.part("tasks", tasks=[dict(bad(1), enabled=False)])["status"], "missing")

    def test_no_measurements(self):
        r = self.run_score(metrics={}, tasks=[], hardware={}, updates={}, gpu={}, reliability=None)
        self.assertIsNone(r["score"])
        self.assertEqual((r["status"], r["coveragePct"]), ("insufficient", 0))

    def test_invalid_numeric_values(self):
        r = self.run_score(metrics={"commitPct": float("nan"), "availGB": float("inf"), "diskFreeGB": True})
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["coveragePct"], 57)  # 65 من 115؛ other fully observed sources retain their weights
        self.assertTrue(all(p["pts"] is None for p in r["parts"] if p["key"] in ("mem", "disk")))

    def test_security_needs_updates(self):
        r = self.run_score(updates={})
        self.assertIsNone(next(p for p in r["parts"] if p["key"] == "sec")["pts"])

    def test_old_backup_reduces_score(self):
        tasks = copy.deepcopy(self.args["tasks"]); tasks[0]["last"] = "2020-01-01T00:00:00+00:00"
        self.assertEqual(self.run_score(tasks=tasks)["score"], 91)     # 105 من 115

    def test_backup_status_file_overrides_scheduler_zero(self):
        # 20/11/2026: المجدول سجّل 0 والسكربت فشل (conhost --headless يبتلع رمز الخروج)؛ ملف الحالة هو الشاهد
        iso = lambda h: datetime.fromtimestamp(self.now - h * 3600, timezone.utc).isoformat()
        base = dict(self.args["tasks"][0], label="نسخ إعدادات Claude")
        failed = dict(base, status={"ok": False, "time": iso(0), "error": "نمط سر في: hooks/pre_bash.py"})
        part = self.backup_part(tasks=[failed])
        self.assertEqual(part["pts"], 0)
        self.assertEqual(part["why"], "نسخ إعدادات Claude: نمط سر في: hooks/pre_bash.py")
        good = dict(self.args["tasks"][0], label="أخرى")
        self.assertEqual(self.backup_part(tasks=[failed, good])["pts"], 5)
        self.assertEqual(self.backup_part(tasks=[dict(base, status={"ok": True, "time": iso(1)})])["pts"], 10)
        stale = self.backup_part(tasks=[dict(base, status={"ok": True, "time": iso(40)})])
        self.assertEqual((stale["pts"], stale["why"]), (0, "نسخ إعدادات Claude: آخر نجاح مسجّل في ملف الحالة قديم"))
        unread = self.backup_part(tasks=[dict(base, status={"ok": None, "error": "تعذّرت قراءة ملف الحالة"})])
        self.assertEqual(unread["pts"], 0)
        # المهمة القديمة بالمجدول لا تُحسب مرتين ولو فشل ملفها أيضًا
        both = dict(failed, last="2020-01-01T00:00:00+00:00")
        self.assertEqual(self.backup_part(tasks=[both, good])["pts"], 5)

    def test_missing_backup_task_is_bad_not_dropped(self):
        # مراجعة 07/12 البند 21: مهمة النسخ المحلية حُذفت والمجدول مقروء؛ لا 10/10 من الخارجية وحدها
        other = {"enabled": True, "result": 0, "group": "cpu", "label": "أخرى", "last": datetime.fromtimestamp(self.now, timezone.utc).isoformat()}
        gone = {"enabled": True, "missing": True, "group": "backup", "label": "نسخ القاعدة"}
        part = self.backup_part(tasks=[other, gone], external=self.ext())
        self.assertEqual(part["pts"], 5)
        self.assertIn("نسخ القاعدة", part["why"])

    def backup_part(self, **changes):
        return next(p for p in self.run_score(**changes)["parts"] if p["key"] == "backup")

    def ext(self, age_h=1, size=100, local=100, name="monitor-20261119.db"):
        return {"dir": "D:\\MWBackup", "copy": {"name": name, "ts": self.now - age_h * 3600, "bytes": size},
                "local": None if local is None else {"name": name, "bytes": local}}

    def test_external_backup_judged_by_file(self):
        # البند 20 من المجلس 19/11: المهمة ناجحة والنسخة الخارجية متوقفة منذ أيام = ليست «حديثة»
        self.assertEqual(self.backup_part(external=self.ext())["pts"], 10)
        stale = self.backup_part(external=self.ext(age_h=6 * 24, name="monitor-20261231.db"))
        self.assertEqual(stale["pts"], 5)
        self.assertIn("monitor-20261231.db", stale["why"])
        self.assertEqual(self.backup_part(external=self.ext(age_h=-2))["pts"], 5)          # من المستقبل: قفزة ساعة
        self.assertEqual(self.backup_part(external=self.ext(size=0, local=None))["pts"], 5)
        self.assertEqual(self.backup_part(external=self.ext(size=90))["pts"], 5)            # نسخة مبتورة
        self.assertEqual(self.backup_part(external=self.ext(local=None))["pts"], 10)        # التدوير المحلي حذف نظيرها
        missing = self.backup_part(external={"dir": "D:\\MWBackup", "copy": None, "local": None})
        self.assertEqual(missing["pts"], 5)
        self.assertEqual(self.backup_part(external={"error": "قرص مفصول"})["pts"], 5)

    def test_external_backup_alone_is_measured(self):
        part = self.backup_part(tasks=[], external=self.ext(age_h=48))
        self.assertEqual((part["pts"], part["status"]), (0, "measured"))
        self.assertEqual(self.backup_part(tasks=[], external=None)["status"], "missing")

    def test_future_probe_not_fresh(self):
        r = self.run_score(probe_ts=self.now + 3600)
        self.assertEqual(next(p for p in r["parts"] if p["key"] == "hw")["status"], "stale")


if __name__ == "__main__":
    unittest.main()
