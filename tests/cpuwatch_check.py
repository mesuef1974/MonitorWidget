"""إنذار المعالج (cpuwatch): من أطلق العملية المستنزِفة، ومتى يُترك مجهولًا. معزول: لا عمليات حقيقية ولا قاعدة حية.

Run: python -X utf8 -B tests/cpuwatch_check.py
"""
import json
import os
import sqlite3
import sys
import threading
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
CONN = sqlite3.connect(":memory:", check_same_thread=False)
CONN.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)")
EVENTS = []


def _meta_get(k, d=None):
    r = CONN.execute("SELECT value FROM meta WHERE key=?", (k,)).fetchone()
    return r[0] if r else d


sys.modules["db"] = types.SimpleNamespace(_lock=threading.RLock(), conn=lambda: CONN, add_event=lambda *a: EVENTS.append(a), _meta_get=_meta_get)
import cpuwatch

S = 10_000_000   # ثانية معالج بوحدات FILETIME


def table(*rows):
    """(pid, ppid, الاسم, وقت الإنشاء) ← (snap, parents)"""
    return {p: (n, c, 0) for p, _, n, c in rows}, {p: pp for p, pp, _, _ in rows}


class Launcher(unittest.TestCase):
    def test_nested_shells_are_skipped_up_to_the_app(self):
        s, p = table((1, 0, "explorer.exe", 1), (2, 1, "ChatGPT.exe", 2), (3, 2, "codex.exe", 3), (4, 3, "pwsh.exe", 4), (5, 4, "pwsh.exe", 5))
        self.assertEqual((cpuwatch.launcher(5, s, p), cpuwatch.launcher(4, s, p)), ("Codex", "Codex"))

    def test_known_app_wins_over_a_nearer_helper(self):
        s, p = table((2, 0, "claude.exe", 2), (3, 2, "bash.exe", 3), (4, 3, "python.exe", 4), (5, 4, "pwsh.exe", 5))
        self.assertEqual(cpuwatch.launcher(5, s, p), "Claude")

    def test_other_program_is_named_as_is(self):
        s, p = table((1, 0, "explorer.exe", 1), (2, 1, "Code.exe", 2), (3, 2, "cmd.exe", 3), (4, 3, "python.exe", 4))
        self.assertEqual(cpuwatch.launcher(4, s, p), "Code.exe")

    def test_unknown_when_desktop_service_dead_parent_or_itself(self):
        s, p = table((1, 0, "explorer.exe", 1), (2, 1, "msedge.exe", 2), (3, 2, "msedge.exe", 3), (4, 99, "pwsh.exe", 4),
                     (5, 0, "svchost.exe", 1), (6, 5, "pwsh.exe", 6), (7, 0, "claude.exe", 1), (8, 7, "claude.exe", 2))
        self.assertEqual([cpuwatch.launcher(i, s, p) for i in (3, 4, 6, 8, 123)], [""] * 5)

    def test_reused_parent_pid_is_rejected(self):
        s, p = table((3, 0, "codex.exe", 50), (4, 3, "pwsh.exe", 4))
        self.assertEqual(cpuwatch.launcher(4, s, p), "")

    def test_parent_cycle_ends(self):
        s, p = table((3, 4, "pwsh.exe", 4), (4, 3, "pwsh.exe", 4))
        self.assertEqual(cpuwatch.launcher(4, s, p), "")


class Alert(unittest.TestCase):
    def setUp(self):
        EVENTS.clear(); cpuwatch._recent.clear(); cpuwatch._launch.clear(); cpuwatch._prev = None
        cpuwatch._ensure()
        CONN.execute("DELETE FROM cpu_top"); CONN.execute("DELETE FROM meta")

    def run_samples(self, snaps, count=21):
        """snaps(i) ← (snap, parents)؛ عيّنة كل 30 ث ثم التقييم."""
        clock = [1_000_000.0]

        def fake(parents=None):
            s, p = snaps(round((clock[0] - 1_000_000) / 30))
            parents.update(p)
            return s

        with mock.patch.object(cpuwatch, "_snap", fake), mock.patch.object(cpuwatch, "_systimes", lambda: (0, int(clock[0] * S))), \
                mock.patch.object(cpuwatch.time, "time", lambda: clock[0]), mock.patch.object(cpuwatch, "_ignored", set), \
                mock.patch.object(cpuwatch, "_min_cores", lambda: 0.6):
            for _ in range(count):
                cpuwatch.sample(); clock[0] += 30
            clock[0] -= 30
            return cpuwatch.evaluate()

    def test_alert_event_and_payload_name_the_launcher_even_after_it_dies(self):
        def snaps(i):
            s = {4: ("pwsh.exe", 4, i * 30 * 8 * S)}
            if i < 3:
                s[3] = ("codex.exe", 3, 0)
            return s, {4: 3, 3: 0}
        r = self.run_samples(snaps)
        self.assertEqual((r["name"], r["by"]), ("pwsh.exe", "Codex"))
        self.assertEqual([e[3] for e in EVENTS], [r["text"]])
        self.assertTrue(r["text"].endswith("(أطلقه Codex)"), r["text"])
        self.assertEqual(json.loads(_meta_get("cpu_alert"))["by"], "Codex")

    def test_no_name_when_no_launcher_has_the_majority(self):
        def snaps(i):
            u = i * 30 * 2 * S
            return ({1: ("codex.exe", 1, 0), 2: ("claude.exe", 1, 0), 4: ("pwsh.exe", 4, u), 5: ("pwsh.exe", 4, u)}, {4: 1, 5: 2, 1: 0, 2: 0})
        r = self.run_samples(snaps)
        self.assertEqual((r["name"], r["by"]), ("pwsh.exe", ""))
        self.assertNotIn("أطلقه", r["text"])

    def test_window_and_cache_do_not_grow(self):
        self.run_samples(lambda i: ({100 + i: ("a.exe", i, 0), 101 + i: ("a.exe", i + 1, 30 * S)}, {}), count=60)
        self.assertLessEqual(len(cpuwatch._recent), 21)
        self.assertLessEqual(len(cpuwatch._launch), 2)


if __name__ == "__main__":
    unittest.main(verbosity=1)
