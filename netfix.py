# -*- coding: utf-8 -*-
"""صفحة «الواي فاي والشبكات» (الدفعة ب): المُشخِّص بخطوة واحدة وأدوات الصيانة.

المُشخِّص (قراءة فقط، بضع حزم): يمشي السلسلة محوّل ← راوتر ← DNS ← إنترنت بقياسات netwatch نفسها، ثم verdict()
الخالصة تحكم بلغة واضحة وتسمّي زر الصيانة الذي يعالج السبب إن وُجد. يعمل في خيط (ثوانٍ) والواجهة تستطلع GET.

الصيانة (تغيّر حالة الجهاز): أربعة أنواع ثابتة، كل منها مهمة مجدولة مرتفعة ثابتة (net_maint.ps1 في المجلد المحمي) يطلقها
space.run_fixed_task بعد مفتاح المالك (space.elevated) وتأكيد 428 من جانب الخادم. الخادم لا يمرّر وسيطة: النوع مثبَّت في
المهمة والمحوّل يختاره السكربت. كل تشغيل يُقاس بالسلّم قبله وبعده ويُسجَّل في actions (kind=netmaint).

    ROUTES / post(route, body, invalidate)   POST /api/net-diagnose يبدأ تشخيصًا، POST /api/net-maint {"kind"} يبدأ إجراءً
    view()                                   GET /api/net-fix: حالة التشخيص والإجراء الأخيرين ومفاتيح الأنواع وجاهزيتها
    verdict(f)                               الحكم من الحقائق (خالصة؛ تُختبر بلا شبكة)
"""
import threading
import time

import db
import errlog
import netwatch
import secure
import space

ROUTES = ("/api/net-diagnose", "/api/net-maint")
PUBLIC_DNS = "1.1.1.1"
GW_PINGS = 4
INET_PINGS = 3
# المفتاح في الطلب ← النوع المرتفع (space.ELEVATED وsecure.CLEAN_TASKS)؛ لا يُقبل غيرها
KINDS = {"dns": "netdns", "renew": "netrenew", "adapter": "netadapter", "reset": "netreset"}
LABELS = {"dns": "مسح ذاكرة DNS", "renew": "تجديد عنوان IP", "adapter": "إعادة تشغيل المحوّل", "reset": "إعادة ضبط Winsock وTCP/IP"}
# مهلة انتظار نتيجة المهمة (ثوانٍ): التجديد وإعادة التشغيل ينتظران عودة الربط داخل السكربت
TIMEOUT = {"dns": 30, "renew": 150, "adapter": 120, "reset": 150}
SETTLE_S = {"dns": 0, "renew": 3, "adapter": 5, "reset": 0}   # مهلة استقرار قبل قياس «بعد»

_lock = threading.Lock()
DIAG = {"running": False, "ts": None, "steps": [], "verdict": None, "err": None}
MAINT = {"running": False, "key": None, "ts": None, "ok": None, "text": None, "err": None, "before": None, "after": None,
         "rebootRequired": False}


# ───────── المُشخِّص ─────────
def _pings(host, n, timeout_ms):
    """(متوسط الزمن أو None، نسبة الفقد %) من n محاولات."""
    v = [netwatch.ping(host, timeout_ms) for _ in range(n)]
    ok = [x for x in v if x is not None]
    return (round(sum(ok) / len(ok), 1) if ok else None), round(100.0 * (n - len(ok)) / n)


def facts():
    """قياسات السلسلة كلها (بضع حزم، ثوانٍ قليلة). المفاتيح ثابتة لأن verdict() تُختبر بها."""
    ads = netwatch.adapters()
    pa = netwatch.primary(ads)
    w = netwatch.wifi()
    f = {"adapter": None, "apipa": False, "signal": (w or {}).get("signal"), "ssid": (w or {}).get("ssid"),
         "gw": None, "gw_ms": None, "gw_loss": None, "dns": None, "dns_ms": None, "pub_dns_ms": None,
         "inet_ms": None, "inet_loss": None}
    if pa is None:
        # بلا طريق افتراضي: هل يوجد محوّل متصل بعنوان ذاتي 169.254 (لم يجبه DHCP)؟
        up = [a for a in ads if a["up"] and a["ifType"] in (6, 71)]
        f["apipa"] = any(ip.startswith("169.254.") for a in up for ip in a["ipv4"])
        f["adapter"] = (up[0]["name"] if up else None)
        return f
    f["adapter"] = pa["name"]
    f["apipa"] = any(ip.startswith("169.254.") for ip in pa["ipv4"])
    f["gw"] = pa["gateway"][0] if pa["gateway"] else None
    if f["gw"]:
        f["gw_ms"], f["gw_loss"] = _pings(f["gw"], GW_PINGS, 1000)
    f["dns"] = pa["dns"][0] if pa["dns"] else None
    if f["dns"]:
        f["dns_ms"] = netwatch.dns_time(f["dns"])
    f["pub_dns_ms"] = netwatch.dns_time(PUBLIC_DNS) if f["dns"] != PUBLIC_DNS else f["dns_ms"]
    f["inet_ms"], f["inet_loss"] = _pings(netwatch.INET_HOST, INET_PINGS, 1500)
    return f


def _step(key, name, state, text):
    return {"key": key, "name": name, "state": state, "text": text}


def _ms(v):
    return "%s ms" % (("%.1f" % v) if v < 10 else ("%d" % round(v)))


def verdict(f):
    """{"steps": [...], "verdict": {"state", "title", "detail", "fix"}} من حقائق facts(). fix مفتاح من KINDS أو None.
    الحكم على أول حلقة مكسورة في السلسلة: ما بعدها لا يُحكم عليه لأنه يتبعها."""
    steps, sig = [], f.get("signal")
    weak = sig is not None and sig < 40
    # 1) المحوّل
    if not f.get("adapter"):
        steps.append(_step("adapter", "المحوّل", "bad", "لا محوّل متصل بشبكة"))
        return {"steps": steps, "verdict": {"state": "bad", "title": "الجهاز غير متصل بأي شبكة",
                "detail": "لا واي فاي متصل ولا كابل. اتصل بالشبكة من أيقونة الواي فاي، فإن لم تظهر الشبكات أعد تشغيل المحوّل.", "fix": "adapter"}}
    if f.get("apipa") or not f.get("gw"):
        steps.append(_step("adapter", "المحوّل", "bad", "%s بلا عنوان من الراوتر%s" % (f["adapter"], " (عنوان ذاتي 169.254)" if f.get("apipa") else "")))
        return {"steps": steps, "verdict": {"state": "bad", "title": "المحوّل لم يحصل على عنوان من الراوتر",
                "detail": "الاتصال بالشبكة قائم لكن الراوتر لم يمنح الجهاز عنوانًا (DHCP). جدّد عنوان IP، فإن تكرر فأعد تشغيل الراوتر.", "fix": "renew"}}
    steps.append(_step("adapter", "المحوّل", "warn" if weak else "ok",
                       "%s%s" % (f["adapter"], (" · إشارة %d%%" % sig) if sig is not None else "")))
    # 2) الراوتر
    gl, gm = f.get("gw_loss"), f.get("gw_ms")
    if gm is None:
        steps.append(_step("gw", "الراوتر", "bad", "لا يجيب (فقد 100%)"))
        return {"steps": steps, "verdict": {"state": "bad", "title": "الراوتر لا يجيب",
                "detail": ("الإشارة ضعيفة (%d%%): اقترب من الراوتر. " % sig if weak else "")
                + "أعد تشغيل المحوّل، فإن بقي لا يجيب فأعد تشغيل الراوتر نفسه.", "fix": "adapter"}}
    gw_bad = (gl or 0) >= 25 or gm >= 100
    gw_warn = (gl or 0) > 0 or gm >= 30
    steps.append(_step("gw", "الراوتر", "bad" if gw_bad else "warn" if gw_warn else "ok",
                       "%s · فقد %d%%" % (_ms(gm), gl or 0)))
    # 3) DNS: خادم المحوّل مقابل خادم عام لتمييز عطل الخادم من عطل الطريق
    dm, pm = f.get("dns_ms"), f.get("pub_dns_ms")
    if dm is None and pm is not None:
        steps.append(_step("dns", "DNS", "bad", "خادم المحوّل %s لا يجيب، و%s يجيب في %s" % (f.get("dns") or "—", PUBLIC_DNS, _ms(pm))))
    elif dm is None:
        steps.append(_step("dns", "DNS", "bad", "لا خادم DNS يجيب"))
    else:
        steps.append(_step("dns", "DNS", "bad" if dm >= 500 else "warn" if dm >= 150 else "ok", "%s %s" % (f.get("dns") or "", _ms(dm))))
    # 4) الإنترنت
    im = f.get("inet_ms")
    if im is None:
        steps.append(_step("inet", "الإنترنت", "bad", "لا ردّ من %s" % netwatch.INET_HOST))
    else:
        steps.append(_step("inet", "الإنترنت", "bad" if im >= 300 else "warn" if im >= 120 or (f.get("inet_loss") or 0) > 0 else "ok",
                           "%s · فقد %d%%" % (_ms(im), f.get("inet_loss") or 0)))
    # الحكم: أول حلقة مكسورة
    if gw_bad:
        v = ("bad", "الواي فاي نفسه غير مستقر", ("الإشارة ضعيفة (%d%%) وفقد الحزم إلى الراوتر %d%%: " % (sig, gl or 0) if weak else
             "فقد الحزم إلى الراوتر %d%% أو تأخيره عالٍ: " % (gl or 0)) + "المشكلة بين جهازك والراوتر لا عند المزوّد. اقترب من الراوتر، أو أعد تشغيل المحوّل.", "adapter")
    elif dm is None and pm is None and im is not None:
        v = ("bad", "DNS لا يعمل والحزم تمر", "الإنترنت يجيب لكن لا خادم DNS يجيب، حتى العام: قد تكون طبقة الشبكة في ويندوز تالفة (برنامج VPN أو جدار حماية). امسح ذاكرة DNS، فإن بقي فأعد ضبط Winsock.", "dns")
    elif dm is None and pm is not None:
        v = ("bad", "خادم DNS في الراوتر لا يجيب", "خادم %s لا يجيب بينما %s يعمل: أعد تشغيل الراوتر، أو اضبط DNS على خادم عام. مسح الذاكرة المؤقتة لا يصلح خادمًا معطّلًا." % (f.get("dns") or "المحوّل", PUBLIC_DNS), None)
    elif im is None and dm is None:
        v = ("bad", "لا إنترنت بعد الراوتر", "الراوتر يجيب لكن لا شيء بعده: الانقطاع عند مزوّد الخدمة أو في خط الراوتر. أعد تشغيل الراوتر، فإن بقي فاتصل بالمزوّد.", None)
    elif im is None:
        v = ("warn", "ping إلى الإنترنت محجوب و DNS يعمل", "استعلامات DNS تنجح فالإنترنت يعمل غالبًا، لكن %s لا يجيب على ping: قد تحجبه الشبكة أو جدار حماية." % netwatch.INET_HOST, None)
    elif dm is not None and dm >= 500:
        v = ("warn", "DNS بطيء جدًا", "استعلام DNS استغرق %s: تحميل الصفحات يبدأ متأخرًا. امسح ذاكرة DNS، فإن بقي فغيّر خادم DNS." % _ms(dm), "dns")
    elif im >= 300:
        v = ("warn", "الإنترنت بطيء والراوتر سليم", "التأخير إلى الإنترنت %s والراوتر يجيب سريعًا: الاختناق عند مزوّد الخدمة أو بسبب تنزيل كبير على الشبكة." % _ms(im), None)
    elif gw_warn or weak:
        v = ("warn", "الاتصال يعمل مع ملاحظات", ("الإشارة ضعيفة (%d%%). " % sig if weak else "") + ("فقد طفيف إلى الراوتر (%d%%)." % gl if gl else "تأخير الراوتر أعلى من المعتاد."), None)
    else:
        v = ("ok", "الاتصال سليم", "كل حلقات السلسلة تجيب بلا فقد ولا تأخير لافت.", None)
    return {"steps": steps, "verdict": {"state": v[0], "title": v[1], "detail": v[2], "fix": v[3]}}


def diagnose():
    """مرور تشخيص واحد (يُستدعى في خيط)."""
    try:
        r = verdict(facts())
        with _lock:
            DIAG.update(ts=int(time.time()), steps=r["steps"], verdict=r["verdict"], err=None)
    except Exception as e:
        errlog.swallowed()
        with _lock:
            DIAG.update(ts=int(time.time()), steps=[], verdict=None, err=str(e)[:160])
    finally:
        with _lock:
            DIAG["running"] = False


# ───────── الصيانة ─────────
def quick():
    """سلّم مختصر قبل الإجراء وبعده: (الراوتر ms، DNS ms، الإنترنت ms) بحزمة لكل حلقة."""
    pa = netwatch.primary(netwatch.adapters())
    if not pa:
        return {"gw": None, "dns": None, "inet": None, "online": False}
    gw = netwatch.ping(pa["gateway"][0], 1000) if pa["gateway"] else None
    dns = netwatch.dns_time(pa["dns"][0]) if pa["dns"] else None
    inet = netwatch.ping(netwatch.INET_HOST, 1500)
    return {"gw": gw, "dns": dns, "inet": inet, "online": inet is not None or dns is not None}


def _record(key, ok, detail):
    try:
        with db._lock:
            c = db.conn()
            c.execute("INSERT INTO actions(ts,kind,src,ok,detail) VALUES(?,?,?,?,?)",
                      (int(time.time()), "netmaint", "page", 1 if ok else 0, ("%s %s" % (key, detail))[:300]))
            c.commit()
    except Exception:
        errlog.swallowed()


def _q(d):
    return "gw=%s dns=%s inet=%s" % tuple((d or {}).get(k) for k in ("gw", "dns", "inet"))


def maint(key):
    """إجراء واحد عبر مهمته الثابتة، مقيسًا بالسلّم قبله وبعده (يُستدعى في خيط)."""
    kind = KINDS[key]
    ok, text, err, before, after, reboot = False, None, None, None, None, False
    try:
        before = quick()
        out, err = space.run_fixed_task(secure.CLEAN_TASKS[kind], secure.clean_result(kind), TIMEOUT[key])
        if out is not None:
            ok, err, reboot = bool(out.get("ok")), out.get("error"), bool(out.get("rebootRequired"))
            if key == "dns":
                text = "مُسحت ذاكرة DNS (%s مدخلًا)" % out.get("entries") if out.get("entries") is not None else "مُسحت ذاكرة DNS"
            elif key == "reset":
                text = "أُعيد ضبط Winsock وTCP/IP؛ أعد تشغيل الجهاز ليسري"
            else:
                text = "%s على %s: %s ← %s" % (LABELS[key], out.get("adapter") or "المحوّل", out.get("before") or "—", out.get("after") or "—")
        if SETTLE_S[key]:
            time.sleep(SETTLE_S[key])
        after = quick()
    except Exception as e:
        errlog.swallowed()
        err = str(e)[:160]
    with _lock:
        MAINT.update(running=False, ts=int(time.time()), ok=ok, text=text, err=None if ok else (err or "تعذّر"), before=before, after=after,
                     rebootRequired=reboot)
    _record(key, ok, "before[%s] after[%s] %s" % (_q(before), _q(after), err or ""))


def _last_maint():
    try:
        with db.ro() as c:
            r = c.execute("SELECT ts,ok,detail FROM actions WHERE kind='netmaint' ORDER BY ts DESC LIMIT 1").fetchone()
        if r:
            key = (r[2] or "").split(" ", 1)[0]
            return {"ts": r[0], "ok": bool(r[1]), "key": key if key in KINDS else None}
    except Exception:
        errlog.swallowed()
    return {}


def view():
    with _lock:
        d, m = dict(DIAG), dict(MAINT)
    if m["ts"] is None and not m["running"]:
        m.update(_last_maint())
    sw = space.get_elevated()
    tools = [dict(space.elevated_state(KINDS[k]), key=k, label=LABELS[k]) for k in KINDS]
    for t in tools:
        t["on"] = bool(sw.get(KINDS[t["key"]]))
    return {"diag": d, "maint": m, "tools": tools}


def post(route, body, invalidate=lambda: None):
    """(رمز الحالة، الردّ) لمسار من ROUTES، أو None إن لم يكن المسار من هذه الوحدة."""
    if route == "/api/net-diagnose":
        with _lock:
            if DIAG["running"]:
                return 409, {"error": "net diagnose already running"}
            DIAG.update(running=True, err=None)
        threading.Thread(target=diagnose, daemon=True).start()
        return 200, {"ok": True}
    if route != "/api/net-maint":
        return None
    body = body if isinstance(body, dict) else {}
    key = body.get("kind")
    if key not in KINDS:
        return 400, {"error": "bad params"}
    gate = space.elevated_gate(KINDS[key])   # مفتاح المالك وجاهزية المهمة قبل أي تأكيد
    if gate:
        return 409, {"error": gate.get("error") or "unavailable"}
    with _lock:
        if MAINT["running"]:
            return 409, {"error": "net maint already running"}
    import routes_destructive   # متأخر: وحدة المسارات الهدّامة ثقيلة الاستيراد، والتأكيد 428 منها وحدها
    r = routes_destructive.confirm_required(route, body)
    if r:
        return r
    with _lock:
        if MAINT["running"]:
            return 409, {"error": "net maint already running"}
        MAINT.update(running=True, key=key, err=None, ok=None, text=None, rebootRequired=False)
    threading.Thread(target=maint, args=(key,), daemon=True).start()
    invalidate()
    return 200, {"ok": True}
