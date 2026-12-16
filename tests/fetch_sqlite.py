"""يجلب مكتبة SQLite الخاصة إلى runtime/sqlite لنسخة عمل نظيفة (CI أو worktree): المجلد خارج git، وبدونه لا تعمل اختبارات
الحجر وأمان الحذف وترحيل القاعدة (مراجعة 16/12 البند 9). المرجع بصمة sqlite_runtime.EXPECTED_DLL_SHA256 وحدها: ملف لا يطابقها
لا يُكتب. لا يكتب فوق مكتبة موجودة مطابقة.

Run: python -X utf8 -B tests/fetch_sqlite.py
"""
import hashlib
import io
import json
import os
import sys
import time
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sqlite_runtime as rt

URL = "https://www.sqlite.org/2026/sqlite-dll-win-x64-3540100.zip"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def download(url, tries=4):
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                return r.read()
        except OSError:
            if i == tries - 1:
                raise
            time.sleep(5 * (i + 1))


def main():
    if rt.DLL_PATH.is_file() and sha(rt.DLL_PATH.read_bytes()) == rt.EXPECTED_DLL_SHA256:
        print("SQLite الخاصة موجودة ومطابقة للبصمة")
    else:
        dll = zipfile.ZipFile(io.BytesIO(download(URL))).read("sqlite3.dll")
        if sha(dll) != rt.EXPECTED_DLL_SHA256:
            sys.exit("بصمة sqlite3.dll المنزَّلة تخالف المثبّتة في sqlite_runtime.py؛ لم يُكتب شيء")
        rt.RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
        rt.DLL_PATH.write_bytes(dll)
        print("نُزّلت SQLite %s وطابقت البصمة" % rt.EXPECTED_VERSION)
    manifest = rt.RUNTIME_DIR / "manifest.json"
    if not manifest.exists():
        manifest.write_text(json.dumps({"version": rt.EXPECTED_VERSION, "source": URL, "dll_sha256": rt.EXPECTED_DLL_SHA256}, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
