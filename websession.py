"""جلسات المتصفح والتذاكر أحادية الاستعمال والرمز المحلي (البند 6/ط من الخارطة): كانت في server.py حرفيًا.

الرمز الطويل العمر في ‎.token‎ يستعمله الويدجت والسكربتات في ترويسة X-Token ولا يظهر في أي رابط أو سطر أوامر.
نافذة المتصفح تُفتح بتذكرة ‎?k=<ticket>‎ تُستهلك مرة واحدة خلال TICKET_TTL ثم تُبدَّل بجلسة في كعكة HttpOnly
تنتهي بعد SESSION_TTL (متغيّر البيئة MW_SESSION_TTL_SECONDS بين دقيقة و7 أيام). الجلسات والتذاكر في الذاكرة فقط:
تسقط كلها مع إعادة تشغيل الخادم عمدًا، وتُخزَّن الجلسة بتلبيدها لا بقيمتها.

    token()                 الرمز المحلي (يُنشأ الملف عند أول طلب إن لم يوجد)
    token_ok(value)         مقارنة بزمن ثابت مع الرمز؛ آمنة مع القيم غير ASCII والفارغة
    read_token_ok(value)    رمز القراءة (‎.token.read‎) أو الكامل؛ للطلبات القرائية GET وحدها
    create() / valid(v) / revoke(v)   الجلسات؛ create تعيد None عند بلوغ MAX_SESSIONS
    cookie(session) / logout_cookie()  ترويسة Set-Cookie للجلسة ولإلغائها
    read_cookie(header, name=COOKIE)   قيمة كعكة من ترويسة Cookie الخام
    issue_ticket() / use_ticket(t)     التذاكر؛ use_ticket تعيد True مرة واحدة فقط ضمن المهلة
"""
import hashlib
import hmac
import os
import secrets
import threading
import time

from paths import ROOT

try:
    SESSION_TTL = max(60, min(7 * 86400, int(os.environ.get("MW_SESSION_TTL_SECONDS", "43200"))))
except ValueError:
    SESSION_TTL = 43200
MAX_SESSIONS = 128
TICKET_TTL = 60
MAX_TICKETS = 256
COOKIE = "mw_s"
TOKEN_FILE = os.path.join(ROOT, ".token")
READ_TOKEN_FILE = os.path.join(ROOT, ".token.read")

_SESSIONS, _SLOCK = {}, threading.Lock()
_TICKETS, _TLOCK = {}, threading.Lock()
_TOKEN = None
_KLOCK = threading.Lock()
_READ_TOKEN = None


def _private_sddl():
    """واصف أمان الرمز عند إنشائه. مرتفعًا (النشر المحمي): المسؤولون والنظام وحدهم ومالكه المسؤولون، كما يكتبه
    deploy_protected.ps1 (Write-Secret -AdminOnly)؛ ولا يُمنح المالك بقيد OWNER RIGHTS لأن ما ينشئه المسؤول قد يملكه حساب
    المستخدم نفسه. غير مرتفع (مجلد المستودع بعد التراجع): المستخدم المالك يقرؤه (الويدجت) مع المسؤولين والنظام، لا غيرهم."""
    import ctypes
    try:
        elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        elevated = False
    return "O:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)" if elevated else "D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;OW)"


def _create_private(path, data):
    """ينشئ path جديدًا (CREATE_NEW) وواصف أمانه مضبوط لحظة الإنشاء، فلا تمرّ لحظة يكون فيها مقروءًا بصلاحيات موروثة
    (مراجعة 07/12 الصف 29: كان الملف يُنشأ بصلاحيات المجلد، وفي app المحمي يقرؤه المستخدمون). FileExistsError إن وُجد."""
    if os.name != "nt":
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _SA(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]

    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    k32.LocalFree.restype = ctypes.c_void_p
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    psd = ctypes.c_void_p()
    if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(_private_sddl(), 1, ctypes.byref(psd), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        sa = _SA(ctypes.sizeof(_SA), psd, False)
        h = k32.CreateFileW(path, 0x40000000, 0, ctypes.byref(sa), 1, 0x80, None)   # GENERIC_WRITE، بلا مشاركة، CREATE_NEW
        err = ctypes.get_last_error()
    finally:
        k32.LocalFree(psd)
    if h is None or h == wintypes.HANDLE(-1).value:
        if err in (80, 183):   # ERROR_FILE_EXISTS / ERROR_ALREADY_EXISTS
            raise FileExistsError(path)
        raise ctypes.WinError(err)
    try:
        fd = msvcrt.open_osfhandle(h, os.O_WRONLY)
    except OSError:
        k32.CloseHandle(h)
        raise
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def token():
    """الرمز المحلي من ‎.token‎؛ يُنشأ بـ 24 بايتًا عشوائيًا عند أول استدعاء إن لم يوجد، ويُخزَّن في الذاكرة بعدها.

    يُكتب في ملف مؤقت بجواره مقفل منذ إنشائه ثم يُنقل باسم ‎.token‎ نقلًا لا يطغى، فلا يرى قارئٌ ملفًا فارغًا ولا يطغى
    طلبان أوّلان متزامنان أحدهما على الآخر (القفل داخل العملية، والنقل يُتخطّى إن سبقنا غيرنا)."""
    global _TOKEN
    if _TOKEN is None:
        with _KLOCK:
            if _TOKEN is None:
                if not os.path.exists(TOKEN_FILE):
                    tmp = f"{TOKEN_FILE}.{os.getpid()}.{secrets.token_hex(4)}.new"
                    _create_private(tmp, secrets.token_urlsafe(24).encode("ascii"))
                    try:
                        # نقل لا يطغى: rename في Windows وlink في غيره يفشلان إن سبقنا منشئٌ آخر، فنقرأ رمزه هو
                        (os.rename if os.name == "nt" else os.link)(tmp, TOKEN_FILE)
                    except FileExistsError:
                        pass
                    finally:
                        if os.path.exists(tmp):
                            os.remove(tmp)
                with open(TOKEN_FILE, encoding="utf-8") as f:
                    _TOKEN = f.read().strip()
    return _TOKEN


def token_ok(value):
    """مقارنة بزمن ثابت؛ الطرفان مرمَّزان حتى لا ترفع ترويسة غير ASCII استثناءً. الفارغ مرفوض دائمًا."""
    return bool(value) and hmac.compare_digest(value.encode("utf-8"), token().encode("utf-8"))


def read_token():
    """رمز القراءة من ‎.token.read‎ أو "" إن لم يوجد. لا يُنشأ هنا أبدًا: ينشئه المثبّت المحمي وحده.

    في النشر المحمي (deploy_protected.ps1) لا يقرأ ‎.token‎ إلا المسؤولون، فيبقى هذا الرمز للبرامج العادية
    (جلسات الفحص والسكربتات) ويقبله الخادم في طلبات GET القرائية وحدها، لا في أي فعل يغيّر الحالة."""
    global _READ_TOKEN
    if _READ_TOKEN is None:
        try:
            with open(READ_TOKEN_FILE, encoding="utf-8") as f:
                _READ_TOKEN = f.read().strip()
        except OSError:
            _READ_TOKEN = ""
    return _READ_TOKEN


def read_token_ok(value):
    """رمز القراءة أو الرمز الكامل؛ رمز قراءة فارغ أو مطابق للكامل لا يُقبل بوصفه رمز قراءة."""
    if token_ok(value):
        return True
    r = read_token()
    return bool(value) and bool(r) and r != token() and hmac.compare_digest(value.encode("utf-8"), r.encode("utf-8"))


def _key(value):
    return hashlib.sha256(value.encode("utf-8")).digest()


def create():
    now = time.time()
    with _SLOCK:
        for key in [key for key, exp in _SESSIONS.items() if exp <= now]:
            del _SESSIONS[key]
        if len(_SESSIONS) >= MAX_SESSIONS:
            return None
        value = secrets.token_urlsafe(32)
        _SESSIONS[_key(value)] = now + SESSION_TTL
        return value


def valid(value):
    if not value or len(value) > 128:
        return False
    key = _key(value)
    with _SLOCK:
        exp = _SESSIONS.get(key, 0)
        if exp <= time.time():
            _SESSIONS.pop(key, None)
            return False
        return True


def revoke(value):
    if not value:
        return
    with _SLOCK:
        _SESSIONS.pop(_key(value), None)


def cookie(session):
    return f"{COOKIE}={session}; Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL}"


def logout_cookie():
    return f"{COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"


def read_cookie(header, name=COOKIE):
    for part in (header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v
    return ""


def issue_ticket():
    t = secrets.token_urlsafe(24)
    with _TLOCK:
        now = time.time()
        for k in [k for k, exp in _TICKETS.items() if exp < now]:
            del _TICKETS[k]
        if len(_TICKETS) >= MAX_TICKETS:
            del _TICKETS[next(iter(_TICKETS))]
        _TICKETS[t] = now + TICKET_TTL
    return t


def use_ticket(t):
    with _TLOCK:
        exp = _TICKETS.pop(t, None)
    return bool(exp and exp >= time.time())
