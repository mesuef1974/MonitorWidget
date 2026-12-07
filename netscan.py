"""صفحة «الواي فاي والشبكات» (الدفعة ج): مسح المحيط وطيف القنوات وازدحامها.

قراءة فقط، أصلية عبر wlanapi بلا عمليات خارجية:
    WlanScan                  يطلب من البطاقة مسحًا جديدًا (بالزر فقط، بفاصل COOLDOWN_S): المسح يُخرج الراديو عن قناته
                              ثوانيَ فيرفع ping الراوتر، فلا يُطلق من المجدول ولا من GET.
    WlanGetNetworkBssList     كل المحطات التي رأتها البطاقة (من ذاكرة ويندوز)، وعناصر المعلومات (IE) في إشاراتها.
الإشارات بيانات يرسلها أي جهاز قريب: محلّل العناصر يتحمّل الأطوال المبتورة ولا يقرأ خارج الحدود.

مركز المنحنى وعرضه من عناصر التشغيل (HT 61، VHT 192، HE 255/36 لـ 6 GHz) لا من ulChCenterFrequency (تردد القناة الأساسية
فقط)؛ وإلا رُسمت شبكات 80 MHz في غير مكانها. المحطات الافتراضية للراديو الواحد (BSSID يختلف في بايت أو بت واحد بالقناة
والعرض نفسيهما) تُجمع في شبكة واحدة، وراديو الراوتر المتصل لا يُحسب تداخلًا على قناته.

الازدحام: مجموع القدرة الخطية (mW) للشبكات الأخرى مرجّحًا بنسبة التداخل الطيفي مع القناة المرشّحة، ثم يعاد إلى dBm؛ لا عدّ
للشبكات ولا جمع لقيم dBm. الاقتراح داخل نطاق الاتصال وحده، وبعرض الاتصال نفسه، ويوسم DFS، ويقال إنه «ما رأته البطاقة».

الأسماء (SSID وBSSID) في الذاكرة فقط: لا صفوف في قاعدة البيانات ولا تُرسل إلى النموذج المحلي.
"""
import ctypes
import ctypes.wintypes as W
import math
import threading
import time

import errlog
import netwatch

COOLDOWN_S = 20
SCAN_WAIT_S = 4.5
MAX_AGE_S = 300           # محطة لم تُرَ إشارتها منذ خمس دقائق تُسقط (ذاكرة ويندوز تحتفظ بها أحيانًا)
ERROR_ACCESS_DENIED = 5
SUGGEST_GAIN_DB = 6       # لا يُقترح تغيير القناة إلا إن كانت البديلة أهدأ بـ 6 dB فأكثر (ربع القدرة)
QUIET_DBM = -85           # تداخل دون هذا لا يُعدّ ازدحامًا


# ───────── القنوات والترددات ─────────
def band_base(band):
    return {"2.4 GHz": 2407, "5 GHz": 5000, "6 GHz": 5950}[band]


def chan_of(freq_mhz):
    """(النطاق، رقم القناة) من التردد المركزي للقناة الأساسية."""
    if not freq_mhz:
        return None, None
    f = round(freq_mhz)
    if f == 2484:
        return "2.4 GHz", 14
    if 2400 <= f < 2500:
        return "2.4 GHz", (f - 2407) // 5
    if 4900 <= f < 5925:
        return "5 GHz", (f - 5000) // 5
    if 5925 <= f <= 7125:
        return "6 GHz", (f - 5950) // 5
    return None, None


def mhz_of(band, ch):
    if band == "2.4 GHz" and ch == 14:
        return 2484
    return band_base(band) + 5 * ch


def is_dfs(band, center, width):
    """القنوات 52-144 في 5 GHz تتطلب كشف الرادار: قد يُطفئها الراوتر فجأة دقيقة كاملة."""
    if band != "5 GHz":
        return False
    half = width // 10 - 2                    # مراكز قنوات 20 MHz داخل الكتلة: 42 بعرض 80 ← 36..48
    return center + half >= 52 and center - half <= 144


# ───────── عناصر المعلومات (IE) ─────────
def walk_ies(raw):
    """[(المعرّف، المعرّف الممتد أو None، المتن)] بلا قراءة خارج الحدود: عنصر مبتور يُوقف المشي."""
    out, i, n = [], 0, len(raw or b"")
    while i + 2 <= n:
        t, ln = raw[i], raw[i + 1]
        if i + 2 + ln > n:
            break
        body = bytes(raw[i + 2:i + 2 + ln])
        if t == 255:
            if ln:
                out.append((255, body[0], body[1:]))
        else:
            out.append((t, None, body))
        i += 2 + ln
    return out


_AKM = {1: "ent", 3: "ent", 5: "ent", 2: "psk", 4: "psk", 6: "psk", 8: "sae", 9: "sae", 24: "sae", 25: "sae",
        11: "ent3", 12: "ent3", 13: "ent3", 18: "owe"}
OUI_IEEE = b"\x00\x0f\xac"


def _rsn(body):
    """(أنواع المصادقة، الشفرات الثنائية) من عنصر RSN؛ مجموعتان فارغتان إن كان مبتورًا."""
    akms, ciphers = set(), set()
    try:
        o = 2 + 4                                       # الإصدار + شفرة المجموعة
        cnt = int.from_bytes(body[o:o + 2], "little"); o += 2
        for k in range(cnt):
            s = body[o + 4 * k:o + 4 * k + 4]
            if len(s) == 4 and s[:3] == OUI_IEEE:
                ciphers.add(s[3])
        o += 4 * cnt
        cnt = int.from_bytes(body[o:o + 2], "little"); o += 2
        for k in range(cnt):
            s = body[o + 4 * k:o + 4 * k + 4]
            if len(s) == 4 and s[:3] == OUI_IEEE:
                akms.add(_AKM.get(s[3], "other"))
    except (IndexError, ValueError):
        pass
    return akms, ciphers


def security_of(ies, privacy):
    """(الوصف، ضعيفة؟) من RSN أو WPA القديم أو بت الخصوصية."""
    rsn = next((b for t, _x, b in ies if t == 48), None)
    if rsn is not None:
        akms, ciphers = _rsn(rsn)
        tkip_only = ciphers and ciphers <= {2}
        if "owe" in akms:
            return "OWE", False
        if "sae" in akms and "psk" in akms:
            label = "WPA2/WPA3-Personal"
        elif "sae" in akms:
            label = "WPA3-Personal"
        elif "ent3" in akms:
            label = "WPA3-Enterprise"
        elif "ent" in akms:
            label = "WPA2-Enterprise"
        else:
            label = "WPA2-Personal"
        return (label + " (TKIP)", True) if tkip_only else (label, False)
    if any(t == 221 and b[:4] == b"\x00\x50\xf2\x01" for t, _x, b in ies):
        return "WPA", True
    if privacy:
        return "WEP", True
    return "مفتوحة", True


def geometry(band, primary, ies):
    """(مركز القناة، العرض MHz) من عناصر التشغيل؛ الافتراضي 20 MHz على القناة الأساسية."""
    center, width = primary, 20
    for t, x, b in ies:
        if t == 61 and len(b) >= 2 and band != "6 GHz":
            off, any_w = b[1] & 3, b[1] & 4
            if any_w and off in (1, 3):
                center, width = primary + (2 if off == 1 else -2), 40
    if band == "5 GHz":
        for t, x, b in ies:
            if t == 192 and len(b) >= 3 and b[0] == 1 and b[1]:
                s0, s1 = b[1], b[2]
                if s1 and abs(s1 - s0) == 8:
                    center, width = s1, 160
                else:
                    center, width = s0, 80
    if band == "6 GHz":
        for t, x, b in ies:
            if t == 255 and x == 36 and len(b) >= 6:
                params = int.from_bytes(b[0:3], "little")
                o = 3 + 1 + 2 + (3 if params & (1 << 14) else 0) + (1 if params & (1 << 15) else 0)
                if params & (1 << 17) and len(b) >= o + 4:
                    w = {0: 20, 1: 40, 2: 80, 3: 160}[b[o + 1] & 3]
                    s0, s1 = b[o + 2], b[o + 3]
                    center, width = (s1 if w == 160 and s1 else s0) or primary, w
    return center, width


# ───────── قراءة المحطات ─────────
def _filetime_now():
    ft = W.FILETIME()
    ctypes.windll.kernel32.GetSystemTimeAsFileTime(ctypes.byref(ft))
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


def _iface(dll, h):
    """(GUID أول بطاقة واي فاي، متصلة؟) مع تفضيل المتصلة."""
    lst = ctypes.c_void_p()
    if dll.WlanEnumInterfaces(h, None, ctypes.byref(lst)) != 0 or not lst.value:
        return None, False
    try:
        hdr = netwatch.WLAN_INTERFACE_INFO_LIST.from_address(lst.value)
        base = lst.value + netwatch.WLAN_INTERFACE_INFO_LIST.InterfaceInfo.offset
        sz = ctypes.sizeof(netwatch.WLAN_INTERFACE_INFO)
        infos = [netwatch.WLAN_INTERFACE_INFO.from_buffer_copy(ctypes.string_at(base + i * sz, sz)) for i in range(hdr.dwNumberOfItems)]
    finally:
        dll.WlanFreeMemory(lst)
    if not infos:
        return None, False
    best = next((x for x in infos if x.isState == 1), infos[0])
    return netwatch.GUID.from_buffer_copy(best.InterfaceGuid), best.isState == 1


def trigger_scan():
    """يطلب مسحًا جديدًا. (رمز الخطأ أو 0، وجود بطاقة)."""
    with netwatch._wlan_lock:
        dll, h = netwatch._wlan_handle()
        if not dll:
            return None, False
        g, _ = _iface(dll, h)
        if g is None:
            return None, False
        return dll.WlanScan(h, ctypes.byref(g), None, None, None), True


def raw_bss():
    """(الحالة، [مدخلات خام]): الحالة ok أو nowifi أو location (رفض الوصول: إذن الموقع في ويندوز 11) أو error."""
    with netwatch._wlan_lock:
        dll, h = netwatch._wlan_handle()
        if not dll:
            return "nowifi", []
        g, _ = _iface(dll, h)
        if g is None:
            return "nowifi", []
        lst = ctypes.c_void_p()
        rc = dll.WlanGetNetworkBssList(h, ctypes.byref(g), None, 0, False, None, ctypes.byref(lst))
        if rc == ERROR_ACCESS_DENIED:
            return "location", []
        if rc != 0 or not lst.value:
            return "error", []
        try:
            hdr = netwatch.WLAN_BSS_LIST.from_address(lst.value)
            total, sz = int(hdr.dwTotalSize), ctypes.sizeof(netwatch.WLAN_BSS_ENTRY)
            off0 = netwatch.WLAN_BSS_LIST.wlanBssEntries.offset
            now_ft, out = _filetime_now(), []
            for i in range(hdr.dwNumberOfItems):
                eo = off0 + i * sz
                if eo + sz > total:
                    break
                e = netwatch.WLAN_BSS_ENTRY.from_buffer_copy(ctypes.string_at(lst.value + eo, sz))
                ie = b""
                if e.ulIeSize and eo + e.ulIeOffset + e.ulIeSize <= total:
                    ie = ctypes.string_at(lst.value + eo + e.ulIeOffset, e.ulIeSize)
                age = (now_ft - e.ullHostTimestamp) / 1e7 if e.ullHostTimestamp else None
                out.append({"ssid": bytes(e.dot11Ssid.ucSSID[:min(32, e.dot11Ssid.uSSIDLength)]).decode("utf-8", "replace"),
                            "bssid": bytes(e.dot11Bssid), "rssi": int(e.lRssi), "quality": int(e.uLinkQuality),
                            "freqMHz": e.ulChCenterFrequency / 1000, "phy": netwatch.PHY.get(e.dot11BssPhyType),
                            "privacy": bool(e.usCapabilityInformation & 0x10), "ie": ie, "age": age})
            return "ok", out
        finally:
            dll.WlanFreeMemory(lst)


def describe(e):
    """مدخل خام ← محطة موصوفة (خالصة؛ تُختبر ببايتات مصنوعة)."""
    band, primary = chan_of(e["freqMHz"])
    ies = walk_ies(e["ie"])
    center, width = geometry(band, primary, ies) if band else (primary, 20)
    sec, weak = security_of(ies, e["privacy"])
    return {"ssid": e["ssid"], "bssid": ":".join(f"{b:02x}" for b in e["bssid"]), "rssi": e["rssi"], "quality": e["quality"],
            "band": band, "channel": primary, "center": center, "width": width, "phy": e.get("phy"), "gen": netwatch.GEN.get(e.get("phy")),
            "security": sec, "weak": weak, "hidden": not e["ssid"], "age": round(e["age"]) if e.get("age") is not None else None,
            "dfs": is_dfs(band, center, width)}


def same_radio(a, b):
    """محطتان افتراضيتان للراديو نفسه: القناة والعرض نفسهما وBSSID يختلف في البايت الأول (بت الإدارة المحلية) أو الأخير وحده."""
    if (a["band"], a["center"], a["width"]) != (b["band"], b["center"], b["width"]):
        return False
    x, y = a["bssid"].split(":"), b["bssid"].split(":")
    return x[1:5] == y[1:5] and abs(a["rssi"] - b["rssi"]) <= 6


def group(stations, my_bssid=None):
    """جمع المحطات الافتراضية في شبكات (راديو واحد): الأقوى يمثّلها، وأسماؤها كلها في ssids."""
    groups = []
    for s in sorted(stations, key=lambda x: -x["rssi"]):
        g = next((g for g in groups if same_radio(g, s)), None)
        if g is None:
            g = dict(s, ssids=[s["ssid"]] if s["ssid"] else [], bssids=[s["bssid"]], mine=False)
            groups.append(g)
        else:
            g["bssids"].append(s["bssid"])
            if s["ssid"] and s["ssid"] not in g["ssids"]:
                g["ssids"].append(s["ssid"])
            if s["weak"] and not g["weak"]:
                g["weak"], g["security"] = True, s["security"]
        if my_bssid and s["bssid"] == my_bssid:
            g["mine"] = True
    for g in groups:
        g["hidden"] = not g["ssids"]
        g["ssid"] = g["ssids"][0] if g["ssids"] else ""
    return groups


# ───────── الازدحام والاقتراح ─────────
def span(band, center, width):
    m = mhz_of(band, center)
    w = 22 if band == "2.4 GHz" and width == 20 else width     # قنوات 2.4 بعرض طيفي 22 MHz فعليًا
    return m - w / 2, m + w / 2


def overlap(a, b):
    """نسبة طيف الشبكة a الواقعة في المدى b."""
    lo, hi = max(a[0], b[0]), min(a[1], b[1])
    return max(0.0, hi - lo) / (a[1] - a[0]) if a[1] > a[0] else 0.0


def interference(nets, band, center, width, exclude=()):
    """(dBm أو None، عدد الشبكات المتداخلة): مجموع القدرة الخطية للشبكات الأخرى مرجّحًا بنسبة التداخل."""
    target, mw, n = span(band, center, width), 0.0, 0
    for g in nets:
        if g["band"] != band or g in exclude:
            continue
        f = overlap(span(band, g["center"], g["width"]), target)
        if f > 0:
            mw += f * 10 ** (g["rssi"] / 10)
            n += 1
    return (round(10 * math.log10(mw), 1) if mw > 0 else None), n


# المراكز المرشّحة لكل (نطاق، عرض)؛ 5 GHz بلا DFS أولًا ثم DFS
CANDIDATES = {
    ("2.4 GHz", 20): [1, 6, 11], ("2.4 GHz", 40): [3, 11],
    ("5 GHz", 20): [36, 40, 44, 48, 149, 153, 157, 161, 165, 52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124, 128, 132, 136, 140, 144],
    ("5 GHz", 40): [38, 46, 151, 159, 54, 62, 102, 110, 118, 126, 134, 142],
    ("5 GHz", 80): [42, 155, 58, 106, 122, 138],
    ("5 GHz", 160): [50, 114],
}


def congestion(nets, mine):
    """تقدير قناة الاتصال الحالية والبدائل في نطاقها وبعرضها. None إن لم يكن هناك اتصال واي فاي."""
    if not mine or not mine.get("band"):
        return None
    band, width, center = mine["band"], mine["width"], mine["center"]
    mine_radio = [g for g in nets if g.get("mine") or (g["band"] == band and g["bssid"].split(":")[1:5] == mine["bssid"].split(":")[1:5])]
    cur_dbm, cur_n = interference(nets, band, center, width, exclude=mine_radio)
    cands = []
    for c in CANDIDATES.get((band, width), []):
        dbm, n = interference(nets, band, c, width, exclude=mine_radio)
        cands.append({"center": c, "dbm": dbm, "n": n, "dfs": is_dfs(band, c, width), "current": c == center})
    if not any(c["current"] for c in cands):
        cands.append({"center": center, "dbm": cur_dbm, "n": cur_n, "dfs": is_dfs(band, center, width), "current": True})
    lvl = lambda d: -200 if d is None else d
    plain = sorted((c for c in cands if not c["dfs"]), key=lambda c: (lvl(c["dbm"]), c["n"]))
    best = plain[0] if plain else None
    suggest, text = None, None
    if band == "6 GHz":
        text = "نطاق 6 GHz واسع وقليل الشبكات: لا حاجة لتغيير القناة."
    elif cur_dbm is None or cur_dbm < QUIET_DBM:
        text = "قناتك الحالية هادئة فيما رأته البطاقة: لا شبكات متداخلة تُذكر."
    elif best and not best["current"] and lvl(cur_dbm) - lvl(best["dbm"]) >= SUGGEST_GAIN_DB:
        suggest = best
        how = "بلا شبكات متداخلة" if best["dbm"] is None else f"تداخل {best['dbm']:.0f} dBm مقابل {cur_dbm:.0f}"
        text = f"القناة {best['center']} ({how}) أهدأ من قناتك {center} فيما رأته البطاقة: غيّرها من إعدادات الراوتر."
    else:
        text = f"قناتك الحالية من أهدأ القنوات المتاحة بعرض {width} MHz فيما رأته البطاقة."
    if band == "5 GHz" and is_dfs(band, center, width):
        text += " قناتك من قنوات DFS: إذا رصد الراوتر رادارًا انتقل إلى قناة أخرى وانقطع الاتصال دقيقة."
    return {"band": band, "width": width, "center": center, "dbm": cur_dbm, "n": cur_n, "candidates": cands, "suggest": suggest, "text": text}


def neighbor_notes(nets, mine):
    out = []
    others = [g for g in nets if not g.get("mine")]
    open_n = [g for g in others if g["weak"] and g["security"] in ("مفتوحة", "WEP")]
    same = [g for g in others if mine and g["ssid"] and g["ssid"] == mine.get("ssid")]
    if mine and same:
        out.append(("info", f"شبكتك تبثّ من أكثر من راديو (نطاق آخر أو مقوٍّ، {len(same)} غير المتصل): يتنقّل الجهاز بينها حسب الإشارة."))
    if open_n:
        out.append(("info", f"شبكات مجاورة مفتوحة أو بتشفير WEP ({len(open_n)}): لا تتصل بها، فحركتها مكشوفة."))
    if mine and mine["band"] == "2.4 GHz" and any(g["band"] == "5 GHz" and g["ssid"] == mine.get("ssid") for g in others):
        out.append(("warn", "شبكتك متاحة على 5 GHz أيضًا والجهاز متصل على 2.4 GHz: 5 GHz أسرع وأقل ازدحامًا."))
    return out


# ───────── الحالة والمسارات ─────────
ROUTES = ("/api/net-scan",)
_lock = threading.Lock()
SCAN = {"running": False, "ts": None, "state": None, "err": None, "nets": [], "fresh": False}
_last_trigger = {"t": 0.0}


def collect(fresh):
    """قراءة المحطات وجمعها؛ fresh = بعد مسح طلبناه."""
    state, raw = raw_bss()
    stations = [describe(e) for e in raw if e["age"] is None or e["age"] <= MAX_AGE_S]
    stations = [s for s in stations if s["band"]]
    w = netwatch.wifi()
    my = (w or {}).get("bssid")
    nets = group(stations, my)
    with _lock:
        SCAN.update(ts=int(time.time()), state=state, nets=nets, fresh=fresh, err=None)


def scan_now():
    try:
        rc, has = trigger_scan()
        if has and rc == ERROR_ACCESS_DENIED:
            with _lock:
                SCAN.update(ts=int(time.time()), state="location", nets=[], err=None)
            return
        if has and rc == 0:
            time.sleep(SCAN_WAIT_S)
        collect(fresh=bool(has and rc == 0))
    except Exception as e:  # noqa: BLE001 — فشل القراءة يُعرض نصًا ولا يُسقط الخادم
        errlog.swallowed()
        with _lock:
            SCAN.update(ts=int(time.time()), err=str(e)[:160])
    finally:
        with _lock:
            SCAN["running"] = False


def view():
    """GET /api/net-scan: آخر مسح (أو قراءة سلبية من ذاكرة ويندوز إن لم يُطلب مسح بعد) مع الازدحام والملاحظات."""
    with _lock:
        never = SCAN["ts"] is None and not SCAN["running"]
    if never:
        try:
            collect(fresh=False)
        except Exception as e:  # noqa: BLE001 — فشل القراءة يُعرض نصًا ولا يُسقط الخادم
            errlog.swallowed()
            with _lock:
                SCAN.update(ts=int(time.time()), err=str(e)[:160])
    with _lock:
        s = dict(SCAN)
    nets = s.pop("nets") or []
    mine = next((g for g in nets if g.get("mine")), None)
    return dict(s, networks=nets, mine=(mine or {}).get("bssid"), congestion=congestion(nets, mine),
                notes=[{"lvl": a, "text": b} for a, b in neighbor_notes(nets, mine)])


def post(route, body, invalidate=lambda: None):
    if route != "/api/net-scan":
        return None
    with _lock:
        if SCAN["running"]:
            return 409, {"error": "net scan already running"}
        if 0 <= time.time() - _last_trigger["t"] < COOLDOWN_S:   # مراجعة 07/12 البند 14: ختم في المستقبل (رجوع الساعة) يُعدّ منتهيًا
            return 429, {"error": "net scan cooldown"}
        SCAN.update(running=True, err=None)
        _last_trigger["t"] = time.time()
    threading.Thread(target=scan_now, daemon=True).start()
    return 200, {"ok": True}
