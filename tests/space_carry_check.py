"""حمل القياس الكامل للمجلد المقطوع (06/12/2026): مسح انقطع عند المهلة (files=-1) لا يُسجَّل أصغر من آخر قياس كامل
للمجلد نفسه، فلا تعرض صفحة المساحة مجلدات القرص صفرًا؛ ويبقى files=-1 فيُعلَّم تقديرًا. والمسح الكامل يُسجَّل كما هو.

Run: python -X utf8 -B tests/space_carry_check.py
"""
import os
import sqlite3
import sys
import unittest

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


if __name__ == "__main__":
    unittest.main()
