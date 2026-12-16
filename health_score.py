"""Pure, coverage-aware scoring. Missing and stale measurements never earn points."""
import math
from datetime import datetime

PROBE_MAX_AGE = 8 * 3600  # collector refreshes every 6h; allow 2h scheduling grace
UPDATES_MAX_AGE = 36 * 3600
GPU_MAX_AGE = 180
MIN_COVERAGE = 50
TASK_OK = frozenset({0, 267009, 267011, 267014, 267008, 267010, 2147946720})   # نتائج المهام المجدولة التي لا تُعدّ فشلًا
LOCK_SKIP = 3   # CleanupEngine يخرج بـ3 حين تعمل جولة أخرى (engine.lock)؛ تخطٍّ مقصود لا فشل


def task_ok(task):
    """True إن لم تفشل المهمة: نجاح/جارية، أو تنظيف (group=clean) تخطّى بسبب قفل جولة أخرى (الرمز 3)."""
    r = task.get("result")
    return r in TASK_OK or (r == LOCK_SKIP and task.get("group") == "clean")


TASK_FUTURE_SLACK = 600   # ثوانٍ؛ كما في db.TASK_FUTURE_SLACK


def task_last_ts(task):
    """وقت آخر تشغيل بثوانٍ، أو None إن تعذّرت قراءته."""
    try:
        return datetime.fromisoformat(str(task["last"]).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, KeyError, OverflowError, OSError):
        return None


def task_from_future(task, now):
    """True إن كان آخر تشغيل بعد الآن: نتيجة سُجّلت بساعة نظام قافزة (14/11/2026) فلا تشهد على حال المهمة،
    ويبقيها المجدول حتى تشغيلها التالي."""
    ts = task_last_ts(task)
    return ts is not None and ts > now + TASK_FUTURE_SLACK


def task_failed(task, now):
    """فشل يُحسب: نتيجة غير ناجحة من تشغيل حقيقي لا من وقت مستقبلي."""
    return not task_ok(task) and not task_from_future(task, now)


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


EXTERNAL_MAX_AGE = 36 * 3600
BACKUP_MAX_AGE = 36 * 3600


def status_problem(task, now):
    """لماذا لا يشهد ملف حالة المهمة (statusFile في tasks.json) بنجاحها؛ None إن شهد أو لم يُعرَّف لها ملف.
    بعض المهام ملفوفة بـ conhost --headless فيسجّل المجدول 0 مع فشل السكربت (20/11/2026)، فملفها هو الشاهد."""
    st = task.get("status")
    if not isinstance(st, dict):
        return None
    if st.get("ok") is not True:
        return str(st.get("error") or "ملف الحالة لا يؤكد النجاح")[:80]
    ts = task_last_ts({"last": st.get("time")})
    if ts is None or now - ts > BACKUP_MAX_AGE or ts - now > TASK_FUTURE_SLACK:
        return "آخر نجاح مسجّل في ملف الحالة قديم"
    return None


def external_problem(external, now):
    """Why the external copy is not trustworthy, judged by the file itself; None when it is (or none is configured)."""
    if not external:
        return None
    if external.get("error"):
        return "تعذّر فحص النسخة الخارجية: " + str(external["error"])[:80]
    copy = external.get("copy")
    if not copy:
        return "لا نسخة في المجلد الخارجي " + str(external.get("dir", ""))
    age = now - copy.get("ts", 0)
    if age > EXTERNAL_MAX_AGE or age < -60:
        return "آخر نسخة خارجية (%s) عمرها %d ساعة" % (copy.get("name"), age // 3600)
    if not copy.get("bytes"):
        return "النسخة الخارجية %s فارغة" % copy.get("name")
    local = external.get("local")
    if local and local.get("bytes") != copy.get("bytes"):
        return "حجم النسخة الخارجية %s يخالف المحلية" % copy.get("name")
    return None


REL_MAX = 15
REL_MAX_AGE = 6 * 3600      # مهمة relia تقرأ سجل ويندوز كل 30 دقيقة؛ أقدم من هذا لا يشهد على الأسبوع
REL_DAYS = 7
REL_COST = (("bsod", 3), ("unexpected", 3), ("disk", 3), ("hardware", 3), ("freeze", 1), ("tdr", 1))   # خصم كل حادثة في 7 أيام


def reliability_part(rel, now):
    """(النقاط أو None، السبب، وقت القياس، قديم؟) من لوحة reliab. مراجعة 16/12 البند 7: الدرجة كانت 100 مع 5 إغلاقات مفاجئة
    و11 تجمّدًا في 7 أيام. قراءة ناقصة أو لا تغطي الأسبوع لا تُثبت أنه بلا حوادث، فتبقى غير مقاسة."""
    if not isinstance(rel, dict) or not rel.get("ok") or not number(rel.get("at")):
        return None, "لم يُقرأ سجل الاعتمادية بعد", None, False
    at = rel["at"]
    if not -60 <= now - at <= REL_MAX_AGE:
        return None, "قياس الاعتمادية قديم", at, True
    if rel.get("failed"):
        return None, "تعذّرت قراءة جزء من سجل ويندوز", at, False
    if number(rel.get("coveredFrom")) and rel["coveredFrom"] > now - REL_DAYS * 86400:
        return None, "السجل المحفوظ أقصر من %d أيام" % REL_DAYS, at, False
    counts, labels = rel.get("counts") or {}, rel.get("labels") or {}
    seen = [(k, cost, (counts.get(k) or {}).get("d7") or 0) for k, cost in REL_COST]
    lost = sum(cost * n for _, cost, n in seen)
    why = "، ".join("%s: %d" % (labels.get(k, k), n) for k, _, n in seen if n)
    return max(0, REL_MAX - lost), "في %d أيام: %s" % (REL_DAYS, why) if why else "لا حوادث في %d أيام" % REL_DAYS, at, False


AUDIT_COST = 5   # خصم ثابت لا لكل ملف: ملف واحد يكفي لتنفيذ مرتفع، والعدد قد يبلغ الآلاف (20/11)


def audit_problem(audit):
    """سبب الخصم من خلاصة فحص الإقلاع (bootaudit.KEY)، أو None. لا خلاصة بعد أو فحص متخطّى (بلا صلاحية مسؤول) لا يخصم."""
    if not isinstance(audit, dict) or audit.get("state") != "bad":
        return None
    return "فحص الإقلاع: ملفات يكتبها المستخدم ويشغّلها شيء مرتفع (المخالفات: %s)" % audit.get("violations")


def build_score(metrics, tasks, probe_ts, hardware, updates_ts, updates, gpu, now, external=None, reliability=None, audit=None):
    hardware = hardware or {}
    parts = []

    def fresh(ts, limit):
        return number(ts) and -60 <= now - ts <= limit

    def linear(value, bad, good, maximum):
        return round(max(0, min(1, (value - bad) / (good - bad))) * maximum, 1)

    def add(key, label, points, maximum, why, measured_at=None, stale=False):
        parts.append({"key": key, "label": label, "pts": points, "max": maximum,
                      "why": why, "measuredAt": measured_at,
                      "status": "stale" if stale else "missing" if points is None else "measured"})

    commit, available = metrics.get("commitPct"), metrics.get("availGB")
    memory_ok = number(commit) and 0 <= commit <= 100 and number(available) and available >= 0
    add("mem", "الذاكرة", round(linear(commit, 97, 70, 22) + linear(available, .4, 3, 8), 1) if memory_ok else None,
        30, "التزام %s%% · متاح %s GB" % (commit, available) if memory_ok else "قياس الذاكرة غير متاح", now if memory_ok else None)
    free = metrics.get("diskFreeGB")
    disk_ok = number(free) and free >= 0
    add("disk", "مساحة القرص", linear(free, 12, 100, 20) if disk_ok else None,
        20, "حر %s GB" % free if disk_ok else "قياس المساحة غير متاح", now if disk_ok else None)

    enabled = [t for t in (tasks or []) if t.get("enabled")]
    task_data = bool(enabled) and all(not t.get("missing") and isinstance(t.get("result"), int) for t in enabled)

    def age_hours(task):
        ts = task_last_ts(task)
        return math.inf if ts is None else (now - ts) / 3600

    def names(items):
        return "، ".join(str(t.get("label", t.get("name", "مهمة"))) for t in items[:3])

    bad = [t for t in enabled if task_failed(t, now)]
    future = [t for t in enabled if not task_ok(t) and task_from_future(t, now)]
    recent_bad = sum(age_hours(t) <= 7 * 24 for t in bad)
    why = ("فشلت: " + names(bad)) if bad else "كلها سليمة"
    if future:
        why += "؛ لا تُحسب نتيجة بوقت تشغيل مستقبلي (قفزة ساعة): " + names(future)
    add("tasks", "المهام المجدولة", max(0, 15 - 5 * recent_bad - 2 * (len(bad) - recent_bad)) if task_data else None,
        15, why if task_data else "بيانات المهام غير مكتملة", now if task_data else None)
    backups = [t for t in enabled if t.get("group") == "backup"]
    readable = lambda t: not t.get("missing") and isinstance(t.get("result"), int)   # noqa: E731
    # مراجعة 07/12 البند 21: مهمة نسخ مفقودة أو بلا نتيجة والمجدول مقروء = وحدة سيئة تُذكر باسمها؛ كانت تُسقط مهام النسخ كلها
    # فينال البند 10/10 «حديثة» من النسخة الخارجية وحدها. إن لم يُقرأ المجدول أصلًا فلا حكم على المهام (كما كان).
    reading_ok = any(readable(t) for t in enabled)
    known = [t for t in backups if readable(t)]
    unknown = [t for t in backups if not readable(t)] if reading_ok else []
    tasks_known = bool(known) or bool(unknown)
    old_backups = [t for t in known if age_hours(t) > 36 or age_hours(t) < -1 / 60 or t.get("result") not in (0, 267009)]
    status_bad = [(t, why) for t in known if t not in old_backups for why in [status_problem(t, now)] if why]
    ext_bad = external_problem(external, now)
    units = len(known) + len(unknown) + (1 if external else 0)
    bad_units = len(old_backups) + len(status_bad) + len(unknown) + (1 if ext_bad else 0)
    backups_known = tasks_known or bool(external)
    backup_points = (10 if not bad_units else 5 if bad_units < units else 0) if backups_known else None
    reasons = ((["مهمة نسخ مفقودة أو بلا نتيجة: " + names(unknown)] if unknown else [])
               + (["نسخة قديمة أو مهمة فاشلة: " + names(old_backups)] if old_backups else [])
               + ["%s: %s" % (names([t]), why) for t, why in status_bad] + ([ext_bad] if ext_bad else []))
    add("backup", "النسخ الاحتياطي", backup_points, 10,
        "؛ ".join(reasons) if reasons else "حديثة" if backups_known else "لم تثبت حالة النسخ الاحتياطي",
        now if backups_known else None)

    probe_fresh = fresh(probe_ts, PROBE_MAX_AGE)
    disks = hardware.get("disks") or []
    hw_known = bool(disks) and all(d.get("health") not in (None, "", "Unknown", "Unspecified") for d in disks)
    hp, reasons = 10, []
    for disk in disks:
        if disk.get("health") not in ("Healthy", None, ""):
            hp -= 6; reasons.append("قرص %s" % disk.get("health"))
        if number(disk.get("wearPct")) and disk["wearPct"] >= 80:
            hp -= 4; reasons.append("تآكل القرص %s%%" % disk["wearPct"])
        if sum(v for v in (disk.get("readErr"), disk.get("writeErr")) if number(v)) > 0:
            hp -= 2; reasons.append("أخطاء قراءة/كتابة")
    battery = hardware.get("battery") or {}
    if number(battery.get("healthPct")) and battery["healthPct"] < 70:
        hp -= 2; reasons.append("سعة البطارية %s%%" % battery["healthPct"])
    add("hw", "العتاد", max(0, hp) if hw_known and probe_fresh else None, 10,
        "؛ ".join(reasons) if hw_known and probe_fresh and reasons else "سليم وفق القياسات المتاحة" if hw_known and probe_fresh
        else "قياس العتاد قديم" if hw_known else "العتاد غير مقاس", probe_ts, bool(hw_known and not probe_fresh))

    defender = hardware.get("defender") or {}
    updates = updates or {}
    sec_known = isinstance(defender.get("realtime"), bool) and number(defender.get("sigAgeDays")) and number(updates.get("n")) and updates["n"] >= 0
    sec_fresh = probe_fresh and fresh(updates_ts, UPDATES_MAX_AGE)
    sp, reasons = 10, []
    if defender.get("realtime") is False:
        sp -= 5; reasons.append("الحماية الفورية متوقفة")
    if number(defender.get("sigAgeDays")) and defender["sigAgeDays"] > 7:
        sp -= 2; reasons.append("تعريفات ديفندر قديمة")
    if hardware.get("pendingReboot"):
        sp -= 2; reasons.append("إعادة تشغيل معلّقة")
    if number(updates.get("n")) and updates["n"] > 0:
        sp -= min(3, updates["n"]); reasons.append("%s تحديث معلّق" % updates["n"])
    audit_bad = audit_problem(audit)
    if audit_bad:
        sp -= AUDIT_COST; reasons.insert(0, audit_bad)
    add("sec", "الأمان والتحديثات", max(0, sp) if sec_known and sec_fresh else None, 10,
        "؛ ".join(reasons) if sec_known and sec_fresh and reasons else "سليم وفق القياسات المتاحة" if sec_known and sec_fresh
        else "قياس الأمان أو التحديثات قديم" if sec_known else "قياسات الأمان والتحديثات غير مكتملة",
        min(probe_ts or 0, updates_ts or 0) or None, bool(sec_known and not sec_fresh))
    gpu = gpu or {}
    gpu_known = number(gpu.get("temp")) and -20 <= gpu["temp"] <= 150
    gpu_fresh = fresh(gpu.get("ts"), GPU_MAX_AGE)
    add("therm", "الحرارة", linear(gpu["temp"], 90, 75, 5) if gpu_known and gpu_fresh else None, 5,
        "حرارة كرت الشاشة %s°" % gpu["temp"] if gpu_known and gpu_fresh else "قياس الحرارة قديم" if gpu_known else "الحرارة غير مقاسة",
        gpu.get("ts"), bool(gpu_known and not gpu_fresh))
    rel_points, rel_why, rel_at, rel_stale = reliability_part(reliability, now)
    add("rel", "الاعتمادية", rel_points, REL_MAX, rel_why, rel_at, rel_stale)

    measured = [p for p in parts if p["pts"] is not None]
    measured_max = sum(p["max"] for p in measured)
    total_max = sum(p["max"] for p in parts)
    # نسبة مئوية من مجموع الأوزان (115 منذ إضافة الاعتمادية)؛ التقريب لا يُظهر 100% وبند ناقص
    coverage = 100 if measured_max == total_max else min(99, round(100 * measured_max / total_max))
    # The denominator includes measured components only; coverage is always shown alongside it.
    result = round(100 * sum(p["pts"] for p in measured) / measured_max) if coverage >= MIN_COVERAGE else None
    return {"score": result, "parts": parts, "probeTs": probe_ts, "coveragePct": coverage,
            "status": "complete" if coverage == 100 else "partial" if result is not None else "insufficient",
            "freshness": {"probeTs": probe_ts, "updatesTs": updates_ts, "gpuTs": gpu.get("ts")},
            "scoringVersion": 4}
