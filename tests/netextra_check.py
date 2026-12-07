"""صفحة الشبكة، الدفعة د (netextra): سجلّ الانقطاعات من صفوف القياس بفجوات السكون، والاستهلاك اليومي من فرق العدّادات
عبر تصفيرها وتغيّر المحوّل وإعادة تشغيل الوكيل، وحكم بوابة الدخول ومتى يُفحص، وتنبيهات الإشارة والفقد مرة لكل
انتقال بحالة تنجو من إعادة التشغيل، ومؤشر الويدجت. معزول: قاعدة مؤقتة ولا طلبات شبكة.

Run: python -X utf8 -B tests/netextra_check.py
"""
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import db  # noqa: E402

db.DB_PATH = os.path.join(tempfile.mkdtemp(), "netextra_check.db")
EVENTS = []
db.add_event = lambda *a: EVENTS.append(a)
import netextra as nx  # noqa: E402
import netwatch as nw  # noqa: E402

nw.init()


def mins(start, states):
    return [(start + 60 * i, s) for i, s in enumerate(states)]


class Outages(unittest.TestCase):
    def test_run_with_recovery(self):
        r = nx.outage_runs(mins(1000, [1, 0, 0, 0, 1, 1]), now=2000)
        self.assertEqual(r, [{"start": 1060, "end": 1240, "mins": 3, "ongoing": False}])

    def test_sleep_gap_splits_and_is_not_outage(self):
        rows = mins(0, [1, 0, 0]) + mins(10000, [1, 1])   # انقطاع ثم سكون ساعات: السلسلة تُغلق عند الفجوة
        r = nx.outage_runs(rows, now=10100)
        self.assertEqual(len(r), 1)
        self.assertFalse(r[0]["ongoing"])
        self.assertEqual(r[0]["mins"], 2)

    def test_single_minute_after_resume_dropped(self):
        rows = mins(0, [1, 1]) + mins(5000, [0, 1, 1])
        self.assertEqual(nx.outage_runs(rows, now=5200), [])
        rows = mins(0, [1, 0, 1])   # دقيقة واحدة بلا فجوة قبلها: انقطاع حقيقي
        self.assertEqual(len(nx.outage_runs(rows, now=200)), 1)

    def test_ongoing_and_newest_first(self):
        rows = mins(0, [0, 0, 1, 1, 0, 0])
        r = nx.outage_runs(rows, now=320)
        self.assertEqual([x["ongoing"] for x in r], [True, False])
        self.assertIsNone(r[0]["end"])
        self.assertFalse(nx.outage_runs(rows, now=5000)[0]["ongoing"])   # القياس توقف بعده: ليس جاريًا


class Usage(unittest.TestCase):
    def setUp(self):
        with db._lock:
            c = db.conn()
            c.executescript(nx.SCHEMA)
            c.execute("DELETE FROM net_usage")
            c.commit()
        db.set_json(nx.K_OCT, None)

    def test_delta_rules(self):
        self.assertEqual(nx.usage_delta([7, 100, 50, 0], [7, 300, 80, 60]), (200, 30))
        self.assertIsNone(nx.usage_delta(None, [7, 1, 1, 0]))
        self.assertIsNone(nx.usage_delta([7, 100, 50, 0], [9, 300, 80, 60]))   # محوّل آخر
        self.assertIsNone(nx.usage_delta([7, 100, 50, 0], [7, 10, 80, 60]))    # تصفير (إعادة تشغيل الجهاز أو المحوّل)
        d0 = nx.day_start(time.time())
        self.assertIsNone(nx.usage_delta([7, 100, 50, d0 - 3 * 86400], [7, 900, 80, d0 + 60]))   # فجوة أيام: لا تُنسب كلها لليوم
        self.assertIsNone(nx.usage_delta([7, 100, 50, d0 + 120], [7, 900, 80, d0 + 60]))         # ختم في المستقبل (رجوع الساعة)
        self.assertEqual(nx.usage_delta([7, 100, 50, d0 + 60], [7, 900, 80, d0 + 50000]), (800, 30))   # اليوم نفسه: أي فجوة
        self.assertEqual(nx.usage_delta([7, 100, 50, d0 - 60], [7, 900, 80, d0 + 60]), (800, 30))      # عبور منتصف الليل بدقيقتين

    def test_accumulates_per_day_across_agent_restart(self):
        t = nx.day_start(time.time()) + 3600
        nx.account(7, (1000, 100), t)
        nx.account(7, (5000, 600), t + 60)
        nx.account(7, (100, 10), t + 120)          # تصفير: يُهمل الفرق ويبدأ من القراءة الجديدة
        nx.account(7, (2100, 210), t + 180)
        self.assertEqual(db.get_json(nx.K_OCT), [7, 2100, 210, t + 180])   # محفوظة في meta: الوكيل الجديد يكمل منها
        u = nx.usage(days=3, now=t + 200)
        self.assertEqual(len(u), 3)
        self.assertEqual((u[-1]["rx"], u[-1]["tx"]), (6000, 700))
        self.assertEqual((u[0]["rx"], u[1]["rx"]), (0, 0))

    def test_no_adapter_resets_baseline(self):
        t = nx.day_start(time.time()) + 7200
        nx.account(7, (1000, 100), t)
        nx.account(None, None, t + 60)
        nx.account(7, (9000, 900), t + 120)
        self.assertEqual(nx.usage(days=1, now=t + 130)[-1]["rx"], 0)


class Portal(unittest.TestCase):
    def test_judge(self):
        self.assertEqual(nx.judge_portal(200, b"Microsoft Connect Test"), "ok")
        self.assertEqual(nx.judge_portal(302, b""), "portal")
        self.assertEqual(nx.judge_portal(200, b"<html>login"), "portal")
        self.assertIsNone(nx.judge_portal(503, b""))
        self.assertIsNone(nx.judge_portal(None, None))

    def test_when_to_probe(self):
        self.assertTrue(nx.should_probe({}, "Home|1", True, True, 1000))
        self.assertFalse(nx.should_probe({"key": "Home|1", "ts": 0}, "Home|1", True, True, 1000))   # الشبكة نفسها وسليمة
        self.assertTrue(nx.should_probe({"key": "Home|1", "ts": 0}, "Home|1", True, False, 1000))   # DNS يجيب والـ ping لا
        self.assertFalse(nx.should_probe({"key": "Home|1", "ts": 900}, "Cafe|2", True, True, 1000))  # حدّ أدنى بين فحصين
        self.assertTrue(nx.should_probe({"key": "Cafe|2", "ts": 0, "state": "portal"}, "Cafe|2", True, True, 1000))  # البوابة تُراجَع
        self.assertTrue(nx.should_probe({"key": "Home|1", "ts": 5000}, "Cafe|2", True, True, 1000))  # ختم في المستقبل: رجوع الساعة

    def test_events_once_per_transition(self):
        EVENTS.clear()
        db.set_json(nx.K_PORTAL, None)
        nx.check_portal("Cafe|10.0.0.1", True, False, 1000, probe=lambda: ("portal", "http://login"))
        nx.check_portal("Cafe|10.0.0.1", True, False, 1100, probe=lambda: ("ok", None))     # داخل الحدّ الأدنى: لا فحص
        self.assertEqual(db.get_json(nx.K_PORTAL)["state"], "portal")
        # بعد الدخول ينجح الإنترنت: ما دامت الحالة portal يُعاد الفحص فيزول التحذير (مراجعة 07/12 البند 2)
        nx.check_portal("Cafe|10.0.0.1", True, True, 1400, probe=lambda: ("ok", None))
        self.assertEqual(db.get_json(nx.K_PORTAL)["state"], "ok")
        nx.check_portal("Cafe|10.0.0.1", True, True, 1800, probe=lambda: ("ok", None))      # سليم ولم تتغير الشبكة: لا فحص ولا حدث
        self.assertEqual([e[3] for e in EVENTS], ["الشبكة تطلب تسجيل الدخول", "اكتمل الدخول إلى الشبكة"])
        self.assertEqual(nx.portal_state()["network"], "Cafe")


class Alerts(unittest.TestCase):
    def rows(self, sig, loss=None):
        return [{"signal": s, "gw_loss": (loss or [0] * len(sig))[i]} for i, s in enumerate(sig)]

    def test_weak_signal_needs_streak_and_fires_once(self):
        st, ev = nx.evaluate(self.rows([30, 30, 30, 30]), True, {})
        self.assertEqual(ev, [])
        st, ev = nx.evaluate(self.rows([30] * 5), True, st)
        self.assertEqual([e[1] for e in ev], ["إشارة الواي فاي ضعيفة"])
        st, ev = nx.evaluate(self.rows([30] * 5), True, st)
        self.assertEqual(ev, [])
        st, ev = nx.evaluate(self.rows([30, 70, 70, 70, 70]), True, st)
        self.assertEqual(ev, [])
        st, ev = nx.evaluate(self.rows([70] * 5), True, st)
        self.assertEqual([e[1] for e in ev], ["عادت إشارة الواي فاي"])

    def test_wired_never_alerts_signal(self):
        st, ev = nx.evaluate(self.rows([None] * 5), False, {"sig": True})
        self.assertEqual((st["sig"], ev), (False, []))

    def test_loss(self):
        st, ev = nx.evaluate(self.rows([80] * 3, [12, 15, 30]), True, {})
        self.assertEqual([e[1] for e in ev], ["فقد حزم إلى الراوتر"])
        st, ev = nx.evaluate(self.rows([80] * 5, [0, 0, 0, 0, 0]), True, st)
        self.assertEqual([e[1] for e in ev], ["زال فقد الحزم"])

    def test_state_persists_in_meta(self):
        EVENTS.clear()
        db.set_json(nx.K_ALERT, None)
        now = int(time.time())
        with db._lock:
            c = db.conn()
            c.execute("DELETE FROM net_samples")
            for i in range(5):
                c.execute("INSERT INTO net_samples(ts, signal, gw_loss, online) VALUES(?,?,?,1)", (now - 240 + 60 * i, 25, 0))
            c.commit()
        nx.alerts(True, now)
        nx.alerts(True, now)   # وكيل جديد بعد النشر يقرأ الحالة من meta فلا يكرر الحدث
        self.assertEqual([e[3] for e in EVENTS], ["إشارة الواي فاي ضعيفة"])


class Mini(unittest.TestCase):
    def test_levels(self):
        now = 10000
        last = {"ts": now - 30, "online": 1, "signal": 25, "gw_loss": 0}
        self.assertIsNone(nx.mini_from(last, now, {}, {}))
        self.assertEqual(nx.mini_from(last, now, {}, {"sig": True})["level"], "warn")
        self.assertIn("25%", nx.mini_from(last, now, {}, {"sig": True})["text"])
        self.assertIn("تسجيل الدخول", nx.mini_from(last, now, {"state": "portal"}, {"sig": True})["text"])
        self.assertEqual(nx.mini_from(dict(last, online=0), now, {}, {})["level"], "bad")
        self.assertIsNone(nx.mini_from(dict(last, online=0), now + 1000, {}, {}))   # القياس قديم: لا إنذار كاذب
        self.assertIsNone(nx.mini_from(None, now, {}, {}))


if __name__ == "__main__":
    unittest.main(verbosity=1)
