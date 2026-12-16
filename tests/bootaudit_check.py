"""فحص الإقلاع (bootaudit، البند 11 من المجلس 19/11): تحليل ناتج PowerShell وحدوده، عدّ المخالفات (المهمة المعطّلة لا تُعدّ)،
التخطّي بلا صلاحية مسؤول، والتنبيه الحرج مع الحالة؛ ثم دوال PowerShell المشتركة على ملفات حقيقية: ملف يملكه المستخدم مخالف،
ومكتبة النظام لا؛ وstartup_mgr يبني على الدوال نفسها (لا نسخة ثانية).

Run: python -X utf8 -B tests/bootaudit_check.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import bootaudit as ba

PWSH = shutil.which("pwsh") or shutil.which("powershell")


def _reset():
    ba._STATE.update(state="pending", ts=None, ms=None, checked=0, tasks=[], procs=[], files=[], error=None)
    ba._ALERTED["v"] = None


class ParseAndCount(unittest.TestCase):
    def test_single_objects_and_nulls_become_lists(self):
        raw = json.dumps({"tasks": {"name": "T", "path": "\\", "state": "Ready", "bad": "C:\\u\\x.ps1"},
                          "procs": None, "files": "C:\\p\\a.dll", "checked": 7})
        tasks, procs, files, checked = ba.parse(raw)
        self.assertEqual(tasks, [{"name": "T", "path": "\\", "state": "Ready", "bad": ["C:\\u\\x.ps1"]}])
        self.assertEqual((procs, files, checked), ([], ["C:\\p\\a.dll"], 7))

    def test_lists_are_capped(self):
        raw = json.dumps({"files": [f"f{i}" for i in range(500)], "tasks": [], "procs": [
            {"pid": 4, "name": "x", "unreadable": False, "bad": [f"m{i}" for i in range(500)]}]})
        _, procs, files, _ = ba.parse(raw)
        self.assertEqual((len(files), len(procs[0]["bad"])), (ba.MAX_LIST, ba.MAX_LIST))

    def test_non_object_is_rejected(self):
        for raw in ("null", "[]", "5"):
            with self.assertRaises(TypeError):
                ba.parse(raw)
        with self.assertRaises(ValueError):
            ba.parse("not json")

    def test_disabled_task_and_unreadable_process_are_not_violations(self):
        st = {"tasks": [{"name": "A", "path": "\\", "state": "Disabled", "bad": ["x", "y"]},
                        {"name": "B", "path": "\\", "state": "Ready", "bad": ["z"]}],
              "procs": [{"pid": 1, "name": "p", "unreadable": True, "bad": []}, {"pid": 2, "name": "q", "unreadable": False, "bad": ["m"]}],
              "files": ["f"]}
        self.assertEqual(ba.violations(st), 3)
        self.assertNotIn("\\A", ba._summary(st))
        self.assertIn("\\B: z", ba._summary(st))


class RunOnce(unittest.TestCase):
    def setUp(self):
        _reset()
        self.events, self.stored = [], []
        self.mods = {"secure": types.SimpleNamespace(is_admin=lambda: True, SECURE_DIR="C:\\S", BIN="C:\\S\\bin"),
                     "paths": types.SimpleNamespace(CNW=0, PWSH="pwsh", ROOT="C:\\S\\app"),
                     "infra": types.SimpleNamespace(log=types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None)),
                     "db": types.SimpleNamespace(add_event=lambda *a: self.events.append(a),
                                                  set_json=lambda k, v: self.stored.append((k, v["state"], v["violations"])))}

    def _run(self, stdout=b"", exc=None, admin=True):
        self.mods["secure"].is_admin = lambda: admin

        def fake(*a, **k):
            if exc:
                raise exc
            return types.SimpleNamespace(stdout=stdout, returncode=0)
        with patch.dict(sys.modules, self.mods), patch.object(ba.subprocess, "run", fake):
            return ba.run_once()

    def test_not_admin_is_skipped_without_scanning(self):
        st = self._run(exc=AssertionError("must not run"), admin=False)
        self.assertEqual((st["state"], self.events, self.stored), ("skipped", [], [("boot_audit", "skipped", 0)]))

    def test_clean_scan_is_ok_without_alert(self):
        st = self._run(json.dumps({"tasks": [], "procs": [], "files": [], "checked": 40}).encode())
        self.assertEqual((st["state"], st["checked"], self.events), ("ok", 40, []))
        self.assertEqual(ba.payload()["violations"], 0)

    def test_violation_raises_one_critical_audit_alert(self):
        out = {"tasks": [{"name": "Bk", "path": "\\", "state": "Ready", "bad": ["C:\\Users\\u\\b.ps1"]}], "procs": [], "files": [], "checked": 3}
        st = self._run(json.dumps(out).encode())
        self.assertEqual(st["state"], "bad")
        self.assertEqual(len(self.events), 1)
        _, source, sev, title, detail = self.events[0]
        self.assertEqual((source, sev), ("audit", "crit"))
        self.assertIn("(1)", title)
        self.assertIn("b.ps1", detail)

    def test_same_violation_alerts_once_and_fix_clears_the_stored_result(self):
        def out(pid, f):
            return json.dumps({"tasks": [], "procs": [{"pid": pid, "name": "p", "unreadable": False, "bad": [f]}], "files": [], "checked": 1}).encode()
        clean = json.dumps({"tasks": [], "procs": [], "files": [], "checked": 1}).encode()
        for raw, alerts in ((out(1, "a"), 1), (out(2, "a"), 1), (out(2, "b"), 2), (clean, 2), (out(3, "b"), 3)):
            self._run(raw)
            self.assertEqual(len(self.events), alerts, raw)
        self.assertEqual([s[1:] for s in self.stored], [("bad", 1)] * 3 + [("ok", 0), ("bad", 1)])

    def test_failures_are_reported_not_raised(self):
        for exc, out in ((subprocess.TimeoutExpired("pwsh", 1), b""), (None, b"garbage"), (None, b"")):
            st = self._run(out, exc)
            self.assertEqual(st["state"], "error", out)
        self.assertEqual((self.events, self.stored), ([], []))   # الفشل لا يمحو آخر نتيجة مكتملة


@unittest.skipUnless(os.name == "nt" and PWSH, "Windows PowerShell checks")
class PowerShellFunctions(unittest.TestCase):
    def ps(self, body, **env):
        r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command", ba.WRITABLE_PS + body],
                           env=dict(os.environ, **env), capture_output=True, timeout=60, check=False)
        return r.stdout.decode("utf-8", "replace").strip()

    def test_user_owned_file_is_unsafe_system_dll_is_not(self):
        d = tempfile.mkdtemp(prefix="mw_audit_")
        f = os.path.join(d, "x.dll")
        with open(f, "wb"):
            pass
        sysdll = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "kernel32.dll")
        out = self.ps("[string](Test-FileUnsafe $env:F) + ',' + [string](Test-FileUnsafe $env:S) + ',' + [string](Test-FileUnsafe $env:M)",
                      F=f, S=sysdll, M=os.path.join(d, "missing.dll"))
        self.assertEqual(out, "True,False,True")   # ما لا يُقرأ يُعدّ غير آمن

    def test_missing_file_is_safe_only_where_users_cannot_plant_it(self):
        d = tempfile.mkdtemp(prefix="mw_audit_")
        win = os.environ.get("SystemRoot", r"C:\Windows")
        cases = {"?" + os.path.join(win, "System32", "mw-none", "x.exe"): "True", "?" + os.path.join(win, "System32", "mw-none.exe"): "True",
                 "?" + os.path.join(d, "none", "x.exe"): "False", "?no-such-tool.exe": "False", "?" + r"\\srv\share\x.exe": "False",
                 "?" + os.path.join(win, "System32", "..", "System32", "mw-none.exe"): "False", os.path.join(win, "System32", "mw-none.exe"): "False"}
        for entry, want in cases.items():
            r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command", ba.WRITABLE_PS + ba.MISSING_PS + "[string](Test-MissingSafe $env:E)"],
                               env=dict(os.environ, E=entry), capture_output=True, timeout=60, check=False)
            self.assertEqual(r.stdout.decode("utf-8", "replace").strip(), want, entry)

    def test_task_with_user_file_lists_it(self):
        d = tempfile.mkdtemp(prefix="mw_audit_")
        f = os.path.join(d, "job.ps1")
        with open(f, "w"):
            pass
        body = ("$t = [pscustomobject]@{ Actions = @([pscustomobject]@{ Execute = 'cmd.exe'; Arguments = ('/c \"' + $env:F + '\"') },"
                " [pscustomobject]@{ Execute = 'no-such-tool.exe'; Arguments = '' }) }; (@(Get-UnsafeFiles $t) -join '|') + '#' + (Get-Writable $t)")
        self.assertEqual(self.ps(body, F=f), f + "|?no-such-tool.exe#True")

    def test_single_quoted_path_inside_double_quotes_is_found(self):
        # مراجعة 07/12 الصف 29: -Command "& 'C:\a b\x.ps1'" كان يُبتلع في المجموعة المزدوجة فلا يُفحص الملف
        d = tempfile.mkdtemp(prefix="mw_audit q_")
        f = os.path.join(d, "job one.ps1")
        with open(f, "w"):
            pass
        body = ("$t = [pscustomobject]@{ Actions = @([pscustomobject]@{ Execute = 'cmd.exe'; Arguments = ('-Command \"& ''' + $env:F + '''\"') }) };"
                " @(Get-UnsafeFiles $t) -join '|'")
        self.assertEqual(self.ps(body, F=f), f)

    def test_generic_write_counts_as_create_in_folder_check(self):
        src = ba.WRITABLE_PS
        self.assertIn("Test-UserWritable $f 0x500D0006", src)   # GENERIC_WRITE وGENERIC_ALL في قناع الملف
        self.assertIn("($r -band 0x40000002) -and ($r -band 0x40)", src)


class SharedWithStartup(unittest.TestCase):
    def test_startup_mgr_uses_the_shared_functions(self):
        with open(os.path.join(ROOT, "startup_mgr.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('TASK_PS = bootaudit.WRITABLE_PS + r"""', src)
        self.assertEqual(src.count("function Test-UserWritable"), 0)
        self.assertIn("Get-Writable $_", src)


if __name__ == "__main__":
    unittest.main(verbosity=1)
