"""قراءة سجل أحداث ويندوز مباشرةً (wevtapi) بلا تشغيل wevtutil: قراءة فقط وبصلاحية المستخدم.

portwatch كان يشغّل wevtutil كل دقيقتين (720 عملية يوميًا)، وحين يضيق الالتزام يتأخر بدء العملية فوق 30 ث وتفشل المهمة
(4 مرات من 06/12 إلى 13/12/2026). نص XML هنا هو نفسه الذي يطبعه wevtutil ‏/f:xml."""
import ctypes
import os
from ctypes import wintypes

_CHANNEL, _REVERSE = 0x1, 0x200   # EvtQueryChannelPath، EvtQueryReverseDirection (الأحدث أولًا)
_XML = 1                          # EvtRenderEventXml
_NO_MORE_ITEMS, _SMALL = 259, 122
_BATCH = 16


def _api():
    a = ctypes.WinDLL("wevtapi", use_last_error=True)
    H, D, PD = ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
    a.EvtQuery.argtypes, a.EvtQuery.restype = [H, wintypes.LPCWSTR, wintypes.LPCWSTR, D], H
    a.EvtNext.argtypes, a.EvtNext.restype = [H, D, ctypes.POINTER(H), D, D, PD], wintypes.BOOL
    a.EvtRender.argtypes, a.EvtRender.restype = [H, H, D, D, ctypes.c_void_p, PD, PD], wintypes.BOOL
    a.EvtClose.argtypes, a.EvtClose.restype = [H], wintypes.BOOL
    return a


def _render(a, ev):
    used, props = wintypes.DWORD(0), wintypes.DWORD(0)
    if not a.EvtRender(None, ev, _XML, 0, None, ctypes.byref(used), ctypes.byref(props)) and ctypes.get_last_error() != _SMALL:
        raise ctypes.WinError(ctypes.get_last_error())
    buf = ctypes.create_string_buffer(used.value)
    if not a.EvtRender(None, ev, _XML, used.value, buf, ctypes.byref(used), ctypes.byref(props)):
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.raw[:used.value].decode("utf-16-le", "replace").rstrip("\0")


def query(channel, xpath, limit=100, timeout_s=20):
    """نص XML لأحدث limit حدثًا مطابقًا. يرمي OSError إن تعذّرت القراءة: فشلٌ لا يُقرأ «لا أحداث»."""
    if os.name != "nt":
        raise OSError("windows only")
    a = _api()
    q = a.EvtQuery(None, channel, xpath, _CHANNEL | _REVERSE)
    if not q:
        raise ctypes.WinError(ctypes.get_last_error())
    out = []
    try:
        while len(out) < limit:
            arr, got = (ctypes.c_void_p * _BATCH)(), wintypes.DWORD(0)
            if not a.EvtNext(q, min(_BATCH, limit - len(out)), arr, int(timeout_s * 1000), 0, ctypes.byref(got)):
                err = ctypes.get_last_error()
                if err == _NO_MORE_ITEMS:
                    break
                raise ctypes.WinError(err)
            evs = [arr[i] for i in range(got.value)]
            try:
                out += [_render(a, e) for e in evs]
            finally:
                for e in evs:
                    a.EvtClose(e)
    finally:
        a.EvtClose(q)
    return "\n".join(out)
