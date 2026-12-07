"""تعريب عناوين أحداث MachineCare عند العرض (evtitle.ar): كل شكل معروف يُعرَّب، والمجهول يبقى كما هو."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import evtitle

CASES = [
    ("BURST new=5 shells=15 conhost=56", "اندفاع طرفيات: 5 جديدة، والمفتوحة 15، وconhost 56"),
    ("heartbeat shells=10 conhost=33", "نبض المراقب: الطرفيات المفتوحة 10، وconhost 33"),
    ("done: mode=Apply candidates=0 killed=0", "انتهى الكانس (تنفيذ): 0 مرشّحة، أُنهي منها 0"),
    ("done: mode=DryRun candidates=3 killed=0", "انتهى الكانس (تجربة): 3 مرشّحة، أُنهي منها 0"),
    (r'KILLED pwsh.exe pid=28132 age=91min parent=claude.exe :: "C:\Program Files\PowerShell\7\pwsh.exe"',
     "أُنهيت pwsh.exe (PID 28132، عمرها 91 دقيقة، أبوها claude.exe)"),
    ("WOULD-KILL-BARE pwsh.exe pid=1 age=377min parent=claude.exe ::",
     "كانت ستُنهى (طرفية فارغة) pwsh.exe (PID 1، عمرها 377 دقيقة، أبوها claude.exe)"),
    ("WOULD-KILL powershell.exe pid=2 age=5min parent=node.exe :: x",
     "كانت ستُنهى powershell.exe (PID 2، عمرها 5 دقيقة، أبوها node.exe)"),
    ("done: candidates=0 wrapped=0 errors=0 skippedElevated=16 dryRun=False",
     "انتهى ترتيب المهام: 0 مرشّحة، غُلّفت 0، وأخطاء 0، وتُخطّيت 16 مرتفعة"),
    (r"needs elevation, skipped: \Masar start", r"تُخطّيت لأنها تحتاج صلاحية مسؤول: \Masar start"),
    (r"failed \Postgres_DailyBackup_Sufian : Access is denied.", r"تعذّر تعديل \Postgres_DailyBackup_Sufian: رُفض الوصول"),
    (r"weekly report written: C:\r\h.md alerts=1", r"كُتب التقرير الأسبوعي (تنبيهات 1): C:\r\h.md"),
    ("policy: disabled postgres-dumps (blocked by neverTouch, failed every month)",
     "السياسة: عُطّلت القاعدة postgres-dumps (blocked by neverTouch, failed every month)"),
    ("فشل في تنظيف weekly", "فشل في التنظيف الأسبوعي"),
    ("install complete", "اكتمل التثبيت"),
]


class EvTitle(unittest.TestCase):
    def test_known_shapes(self):
        for src, want in CASES:
            with self.subTest(src=src):
                self.assertEqual(evtitle.ar(src), want)

    def test_unknown_and_empty_pass_through(self):
        for t in ("حارس الذاكرة نفّذ إجراءً", "something new", "", None):
            self.assertEqual(evtitle.ar(t), t)

    def test_rows_in_place(self):
        rs = [{"title": "install complete"}, {"title": None}, {"x": 1}]
        self.assertIs(evtitle.rows(rs), rs)
        self.assertEqual(rs[0]["title"], "اكتمل التثبيت")
        self.assertIsNone(rs[1]["title"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
