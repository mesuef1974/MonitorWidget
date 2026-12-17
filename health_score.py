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


def _part(key, label, points, maximum, why, measured_at=None, stale=False):
    return {"key": key, "label": label, "pts": points, "max": maximum, "why": why, "measuredAt": measured_at,
            "status": "stale" if stale else "missing" if points is None else "measured"}


def _fresh(ts, limit, now):
    return number(ts) and -60 <= now - ts <= limit


def _linear(value, bad, good, maximum):
    return round(max(0, min(1, (value - bad) / (good - bad))) * maximum, 1)


def _names(tasks):
    return "، ".join(str(t.get("label", t.get("name", "مهمة"))) for t in tasks[:3])


def _age_hours(task, now):
    ts = task_last_ts(task)
    return math.inf if ts is None else (now - ts) / 3600


def _readable(task):
    return not task.get("missing") and isinstance(task.get("result"), int)


def _memory_part(metrics, now):
    commit, available = metrics.get("commitPct"), metrics.get("availGB")
    if not (number(commit) and 0 <= commit <= 100 and number(available) and available >= 0):
        return _part("mem", "الذاكرة", None, 30, "قياس الذاكرة غير متاح")
    points = round(_linear(commit, 97, 70, 22) + _linear(available, .4, 3, 8), 1)
    return _part("mem", "الذاكرة", points, 30, "التزام %s%% · متاح %s GB" % (commit, available), now)


def _disk_part(metrics, now):
    free = metrics.get("diskFreeGB")
    if not (number(free) and free >= 0):
        return _part("disk", "مساحة القرص", None, 20, "قياس المساحة غير متاح")
    return _part("disk", "مساحة القرص", _linear(free, 12, 100, 20), 20, "حر %s GB" % free, now)


def _tasks_part(enabled, now):
    if not (enabled and all(_readable(t) for t in enabled)):
        return _part("tasks", "المهام المجدولة", None, 15, "بيانات المهام غير مكتملة")
    bad = [t for t in enabled if task_failed(t, now)]
    future = [t for t in enabled if not task_ok(t) and task_from_future(t, now)]
    recent_bad = sum(_age_hours(t, now) <= 7 * 24 for t in bad)
    why = ("فشلت: " + _names(bad)) if bad else "كلها سليمة"
    if future:
        why += "؛ لا تُحسب نتيجة بوقت تشغيل مستقبلي (قفزة ساعة): " + _names(future)
    return _part("tasks", "المهام المجدولة", max(0, 15 - 5 * recent_bad - 2 * (len(bad) - recent_bad)), 15, why, now)


def _backup_outdated(task, now):
    age = _age_hours(task, now)
    return age > 36 or age < -1 / 60 or task.get("result") not in (0, 267009)


def _backup_reasons(unknown, old, status_bad, ext_bad):
    reasons = ["مهمة نسخ مفقودة أو بلا نتيجة: " + _names(unknown)] if unknown else []
    if old:
        reasons.append("نسخة قديمة أو مهمة فاشلة: " + _names(old))
    reasons += ["%s: %s" % (_names([t]), why) for t, why in status_bad]
    return reasons + ([ext_bad] if ext_bad else [])


def _backup_part(enabled, external, now):
    backups = [t for t in enabled if t.get("group") == "backup"]
    known = [t for t in backups if _readable(t)]
    # مراجعة 07/12 البند 21: مهمة نسخ مفقودة أو بلا نتيجة والمجدول مقروء = وحدة سيئة تُذكر باسمها؛ كانت تُسقط مهام النسخ كلها
    # فينال البند 10/10 «حديثة» من النسخة الخارجية وحدها. إن لم يُقرأ المجدول أصلًا فلا حكم على المهام (كما كان).
    reading_ok = any(_readable(t) for t in enabled)
    unknown = [t for t in backups if not _readable(t)] if reading_ok else []
    units = len(known) + len(unknown) + (1 if external else 0)
    if not units:
        return _part("backup", "النسخ الاحتياطي", None, 10, "لم تثبت حالة النسخ الاحتياطي")
    old = [t for t in known if _backup_outdated(t, now)]
    status_bad = [(t, why) for t in known if t not in old for why in [status_problem(t, now)] if why]
    ext_bad = external_problem(external, now)
    bad_units = len(old) + len(status_bad) + len(unknown) + (1 if ext_bad else 0)
    reasons = _backup_reasons(unknown, old, status_bad, ext_bad)
    points = 10 if not bad_units else 5 if bad_units < units else 0
    return _part("backup", "النسخ الاحتياطي", points, 10, "؛ ".join(reasons) if reasons else "حديثة", now)


def _measured_part(key, label, losses, known, is_fresh, measured_at, stale_why, missing_why):
    """بند من 10 يُخصم منه ما في losses [(نقاط، سبب)]، ولا يُحتسب إلا بقياس كامل وحديث."""
    if not known:
        return _part(key, label, None, 10, missing_why, measured_at)
    if not is_fresh:
        return _part(key, label, None, 10, stale_why, measured_at, True)
    why = "؛ ".join(reason for _, reason in losses) or "سليم وفق القياسات المتاحة"
    return _part(key, label, max(0, 10 - sum(cost for cost, _ in losses)), 10, why, measured_at)


def _disk_losses(disk):
    losses = []
    if disk.get("health") not in ("Healthy", None, ""):
        losses.append((6, "قرص %s" % disk.get("health")))
    if number(disk.get("wearPct")) and disk["wearPct"] >= 80:
        losses.append((4, "تآكل القرص %s%%" % disk["wearPct"]))
    if sum(v for v in (disk.get("readErr"), disk.get("writeErr")) if number(v)) > 0:
        losses.append((2, "أخطاء قراءة/كتابة"))
    return losses


def _hardware_part(hardware, probe_ts, probe_fresh):
    disks = hardware.get("disks") or []
    known = bool(disks) and all(d.get("health") not in (None, "", "Unknown", "Unspecified") for d in disks)
    losses = [loss for disk in disks for loss in _disk_losses(disk)]
    battery = hardware.get("battery") or {}
    if number(battery.get("healthPct")) and battery["healthPct"] < 70:
        losses.append((2, "سعة البطارية %s%%" % battery["healthPct"]))
    return _measured_part("hw", "العتاد", losses, known, probe_fresh, probe_ts, "قياس العتاد قديم", "العتاد غير مقاس")


def _security_losses(hardware, defender, updates, audit):
    losses = []
    audit_bad = audit_problem(audit)
    if audit_bad:
        losses.append((AUDIT_COST, audit_bad))
    if defender.get("realtime") is False:
        losses.append((5, "الحماية الفورية متوقفة"))
    if number(defender.get("sigAgeDays")) and defender["sigAgeDays"] > 7:
        losses.append((2, "تعريفات ديفندر قديمة"))
    if hardware.get("pendingReboot"):
        losses.append((2, "إعادة تشغيل معلّقة"))
    if number(updates.get("n")) and updates["n"] > 0:
        losses.append((min(3, updates["n"]), "%s تحديث معلّق" % updates["n"]))
    return losses


def _security_part(hardware, probe_ts, probe_fresh, updates_ts, updates, audit, now):
    defender, updates = hardware.get("defender") or {}, updates or {}
    known = (isinstance(defender.get("realtime"), bool) and number(defender.get("sigAgeDays"))
             and number(updates.get("n")) and updates["n"] >= 0)
    return _measured_part("sec", "الأمان والتحديثات", _security_losses(hardware, defender, updates, audit), known,
                          probe_fresh and _fresh(updates_ts, UPDATES_MAX_AGE, now), min(probe_ts or 0, updates_ts or 0) or None,
                          "قياس الأمان أو التحديثات قديم", "قياسات الأمان والتحديثات غير مكتملة")


def _thermal_part(gpu, now):
    temp, ts = gpu.get("temp"), gpu.get("ts")
    if not (number(temp) and -20 <= temp <= 150):
        return _part("therm", "الحرارة", None, 5, "الحرارة غير مقاسة", ts)
    if not _fresh(ts, GPU_MAX_AGE, now):
        return _part("therm", "الحرارة", None, 5, "قياس الحرارة قديم", ts, True)
    return _part("therm", "الحرارة", _linear(temp, 90, 75, 5), 5, "حرارة كرت الشاشة %s°" % temp, ts)


def _summary(parts):
    """(الدرجة أو None، نسبة التغطية، الحالة) من البنود المقيسة وحدها."""
    measured = [p for p in parts if p["pts"] is not None]
    measured_max = sum(p["max"] for p in measured)
    total_max = sum(p["max"] for p in parts)
    # نسبة مئوية من مجموع الأوزان (115 منذ إضافة الاعتمادية)؛ التقريب لا يُظهر 100% وبند ناقص
    coverage = 100 if measured_max == total_max else min(99, round(100 * measured_max / total_max))
    # The denominator includes measured components only; coverage is always shown alongside it.
    result = round(100 * sum(p["pts"] for p in measured) / measured_max) if coverage >= MIN_COVERAGE else None
    return result, coverage, "complete" if coverage == 100 else "partial" if result is not None else "insufficient"


def build_score(metrics, tasks, probe_ts, hardware, updates_ts, updates, gpu, now, external=None, reliability=None, audit=None):
    hardware, gpu = hardware or {}, gpu or {}
    enabled = [t for t in (tasks or []) if t.get("enabled")]
    probe_fresh = _fresh(probe_ts, PROBE_MAX_AGE, now)
    rel_points, rel_why, rel_at, rel_stale = reliability_part(reliability, now)
    parts = [_memory_part(metrics, now),
             _disk_part(metrics, now),
             _tasks_part(enabled, now),
             _backup_part(enabled, external, now),
             _hardware_part(hardware, probe_ts, probe_fresh),
             _security_part(hardware, probe_ts, probe_fresh, updates_ts, updates, audit, now),
             _thermal_part(gpu, now),
             _part("rel", "الاعتمادية", rel_points, REL_MAX, rel_why, rel_at, rel_stale)]
    result, coverage, status = _summary(parts)
    return {"score": result, "parts": parts, "probeTs": probe_ts, "coveragePct": coverage, "status": status,
            "freshness": {"probeTs": probe_ts, "updatesTs": updates_ts, "gpuTs": gpu.get("ts")},
            "scoringVersion": 4}
