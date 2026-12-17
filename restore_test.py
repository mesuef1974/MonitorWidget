"""اختبار استعادة النسخ الاحتياطية: ينسخ النسخة إلى مجلد مؤقت معزول، يرحّلها ويفحص سلامتها ثم يقرؤها بقراءات الخدمة نفسها.
لا يفتح القاعدة الحية ولا يكتب في النسخة. يقيس استعادة القاعدة وقراءات الخدمة وحدها: المهام المجدولة والأسرار وملفات
الإعدادات والمحجور تحتاج تمرينًا منفصلًا.

الوكيل يستدعي job() كل يوم، ولا يعمل الاختبار إلا بعد PERIOD_S من آخر نجاح: الفشل يُعاد في اليوم التالي لا بعد شهر.
يختبر أحدث نسخة محلية، وأحدث نسخة في المجلد الخارجي (backup.extra_dir) إن ضُبط.

يدويًّا: python restore_test.py [--backup FILE | --backup-dir DIR] [--sandbox-parent DIR]
"""
import argparse, glob, json, os, shutil, subprocess, sys, time, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
KEY = "restore_test"             # في القاعدة: {ok_ts, ts, ok, results, error}
CHECK_S = 24 * 3600
PERIOD_S = 30 * 24 * 3600
TIMEOUT_S = 600                  # مهلة المهمة: نسختان بحد CHILD_S لكل منهما
CHILD_S = 240
STALE_S = 24 * 3600              # مجلد مؤقت تركه توقف مفاجئ
SANDBOX = os.path.join(HERE, "restore_sandbox")   # داخل المجلد المحمي: الكود المنسوخ يعمل بصلاحية الوكيل
PREFIX = "mw_restore_"

CHILD = r'''import sys
sys.path.insert(0,sys.argv[1])
from sqlite_runtime import ensure_sqlite
ensure_sqlite()
import json,sqlite3,time
import db,dbview,infra
c=db.bootstrap()
check=c.execute("PRAGMA integrity_check").fetchone()[0]
assert check == "ok",check
assert not c.execute("PRAGMA foreign_key_check").fetchall()
info=db.info()
history=db.history("all")
view=dbview.overview()
ops=infra.overview(c)
assert info["schema"] == ops["db"]["schema"] == view["schema"]
assert "series" in history and "tables" in view
last=c.execute("SELECT max(ts) FROM samples").fetchone()[0]
assert last, "no samples in the backup"
print(json.dumps({"integrity":check,"schema":info["schema"],"tables":len(view["tables"]),"service_reads":["db.info","db.history","dbview.overview","infra.overview"],"last_sample":last}))
c.close()
'''


def _remaining(seconds):
    """مهلة المهمة الجارية في المجدول؛ خارجه المهلة كما هي."""
    sched = sys.modules.get("mwsched")
    return sched.remaining_timeout(seconds) if sched else seconds


def _sweep(parent):
    for d in glob.glob(os.path.join(parent, PREFIX + "*")):
        try:
            if time.time() - os.path.getmtime(d) > STALE_S:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def check(src, parent=SANDBOX):
    """يستعيد src في مجلد معزول ويعيد قياساته، أو يرفع RuntimeError بالسبب."""
    src = os.path.abspath(src)
    started = time.monotonic()
    os.makedirs(parent, exist_ok=True)
    _sweep(parent)
    # لا tempfile: صلاحيات 0o700 فيه تقطع الوراثة فيملك المستخدم مجلدًا يشغّل الوكيل المرتفع كوده
    box = os.path.join(parent, PREFIX + uuid.uuid4().hex)
    os.mkdir(box)
    try:
        shutil.copyfile(src, os.path.join(box, "monitor.db"))
        # تُستورد النسخ وحدها: السجلات والترحيل وكل كتابة تبقى هنا
        for name in os.listdir(HERE):
            if name.endswith(".py"):
                shutil.copyfile(os.path.join(HERE, name), os.path.join(box, name))
        runtime = os.path.join(box, "runtime", "sqlite")
        os.makedirs(runtime)
        for name in ("sqlite3.dll", "manifest.json"):
            shutil.copyfile(os.path.join(HERE, "runtime", "sqlite", name), os.path.join(runtime, name))
        run = subprocess.run([sys.executable, "-I", "-B", "-c", CHILD, box], cwd=box, capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=_remaining(CHILD_S), creationflags=0x08000000)
        if run.returncode:
            raise RuntimeError("isolated restore/service reads: " + run.stderr.strip()[-600:])
        data = json.loads(run.stdout.strip().splitlines()[-1])
    finally:
        shutil.rmtree(box, ignore_errors=True)
    # العمر من وقت أخذ النسخة لا من الآن: المفقود لو تعطّل القرص هو ما بعد آخر عيّنة
    data["rpo_observed_seconds"] = max(0, int(time.time() - data["last_sample"]))
    data["rto_observed_seconds"] = round(time.monotonic() - started, 3)
    data["backup"] = os.path.basename(src)
    data["scope"] = "database + isolated service reads; not full Windows/task/file recovery"
    return data


def sources():
    """[(المكان, الملف)]: أحدث نسخة محلية ثم أحدث نسخة خارجية. مجلد خارجي مضبوط بلا نسخة فشلٌ لا تخطٍّ."""
    import infra
    local = infra.by_age(infra.BK_DIR)
    out = [("local", local[-1] if local else None)]
    ext = infra.external_backup_state()
    if ext:
        out.append(("external", os.path.join(ext["dir"], ext["copy"]["name"]) if ext["copy"] else None))
    return out


PLACES = {"local": "المحلية", "external": "الخارجية"}


def job(now=None):
    """مهمة الوكيل. ترفع استثناءً عند الفشل ليسجّله المجدول خطأً، بعد تنبيه في سجل التنبيهات."""
    import db
    now = int(now or time.time())
    prev = db.get_json(KEY) or {}
    ok_ts = prev.get("ok_ts") or 0
    if 0 <= now - ok_ts < PERIOD_S:   # موعد في المستقبل (قفزة ساعة) لا يؤجّل الاختبار
        return "not due"
    results, errors = {}, []
    for place, path in sources():
        try:
            if not path:
                raise RuntimeError("no backup found")
            results[place] = check(path)
        except Exception as exc:
            errors.append((place, str(exc)[-600:]))
    state = {"ts": now, "ok": not errors, "ok_ts": ok_ts if errors else now, "results": results,
             "error": "; ".join(f"{p}: {e}" for p, e in errors) or None}
    db.set_json(KEY, state)
    if errors:
        names = " و".join(PLACES[p] for p, _ in errors)
        db.add_event(now, "health", "error", f"فشل اختبار استعادة النسخة الاحتياطية {names}", state["error"][:1000])
        raise RuntimeError("restore test failed: " + state["error"][:300])
    return "restored " + ", ".join(f"{p} {r['backup']} {r['rto_observed_seconds']}s" for p, r in results.items())


def main():
    parser = argparse.ArgumentParser(description="Restore a backup into an isolated folder and read it")
    parser.add_argument("--backup", help="explicit backup file to validate")
    parser.add_argument("--backup-dir", default=os.path.join(HERE, "backups"))
    parser.add_argument("--sandbox-parent", default=SANDBOX)
    args = parser.parse_args()
    files = sorted(glob.glob(os.path.join(args.backup_dir, "monitor-*.db")), key=os.path.getmtime)
    if not args.backup and not files:
        print("FAIL required backup missing")
        return 1
    if not os.path.isfile(os.path.join(HERE, "runtime", "sqlite", "sqlite3.dll")):
        print("FAIL runtime/sqlite missing: run the deployed copy, or tests/fetch_sqlite.py first")
        return 1
    try:
        data = check(args.backup or files[-1], args.sandbox_parent)
    except Exception as exc:
        print("FAIL", exc)
        return 1
    print("PASS isolated restore", json.dumps(data, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
