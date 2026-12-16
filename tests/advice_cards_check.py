"""بطاقات التوصيات (insight.advice_payload): بطاقة Claude واحدة تضمّ العدد إلى الحجم، ونسخ التنظيف القديمة الصغيرة
(أقل من OLDBAK_MIN_GB بحجم مقاس كامل) لا تُعرض، وعنوان النسخة الخارجية بلا «لـ D:» (حالة 18/11/2026).
معزول: قاعدة ومجلد مؤقتان، والمسابير الحية مستبدلة.

Run: python -X utf8 -B tests/advice_cards_check.py
"""
import atexit
import os
import re
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp(prefix="mw_adv_")
atexit.register(shutil.rmtree, TMP, True)
import db

db.DB_PATH = os.path.join(TMP, "monitor.db")
db._conn = None
import insight

insight.APPDIR = TMP
insight.reaper_info = lambda: None
insight.health.get_hw = lambda k: (None, None)
insight.gpuwatch.api_payload = lambda w: {"notes": []}
CRIT = {"ok": False}
insight._cached = lambda k, ttl, fn: CRIT if k == "battpolicy" else fn()   # لا powercfg حقيقي
insight._power_status = lambda: {"noBattery": False}
insight._top_commit = lambda: " أكبر مستهلك python.exe (67 عملية): 19.9 GB."
APPS = os.path.join(TMP, "cleanup_apps")


def _ids(m=None, extra=None):
    return {i["id"]: i for i in insight.advice_payload(m or {}, extra or {}, None)["items"]}


class AdviceCards(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(APPS, True)
        os.makedirs(APPS)

    def test_claude_single_card_with_count(self):
        it = _ids({"claude": 33}, {"claudeGB": 8.4})
        self.assertIn("claude", it)
        self.assertNotIn("claude_n", it)
        self.assertEqual(it["claude"]["title"], "عمليات Claude تستهلك 8.4 GB (33 عملية)")

    def test_claude_count_only_when_small_memory(self):
        it = _ids({"claude": 25}, {"claudeGB": 1.0})
        self.assertNotIn("claude", it)
        self.assertIn("claude_n", it)

    def test_oldbak_small_hidden_large_shown(self):
        for i in range(5):
            os.makedirs(os.path.join(APPS, f"x_backup_{i}"))
        insight._oldbak_gb = lambda p: 0.004
        self.assertNotIn("oldbak", _ids())
        insight._oldbak_gb = lambda p: 2.5
        self.assertIn("2.5 GB", _ids()["oldbak"]["text"])
        insight._oldbak_gb = lambda p: None  # لم يُحسب بعد: تُعرض بلا حجم
        self.assertIn("oldbak", _ids())

    def test_commit_card_names_the_real_consumer(self):
        for pct in (88, 96):
            self.assertIn("python.exe (67 عملية): 19.9 GB", _ids({"commitPct": pct})["commit"]["text"])

    def test_battery_policy_card(self):
        self.assertNotIn("battpolicy", _ids())
        CRIT.update(ok=True, risk="hibernate_off", riskText="x", level=5)
        self.addCleanup(lambda: (CRIT.clear(), CRIT.update(ok=False)))
        it = _ids()["battpolicy"]
        self.assertEqual((it["lvl"], it["go"]), ("warn", "power"))
        self.assertIn("ينطفئ عند 5% أو قبلها", it["text"])

    def test_backup_title(self):
        with open(os.path.join(APPS, "backup_d_1.log"), "w", encoding="utf-8") as fh:
            fh.write("ABORT no external disk")
        self.assertEqual(_ids()["backup"]["title"], "لا نسخة احتياطية خارجية للقرص D")

    def test_stale_reboot_and_updates_are_hidden(self):
        # البطاقتان تُبنيان على المسبار وخيط التحديثات؛ القياس الأقدم من حدّ درجة الصحة لا يُعرض
        now = time.time()
        old = now - insight.health_score.UPDATES_MAX_AGE - 3600
        hw = {"probe": {"pendingReboot": True}, "updates": {"n": 3}}
        try:
            insight.health.get_hw = lambda k: (now - 60, hw[k])
            it = _ids()
            self.assertIn("reboot", it)
            self.assertIn("updates", it)
            insight.health.get_hw = lambda k: (old, hw[k])
            it = _ids()
            self.assertNotIn("reboot", it)
            self.assertNotIn("updates", it)
        finally:
            insight.health.get_hw = lambda k: (None, None)


class Reliability(unittest.TestCase):
    """مراجعة 16/12 البند 7: بطاقة حين يتعثّر الجهاز، بالأعداد المقيسة، ولا بطاقة حين لا تُقرأ البيانات."""

    def card(self, **d7):
        import reliab
        rel = {"ok": True, "at": time.time(), "counts": {k: {"d7": n} for k, n in d7.items()}, "labels": {k: v[0] for k, v in reliab.KINDS.items()}, "failed": []}
        real, reliab.snapshot = reliab.snapshot, lambda _db: rel
        try:
            return _ids().get("reliab")
        finally:
            reliab.snapshot = real

    def test_card_levels(self):
        self.assertIsNone(self.card())
        self.assertIsNone(self.card(unexpected=1, freeze=2))
        self.assertEqual(self.card(unexpected=2)["lvl"], "warn")
        c = self.card(unexpected=5, freeze=11)
        self.assertEqual((c["lvl"], c["go"]), ("bad", "health"))
        self.assertIn("تجمّد النظام: 11", c["text"])

    def test_no_card_before_first_scan(self):
        self.assertNotIn("reliab", _ids())


class AlertsLog(unittest.TestCase):
    """انحدار: سجل التنبيهات كان يرشّح cpu/health/guard/fix فقط فلا تظهر تنبيهات الالتزام والقرص والإقلاع والذكاء المحلي والشبكة."""

    def test_all_alert_sources_appear(self):
        now = int(time.time())
        srcs = ("cpu", "commit", "disk", "boot", "localai", "net")
        for i, src in enumerate(srcs):
            db.add_event(now - i, src, "warn" if src != "boot" else "error", "تنبيه " + src)
        db.add_event(now - 100, "boot", "info", "إقلاع الجهاز")   # المعلومة ليست تنبيهًا
        log = insight.alerts_payload()["log"]
        self.assertEqual({x["source"] for x in log}, set(srcs))

    def test_commit_jumps_are_merged_per_hour_and_do_not_crowd_out_others(self):
        # مراجعة 07/12 البند 30: 26 من 40 سطرًا كانت قفزات التزام فأُزيحت تنبيهات الشبكة والصحة
        rows = [(10_000 - i * 60, "commit", "warn", "الالتزام: p%d قفز 400 MB" % i, "") for i in range(60)]   # 60 قفزة في ساعة
        rows.insert(5, (10_000 - 290, "net", "warn", "انقطاع الشبكة", ""))
        rows += [(10_000 - 3700 - i, "health", "bad", "صحة %d" % i, "") for i in range(3)]
        rows.sort(key=lambda r: -r[0])
        out = insight._merge_commit_alerts(rows)
        commits = [x for x in out if x["source"] == "commit"]
        self.assertEqual(len(commits), 1)
        self.assertIn("و59 قفزة أخرى", commits[0]["title"])
        self.assertEqual({x["source"] for x in out}, {"commit", "net", "health"})
        self.assertEqual(len(out), 5)
        two = insight._merge_commit_alerts([(100, "commit", "warn", "a قفز 1", ""), (90, "commit", "warn", "b قفز 1", ""), (80, "commit", "warn", "c قفز 1", ""),
                                            (-5000, "commit", "warn", "d قفز 1", None)])
        self.assertEqual([x["title"] for x in two], ["a قفز 1 (وقفزتان أخريان خلال ساعة)", "d قفز 1"])
        # حدث المستوى الكلي لا يُدمج في قفزة أحدث منه
        lvl = insight._merge_commit_alerts([(100, "commit", "warn", "a قفز 1", ""), (90, "commit", "error", "الالتزام بلغ 95%", "")])
        self.assertEqual([x["title"] for x in lvl], ["a قفز 1", "الالتزام بلغ 95%"])
        self.assertEqual(insight._ar_more_jumps(3), "و3 قفزات أخرى")

    def test_reaper_log_rotation_reads_from_start(self):
        # مراجعة 07/12 البند 27: سجل دُوِّر بعد أخذ الموضع فصار أقصر منه: يُقرأ من أوله لا تُعلَن مهلة كاذبة
        p = os.path.join(TMP, "machinecare.log")
        with open(p, "w", encoding="utf-8") as f:
            f.write("Reaper start\nReaper done: mode=dry\n")
        self.assertEqual(len(insight._reaper_lines(p, 10_000)), 2)
        self.assertEqual(insight._reaper_lines(p, os.path.getsize(p)), [])

    def test_frontend_labels_every_alert_source(self):
        src = open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8").read()
        labels = re.search(r"const SRC = \{([^}]*)\}", src).group(1)
        for name in insight.ALERT_SOURCES:
            self.assertIn(name + ": ", labels)


if __name__ == "__main__":
    unittest.main(verbosity=2)
