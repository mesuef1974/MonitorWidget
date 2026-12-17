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
from unittest import mock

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


class CardRules(unittest.TestCase):
    """كل بطاقة بحدّها ونصّها وترتيبها، وفشل مصدر واحد لا يُسقط بقية البطاقات."""

    def setUp(self):
        shutil.rmtree(APPS, True)
        os.makedirs(APPS)

    def patch(self, obj, name, value):
        p = mock.patch.object(obj, name, value)
        p.start()
        self.addCleanup(p.stop)

    def payload(self, m=None, extra=None, maint=None):
        return insight.advice_payload(m, extra, maint)

    def test_nothing_urgent_card(self):
        p = self.payload()
        self.assertEqual([i["id"] for i in p["items"]], ["fine"])
        self.assertEqual((p["ok"], p["counts"]), (True, {"bad": 0, "warn": 0, "info": 0, "ok": 1}))
        self.assertEqual([i["id"] for i in self.payload({"claude": 25})["items"]], ["fine", "claude_n"])   # معلومة وحدها ليست عاجلة
        self.assertNotIn("fine", _ids({"diskFreeGB": 1}))

    def test_threshold_cards(self):
        cfg = insight.alertcfg.get()
        mem, disk = cfg["mem"], cfg["disk"]
        for m, iid, lvl, go in (({"ramPct": mem["ramBad"], "availGB": 1.25}, "ram", "bad", "procs"), ({"ramPct": mem["ramWarn"]}, "ram", "warn", "procs"),
                                ({"commitPct": mem["commitBad"]}, "commit", "bad", "mem"), ({"commitPct": mem["commitWarn"]}, "commit", "warn", "mem"),
                                ({"diskFreeGB": disk["freeBadGB"] - 1}, "disk", "bad", "space"), ({"diskFreeGB": disk["freeBadGB"]}, "disk", "warn", "space")):
            c = _ids(m)[iid]
            self.assertEqual((c["lvl"], c["go"], c["action"]), (lvl, go, None), m)
        self.assertIn("1.2 GB", _ids({"ramPct": mem["ramBad"], "availGB": 1.25})["ram"]["text"])
        below = {"ramPct": mem["ramWarn"] - 1, "commitPct": mem["commitWarn"] - 1, "diskFreeGB": disk["freeWarnGB"]}
        self.assertEqual(list(_ids(below)), ["fine"])

    def test_wsl_card(self):
        self.assertNotIn("wsl", _ids(extra={"wslGB": 2.9}))
        self.assertEqual(_ids(extra={"wslGB": 3})["wsl"]["title"], "WSL يحجز 3.0 GB من الذاكرة")

    def test_reaper_cards(self):
        self.patch(insight, "reaper_info", lambda: {"mode": "DryRun", "would24h": 4, "killed24h": 7})
        it = _ids()
        self.assertEqual((it["reaper"]["lvl"], it["reaper_k"]["lvl"]), ("info", "ok"))
        self.assertIn("(4 في", it["reaper"]["text"])
        self.assertIn("7 عملية", it["reaper_k"]["title"])
        self.patch(insight, "reaper_info", mock.Mock(side_effect=OSError("x")))
        self.assertEqual(list(_ids({"claude": 25})), ["fine", "claude_n"])

    def test_maintenance_card(self):
        for days, lvl in ((1, "info"), (4, "warn")):
            c = next(i for i in self.payload(maint={"on": True, "since": time.time() - days * 86400})["items"] if i["id"] == "maint")
            self.assertEqual((c["lvl"], c["go"], c["action"]["api"], c["action"]["body"]), (lvl, "ctrl", "/api/maintenance", {"on": False}))
            self.assertIn("منذ %d يوماً" % days, c["title"])
        self.assertIn("منذ 0 يوماً", self.payload(maint={"on": True})["items"][1]["title"])
        self.assertEqual(len(self.payload(maint={"on": False, "since": 1})["items"]), 1)

    def test_gpu_notes_and_partial_failure(self):
        notes = [{"lvl": "warn", "title": "حرارة مرتفعة جدًّا", "text": "t"}, {"lvl": "info", "title": "هادئ", "text": "t"}]
        self.patch(insight.gpuwatch, "api_payload", lambda w: {"notes": notes})
        it = _ids()
        self.assertEqual([k for k in it if k.startswith("gpu_")], ["gpu_" + "حرارة مرتفعة جدًّا"[:10]])
        notes.insert(1, {"lvl": "bad"})                  # ملاحظة ناقصة بعد سليمة: ما سبقها يبقى
        self.assertEqual([k for k in _ids() if k.startswith("gpu_")], ["gpu_" + "حرارة مرتفعة جدًّا"[:10]])
        self.patch(insight.gpuwatch, "api_payload", mock.Mock(side_effect=OSError("x")))
        self.assertEqual(list(_ids()), ["fine"])

    def test_probe_read_failure_hides_probe_cards_only(self):
        self.patch(insight.health, "get_hw", mock.Mock(side_effect=OSError("locked")))
        self.assertEqual(list(_ids({"diskFreeGB": 1})), ["disk"])

    def test_order_is_by_level_then_by_rule(self):
        now = time.time()
        self.patch(insight, "reaper_info", lambda: {"mode": "DryRun", "would24h": 0, "killed24h": 1})
        self.patch(insight.health, "get_hw", lambda k: (now, {"pendingReboot": True} if k == "probe" else {"n": 2}))
        self.patch(insight.gpuwatch, "api_payload", lambda w: {"notes": [{"lvl": "bad", "title": "g", "text": "t"}]})
        self.patch(insight, "_cached", lambda k, ttl, fn: {"risk": "x", "riskText": "r"})
        self.patch(insight, "_oldbak_gb", lambda p: 5)
        with open(os.path.join(APPS, "backup_d_1.log"), "w", encoding="utf-8") as fh:
            fh.write("ABORT")
        os.makedirs(os.path.join(APPS, "x_backup_1"))
        p = self.payload({"ramPct": 100, "commitPct": 100, "diskFreeGB": 0, "claude": 30}, {"wslGB": 9, "claudeGB": 9}, {"on": True, "since": 1})
        self.assertEqual([i["id"] for i in p["items"]], ["ram", "commit", "disk", "gpu_g", "wsl", "claude", "maint", "battpolicy", "reboot",
                                                        "reaper", "updates", "backup", "oldbak", "reaper_k"])
        self.assertEqual(p["counts"], {"bad": 4, "warn": 5, "info": 4, "ok": 1})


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
