"""رصد قفزات الالتزام (commitwatch): قفزة 52 إلى 700 MB تُسجَّل، والثابت لا، والعملية الجديدة لا تُعدّ قفزة في أول قياس،
والنافذة تنسى القديم، والعملية المختفية تُحذف، وحدّ حدث واحد لكل اسم، والمشروع في التفاصيل، ومهمة job بمسح وdb وهميين.
معزول: commitinfo وdb بدائل وهمية؛ لا مسح حقيقي ولا قاعدة بيانات.

Run: python -X utf8 -B tests/commitwatch_check.py
"""
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
SCANS = []
EVENTS = []
SAMPLES = []
STATUS = [None]
sys.modules["commitinfo"] = types.SimpleNamespace(scan=lambda with_cmd=False: (SCANS.pop(0) if SCANS else [], 0), status=lambda: STATUS[0])
sys.modules["db"] = types.SimpleNamespace(add_event=lambda *a: EVENTS.append(a), add_commit_sample=lambda *a: SAMPLES.append(a))
import commitwatch as cw


def row(pid, name, mb):
    return {"pid": pid, "ppid": 0, "name": name, "commitMB": mb, "wsMB": 10}


def feed(hist, series, start=1000.0, step=30):
    """series: قائمة قياسات لعملية واحدة (pid 8011)."""
    for i, mb in enumerate(series):
        cw.update(hist, [row(8011, "python.exe", mb)], start + i * step)
    return start + (len(series) - 1) * step


class Level(unittest.TestCase):
    """مستوى الالتزام الكلي (مراجعة 16/12): حدث عند التنبيه ثم عند الخطر، بلا تكرار، ويسمّي أكبر مستهلك مجموعًا بالاسم."""

    def test_limits_follow_owner_settings(self):
        self.assertEqual(cw.limits({"commitWarn": 85, "commitBad": 95}), (90, 95))
        self.assertEqual(cw.limits({"commitWarn": 92, "commitBad": 94}), (92, 94))

    def test_episode(self):
        ep = {"level": None}
        seq = [(80, None), (90, "warn"), (93, None), (96, "bad"), (91, None), (96, None), (89, None), (90, None), (84.9, None), (97, "bad")]
        for pct, want in seq:
            self.assertEqual(cw.step(ep, pct, 90, 95), want, pct)

    def test_top_consumer_sums_by_name(self):
        rows = [row(1, "big.exe", 5000)] + [row(i, "Python.exe", 1000) for i in range(2, 22)]
        t = cw.top_consumer(rows)
        self.assertEqual((t["name"], t["n"], t["gb"]), ("Python.exe", 20, 19.5))
        self.assertEqual(cw.describe(t), "Python.exe (20 عملية): 19.5 GB")
        self.assertEqual(cw.describe({"name": "a.exe", "n": 1, "gb": 2.0}), "a.exe: 2.0 GB")
        self.assertEqual(cw.describe({"name": "a.exe", "n": 5, "gb": 2.0}), "a.exe (5 عمليات): 2.0 GB")
        self.assertIsNone(cw.top_consumer([]))

    def test_watch_level_writes_one_event(self):
        EVENTS.clear()
        ep = {"level": None}
        STATUS[0] = {"pct": 95.2, "usedGB": 58.8, "limitGB": 61.8}
        SCANS[:] = [[row(1, "big.exe", 13600)]]
        for _ in range(3):
            cw.watch_level(1000, lambda *a: EVENTS.append(a), ep)
        STATUS[0] = None
        self.assertEqual(len(EVENTS), 1)
        self.assertEqual(EVENTS[0][1:4], ("commit", "error", "الالتزام بلغ 95%"))
        self.assertIn("big.exe: 13.3 GB", EVENTS[0][4])

    def test_mini(self):
        cw._top.update(at=None, top=None)
        self.assertIsNone(cw.mini(None))
        self.assertIsNone(cw.mini(89.9))
        SCANS[:] = [[row(1, "big.exe", 13600)]]
        a = cw.mini(91.0)
        self.assertEqual(a["level"], "warn")
        self.assertIn("big.exe: 13.3 GB", a["text"])
        self.assertEqual(cw.mini(95.0)["level"], "bad")   # المسح مخزَّن: لا مسح ثانٍ
        cw._top.update(at=None, top=None)


class Rise(unittest.TestCase):
    """الصعود السريع: من 70% إلى الامتلاء في دقيقتين يُنبَّه له قبل حدّ 90%."""

    def st(self, used, limit=60.0):
        return {"pct": round(100 * used / limit, 1), "usedGB": used, "limitGB": limit}

    def test_fast_rise_is_forecast_and_slow_is_not(self):
        h = []
        self.assertIsNone(cw.forecast(h, 1000, self.st(36)))
        self.assertAlmostEqual(cw.forecast(h, 1030, self.st(45)), 50.0)   # 9 GB في 30 ث، والباقي 15
        h = []
        for i, u in enumerate((40, 40.5, 41, 41.5)):
            self.assertIsNone(cw.forecast(h, 1000 + 30 * i, self.st(u)))

    def test_far_from_limit_falling_and_clock_back(self):
        h = []
        cw.forecast(h, 1000, self.st(5))
        self.assertIsNone(cw.forecast(h, 1030, self.st(20)))     # 33%: بعيد
        h = [(1000, 50.0)]
        self.assertIsNone(cw.forecast(h, 1030, self.st(40)))     # ينخفض
        self.assertIsNone(cw.forecast(h, 500, self.st(55)))      # ساعة رجعت: سجل جديد
        self.assertEqual(h, [(500, 55.0)])

    def test_event_once_and_level_still_fires(self):
        EVENTS.clear()
        cw._rise.update(job=[], event=None)
        ep, add = {"level": None}, lambda *a: EVENTS.append(a)   # noqa: E731
        got = [cw.watch_level(1000 + 30 * i, add, ep, self.st(u)) for i, u in enumerate((36, 45, 50, 58))]
        cw._rise.update(job=[], event=None)
        self.assertEqual(got, [None, "rise", None, "bad"])
        self.assertIn("خلال نحو دقيقة", EVENTS[0][3])

    def test_mini_warns_before_the_level(self):
        cw._top.update(at=None, top=None)
        SCANS[:] = [[row(1, "big.exe", 13600)]]
        cw._rise["mini"] = [(cw.time.time() - 30, 36.0)]
        STATUS[0] = self.st(45)
        try:
            a = cw.mini(75.0)
        finally:
            STATUS[0] = None
            cw._rise["mini"] = []
            cw._top.update(at=None, top=None)
        self.assertEqual(a["level"], "warn")
        self.assertIn("يرتفع بسرعة", a["text"])

    def test_script_is_named(self):
        SCANS[:] = [[{**row(i, "python.exe", 600), "cmd": r"python.exe C:\\w\\scan.py"} for i in range(1, 4)]]
        self.assertEqual(cw.describe(cw._top_now()), "python.exe (3 عمليات): 1.8 GB، أكبرها scan.py: 1.8 GB")


class Spikes(unittest.TestCase):
    def test_8011_swing_is_a_spike(self):
        h = {}
        feed(h, [52, 55, 700])
        sp = cw.find_spikes(h)
        self.assertEqual(len(sp), 1)
        self.assertEqual((sp[0]["pid"], sp[0]["from"], sp[0]["to"]), (8011, 52, 700))
        self.assertEqual(round(sp[0]["delta"]), 648)

    def test_steady_and_small_growth_are_not(self):
        h = {}
        feed(h, [500, 505, 498, 510])
        self.assertEqual(cw.find_spikes(h), [])
        h = {}
        feed(h, [100, 350, 599])    # +499 دون العتبة
        self.assertEqual(cw.find_spikes(h), [])

    def test_drop_after_spike_is_not_a_spike(self):
        h = {}
        feed(h, [52, 700, 60])
        self.assertEqual(cw.find_spikes(h), [])

    def test_new_process_has_no_baseline(self):
        h = {}
        cw.update(h, [row(1, "big.exe", 5000)], 1000.0)
        self.assertEqual(cw.find_spikes(h), [])

    def test_window_forgets_old_low_reading(self):
        h = {}
        cw.update(h, [row(1, "a.exe", 50)], 1000.0)
        cw.update(h, [row(1, "a.exe", 800)], 1000.0 + cw.WINDOW_S + 1)   # القياس الأول خرج من النافذة
        self.assertEqual(cw.find_spikes(h), [])

    def test_vanished_process_dropped_and_pid_reuse_is_separate(self):
        h = {}
        cw.update(h, [row(1, "a.exe", 50), row(2, "b.exe", 60)], 1000.0)
        cw.update(h, [row(2, "b.exe", 60)], 1030.0)
        self.assertNotIn((1, "a.exe"), h)
        cw.update(h, [row(2, "c.exe", 900)], 1060.0)    # نفس pid باسم آخر = عملية أخرى بلا قياس سابق
        self.assertEqual(cw.find_spikes(h), [])

    def test_sorted_by_size(self):
        h = {}
        cw.update(h, [row(1, "a.exe", 50), row(2, "b.exe", 100)], 1000.0)
        cw.update(h, [row(1, "a.exe", 600), row(2, "b.exe", 900)], 1030.0)
        self.assertEqual([s["name"] for s in cw.find_spikes(h)], ["b.exe", "a.exe"])


class Worth(unittest.TestCase):
    """مراجعة 16/12 البند 10: القفزة تنبيهٌ حين يقترب الالتزام الكلي من حدّه، ومعلومةٌ (الكبيرة وحدها) حين يبتعد."""
    SP = [{"name": "big.exe", "delta": 2500}, {"name": "mid.exe", "delta": 700}, {"name": "small.exe", "delta": 400}]

    def names(self, pct):
        got, sev = cw.worth(self.SP, pct, 85)
        return [s["name"] for s in got], sev

    def test_levels(self):
        self.assertEqual(self.names(40), (["big.exe"], "info"))
        self.assertEqual(self.names(84.9), (["big.exe"], "info"))
        self.assertEqual(self.names(85), (["big.exe", "mid.exe"], "warn"))
        self.assertEqual(self.names(None), (["big.exe", "mid.exe"], "warn"))   # مستوى مجهول لا يُخفي تنبيهًا

    def test_info_does_not_silence_a_later_warning(self):
        EVENTS.clear()
        last, add = {}, lambda *a: EVENTS.append(a)   # noqa: E731
        sp = [{"name": "a.exe", "pid": 1, "from": 1, "to": 2501, "delta": 2500, "secs": 30}]
        self.assertEqual(cw.emit(sp, 1000, last, add, lambda p: None, sev="info"), 1)
        self.assertEqual(cw.emit(sp, 1060, last, add, lambda p: None, sev="warn"), 1)
        self.assertEqual(cw.emit(sp, 1120, last, add, lambda p: None, sev="warn"), 0)
        self.assertEqual([e[2] for e in EVENTS], ["info", "warn"])


class Emit(unittest.TestCase):
    def setUp(self):
        EVENTS.clear()

    def test_event_text_and_project(self):
        h, last = {}, {}
        now = feed(h, [52, 700])
        n = cw.emit(cw.find_spikes(h), now, last, lambda *a: EVENTS.append(a), lambda pid: "المشروع ب" if pid == 8011 else None)
        self.assertEqual(n, 1)
        ts, src, sev, title, detail = EVENTS[0]
        self.assertEqual((src, sev), ("commit", "warn"))
        self.assertIn("python.exe", title)
        self.assertIn("648 MB", title)
        self.assertIn("من 52 إلى 700 MB", detail)
        self.assertIn("المشروع ب", detail)
        self.assertIn("pid 8011", detail)

    def test_unknown_project_label(self):
        h, last = {}, {}
        now = feed(h, [52, 700])
        cw.emit(cw.find_spikes(h), now, last, lambda *a: EVENTS.append(a), lambda pid: None)
        self.assertIn("غير مصنّف", EVENTS[0][4])

    def test_cooldown_per_name(self):
        h, last = {}, {}
        now = feed(h, [52, 700])
        add = lambda *a: EVENTS.append(a)   # noqa: E731
        self.assertEqual(cw.emit(cw.find_spikes(h), now, last, add, lambda p: None), 1)
        self.assertEqual(cw.emit(cw.find_spikes(h), now + 60, last, add, lambda p: None), 0)
        self.assertEqual(cw.emit(cw.find_spikes(h), now + cw.COOLDOWN_S + 1, last, add, lambda p: None), 1)
        self.assertEqual(len(EVENTS), 2)

    def test_western_digits_only(self):
        h, last = {}, {}
        now = feed(h, [52, 700])
        cw.emit(cw.find_spikes(h), now, last, lambda *a: EVENTS.append(a), lambda p: None)
        text = EVENTS[0][3] + EVENTS[0][4]
        self.assertFalse(any("٠" <= c <= "٩" for c in text))


class Job(unittest.TestCase):
    def test_job_end_to_end_with_fakes(self):
        EVENTS.clear()
        cw._hist.clear()
        cw._last.clear()
        SCANS[:] = [[row(8011, "python.exe", 52)], [row(8011, "python.exe", 700)]]
        t = [2000.0]
        real = cw.time.time
        cw.time.time = lambda: t[0]
        try:
            self.assertNotIn("حدث", cw.job())
            t[0] += 30
            msg = cw.job()
        finally:
            cw.time.time = real
        self.assertIn("حدث", msg)
        self.assertEqual(len(EVENTS), 1)
        self.assertEqual(EVENTS[0][1], "commit")

    def test_job_ignores_mid_jump_when_commit_is_far_from_limit(self):
        EVENTS.clear()
        cw._hist.clear()
        cw._last.clear()
        SCANS[:] = [[row(1, "python.exe", 52)], [row(1, "python.exe", 700)]]
        STATUS[0] = {"pct": 40.0, "usedGB": 24.0, "limitGB": 61.8}
        try:
            cw.job()
            cw.job()
        finally:
            STATUS[0] = None
        self.assertEqual(EVENTS, [])


if __name__ == "__main__":
    unittest.main(verbosity=1)
