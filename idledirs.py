# -*- coding: utf-8 -*-
"""كاشف المجلدات الكبيرة الخاملة (نواقص التنظيف 16/12/2026): عرض فقط، لا حذف ولا نقل ولا زر حذف.

المجلد خامل إن لم يُنشأ ولم يُعدَّل أي ملف فيه منذ IDLE_DAYS، وحجمه MIN_GB فأكثر. يُعرض أعلى مجلد خامل وحده لا ما تحته.
الوقت هو الأحدث من التعديل والإنشاء: ملف قديم التاريخ نُسخ أو فُكّ أمس ليس خاملًا. القراءة لا تُرصد (ويندوز لا يحدّث وقت
آخر وصول بانتظام)، فالمجلد الخامل قد يكون مستعملًا للقراءة كنموذج ذكاء محلي؛ والصفحة تقول ذلك.
ما تعذّرت قراءة شيء منه لا يُعدّ خاملًا، فأحدث ملف فيه مجهول؛ وكذلك ما لم يكتمل فحصه قبل المهلة.
الأحجام من سرد المجلد نفسه (بلا فتح للملفات)، والملفات الكبيرة وحدها بحجمها الفعلي على القرص: قرابة 2.4 مليون ملف في 32 ثانية."""
import os
import threading
import time

import errlog
import space

IDLE_DAYS = 30
MIN_GB = 1
MAX_ROWS = 40
BUDGET_S = 600
EXACT_FROM = 64 * 2**20   # من هذا الحجم يُسأل عن المخصَّص فعلًا (أقراص VHDX المتناثرة)
KEY = "space.idle"
SKIP_TOP = {"$recycle.bin", "system volume information", "config.msi", "recovery"}
# برامج مثبّتة وبيانات تطبيقات المتجر: ثباتها طبيعي وإزالتها بإلغاء التثبيت لا بحذف المجلد
SKIP_PATHS = (os.path.join(space.LA, "Programs"), os.path.join(space.LA, "Packages"))
# جزء خامل داخل بيئة (ومنها كل مجلد فيه pyvenv.cfg) أو مستودع مستعمل لا يُحذف وحده: لا يُعرض إلا مع مجلده كاملًا
INNER = {"site-packages", "node_modules", ".git"}

_lock = threading.Lock()
_state = {"busy": False}


class _Dir:
    __slots__ = ("path", "subs", "size", "newest", "files", "unread", "rows", "whole")

    def __init__(self, path):
        self.path, self.subs, self.size, self.newest, self.files, self.unread, self.rows = path, [], 0, 0.0, 0, False, []
        self.whole = os.path.basename(path).lower() in INNER


def _born(st):
    return getattr(st, "st_birthtime", st.st_ctime)   # على ويندوز st_ctime وقت الإنشاء أيضًا


def _open(path, skip):
    d = _Dir(path)
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                    attr = getattr(st, "st_file_attributes", 0)
                    if e.is_symlink() or (attr & space._REPARSE and not attr & space.CLOUD):
                        continue   # الوصلة تُقاس حيث يقع هدفها
                    if e.is_dir(follow_symlinks=False):
                        if os.path.normcase(e.path) not in skip:
                            d.subs.append(e.path)
                        continue
                    d.files += 1
                    d.whole = d.whole or e.name.lower() == "pyvenv.cfg"
                    d.newest = max(d.newest, st.st_mtime, _born(st))
                    if not attr & space.CLOUD:   # ملف سحابي غير منزّل: لا يشغل القرص
                        d.size += space._alloc(e.path, st.st_size) if st.st_size >= EXACT_FROM else st.st_size
                except OSError:
                    d.unread = True
    except OSError:
        d.unread = True
    return d


def find(root, cut, min_bytes, deadline, skip=frozenset()):
    """(صفوف المجلدات الخاملة تحت root، عدد الملفات، هل اكتمل). الجذر نفسه لا يُعرض. لا يرمي لمجلد يتعذّر سرده."""
    stack = [_open(root, skip)]
    while True:
        d = stack[-1]
        if d.subs:
            if time.time() > deadline:   # ما اكتمل تحت الآباء المفتوحين صحيح؛ والآباء أنفسهم مجهولون
                return [r for x in stack for r in x.rows], sum(x.files for x in stack), False
            stack.append(_open(d.subs.pop(), skip))
            continue
        stack.pop()
        if not stack:
            return d.rows, d.files, True
        if d.size >= min_bytes and d.newest < cut and not d.unread:
            rows = [{"path": d.path, "gb": round(d.size / 2**30, 2), "files": d.files, "last": int(d.newest)}]
        else:
            rows = [] if d.whole else d.rows
        up = stack[-1]
        up.size += d.size
        up.files += d.files
        up.newest = max(up.newest, d.newest)
        up.unread = up.unread or d.unread
        up.rows += rows


def roots():
    """ملف المستخدم وجذور الأقراص الثابتة الأخرى؛ ويندوز وProgram Files خارج الفحص."""
    return [space.H] + [d["letter"] + ":\\" for d in space.drives() if d["letter"] != "C"]


def scan(budget=BUDGET_S):
    """مهمة الوكيل الأسبوعية وزر الصفحة: يفحص ويحفظ النتيجة في الإعدادات. بأولوية قرص منخفضة، ولا يتكرر وهو جارٍ."""
    import procprio
    if not _lock.acquire(blocking=False):
        return "فحص آخر جارٍ؛ تُخطّي"
    try:
        _state["busy"] = True
        t0 = time.time()
        rows, files, full = [], 0, True
        with procprio.background_thread():
            for r in roots():
                skip = {os.path.normcase(p) for p in SKIP_PATHS} | {os.path.normcase(os.path.join(r, n)) for n in SKIP_TOP}
                got, n, done = find(r, t0 - IDLE_DAYS * 86400, MIN_GB * 2**30, t0 + budget, skip)
                rows += got; files += n; full = full and done
        rows.sort(key=lambda x: -x["gb"])
        total = round(sum(x["gb"] for x in rows), 1)
        space._setting_set(KEY, {"ts": int(t0), "secs": round(time.time() - t0), "files": files, "partial": not full,
                                 "count": len(rows), "totalGB": total, "rows": rows[:MAX_ROWS]})
        return "%d مجلدًا خاملًا (%.1f GB) من %d ملف في %.0f ث%s" % (len(rows), total, files, time.time() - t0, "" if full else "؛ لم يكتمل")
    finally:
        _state["busy"] = False
        _lock.release()


def _run():
    try:
        scan()
    except Exception:
        errlog.swallowed()


def start():
    """زر «افحص الآن»: يبدأ في الخلفية؛ False إن كان جاريًا."""
    if _lock.locked():
        return False
    _state["busy"] = True   # قبل الخيط، فتعرضه الصفحة فورًا؛ يُمسح في scan
    threading.Thread(target=_run, daemon=True, name="idle-dirs").start()
    return True


def overview():
    return {"busy": _state["busy"], "days": IDLE_DAYS, "minGB": MIN_GB, "data": space._setting(KEY)}
