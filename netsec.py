"""صفحة «الواي فاي والشبكات» (الدفعة ج): فحص الأمان. قراءة فقط، بلا مسح نشط للشبكة ولا طلبات خارجية إلا بالزر.

    profiles()   الشبكات المحفوظة من WlanGetProfileList/WlanGetProfile: المصادقة والتشفير ووضع الاتصال وحدها. لا يُطلب
                 المفتاح نصًا صريحًا أبدًا (pdwFlags = NULL)، فالخادم المرتفع لا يرى كلمات المرور، ومادة المفتاح المشفّرة تُهمل.
    devices()    الأجهزة التي تخاطبها هذا الجهاز مؤخرًا على شبكته (جدول ARP في GetIpNetTable، سلبي: لا مسح للعناوين).
    listeners()  منافذ TCP المفتوحة لغير الجهاز نفسه (portwatch.native_rows) ومالكها.
    firewall()   حالة جدار ويندوز لكل ملف من السجل (سياسة المجموعة أولًا ثم المحلي)؛ جدران الطرف الثالث لا تُكشف.
    category()   تصنيف الشبكة الحالية في ويندوز (عامة/خاصة) من NetworkList.
    dns_check()  بالزر فقط: استعلامان لخادم DNS المحوّل يكشفان التلاعب: اسم عشوائي لا وجود له يجب ألا يعيد عنوانًا، و
                 one.one.one.one يجب أن يعيد 1.1.1.1 أو 1.0.0.1 (عنوان ثابت لا تغيّره الشبكات الموزّعة).
    findings()   الحكم (خالصة؛ تُختبر بلا شبكة).
"""
import ctypes
import ctypes.wintypes as W
import random
import re
import socket
import struct
import threading
import time
import winreg

import errlog
import netwatch

CACHE_S = 30
SYSTEM_PORTS = {135: "RPC", 139: "NetBIOS", 445: "مشاركة الملفات SMB", 5040: "خدمة الأجهزة المتصلة", 7680: "تحسين التسليم",
                5357: "اكتشاف الأجهزة WSD", 2869: "UPnP", 3389: "سطح المكتب البعيد"}
DB_PORTS = {5432: "PostgreSQL", 3306: "MySQL", 1433: "SQL Server", 6379: "Redis", 6380: "Redis", 27017: "MongoDB", 9200: "Elasticsearch", 11434: "Ollama", 1234: "LM Studio"}
FIXED_NAME = "one.one.one.one"
FIXED_IPS = {"1.1.1.1", "1.0.0.1"}


# ───────── الشبكات المحفوظة ─────────
class WLAN_PROFILE_INFO(ctypes.Structure):
    _fields_ = [("strProfileName", ctypes.c_wchar * 256), ("dwFlags", W.DWORD)]


class WLAN_PROFILE_INFO_LIST(ctypes.Structure):
    _fields_ = [("dwNumberOfItems", W.DWORD), ("dwIndex", W.DWORD), ("ProfileInfo", WLAN_PROFILE_INFO * 1)]


WEAK_AUTH = {"open", "shared", "WPA", "WPAPSK"}
WEAK_ENC = {"WEP", "TKIP"}


def parse_profile(xml):
    """نص XML ملف الشبكة ← الحقول الثلاثة فقط (خالصة). أي مادة مفتاح تُهمل ولا تُقرأ."""
    def tag(name):
        m = re.search(rf"<{name}>([^<]*)</{name}>", xml or "")
        return m.group(1).strip() if m else None
    auth, enc, mode = tag("authentication"), tag("encryption"), tag("connectionMode")
    is_open = auth == "open" and enc in (None, "none")
    weak = is_open or auth in WEAK_AUTH or enc in WEAK_ENC
    return {"auth": auth, "enc": enc, "auto": mode == "auto", "open": is_open, "weak": weak}


def profiles():
    with netwatch._wlan_lock:
        dll, h = netwatch._wlan_handle()
        if not dll:
            return None
        import netscan
        g, _ = netscan._iface(dll, h)
        if g is None:
            return None
        lst = ctypes.c_void_p()
        if dll.WlanGetProfileList(h, ctypes.byref(g), None, ctypes.byref(lst)) != 0 or not lst.value:
            return None
        try:
            hdr = WLAN_PROFILE_INFO_LIST.from_address(lst.value)
            base = lst.value + WLAN_PROFILE_INFO_LIST.ProfileInfo.offset
            names = [WLAN_PROFILE_INFO.from_address(base + i * ctypes.sizeof(WLAN_PROFILE_INFO)).strProfileName for i in range(hdr.dwNumberOfItems)]
        finally:
            dll.WlanFreeMemory(lst)
        out = []
        for n in names:
            xml = ctypes.c_wchar_p()
            # pdwFlags = NULL: المفتاح يبقى محميًا؛ لا WLAN_PROFILE_GET_PLAINTEXT_KEY أبدًا
            if dll.WlanGetProfile(h, ctypes.byref(g), n, None, ctypes.byref(xml), None, None) != 0 or not xml.value:
                continue
            try:
                out.append(dict(parse_profile(xml.value), name=n))
            finally:
                dll.WlanFreeMemory(xml)
        return out


# ───────── الأجهزة على الشبكة (ARP) ─────────
class MIB_IPNETROW(ctypes.Structure):
    _fields_ = [("dwIndex", W.DWORD), ("dwPhysAddrLen", W.DWORD), ("bPhysAddr", ctypes.c_ubyte * 8),
                ("dwAddr", W.DWORD), ("dwType", W.DWORD)]


def arp_rows():
    fn = ctypes.windll.iphlpapi.GetIpNetTable
    size = ctypes.c_ulong(0)
    fn(None, ctypes.byref(size), False)
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value + 32 * ctypes.sizeof(MIB_IPNETROW))
        size = ctypes.c_ulong(len(buf))
        rc = fn(buf, ctypes.byref(size), True)
        if rc == 0:
            break
        if rc != 122:
            return []
    else:
        return []
    n = ctypes.c_ulong.from_buffer(buf).value
    rows, off = [], ctypes.sizeof(ctypes.c_ulong)
    for i in range(n):
        r = MIB_IPNETROW.from_buffer_copy(buf.raw[off + i * ctypes.sizeof(MIB_IPNETROW):off + (i + 1) * ctypes.sizeof(MIB_IPNETROW)])
        rows.append((int(r.dwIndex), socket.inet_ntoa(struct.pack("<L", r.dwAddr)),
                     "-".join(f"{b:02X}" for b in r.bPhysAddr[:r.dwPhysAddrLen]), int(r.dwType)))
    return rows


def devices(rows, index, gw, me):
    """صفوف ARP ← أجهزة المحوّل الأساسي (خالصة): ديناميكية أو ثابتة، بلا بث ولا تعدد بث ولا عنوان فارغ."""
    out = []
    for idx, ip, mac, typ in rows:
        if idx != index or typ not in (3, 4) or not mac or mac in ("00-00-00-00-00-00", "FF-FF-FF-FF-FF-FF"):
            continue
        first = int(ip.split(".")[0])
        if 224 <= first <= 239 or ip.endswith(".255") or mac.startswith("01-00-5E"):
            continue
        out.append({"ip": ip, "mac": mac, "gateway": ip == gw, "me": ip in me, "random": bool(int(mac[:2], 16) & 2),
                    "static": typ == 4})
    return sorted(out, key=lambda d: tuple(int(x) for x in d["ip"].split(".")))


# ───────── المنافذ المفتوحة ─────────
_names = {}


def proc_name(pid):
    if pid in (0, 4):
        return "System"
    if pid in _names:
        return _names[pid]
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = W.HANDLE
    h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    name = None
    if h:
        try:
            buf, n = ctypes.create_unicode_buffer(520), W.DWORD(520)
            if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                name = buf.value.rsplit("\\", 1)[-1]
        finally:
            k.CloseHandle(h)
    _names[pid] = name
    return name


def listeners(rows, namer=proc_name):
    """صفوف portwatch ← منافذ TCP المستمعة لغير loopback، منفذ واحد لكل (منفذ، عملية)."""
    seen, out = set(), []
    for proto, local, _remote, st, pid in rows:
        if proto != "TCP" or st != "LISTENING":
            continue
        host, _, port = local.rpartition(":")
        if host in ("127.0.0.1", "[::1]") or host.startswith("127."):
            continue
        port = int(port)
        if (port, pid) in seen:
            continue
        seen.add((port, pid))
        out.append({"port": port, "pid": pid, "proc": namer(pid), "all": host in ("0.0.0.0", "[::]"),
                    "system": port in SYSTEM_PORTS or 49664 <= port <= 49700, "label": SYSTEM_PORTS.get(port) or DB_PORTS.get(port),
                    "db": port in DB_PORTS})
    return sorted(out, key=lambda x: (x["system"], x["port"]))


# ───────── الجدار الناري وتصنيف الشبكة ─────────
FW_KEYS = {"domain": "DomainProfile", "private": "StandardProfile", "public": "PublicProfile"}
FW_POLICY = {"domain": "DomainProfile", "private": "PrivateProfile", "public": "PublicProfile"}


def _reg(root, path, name):
    try:
        with winreg.OpenKey(root, path) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def firewall():
    out = {}
    for p, key in FW_KEYS.items():
        pol = _reg(winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Policies\Microsoft\WindowsFirewall\{FW_POLICY[p]}", "EnableFirewall")
        loc = _reg(winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\{key}", "EnableFirewall")
        v = pol if pol is not None else loc
        out[p] = None if v is None else bool(v)
    return out


CATEGORY = {0: "public", 1: "private", 2: "domain"}


def _systime(b):
    """DateLastConnected (SYSTEMTIME ثنائي) ← صف قابل للمقارنة."""
    if not isinstance(b, (bytes, bytearray)) or len(b) < 14:
        return (0,)
    y, mo, _dow, d, h, mi, sec = struct.unpack("<7H", bytes(b[:14]))
    return (y, mo, d, h, mi, sec)


def pick_category(hits, name):
    """[(ProfileName, Category, DateLastConnected)] ← تصنيف الملف الحالي (خالصة). ويندوز ينشئ «اسم 2» و«اسم 3» للشبكة
    نفسها، فالمطابق الأحدث اتصالًا هو الحالي لا المطابق حرفيًا."""
    m = [h for h in hits if h[0] == name or (h[0] and re.fullmatch(re.escape(name) + r" \d+", h[0]))]
    if not m:
        return None
    return CATEGORY.get(max(m, key=lambda h: _systime(h[2]))[1])


def category(name):
    """تصنيف ملف الشبكة الحالية من NetworkList (قراءته تحتاج المسؤول، والخلفية مسؤول)."""
    if not name:
        return None
    base = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Profiles"
    hits = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                path = base + "\\" + sub
                hits.append(tuple(_reg(winreg.HKEY_LOCAL_MACHINE, path, v) for v in ("ProfileName", "Category", "DateLastConnected")))
    except OSError:
        return None
    return pick_category(hits, name)


# ───────── فحص تلاعب DNS ─────────
def parse_a(resp, qid):
    """(rcode، [عناوين IPv4]) من ردّ DNS، أو None إن لم يكن ردًا على استعلامنا. يتحمّل ضغط الأسماء ولا يقرأ خارج الحدود."""
    if len(resp) < 12:
        return None
    rid, flags, qd, an = struct.unpack(">HHHH", resp[:8])
    if rid != qid or not flags & 0x8000:
        return None
    o = 12

    def skip_name(o):
        while o < len(resp):
            ln = resp[o]
            if ln & 0xC0 == 0xC0:
                return o + 2
            if ln == 0:
                return o + 1
            o += 1 + ln
        raise ValueError("truncated")
    ips = []
    try:
        for _ in range(qd):
            o = skip_name(o) + 4
        for _ in range(an):
            o = skip_name(o)
            typ, _cls, _ttl, rdl = struct.unpack(">HHIH", resp[o:o + 10])
            o += 10
            if typ == 1 and rdl == 4 and o + 4 <= len(resp):
                ips.append(socket.inet_ntoa(resp[o:o + 4]))
            o += rdl
    except (ValueError, struct.error):
        pass
    return flags & 0xF, ips


def query_a(server, name, timeout=2.0):
    qid = random.randint(1, 0xFFFF)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.sendto(netwatch.dns_packet(name, qid), (server, 53))
        deadline = time.time() + timeout
        while time.time() < deadline:
            resp, _ = s.recvfrom(1500)
            r = parse_a(resp, qid)
            if r is not None:
                return r
    except OSError:
        return None
    finally:
        s.close()
    return None


def dns_check(server):
    if not server:
        return None
    junk = f"mw-{random.getrandbits(40):010x}.example.com"
    r1, r2 = query_a(server, junk), query_a(server, FIXED_NAME)
    return judge_dns(server, r1, r2)


def judge_dns(server, junk, fixed):
    """الحكم من ردَّي الاستعلامين (خالصة). junk/fixed = (rcode, ips) أو None (لا ردّ)."""
    if junk is None and fixed is None:
        return {"server": server, "state": "none", "text": "خادم DNS لم يُجب على الاستعلامين."}
    if junk is not None and junk[1]:
        return {"server": server, "state": "bad", "text": f"خادم DNS يعيد عنوانًا ({junk[1][0]}) لاسم لا وجود له: يعيد توجيه الأخطاء إلى صفحة إعلانات أو بحث، وهذا تلاعب."}
    if fixed is not None and fixed[1] and not set(fixed[1]) <= FIXED_IPS:
        return {"server": server, "state": "bad", "text": "{} يُحلّ إلى {} بدل 1.1.1.1: خادم DNS يغيّر الإجابات.".format(FIXED_NAME, ", ".join(fixed[1][:2]))}
    if fixed is not None and not fixed[1]:
        return {"server": server, "state": "warn", "text": f"{FIXED_NAME} لم يُحلّ: قد يحجب خادم DNS أسماء خوادم DNS العامة."}
    return {"server": server, "state": "ok", "text": "خادم DNS يجيب بصدق: لا عنوان لاسم غير موجود، والعنوان الثابت صحيح."}


# ───────── الحكم ─────────
def findings(prof, devs, lis, fw, cat, dns, wifi):
    """[(lvl, نص)] مرتّبة بالأهمية."""
    out = []
    if wifi and wifi.get("weak"):
        out.append(("bad", "الشبكة المتصلة الآن بتشفير ضعيف أو بلا تشفير ({}).".format(wifi.get("auth"))))
    if dns and dns.get("state") == "bad":
        out.append(("bad", dns["text"]))
    off = [p for p, v in (fw or {}).items() if v is False]
    if off:
        names = {"domain": "النطاق", "private": "الخاصة", "public": "العامة"}
        out.append(("bad" if "public" in off else "warn", "جدار ويندوز معطّل لملف الشبكات {} (إلا إن كان جدار آخر يعمل).".format("، ".join(names[p] for p in off))))
    smb = [x for x in (lis or []) if x["port"] in (139, 445)]
    rdp = [x for x in (lis or []) if x["port"] == 3389]
    if cat == "private" and wifi and wifi.get("weak"):
        out.append(("warn", "الشبكة مصنّفة «خاصة» وتشفيرها ضعيف: اجعلها «عامة» ليغلق ويندوز المشاركة عليها."))
    if rdp:
        out.append(("warn", "سطح المكتب البعيد يستمع على المنفذ 3389: أغلقه إن لم تستعمله."))
    if smb and cat == "public":
        out.append(("info", "مشاركة الملفات (SMB) تستمع والشبكة «عامة»: الجدار يحجبها عن الآخرين ما دام مفعّلًا."))
    auto_weak = [p for p in (prof or []) if p["weak"] and p["auto"]]
    weak = [p for p in (prof or []) if p["weak"]]
    if auto_weak:
        out.append(("warn", f"شبكات محفوظة ضعيفة أو مفتوحة يتصل بها الجهاز تلقائيًا ({len(auto_weak)}): أي جهاز ينتحل اسمها يلتقط اتصالك. احذفها أو اجعلها يدوية."))
    elif weak:
        out.append(("info", f"شبكات محفوظة ضعيفة أو مفتوحة اتصالها يدوي ({len(weak)})."))
    dbs = [x for x in (lis or []) if x.get("db") and x["all"]]
    if dbs:
        names = "، ".join(sorted({x["label"] for x in dbs}))
        out.append(("warn", f"خدمات تستمع لكل الشبكة لا للجهاز وحده: {names}. الجدار يحجبها إن لم تُفتح لها قاعدة، والأسلم ربطها بـ 127.0.0.1."))
    other = [x for x in (lis or []) if not x["system"] and not x.get("db")]
    if other:
        out.append(("info", f"منافذ تفتحها برامج لكل الشبكة ({len(other)}): راجع القائمة، وأغلق ما لا تحتاجه."))
    if not [x for x in out if x[0] in ("bad", "warn")]:
        out.insert(0, ("ok", "لا ثغرة لافتة في إعدادات الشبكة."))
    rank = {"bad": 0, "warn": 1, "info": 2, "ok": 3}
    return sorted(out, key=lambda x: rank[x[0]])


# ───────── الحالة والمسارات ─────────
ROUTES = ("/api/net-sec",)
_lock = threading.Lock()
_cache = {"t": 0.0, "v": None}
DNS = {"running": False, "ts": None, "result": None}
_last = {"t": 0.0}
COOLDOWN_S = 20


def gather():
    w = netwatch.wifi()
    pa = netwatch.primary(netwatch.adapters())
    _names.clear()   # مراجعة 07/12 البند 24: أرقام العمليات يُعاد استعمالها؛ الاسم المخزَّن من فحص سابق قد يكون لعملية ماتت
    try:
        import portwatch
        lis = listeners(portwatch.native_rows())
    except Exception:  # noqa: BLE001 — فشل جدول المنافذ لا يمنع بقية الفحص
        errlog.swallowed()
        lis = None
    try:
        devs = devices(arp_rows(), pa["index"], (pa["gateway"] or [None])[0], set(pa["ipv4"])) if pa else []
    except Exception:  # noqa: BLE001
        errlog.swallowed()
        devs = None
    try:
        prof = profiles()
    except Exception:  # noqa: BLE001
        errlog.swallowed()
        prof = None
    return {"wifi": w, "profiles": prof, "devices": devs, "listeners": lis, "firewall": firewall(),
            "category": category((w or {}).get("profile") or (w or {}).get("ssid")), "dnsServer": (pa or {}).get("dns", [None])[0] if pa and pa["dns"] else None}


def view():
    now = time.time()
    with _lock:
        cached = _cache["v"] if 0 <= now - _cache["t"] < CACHE_S else None   # مراجعة 07/12 البند 14: ختم في المستقبل (رجوع الساعة) يُعدّ منتهيًا
    if cached is None:
        cached = gather()
        with _lock:
            _cache.update(t=now, v=cached)
    with _lock:
        d = dict(DNS)
    w = cached["wifi"]
    f = findings(cached["profiles"], cached["devices"], cached["listeners"], cached["firewall"], cached["category"], d["result"], w)
    return {"ts": int(_cache["t"]), "profiles": cached["profiles"], "devices": cached["devices"], "listeners": cached["listeners"],
            "firewall": cached["firewall"], "category": cached["category"], "dnsServer": cached["dnsServer"], "dns": d,
            "findings": [{"lvl": a, "text": b} for a, b in f]}


def _run_dns(server):
    try:
        r = dns_check(server)
    except Exception as e:  # noqa: BLE001
        errlog.swallowed()
        r = {"server": server, "state": "none", "text": f"تعذّر الفحص: {str(e)[:120]}"}
    with _lock:
        DNS.update(running=False, ts=int(time.time()), result=r)


def post(route, body, invalidate=lambda: None):
    """POST /api/net-sec: فحص تلاعب DNS (استعلامان لخادم المحوّل)، بفاصل COOLDOWN_S."""
    if route != "/api/net-sec":
        return None
    pa = netwatch.primary(netwatch.adapters())
    server = pa["dns"][0] if pa and pa["dns"] else None
    if not server:
        return 409, {"error": "no dns server"}
    with _lock:
        if DNS["running"]:
            return 409, {"error": "net sec already running"}
        if 0 <= time.time() - _last["t"] < COOLDOWN_S:
            return 429, {"error": "net scan cooldown"}
        DNS["running"] = True
        _last["t"] = time.time()
    threading.Thread(target=_run_dns, args=(server,), daemon=True).start()
    return 200, {"ok": True}
