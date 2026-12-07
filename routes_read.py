# -*- coding: utf-8 -*-
"""المسارات القرائية (البند 6/ح من الخارطة): جدول GET /api/* المصادَق عليها بمعالجة أخطاء موحّدة. كل مسار دالة تأخذ
معاملات الاستعلام (قاموس نصّي) وتعيد الحمولة؛ الرموز والردود كما كانت في server.py حرفيًا، والجديد الوحيد أنّ كل 500
يُسجَّل بسببه الكامل في infra.log (كان 500 /api/advice يضيع سببه) وأنّ مسارًا كان يرفع استثناءً بلا ردّ صار يردّ 500 internal error.

    ROUTES            المسارات القرائية التي تجيب عنها هذه الوحدة (يفحصها check_all مع ROUTES في بقية الوحدات)
    get(path, q)      (رمز الحالة، الردّ) لمسار من ROUTES، أو None إن لم يكن المسار من هنا؛ q = {اسم: أول قيمة}

لا يُعالج هنا: /api/healthz (بلا مصادقة، في الخادم) والملفات الثابتة والصفحة.
"""
import secrets
import sqlite3
import threading
import time

import bootaudit
import commitinfo
import commitmap
import cpuwatch
import db
import dbview
import errlog
import gpupurge
import gpuwatch
import netfix
import netaudit
import netscan
import netsec
import netwatch
import health
import infra
import insight
import pageuse
import routes_policy
import routes_settings
import selfwatch
import mwsched as sched
import boothist
import shellwin
import widgetwatch
import snapshot
import space
import updwatch
import startup_mgr
import widgetctl
import askstore
import assistant
import localai
import winguard

try:
    import diskio_api
except Exception:
    diskio_api = None
try:
    import homeapi
except Exception:
    homeapi = None
try:
    import reliab
except Exception:
    reliab = None


def _ival(q, k, d, lo, hi):
    return max(lo, min(hi, int(q.get(k, d))))


APPEARANCE_WAIT_S = 25
APPEARANCE_STEP_S = 0.25
# سقف الانتظارات الطويلة المتزامنة (مراجعة 07/12 الصف 29): كل انتظار يحجز خيطًا من MAX_HTTP_THREADS (24) حتى 25 ث، فلا
# يستنزفها عميلٌ يفتح اتصالات كثيرة. ما فوق السقف يُجاب فورًا بالحالة الحالية، والويدجت يتمهّل 650 ms عند ردّ فوري بلا تغيير.
APPEARANCE_MAX_WAITERS = 4
_APPEARANCE_SLOTS = threading.BoundedSemaphore(APPEARANCE_MAX_WAITERS)


def appearance_key(state):
    """بصمة حالة المظهر التي يقارن بها العميل: المراجعة والوضع واللوحة وعلامة الاسترداد."""
    return f"{state.get('revision')}|{state.get('mode')}|{state.get('palette')}|{int(bool(state.get('recoveryRequired')))}"


def _appearance(q, now=time.monotonic, sleep=time.sleep):
    """GET /api/appearance؛ مع ?key=<بصمة> انتظار طويل: يعود فور تغيّر الحالة عن البصمة أو بعد APPEARANCE_WAIT_S.
    كان الويدجت يسأل كل 650 ms (نحو 1.5 اتصال جديد في الثانية)؛ صار يسأل مرة لكل تغيير أو كل 25 ث، والتغيير يصل خلال 250 ms."""
    state = routes_settings.APPEARANCE.get()
    key = q.get("key")
    if not key:
        return state
    if appearance_key(state) != key or not _APPEARANCE_SLOTS.acquire(blocking=False):
        return state
    try:
        end = now() + APPEARANCE_WAIT_S
        while appearance_key(state) == key and now() < end:
            sleep(APPEARANCE_STEP_S)
            state = routes_settings.APPEARANCE.get()
        return state
    finally:
        _APPEARANCE_SLOTS.release()


def _db_rows(q):
    return dbview.rows(q.get("table", ""), q.get("limit", "25"), q.get("offset", "0"))


def _actions(q):
    with db._lock:
        rows = [dict(r) for r in db.conn().execute("SELECT * FROM actions ORDER BY ts DESC LIMIT 100")]
    return {"rows": rows}


def _space(q):
    infra.log.info("space: request received")
    t0 = time.time()
    d = space.overview()
    infra.log.info("space: overview built in %.2fs" % (time.time() - t0))
    d["quarantine"] = space.quarantine_list()
    d["qpurge"] = dict(space.QP)
    return d


def _infra(q):
    with db.ro() as rc:
        return infra.overview(rc)


def _health(q):
    out = health.overview(snapshot.native_metrics(), snapshot.tasks())
    try:
        with db._lock:
            out["bootTrend"] = boothist.payload(db.conn())   # اتجاه زمن الإقلاع من كل الإقلاعات المحفوظة
    except Exception:
        errlog.swallowed()
        out["bootTrend"] = None
    return out


def _apphealth(q):
    """صحة التطبيق نفسه لصفحة «التحكم» (البند 30 من المجلس 19/11، كانت في /api/health): محرّك نافذة التطبيق وسبب سقوطه، وسقطات الويدجت."""
    out = {"shell": shellwin.shell_status()}
    try:
        out["widget"] = widgetwatch.payload()   # سقطات الويدجت وتوقفات واجهته وإعادات تشغيله من widget.log
    except Exception:
        errlog.swallowed()
        out["widget"] = None
    return out


def _events(q):
    return db.events(_ival(q, "limit", 10, 1, 100), _ival(q, "offset", 0, 0, 10**7), q.get("sev"), (q.get("q") or "")[:60] or None, q.get("range"))


def _home(q):
    if homeapi is None:   # module failed to import: answer clearly instead of hanging the request
        return 503, {"error": "home module unavailable"}
    out = homeapi.payload(db, q.get("range", "1h"))
    if isinstance(out, dict):
        try:
            out["self"] = selfwatch.view()   # صحة المرصد نفسه وميزانيته (البندان 21 و22 من المجلس 19/11)
        except Exception:
            errlog.swallowed()
            out["self"] = None
    return out


# المسار: (الدالة، نصّ خطأ 500). النصّ إمّا ثابت أو دالة تأخذ الاستثناء (المسارات التي كانت تعيد str(e)[:200] أو collect failed)؛
# None = لم يكن للمسار معالج أخطاء (كان الاستثناء يسقط بلا ردّ) فيردّ الآن 500 internal error مع request_id كما في do_POST.
_E200 = lambda e: str(e)[:200]   # noqa: E731
_TABLE = {
    "/api/db": (lambda q: dbview.overview(), None),
    "/api/db/rows": (_db_rows, None),   # ValueError/sqlite3.Error → 400 bad params (أدناه)
    "/api/jobs": (lambda q: {"jobs": sched.listing(), "agent": space._agent_status(), "quarantine": space.quarantine_list()}, None),
    "/api/startup": (lambda q: dict(startup_mgr.list_items(), updaters=updwatch.payload()), None),   # البند 23: حالة مهام التحديث بجانب العناصر
    "/api/actions": (_actions, None),
    "/api/space": (_space, None),
    "/api/space-preview": (lambda q: space.preview_status(q.get("kind", "")), None),   # تقدّم المعاينة الخلفية ونتيجتها
    "/api/space-clean": (lambda q: space.clean_status(q.get("kind", "")), None),     # تقدّم التنظيف الفعلي ونتيجته (kind=all للتنظيف الجماعي)
    "/api/widget": (lambda q: widgetctl.status(), None),
    "/api/infra": (_infra, _E200),
    "/api/state": (lambda q: snapshot.state(), lambda e: "collect failed: %s" % e),
    "/api/history": (lambda q: db.history(q.get("range", "24h")), _E200),
    "/api/compare": (lambda q: db.compare(168 if q.get("hours") == "168" else 24), _E200),
    "/api/assistant": (lambda q: askstore.payload(), _E200),
    "/api/events": (_events, _E200),
    "/api/runs": (lambda q: db.runs(_ival(q, "limit", 10, 1, 100), _ival(q, "offset", 0, 0, 10**7)), _E200),
    "/api/theme": (lambda q: {"theme": routes_settings.get_theme()}, _E200),
    "/api/appearance": (_appearance, _E200),
    "/api/health": (_health, _E200),
    "/api/apphealth": (_apphealth, _E200),
    "/api/page-use": (lambda q: pageuse.stats_shared(), _E200),   # عدّاد فتح الصفحات (البند 5): آخر أسبوعين لصفحة الإعدادات والتحكم
    "/api/db-info": (lambda q: db.info(), _E200),
    "/api/maintenance": (lambda q: routes_policy.maintenance_state(), None),
    "/api/cpu": (lambda q: cpuwatch.api_payload(), "cpu data unavailable"),
    "/api/gpu": (lambda q: gpuwatch.api_payload(q.get("range", "24h")), "gpu data unavailable"),
    "/api/net": (lambda q: netwatch.api_payload(q.get("range", "24h")), "net data unavailable"),   # صفحة الواي فاي والشبكات: الحالة الحية وسلّم الجودة والسجل
    "/api/net-fix": (lambda q: netfix.view(), None),   # المُشخِّص وأدوات الصيانة: آخر تشخيص وآخر إجراء ومفاتيح الأنواع
    "/api/net-scan": (lambda q: netscan.view(), "net scan unavailable"),   # مسح المحيط: الشبكات المجاورة وطيف القنوات والازدحام واقتراح القناة
    "/api/net-sec": (lambda q: netsec.view(), "net sec unavailable"),   # الأمان: الشبكات المحفوظة والأجهزة والمنافذ والجدار وفحص DNS
    "/api/net-audit": (lambda q: netaudit.view(), "net audit unavailable"),   # فحص التسريع: DNS مقيس وإعدادات المحوّل والاستهلاك الخلفي
    "/api/gpu-purge": (lambda q: gpupurge.view(), None),   # حالة آخر تفريغ لذاكرة الشاشة (الزر في صفحة الرسوميات)
    "/api/mem": (lambda q: insight.mem_payload(snapshot.native_metrics(), snapshot.metrics_extra(), q.get("range", "24h")), "data unavailable"),
    "/api/commit": (lambda q: commitinfo.payload(_ival(q, "n", 10, 1, 50)), "commit data unavailable"),
    "/api/commit-map": (lambda q: commitmap.payload(_ival(q, "target", commitmap.TARGET_PCT, 10, 95)), "commit map unavailable"),   # الالتزام حسب المشروع والحجز الخامل والحاويات والحاسبة   # التزام الذاكرة: الحالة الكلية وأعلى العمليات بـ PrivateUsage؛ التنظيف لا يخفّضه
    "/api/procs": (lambda q: insight.procs_payload(), "data unavailable"),
    "/api/wsl": (lambda q: insight.wsl_payload(q.get("range", "6h")), "data unavailable"),
    "/api/power": (lambda q: insight.power_payload(q.get("range", "24h")), "data unavailable"),
    "/api/alerts": (lambda q: insight.alerts_payload(), "data unavailable"),
    "/api/boot-audit": (lambda q: bootaudit.payload(), None),   # البند 11: فحص الإقلاع للملفات التي يكتبها المستخدم ويشغّلها شيء مرتفع
    "/api/advice": (lambda q: insight.advice_payload(snapshot.native_metrics(), snapshot.metrics_extra(), routes_policy.maintenance_state()), "data unavailable"),
    "/api/io": (lambda q: diskio_api.payload(db, q.get("range", "24h"), q.get("dev", "disk0")), "io data unavailable"),
    "/api/home": (_home, "home data unavailable"),
    "/api/reliab": (lambda q: reliab.snapshot(db), "reliability data unavailable"),
    "/api/mini": (lambda q: snapshot.mini(), None),
    "/api/winguard": (lambda q: winguard.payload(), "window guard unavailable"),
    "/api/local-ai": (lambda q: localai.payload(), "local ai status unavailable"),
    "/api/ask": (lambda q: assistant.status(q.get("id", "")), "assistant unavailable"),
}
ROUTES = tuple(_TABLE)
# البند 10 من المجلس 19/11: أسئلة المالك للمساعد وحقائقه لا يكشفها رمز القراءة (يقرؤه كل برنامج بصلاحية المستخدم)؛
# يلزمها الرمز الكامل أو جلسة المتصفح. جداول ask_* كلها بالبادئة، فلا يكشفها جدول يُضاف لاحقًا.
FULL_ONLY = frozenset({"/api/assistant", "/api/ask"})


def needs_full(path, q):
    """هل يلزم المسار القرائي الرمز الكامل لا رمز القراءة؟"""
    return path in FULL_ONLY or (path == "/api/db/rows" and str(q.get("table", "")).strip().lower().startswith("ask_"))


def get(path, q):
    """(رمز الحالة، الردّ) لمسار قرائي، أو None. الدالة قد تعيد (رمز، ردّ) بنفسها (مثل 503 home) وإلا فالرمز 200."""
    entry = _TABLE.get(path)
    if entry is None:
        return None
    fn, err = entry
    try:
        out = fn(q)
    except (ValueError, sqlite3.Error) if path == "/api/db/rows" else ():
        return 400, {"error": "bad params"}
    except Exception as e:
        request_id = secrets.token_hex(6)
        infra.log.exception("GET failed request_id=%s route=%s", request_id, path)   # السبب الكامل في السجل (كان يضيع)
        if err is None:
            return 500, {"error": "internal error", "request_id": request_id}
        return 500, {"error": err(e) if callable(err) else err, "request_id": request_id}
    if isinstance(out, tuple) and len(out) == 2 and isinstance(out[0], int):
        return out
    return 200, out
