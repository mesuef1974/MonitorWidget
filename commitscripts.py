"""مجموعات سكربتات بايثون في خطة الالتزام، ومعدّل المعالج لكل عملية، وإغلاق سكربت واحد بطلب صريح.

دراسة 16/12/2026: بايثون أكبر مستهلك في 57 من 67 نوبة التزام، وغالبًا بعشرات العمليات من سكربت واحد، وكانت تقع كلها في
«غير مصنّف» فلا تظهر في الخطة. المجموعة = كل عمليات بايثون التي تشغّل الملف نفسه بمساره المطلق، ومعها العمّال الذين بلا ملف
(multiprocessing أو ‎-c‎) من أبنائها. المسار النسبي (manage.py) لا يميّز مشروعًا من مشروع فمجموعته شجرة عملية واحدة.

الإغلاق (قرار المالك 16/12/2026): سكربت واحد بتأكيد واحد، ولا إغلاق آلي أبدًا. كل عملية تمرّ بفحوص procclose كاملة، وإن رُفضت
واحدة منها قبل التأكيد رُفض الطلب كله. عدا close_group فالدوال نقية.

    groups(rows, cores, owner, skip)  -> مجموعات ≥ MIN_MB بالأكبر أولًا
    rates(rows, prev, mono, wall)     -> {pid: أنوية}؛ من قياسين، وإلا متوسط عمر العملية
    close_group(key, seen, ...)       -> نتيجة الإغلاق
"""
import re

PYTHON = ("python.exe", "pythonw.exe", "py.exe")
MIN_MB = 500             # مجموعة أصغر من هذا لا تستحق خطوة
BUSY_CORES = 0.05        # فوقه العملية تعمل الآن
RATE_MIN_S = 5           # قياسان أقرب من هذا لا يعطيان معدّلًا موثوقًا
DEPTH = 6
MAX_PROCS = 500
_EPOCH = 11644473600     # فرق حقبة FILETIME عن يونكس بالثواني
_TOKEN = re.compile(r'"([^"]*)"|(\S+)')
_SPAWN = re.compile(r"parent_pid=(\d+)")
_SESSION = re.compile(r"[\\/]temp[\\/]claude[\\/]", re.I)


def script_of(cmd):
    """ملف بايثون الذي تشغّله العملية كما كُتب في سطر الأمر، أو «-m وحدة»، أو None (‎-c‎ وعمّال multiprocessing والتفاعلي)."""
    toks = [a or b for a, b in _TOKEN.findall(str(cmd or ""))][1:]
    i = 0
    while i < len(toks):
        t = toks[i]
        if t == "-m":
            return "-m " + toks[i + 1] if i + 1 < len(toks) else None
        if t == "-c" or t == "-":
            return None
        if t in ("-X", "-W"):
            i += 2
            continue
        if not t.startswith("-"):
            return t
        i += 1
    return None


def _absolute(path):
    return bool(re.match(r"^(?:[A-Za-z]:)?[\\/]", path))


def _created(r):
    try:
        return int(r.get("created") or 0)
    except (TypeError, ValueError):
        return 0


def key_of(row, by_pid):
    """(مفتاح المجموعة، السكربت أو None). العامل بلا ملف يتبع أقرب أب بايثون له ملف؛ والأب الأحدث من ابنه معرّف أُعيد استعماله."""
    p, root, path = row, row, script_of(row.get("cmd"))
    for _ in range(DEPTH):
        if path:
            break
        q = by_pid.get(p.get("ppid"))
        if q is None or q["pid"] == p["pid"] or (_created(q) and _created(p) and _created(q) > _created(p)):
            break
        p = q
        if str(q.get("name") or "").lower() in PYTHON:
            root, path = q, script_of(q.get("cmd"))
    if path and _absolute(path):
        return path.replace("/", "\\").lower(), path
    if not path:
        m = _SPAWN.search(str(root.get("cmd") or ""))
        if m:   # أبوه انتهى: عمّال الأب الواحد مجموعة واحدة
            return "#spawn:" + m.group(1), None
    return "#%s:%s" % (root["pid"], root.get("created") or ""), path


def rates(rows, prev, mono, wall):
    """{pid: عدد الأنوية المستعملة}. prev قاموس يبقى بين النداءات: (pid, created) -> (وقت، ثواني المعالج، آخر معدّل).
    في أول قياس يُستعمل متوسط العملية منذ بدئها؛ والعملية بلا أزمنة لا تدخل الناتج."""
    out, live = {}, set()
    for r in rows:
        cpu, born = r.get("cpuS"), _created(r)
        if cpu is None or not born:
            continue
        k = (r["pid"], born)
        live.add(k)
        old = prev.get(k)
        if old and mono - old[0] < RATE_MIN_S:
            out[r["pid"]] = old[2]
            continue
        if old:
            rate = max(0.0, cpu - old[1]) / (mono - old[0])
        else:
            rate = cpu / max(1.0, wall - (born / 1e7 - _EPOCH))
        prev[k] = (mono, cpu, rate)
        out[r["pid"]] = rate
    for k in [k for k in prev if k not in live]:
        del prev[k]
    return out


def _members(rows):
    by_pid = {r["pid"]: r for r in rows}
    acc = {}
    for r in rows:
        if str(r.get("name") or "").lower() in PYTHON:
            key, path = key_of(r, by_pid)
            g = acc.setdefault(key, {"path": path, "rows": []})
            g["path"] = g["path"] or path
            g["rows"].append(r)
    return acc


def _label(path):
    if not path:
        return "بايثون بلا ملف"
    return path if path.startswith("-m ") else re.split(r"[\\/]", path)[-1]


def groups(rows, cores=None, owner=None, skip=(), min_mb=MIN_MB):
    """مجموعات السكربتات بالأكبر أولًا. skip: مشاريع لا تدخل (المرصد نفسه ومشاريع keep)، وowner تصنيف العملية بذاتها لا الموروث
    من أبيها: سكربت تشغّله جلسة تعمل في مجلد المرصد ليس المرصد. مجموعة فيها عملية واحدة من skip لا تدخل كلها."""
    cores, owner, out = cores or {}, owner or {}, []
    for key, g in _members(rows).items():
        rs = g["rows"]
        mb = sum(float(r.get("commitMB") or 0) for r in rs)
        if mb < min_mb or any(owner.get(r["pid"]) in skip for r in rs):
            continue
        known = [cores[r["pid"]] for r in rs if r["pid"] in cores]
        use = sum(known) if known else None
        born = [_created(r) for r in rs if _created(r)]
        rs.sort(key=lambda r: (_created(r), r["pid"]))
        out.append({"key": key, "name": _label(g["path"]), "path": g["path"] or "", "session": bool(_SESSION.search(g["path"] or "")),
                    "n": len(rs), "commitMB": int(round(mb)), "wsMB": int(round(sum(float(r.get("wsMB") or 0) for r in rs))),
                    "cores": None if use is None else round(use, 2), "busy": use is not None and use >= BUSY_CORES,
                    "started": int(min(born) / 1e7 - _EPOCH) if born else None,
                    "closable": len(rs) <= MAX_PROCS and len(born) == len(rs) and all(str(r["name"]).lower() != "pythonw.exe" for r in rs),
                    "procs": [{"pid": r["pid"], "name": r["name"], "created": str(r.get("created") or "")} for r in rs]})
    return sorted(out, key=lambda g: (-g["commitMB"], g["key"]))


def top_label(rows):
    """«full.py: 21.8 GB» لأكبر سكربت في مسح بسطر الأمر، أو نص فارغ."""
    g = groups(rows)
    return "%s: %.1f GB" % (g[0]["name"], g[0]["commitMB"] / 1024.0) if g else ""


def check_group(g, check):
    """سبب الرفض لأول عملية ترفضها سياسة procclose، أو None. ما انتهى منها في الأثناء ليس رفضًا."""
    if not g["closable"]:
        return "protected"
    for p in g["procs"]:
        ok, why = check(p["pid"], p["name"], p["created"])
        if not ok and why != "not_found":
            return why
    return None


def find(live, key, seen):
    """المجموعة الحالية بهذا المفتاح إن بقيت فيها عملية واحدة على الأقل مما رآه المالك؛ وإلا None (انتهى السكربت أو أُعيد تشغيله)."""
    want = {(s.get("pid"), str(s.get("created"))) for s in seen}
    for g in live:
        if g["key"] == key and any((p["pid"], p["created"]) in want for p in g["procs"]):
            return g
    return None


def remaining(live, g):
    """ما بقي من المجموعة: بمفتاحها، أو عمّال وُلدوا أثناء الإغلاق ثم مات أبوهم فصار مفتاحهم ‎#spawn:pid‎. None إن لم يبق شيء."""
    keys = {g["key"]} | {"#spawn:%s" % p["pid"] for p in g["procs"]}
    procs = [p for x in live if x["key"] in keys for p in x["procs"]]
    return {**g, "procs": procs, "n": len(procs)} if procs else None


def close_group(g, close, rescan):
    """يغلق عمليات المجموعة، الأقدم أولًا: الأب قبل عمّاله وإلا عوّض المجمع ما أُغلق. ثم مرة ثانية لما وُلد أثناء الإغلاق.
    close(pid, name, created) -> نتيجة procclose.close، وrescan() -> المجموعة الحالية أو None."""
    closed, freed, errors, left = 0, 0, [], g
    for _ in range(2):
        for p in left["procs"]:
            r = close(p["pid"], p["name"], p["created"])
            if r.get("ok") and r.get("exited"):
                closed += 1
                freed += int(r.get("commitMB") or 0)
            elif r.get("error") != "not_found":
                errors.append(r.get("error") or "running")
        left = rescan()
        if not left:
            break
    return {"ok": not left, "closed": closed, "freedMB": freed, "remaining": left["n"] if left else 0, "error": None if not left else (errors or ["running"])[0]}
