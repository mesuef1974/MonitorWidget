"""رصد قفزات الالتزام لكل عملية: يسجّل حدثًا حين يرتفع التزام عملية فجأة (حادثة 8011: حجز يتأرجح بين 52 و700 MB).

يعمل داخل agent.py كل 30 ثانية بصلاحية المستخدم (commitinfo.scan بلا سطر الأمر). لكل عملية (pid، اسم) تُحفظ قياسات آخر
WINDOW_S ثانية في الذاكرة؛ إن زاد آخر قياس عن أدنى قياس في النافذة بمقدار JUMP_MB (أو JUMP_FAR_MB والالتزام الكلي بعيد عن الحدّ، انظر worth) سُجّل حدث في جدول events (مصدره commit)
باسم العملية ومشروعها، وبحدّ حدث واحد لكل اسم كل COOLDOWN_S. لا لوحة ولا ويدجت ولا كتابة غير جدول الأحداث.
العملية الجديدة لا قياس سابق لها فلا تُعدّ قفزة في أول قياس. الدوال update/find_spikes/emit نقية وتُختبر معزولة.

ومستوى الالتزام الكلي (مراجعة 16/12: 27 من 32 تجمّدًا في 30 يومًا سبقها التزام ≥ 95% بلا أي تنبيه): حدث واحد في كل نوبة عند
حدّ التنبيه ثم عند حدّ الخطر، يسمّي أكبر مستهلك؛ وmini() يعطي الويدجت النص نفسه. الدوال limits/step/top_consumer/describe نقية.
"""
import threading
import time

import commitinfo

INTERVAL = 30
WINDOW_S = 300
JUMP_MB = 500           # القفزة التي تهمّ حين يقترب الالتزام الكلي من حدّه (commitWarn فأعلى): تنبيه
JUMP_FAR_MB = 2000      # والالتزام بعيد عن الحدّ لا تُسجَّل إلا القفزة الكبيرة، ومعلومةً لا تنبيهًا
COOLDOWN_S = 3600
REARM_PAD = 5    # تنتهي النوبة حين يهبط الالتزام تحت حدّ التنبيه بهذا القدر، فالتأرجح حوله لا يكرّر الحدث
TOP_TTL = 30     # أكبر مستهلك في mini(): المسح لا يُعاد مع كل طلب من الويدجت

_hist = {}   # (pid, name) -> [(ts, commitMB)]
_last = {}   # name -> وقت آخر حدث
_episode = {"level": None}
_top = {"at": None, "top": None}
_top_lock = threading.Lock()


def update(hist, rows, now, window=WINDOW_S):
    """يضيف قياس كل عملية، ويقصّ ما أقدم من النافذة، ويحذف العمليات التي اختفت."""
    seen = set()
    for r in rows:
        k = (r.get("pid"), str(r.get("name") or ""))
        seen.add(k)
        h = hist.setdefault(k, [])
        h.append((now, float(r.get("commitMB") or 0)))
        while h and now - h[0][0] > window:
            h.pop(0)
    for k in [k for k in hist if k not in seen]:
        del hist[k]


def find_spikes(hist, jump_mb=JUMP_MB):
    """قفزات: آخر قياس − أدنى قياس في النافذة ≥ jump_mb؛ تنازليًا بحجم القفزة."""
    out = []
    for (pid, name), h in hist.items():
        if len(h) < 2:
            continue
        cur, lo = h[-1][1], min(v for _, v in h)
        if cur - lo >= jump_mb:
            out.append({"pid": pid, "name": name, "from": lo, "to": cur, "delta": cur - lo, "secs": h[-1][0] - h[0][0]})
    out.sort(key=lambda s: (-s["delta"], s["name"].lower(), s["pid"] or 0))
    return out


def worth(spikes, pct, warn):
    """(القفزات التي تستحق حدثًا، شدّتها). مراجعة 16/12 البند 10: 529 تنبيه قفزة في 14 يومًا، وثلاثة أرباعها والالتزام الكلي
    دون 85% فلا خطر منها. مستوى كلي غير معروف يُعامل كأنه قريب من الحدّ: لا يُخفى تنبيه بسبب قياس ناقص."""
    if pct is None or pct >= warn:
        return [s for s in spikes if s["delta"] >= JUMP_MB], "warn"
    return [s for s in spikes if s["delta"] >= JUMP_FAR_MB], "info"


def emit(spikes, now, last, add_event, project_of, cooldown=COOLDOWN_S, sev="warn"):
    """يسجّل حدثًا لكل اسم لم يُسجَّل له حدث خلال cooldown؛ يعيد عدد الأحداث."""
    n = 0
    for s in spikes:
        key = (sev, s["name"])   # معلومةٌ سُجّلت والالتزام منخفض لا تُسكت تنبيهًا بعد اقترابه من الحدّ
        prev = last.get(key)
        if prev is not None and 0 <= now - prev < cooldown:   # ساعة رجعت إلى الوراء لا تُسكت الاسم
            continue
        last[key] = int(now)
        proj = project_of(s["pid"]) or "غير مصنّف"
        add_event(now, "commit", sev, "الالتزام: %s قفز %d MB" % (s["name"], round(s["delta"])),
                  "من %d إلى %d MB خلال نحو %d ثانية. المشروع: %s (pid %s)" % (round(s["from"]), round(s["to"]), round(s["secs"]), proj, s["pid"]))
        n += 1
    return n


def _project_of(pid):
    """اسم مشروع العملية بقواعد خريطة الالتزام (مسح واحد بسطر الأمر عند القفزة فقط)؛ None إن تعذّر."""
    try:
        import commitmap
        rows, _ = commitinfo.scan(with_cmd=True)
        rules = commitmap.load_rules()
        pid_proj = commitmap.assign(rows, rules).get(pid)
        names = {r["id"]: r["name"] for r in rules}
        names[commitmap.OTHER["id"]] = commitmap.OTHER["name"]
        return names.get(pid_proj)
    except Exception:
        return None


def limits(mem):
    """(حدّ التنبيه، حدّ الخطر) من إعدادات المالك: الخطر commitBad، والتنبيه قبله بـ5 نقاط ولا ينزل عن commitWarn."""
    bad = mem["commitBad"]
    return max(mem["commitWarn"], bad - 5), bad


def step(episode, pct, warn, bad):
    """المستوى الجديد الذي يستحق حدثًا الآن («warn» أو «bad») أو None؛ يحدّث episode في مكانه."""
    if pct < warn - REARM_PAD:
        episode["level"] = None
        return None
    level = "bad" if pct >= bad else "warn" if pct >= warn else None
    order = {None: 0, "warn": 1, "bad": 2}
    if order[level] <= order[episode["level"]]:
        return None
    episode["level"] = level
    return level


def top_consumer(rows):
    """أكبر مستهلك مجموعًا بالاسم: {name, n, gb}؛ عشرون عملية بايثون صغيرة قد تفوق أكبر عملية مفردة. None بلا صفوف."""
    acc = {}
    for r in rows:
        name = str(r.get("name") or "")
        if name:
            g = acc.setdefault(name.lower(), {"name": name, "n": 0, "mb": 0.0})
            g["n"] += 1
            g["mb"] += float(r.get("commitMB") or 0)
    if not acc:
        return None
    t = max(acc.values(), key=lambda g: (g["mb"], g["name"]))
    return {"name": t["name"], "n": t["n"], "gb": round(t["mb"] / 1024.0, 1)}


def describe(top):
    """«python.exe (67 عملية): 19.9 GB»، أو نص فارغ إن لم يُعرف."""
    if not top:
        return ""
    n = top["n"]
    many = "" if n == 1 else " (عمليتان)" if n == 2 else " (%d %s)" % (n, "عمليات" if 3 <= n % 100 <= 10 else "عملية")
    return "%s%s: %.1f GB" % (top["name"], many, top["gb"])


def _cached_top():
    with _top_lock:
        now = time.monotonic()
        if _top["at"] is None or now - _top["at"] > TOP_TTL:
            _top.update(at=now, top=top_consumer(commitinfo.scan()[0]))
        return _top["top"]


def mini(pct):
    """إنذار الالتزام لحمولة /api/mini: {level, pct, text} أو None دون الحدّ. لا يرمي أبدًا."""
    try:
        import alertcfg
        warn, bad = limits(alertcfg.get()["mem"])
        if pct is None or pct < warn:
            return None
        who = describe(_cached_top())
        return {"level": "bad" if pct >= bad else "warn", "pct": pct,
                "text": "الالتزام %d%%؛ %sأغلق ما لا تحتاجه، فعند الامتلاء تفشل التطبيقات وقد يتجمّد الجهاز." % (int(pct), "أكبر مستهلك " + who + ". " if who else "")}
    except Exception:
        return None


def watch_level(rows, now, add_event, episode=_episode):
    """حدث عند بلوغ مستوى جديد في النوبة؛ يعيد المستوى أو None."""
    import alertcfg
    st = commitinfo.status()
    if not st:
        return None
    warn, bad = limits(alertcfg.get()["mem"])
    level = step(episode, st["pct"], warn, bad)
    if level:
        top = top_consumer(rows)
        add_event(now, "commit", "error" if level == "bad" else "warn", "الالتزام بلغ %d%%" % int(st["pct"]),
                  "المستخدم %.1f من %.1f GB. أكبر مستهلك %s" % (st["usedGB"], st["limitGB"], describe(top) or "غير معروف"))
    return level


def job():
    import db
    now = time.time()
    rows, _ = commitinfo.scan()
    try:
        watch_level(rows, now, db.add_event)
    except Exception:
        import errlog
        errlog.swallowed()   # تنبيه المستوى لا يوقف رصد القفزات
    update(_hist, rows, now)
    sp = find_spikes(_hist)
    n = 0
    if sp:
        import alertcfg
        st = commitinfo.status()
        sp, sev = worth(sp, st["pct"] if st else None, alertcfg.get()["mem"]["commitWarn"])
        n = emit(sp, now, _last, db.add_event, _project_of, sev=sev)
    return "%d عملية%s" % (len(rows), (" | قفزة %s +%d MB" % (sp[0]["name"], round(sp[0]["delta"]))) if sp else "") + (" | حدث" if n else "")
