"""صفحة الشبكة (الدفعة د، الإضافات): سجلّ الانقطاعات، واستهلاك البيانات اليومي، وكشف بوابة الدخول، وتنبيهات الإشارة
والفقد، ومؤشر الويدجت.

كاتب واحد: الوكيل (netwatch.job كل دقيقة) يكتب net_usage وحالة التنبيهات والبوابة في meta؛ الخادم يقرأ فقط.
    الانقطاعات   تُشتق من صفوف net_samples (online=0 المتتالية)، لا من ذاكرة العملية: تنجو من إعادة تشغيل الوكيل والنشر.
                 فجوة أكثر من GAP_S بين صفين تقطع السلسلة (سكون الجهاز ليس انقطاعًا)، ودقيقة واحدة بلا ردّ بعد فجوة
                 (العودة من السكون قبل اتصال الواي فاي) لا تُعدّ.
    الاستهلاك    فرق عدّادات المحوّل الأساسي بين دورتين متتاليتين يُجمع في يوم محلي بجدول net_usage. آخر قراءة محفوظة في
                 meta فلا يضيع ما بين دورتين عبر إعادة تشغيل الوكيل؛ ويُهمل الفرق عند تغيّر المحوّل أو تصفير العدّاد
                 (إعادة تشغيل الجهاز أو المحوّل). هو حركة هذا الجهاز وحده لا الشبكة كلها.
    البوابة      طلب HTTP واحد إلى عنوان فحص ويندوز نفسه (NCSI) بلا تتبّع تحويل، عند الانتقال فقط: شبكة أو راوتر جديد، أو
                 DNS يجيب والـ ping لا (علامة البوابة)، وبحدّ أدنى PORTAL_EVERY_S بين فحصين.
    التنبيهات    حدث مصدره net عند استمرار الحالة دقائق (لا لحظة عابرة)، مرة لكل انتقال مع حدث العودة؛ الحالة في meta فلا
                 يتكرر الحدث بعد كل نشر. لا تنبيه إشارة على الاتصال السلكي.
"""
import http.client
import time

import db
import errlog

GAP_S = 180
USAGE_DAYS = 14
USAGE_GAP_S = 3600        # أقصى عمر لقراءة سابقة من يوم آخر يُنسب فرقها إلى اليوم الحالي
SIG_BAD = 40            # الحدّ نفسه في netwatch.notes ‹ضعيفة جدًا›
LOSS_BAD = 10           # الحدّ نفسه في netwatch.ladder ‹bad›
LOSS_OK = 2             # الحدّ نفسه في netwatch.notes ‹فقد حزم›
SIG_FIRE_N, SIG_CLEAR_N = 5, 5
LOSS_FIRE_N, LOSS_CLEAR_N = 3, 5
PORTAL_HOST, PORTAL_PATH, PORTAL_BODY = "www.msftconnecttest.com", "/connecttest.txt", b"Microsoft Connect Test"
PORTAL_EVERY_S = 300
MINI_TTL = 20

SCHEMA = "CREATE TABLE IF NOT EXISTS net_usage(ts INTEGER PRIMARY KEY, rx INTEGER, tx INTEGER);"
K_OCT, K_ALERT, K_PORTAL = "net_oct_last", "net_alert_state", "net_portal"


# ───────── الانقطاعات (خالصة) ─────────
def outage_runs(rows, gap=GAP_S, now=None):
    """[(ts, online)] مرتّبة ← [{start, end, mins, ongoing}] الأحدث أولًا. السلسلة: صفوف online=0 متتالية بلا فجوة."""
    runs, cur, prev_ts = [], None, None
    for ts, online in rows:
        gapped = prev_ts is None or ts - prev_ts > gap
        if gapped and cur:
            runs.append(cur)
            cur = None
        if online == 0:
            if cur is None:
                cur = {"start": ts, "end": ts, "n": 1, "afterGap": gapped}
            else:
                cur["end"], cur["n"] = ts, cur["n"] + 1
        elif cur:
            cur["endOk"] = ts
            runs.append(cur)
            cur = None
        prev_ts = ts
    if cur:
        cur["ongoing"] = now is None or now - cur["end"] <= gap
        runs.append(cur)
    out = []
    for r in runs:
        if r["n"] == 1 and r["afterGap"] and "endOk" in r:
            continue   # دقيقة واحدة بعد السكون ثم عودة: الواي فاي لم يتصل بعد، لا انقطاع
        end = r.get("endOk", r["end"] + 60)
        out.append({"start": r["start"], "end": None if r.get("ongoing") else end,
                    "mins": max(1, round((end - r["start"]) / 60)), "ongoing": bool(r.get("ongoing"))})
    return out[::-1]


# ───────── الاستهلاك اليومي ─────────
def day_start(t):
    lt = time.localtime(t)
    return int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)))


def usage_delta(last, cur):
    """last وcur = [index, in, out, ts] أو None ← (rx, tx) أو None: لا فرق عند أول قراءة أو تغيّر المحوّل أو تصفير العدّاد.

    مراجعة 07/12 (منخفضة): ولا فرق إن كانت القراءة السابقة من يوم محلي آخر وأقدم من USAGE_GAP_S (الوكيل متوقف أيامًا
    والجهاز يعمل): لا يُعرف كيف توزّع ذلك على الأيام، فيُهمل بدل نسبته كله إلى اليوم. ختم في المستقبل (رجوع الساعة) يُهمل كذلك."""
    if not last or not cur or len(last) < 4 or last[0] != cur[0] or cur[1] < last[1] or cur[2] < last[2]:
        return None
    age = cur[3] - last[3]
    if not (0 <= age < USAGE_GAP_S or (age >= 0 and day_start(last[3]) == day_start(cur[3]))):
        return None
    return cur[1] - last[1], cur[2] - last[2]


def account(index, oc, now):
    """يجمع فرق العدّادات منذ آخر دورة في يوم اليوم المحلي (الوكيل وحده يستدعيها)."""
    cur = [index, oc[0], oc[1], int(now)] if index is not None and oc else None
    d = usage_delta(db.get_json(K_OCT), cur)
    with db._lock:
        c = db.conn()
        c.executescript(SCHEMA)
        if d and (d[0] or d[1]):
            c.execute("INSERT INTO net_usage VALUES(?,?,?) ON CONFLICT(ts) DO UPDATE SET rx=rx+excluded.rx, tx=tx+excluded.tx",
                      (day_start(now), d[0], d[1]))
        c.commit()
    db.set_json(K_OCT, cur)
    return d


def usage(days=USAGE_DAYS, now=None):
    """[{ts, rx, tx}] لآخر days يومًا (الأقدم أولًا، والأيام بلا حركة صفر)، ومجموع اليوم."""
    now = now or time.time()
    first = day_start(now - (days - 1) * 86400)
    try:
        with db.ro() as c:
            got = {r[0]: (r[1], r[2]) for r in c.execute("SELECT ts, rx, tx FROM net_usage WHERE ts>=?", (first,))}
    except Exception:
        got = {}   # الجدول لم يُنشأ بعد (قبل أول دورة للوكيل)
    out, d, today = [], first, day_start(now)
    while d <= today:
        rx, tx = got.get(d, (0, 0))
        out.append({"ts": d, "rx": rx, "tx": tx})
        d = day_start(d + 86400 + 3 * 3600)   # +3 س تعبر يوم تغيير التوقيت (23 أو 25 ساعة) ثم day_start تعيدها إلى منتصف الليل
    return out


# ───────── بوابة الدخول ─────────
def judge_portal(status, body):
    """ردّ عنوان فحص ويندوز ← ok أو portal (تحويل أو نص مختلف: شيء اعترض الطلب) أو None (خطأ خادم: لا حكم)."""
    if status == 200 and (body or b"").strip() == PORTAL_BODY:
        return "ok"
    return "portal" if status and status < 500 else None


def probe_portal(timeout=3.0):
    """طلب واحد بلا تتبّع تحويل وقراءة 64 بايتًا ← (ok|portal|None، عنوان التحويل)."""
    try:
        h = http.client.HTTPConnection(PORTAL_HOST, 80, timeout=timeout)
        h.request("GET", PORTAL_PATH, headers={"User-Agent": "Microsoft NCSI", "Cache-Control": "no-cache"})
        r = h.getresponse()
        body, loc = r.read(64), r.getheader("Location")
        h.close()
        return judge_portal(r.status, body), loc
    except Exception:
        return None, None


def should_probe(st, key, dns_ok, inet_ok, now):
    """فحص عند تغيّر الشبكة أو الراوتر، أو حين يجيب DNS والإنترنت صامت، أو ما دامت الشبكة نفسها «portal» (بعد الدخول
    ينجح الإنترنت فلا يُعاد الفحص بغير هذا ويبقى التحذير؛ مراجعة 07/12 البند 2)؛ وبحدّ أدنى PORTAL_EVERY_S بين فحصين.
    ختم في المستقبل (رجوع الساعة) يُعدّ منتهيًا لا مانعًا."""
    st = st or {}
    if 0 <= now - st.get("ts", 0) < PORTAL_EVERY_S:
        return False
    return st.get("key") != key or (dns_ok and not inet_ok) or st.get("state") == "portal"


def check_portal(key, dns_ok, inet_ok, now, probe=None):
    probe = probe or probe_portal   # يُقرأ عند الاستدعاء فتستبدله الاختبارات
    st = db.get_json(K_PORTAL) or {}
    if not key or not should_probe(st, key, dns_ok, inet_ok, now):
        return st
    state, loc = probe()
    if state is None and st.get("key") == key:
        state = st.get("state") if not inet_ok else None   # بلا ردّ: لا نحكم، ونُبقي حكم الشبكة نفسها
    new = {"key": key, "ts": int(now), "state": state, "loc": loc}
    if state == "portal" and st.get("state") != "portal":
        db.add_event(int(now), "net", "warn", "الشبكة تطلب تسجيل الدخول", "افتح المتصفح لإكمال الدخول (بوابة %s)" % key.split("|")[0])
    elif state == "ok" and st.get("state") == "portal" and st.get("key") == key:
        db.add_event(int(now), "net", "info", "اكتمل الدخول إلى الشبكة", "عنوان فحص ويندوز يجيب مباشرة")
    db.set_json(K_PORTAL, new)
    return new


# ───────── التنبيهات (خالصة + حالة في meta) ─────────
def _streak(vals, pred):
    n = 0
    for v in reversed(vals):
        if v is None or not pred(v):
            break
        n += 1
    return n


def evaluate(rows, wifi_now, st):
    """rows: آخر صفوف net_samples (الأقدم أولًا) {signal, gw_loss}؛ st: {"sig": bool, "loss": bool} ← (st جديد، أحداث)."""
    st, ev = dict(st or {}), []
    sig = [r.get("signal") for r in rows]
    loss = [r.get("gw_loss") for r in rows]
    if not wifi_now:
        if st.get("sig"):
            st["sig"] = False   # سلكي أو بلا واي فاي: لا معنى لإشارة ضعيفة، تُطوى بصمت
    elif not st.get("sig") and _streak(sig, lambda v: v < SIG_BAD) >= SIG_FIRE_N:
        st["sig"] = True
        ev.append(("warn", "إشارة الواي فاي ضعيفة", "دون %d%% منذ %d دقائق (الآن %d%%)" % (SIG_BAD, SIG_FIRE_N, round(sig[-1]))))
    elif st.get("sig") and _streak(sig, lambda v: v >= SIG_BAD) >= SIG_CLEAR_N:
        st["sig"] = False
        ev.append(("info", "عادت إشارة الواي فاي", "فوق %d%% منذ %d دقائق (الآن %d%%)" % (SIG_BAD, SIG_CLEAR_N, round(sig[-1]))))
    if not st.get("loss") and _streak(loss, lambda v: v >= LOSS_BAD) >= LOSS_FIRE_N:
        st["loss"] = True
        ev.append(("warn", "فقد حزم إلى الراوتر", "%d%% فأكثر منذ %d دقائق (الآن %.0f%%)" % (LOSS_BAD, LOSS_FIRE_N, loss[-1])))
    elif st.get("loss") and _streak(loss, lambda v: v < LOSS_OK) >= LOSS_CLEAR_N:
        st["loss"] = False
        ev.append(("info", "زال فقد الحزم", "دون %d%% منذ %d دقائق" % (LOSS_OK, LOSS_CLEAR_N)))
    return st, ev


def alerts(wifi_now, now):
    """يقرأ آخر الصفوف (بعد إدراج صف الدقيقة) ويكتب الأحداث الجديدة وحالتها (الوكيل وحده)."""
    n = max(SIG_FIRE_N, SIG_CLEAR_N, LOSS_FIRE_N, LOSS_CLEAR_N)
    with db.ro() as c:
        rows = [dict(zip(("ts", "signal", "gw_loss"), r)) for r in
                c.execute("SELECT ts, signal, gw_loss FROM net_samples ORDER BY ts DESC LIMIT ?", (n,))][::-1]
    rows = [r for r in rows if now - r["ts"] <= (n + 1) * 60 + GAP_S]   # صفوف ما قبل السكون لا تُكمل سلسلة جديدة
    old = db.get_json(K_ALERT) or {}
    st, ev = evaluate(rows, wifi_now, old)
    for lvl, title, detail in ev:
        db.add_event(int(now), "net", lvl, title, detail)
    if st != old:
        db.set_json(K_ALERT, st)
    return st


IF_WIFI = 71


def wifi_primary(w, pa):
    """الواي فاي هو مسار الحركة الآن: ارتباط قائم والمحوّل الأساسي (صاحب الطريق الافتراضي) لاسلكي. الجهاز الموصول بكابل
    وواي فاي ضعيف إلى جانبه لا يُنبَّه على إشارة لا تمرّ بها حركته."""
    return bool(w) and bool(pa) and pa.get("ifType") == IF_WIFI


def run(w, pa, oc, dns_ok, inet_ok, now):
    """خطوات الدفعة د في مهمة الدقيقة؛ كل خطوة معزولة فلا يُسقط خطأ إحداها صفّ القياس ولا الأخرى."""
    for step in (lambda: account(pa["index"] if pa else None, oc, now),
                 lambda: alerts(wifi_primary(w, pa), now),
                 lambda: check_portal(("%s|%s" % ((w or {}).get("ssid") or (pa or {}).get("desc"), (pa or {}).get("gateway", [None])[0]))
                                      if pa and pa.get("gateway") else None, dns_ok, inet_ok, now)):
        try:
            step()
        except Exception:
            errlog.swallowed()


# ───────── قراءة الخادم ─────────
def portal_state():
    st = db.get_json(K_PORTAL) or {}
    return {"state": st.get("state"), "ts": st.get("ts"), "network": (st.get("key") or "").split("|")[0] or None}


def mini_from(last, now, portal, alert):
    """مؤشر الويدجت من آخر صف وحالتي البوابة والتنبيه ← {level, text} أو None (سليم أو القياس قديم)."""
    if not last or now - last["ts"] > 300:
        return None
    if last.get("online") == 0:
        return {"level": "bad", "text": "الشبكة: لا إنترنت"}
    if (portal or {}).get("state") == "portal":
        return {"level": "warn", "text": "الشبكة تطلب تسجيل الدخول من المتصفح"}
    if (alert or {}).get("loss"):
        return {"level": "warn", "text": "الشبكة: فقد حزم إلى الراوتر %.0f%%" % (last.get("gw_loss") or 0)}
    if (alert or {}).get("sig"):
        return {"level": "warn", "text": "الواي فاي: إشارة ضعيفة %d%%" % round(last.get("signal") or 0)}
    return None


_mini = {"t": 0.0, "v": None}


def mini():
    """حقل net في /api/mini (يُطلب كل 2 ث): مخزّن MINI_TTL ثانية، وقراءة صف واحد بالمفتاح."""
    now = time.time()
    if 0 <= now - _mini["t"] < MINI_TTL:   # مراجعة 07/12 البند 14: ختم في المستقبل (رجوع الساعة) يُعدّ منتهيًا
        return _mini["v"]
    try:
        with db.ro() as c:
            r = c.execute("SELECT ts, online, signal, gw_loss FROM net_samples ORDER BY ts DESC LIMIT 1").fetchone()
        last = dict(zip(("ts", "online", "signal", "gw_loss"), r)) if r else None
        v = mini_from(last, now, db.get_json(K_PORTAL), db.get_json(K_ALERT))
    except Exception:
        v = None
    _mini.update(t=now, v=v)
    return v


def payload(rows_ts_online, now):
    """إضافات حمولة /api/net."""
    runs = outage_runs(rows_ts_online, now=now)
    return {"outageList": runs[:50], "outages": len(runs), "usage": usage(now=now), "portal": portal_state()}
