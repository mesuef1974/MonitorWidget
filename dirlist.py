"""سرد المجلد دفعة واحدة مع الحجم المخصَّص على القرص وهوية كل ملف، بلا فتح للملفات (GetFileInformationByHandleEx).

المسح الكبير كان يفتح كل ملف مرتين: os.stat لكشف الوصلات الصلبة وGetCompressedFileSizeW للحجم الفعلي، فبلغ 16-26 دقيقة يوميًا
(11-17/12/2026). فهرس المجلد يعطي الاثنين. لكن حجمه المخصَّص قد يكون قديمًا للوصلات الصلبة وصفرًا للمضغوط بـ WOF، فمن يستعمله
يسأل عن الملف نفسه حين يقلّ المخصَّص عن الحجم (space._size)."""
import ctypes
import os
import struct
from ctypes import wintypes

_HEAD = struct.Struct("<II6qIII")   # NextEntryOffset, FileIndex, 4 أوقات، EndOfFile، AllocationSize، Attributes، NameLength، EaSize
_ID_AT, _NAME_AT = 96, 104          # FILE_ID_BOTH_DIR_INFO: FileId ثم FileName
_RESTART, _NEXT = 11, 10            # FileIdBothDirectoryRestartInfo / FileIdBothDirectoryInfo
_NO_MORE_FILES = 18
BUF_BYTES = 256 * 1024
DIRECTORY, REPARSE = 0x10, 0x400
_LINKS = (0xA000000C, 0xA0000003)   # SYMLINK وMOUNT_POINT؛ وسم إعادة التوجيه يأتي في حقل EaSize


def decode(raw):
    """بايتات دفعة ← (الاسم، السمات، الحجم، المخصَّص، الهوية، رابط؟). دالة نقية تُختبر ببايتات مصنوعة."""
    at = 0
    while True:
        nxt, _, _, _, _, _, size, alloc, attr, nlen, tag = _HEAD.unpack_from(raw, at)
        name = raw[at + _NAME_AT:at + _NAME_AT + nlen].decode("utf-16-le", "surrogatepass")
        if name not in (".", ".."):
            yield name, attr, size, alloc, struct.unpack_from("<Q", raw, at + _ID_AT)[0], bool(attr & REPARSE) and tag in _LINKS
        if not nxt:
            return
        at += nxt


def _long(path):
    """بادئة المسارات الطويلة للمسار المطلق؛ ومسار الشبكة والمسبوق أصلًا كما هما."""
    p = os.path.abspath(path)
    return p if p.startswith("\\\\") else "\\\\?\\" + p


def _api():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k.CreateFileW.restype = wintypes.HANDLE
    k.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


_k = _api() if os.name == "nt" else None


def entries(path):
    """قائمة مداخل المجلد كما في decode. يرمي OSError برمز ويندوز (وPermissionError للممنوع) كما يفعل os.scandir."""
    if _k is None:
        raise OSError("windows only")
    h = _k.CreateFileW(_long(path), 1, 7, None, 3, 0x02000000, None)   # FILE_LIST_DIRECTORY، مشاركة كاملة، OPEN_EXISTING، BACKUP_SEMANTICS
    if h == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buf, out, cls = ctypes.create_string_buffer(BUF_BYTES), [], _RESTART
        while _k.GetFileInformationByHandleEx(h, cls, buf, BUF_BYTES):
            out.extend(decode(buf.raw))
            cls = _NEXT
        err = ctypes.get_last_error()
        if err != _NO_MORE_FILES:
            raise ctypes.WinError(err)
        return out
    finally:
        _k.CloseHandle(h)
