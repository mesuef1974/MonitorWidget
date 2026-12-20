"""حمل القياس الكامل للمجلد المقطوع (06/12/2026): مسح انقطع عند المهلة (files=-1) لا يُسجَّل أصغر من آخر قياس كامل
للمجلد نفسه، فلا تعرض صفحة المساحة مجلدات القرص صفرًا؛ ويبقى files=-1 فيُعلَّم تقديرًا. والمسح الكامل يُسجَّل كما هو.

Run: python -X utf8 -B tests/space_carry_check.py
"""
import os
import sqlite3
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import space


def _db(rows):
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE dirsize(ts INTEGER NOT NULL, key TEXT NOT NULL, gb REAL, files INTEGER, PRIMARY KEY(ts,key)) WITHOUT ROWID")
    c.executemany("INSERT INTO dirsize VALUES(?,?,?,?)", rows)
    return c


class Carry(unittest.TestCase):
    def test_truncated_zero_takes_last_complete(self):
        c = _db([(100, "vol_D_misk", 1.3, 57451), (200, "vol_D_misk", 1.4, 57500), (250, "vol_D_misk", 0.2, -1)])
        self.assertEqual(space._carry_truncated(c, [(300, "vol_D_misk", 0.0, -1)]), [(300, "vol_D_misk", 1.4, -1)])

    def test_truncated_larger_than_history_kept(self):
        c = _db([(100, "big_windows", 20.0, 9000)])
        self.assertEqual(space._carry_truncated(c, [(300, "big_windows", 25.5, -1)]), [(300, "big_windows", 25.5, -1)])

    def test_complete_scan_untouched_even_if_smaller(self):
        c = _db([(100, "vol_D_sima", 1.4, 43014)])
        self.assertEqual(space._carry_truncated(c, [(300, "vol_D_sima", 0.5, 120)]), [(300, "vol_D_sima", 0.5, 120)])

    def test_no_history_keeps_partial(self):
        c = _db([])
        self.assertEqual(space._carry_truncated(c, [(300, "vol_D_new", 0.0, -1)]), [(300, "vol_D_new", 0.0, -1)])

    def test_db_error_does_not_raise(self):
        c = sqlite3.connect(":memory:")   # بلا جدول: الاستعلام يفشل فيُسجَّل الجزئي كما هو
        self.assertEqual(space._carry_truncated(c, [(300, "vol_D_x", 0.0, -1)]), [(300, "vol_D_x", 0.0, -1)])


class Retry(unittest.TestCase):
    """20/12/2026: المسح الذي قطعته مهلته يُعاد بعد ساعة، وبحد أقصى في اليوم."""
    def run_with(self, rows):
        c = _db(rows)
        with patch.object(space, "_c", return_value=c), patch.object(space.db, "_lock", threading.RLock()), \
                patch.object(space, "scan_big", return_value="13 بندًا") as s:
            return space.scan_big_retry(), s.call_count

    def test_cut_scan_is_repeated_after_an_hour(self):
        t = int(time.time()) - 4000
        out, n = self.run_with([(t, "big_windows", 30, 5), (t, "big_profile", 126, -1)])
        self.assertEqual(n, 1); self.assertIn("13 بندًا", out)

    def test_cut_on_another_drive_counts(self):
        t = int(time.time()) - 4000
        self.assertEqual(self.run_with([(t, "big_windows", 30, 5), (t + 900, "vol_D_misk", 1, -1)])[1], 1)

    def test_not_before_an_hour_nor_after_a_complete_scan(self):
        t = int(time.time())
        self.assertEqual(self.run_with([(t - 1000, "big_profile", 126, -1)]), (None, 0))
        self.assertEqual(self.run_with([(t - 9000, "big_profile", 126, -1), (t - 4000, "big_profile", 126, 70)]), (None, 0))
        self.assertEqual(self.run_with([]), (None, 0))

    def test_daily_cap(self):
        t = int(time.time()) - 4000
        self.assertEqual(self.run_with([(t - i * 4000, "big_profile", 126, -1) for i in range(space.BIG_RETRY_MAX)]), (None, 0))
        self.assertEqual(self.run_with([(t - i * 4000, "big_profile", 126, -1) for i in range(space.BIG_RETRY_MAX - 1)])[1], 1)


class RootCut(unittest.TestCase):
    """مجلدات جذر C التي لم تبلغها المهلة كانت تختفي من الصفحة (19/12: 7 بنود بدل 13)؛ تُعرض بآخر قياس كامل."""
    def test_unreached_root_folder_keeps_last_size_and_tiny_one_stays_out(self):
        c = _db([(100, "big_root_Recovery", 5.267, 494)])
        ent = [types.SimpleNamespace(name=n, path="C:\\" + n, is_dir=lambda follow_symlinks=True: True,
                                     stat=lambda follow_symlinks=True: types.SimpleNamespace(st_file_attributes=0x10)) for n in ("Recovery", "tiny")]
        with patch.object(space, "BIG", {}), patch.object(space, "_c", return_value=c), patch.object(space.db, "_lock", threading.RLock()), \
                patch.object(space.os, "scandir", return_value=ent), patch.object(space, "_size", return_value=(0, 0)), \
                patch.object(space, "drives", return_value=[]):
            self.assertEqual(space._scan_big(-1), 1)
        self.assertEqual(c.execute("SELECT key, gb, files FROM dirsize WHERE ts>100").fetchall(), [("big_root_Recovery", 5.267, -1)])


if __name__ == "__main__":
    unittest.main()
