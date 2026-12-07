"""صفحة «الواي فاي والشبكات» (الدفعة أ): الحالة الحية وسلّم الجودة وحركة البيانات.

كل القراءات أصلية عبر ctypes بلا عمليات خارجية في المسار الساخن (نمط portwatch):
    wlanapi.WlanQueryInterface   الشبكة المتصلة: SSID وBSSID والمعيار والإشارة وسرعة الربط والتشفير والقناة وRSSI
    wlanapi.WlanGetNetworkBssList تردد المحطة المتصلة (يميّز 2.4 و5 و6 GHz؛ القناة وحدها لا تكفي لـ 6 GHz)
    iphlpapi.GetAdaptersAddresses المحوّلات وعناوينها والراوتر وخوادم DNS
    iphlpapi.GetIfEntry2          عدّادات البايتات لحساب سرعة التنزيل والرفع
    iphlpapi.IcmpSendEcho         ping بلا صلاحية مسؤول
    socket UDP                    استعلام DNS خام إلى خادم المحوّل نفسه (يتجاوز ذاكرة ويندوز المؤقتة)
قدرات البطاقة (المعايير المدعومة) من `netsh wlan show drivers` مرة كل 6 ساعات فقط، بلا نافذة.

سلّم الجودة (قرار المالك 06/12: طلبات خارجية خفيفة فقط):
    الراوتر   ping كل 10 ث (محلي)                 ← فقده وتذبذبه يعنيان مشكلة الواي فاي نفسه
    DNS       استعلام واحد كل دقيقة لخادم المحوّل  ← بطؤه وحده يعني مشكلة DNS
    الإنترنت  ping واحد كل دقيقة إلى 1.1.1.1      ← سوء هذا وحده يعني مزوّد الخدمة
العيّنات في حلقة ذاكرة (tick كل 10 ث) وتُلخَّص كل دقيقة في صف واحد بجدول net_samples (احتفاظ 30 يومًا في db.RETENTION).
"""
import ctypes
import ctypes.wintypes as W
import math
import random
import re
import socket
import struct
import subprocess
import threading
import time
from collections import deque

import db
import errlog
import netextra

TICK_S = 10
INTERVAL = 60
RING_S = 900
INET_HOST = "1.1.1.1"
DNS_PROBE_NAME = "www.msftconnecttest.com"
RANGES = {"1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400}
MAX_POINTS = 240
CNW = 0x08000000

SCHEMA = """
CREATE TABLE IF NOT EXISTS net_samples(
  ts INTEGER PRIMARY KEY, iface TEXT, ssid TEXT, bssid TEXT, band TEXT, channel INTEGER, phy TEXT,
  signal REAL, rssi REAL, rx_mbps REAL, tx_mbps REAL,
  gw_ms REAL, gw_jit REAL, gw_loss REAL, dns_ms REAL, inet_ms REAL, inet_loss REAL,
  down_bps REAL, up_bps REAL, online INTEGER);
"""

# ───────── WLAN API ─────────
PHY = {1: "FHSS", 2: "DSSS", 3: "IR", 4: "802.11a", 5: "802.11b", 6: "802.11g", 7: "802.11n", 8: "802.11ac",
       9: "802.11ad", 10: "802.11ax", 11: "802.11be"}
GEN = {"802.11n": "WiFi 4", "802.11ac": "WiFi 5", "802.11ax": "WiFi 6", "802.11be": "WiFi 7"}
AUTH = {1: "مفتوحة", 2: "WEP مشترك", 3: "WPA", 4: "WPA-Personal", 5: "WPA-None", 6: "WPA2-Enterprise",
        7: "WPA2-Personal", 8: "WPA3-Enterprise 192", 9: "WPA3-Personal", 10: "OWE", 11: "WPA3-Enterprise"}
# قيم DOT11_CIPHER_ALGORITHM (مراجعة 07/12): 0x100 = WPA_USE_GROUP/RSN_USE_GROUP لا WEP، وWEP العام 0x101، و0x0A = CCMP-256
CIPHER = {0: "بلا تشفير", 1: "WEP-40", 2: "TKIP", 4: "CCMP", 5: "WEP-104", 6: "BIP", 8: "GCMP", 9: "GCMP-256", 0x0A: "CCMP-256",
          0x100: "شفرة المجموعة", 0x101: "WEP"}
WEAK_AUTH = {1, 2, 3, 4, 5}


class GUID(ctypes.Structure):
    _fields_ = [("Data1", W.DWORD), ("Data2", W.WORD), ("Data3", W.WORD), ("Data4", ctypes.c_ubyte * 8)]


class WLAN_INTERFACE_INFO(ctypes.Structure):
    _fields_ = [("InterfaceGuid", GUID), ("strInterfaceDescription", ctypes.c_wchar * 256), ("isState", W.DWORD)]


class WLAN_INTERFACE_INFO_LIST(ctypes.Structure):
    _fields_ = [("dwNumberOfItems", W.DWORD), ("dwIndex", W.DWORD), ("InterfaceInfo", WLAN_INTERFACE_INFO * 1)]


class DOT11_SSID(ctypes.Structure):
    _fields_ = [("uSSIDLength", ctypes.c_ulong), ("ucSSID", ctypes.c_ubyte * 32)]


class WLAN_ASSOCIATION_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("dot11Ssid", DOT11_SSID), ("dot11BssType", W.DWORD), ("dot11Bssid", ctypes.c_ubyte * 6),
                ("dot11PhyType", W.DWORD), ("uDot11PhyIndex", ctypes.c_ulong), ("wlanSignalQuality", ctypes.c_ulong),
                ("ulRxRate", ctypes.c_ulong), ("ulTxRate", ctypes.c_ulong)]


class WLAN_SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("bSecurityEnabled", W.BOOL), ("bOneXEnabled", W.BOOL), ("dot11AuthAlgorithm", W.DWORD),
                ("dot11CipherAlgorithm", W.DWORD)]


class WLAN_CONNECTION_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("isState", W.DWORD), ("wlanConnectionMode", W.DWORD), ("strProfileName", ctypes.c_wchar * 256),
                ("wlanAssociationAttributes", WLAN_ASSOCIATION_ATTRIBUTES), ("wlanSecurityAttributes", WLAN_SECURITY_ATTRIBUTES)]


class WLAN_RATE_SET(ctypes.Structure):
    _fields_ = [("uRateSetLength", ctypes.c_ulong), ("usRateSet", ctypes.c_ushort * 126)]


class WLAN_BSS_ENTRY(ctypes.Structure):
    _fields_ = [("dot11Ssid", DOT11_SSID), ("uPhyId", ctypes.c_ulong), ("dot11Bssid", ctypes.c_ubyte * 6),
                ("dot11BssType", W.DWORD), ("dot11BssPhyType", W.DWORD), ("lRssi", ctypes.c_long),
                ("uLinkQuality", ctypes.c_ulong), ("bInRegDomain", ctypes.c_ubyte), ("usBeaconPeriod", ctypes.c_ushort),
                ("ullTimestamp", ctypes.c_ulonglong), ("ullHostTimestamp", ctypes.c_ulonglong),
                ("usCapabilityInformation", ctypes.c_ushort), ("ulChCenterFrequency", ctypes.c_ulong),
                ("wlanRateSet", WLAN_RATE_SET), ("ulIeOffset", ctypes.c_ulong), ("ulIeSize", ctypes.c_ulong)]


class WLAN_BSS_LIST(ctypes.Structure):
    _fields_ = [("dwTotalSize", W.DWORD), ("dwNumberOfItems", W.DWORD), ("wlanBssEntries", WLAN_BSS_ENTRY * 1)]


OP_CURRENT_CONNECTION, OP_CHANNEL, OP_RSSI = 7, 8, 0x10000102
_wlan = {"h": None, "dll": None}
_freq_cache = {}
_wlan_lock = threading.Lock()


def _wlan_handle():
    """مقبض WLAN واحد طوال عمر العملية (فتحه يكلّف ~ms ويستهلك جلسة من الخدمة؛ لا يُفتح في كل قراءة)."""
    if _wlan["h"] is None:
        try:
            dll = ctypes.WinDLL("wlanapi.dll")
        except OSError:
            return None, None
        ver, h = W.DWORD(), W.HANDLE()
        if dll.WlanOpenHandle(2, None, ctypes.byref(ver), ctypes.byref(h)) != 0:
            return None, None
        _wlan["dll"], _wlan["h"] = dll, h
    return _wlan["dll"], _wlan["h"]


WLAN_STALE = (6, 1717, 1722, 1753)   # مقبض باطل، أو خدمة Wlansvc أُعيد تشغيلها (RPC)


def _wlan_reset():
    """يغلق المقبض المحفوظ فيُفتح جديد في الاستدعاء التالي (مراجعة 07/12 البند 13: بعد إعادة تشغيل Wlansvc كان المقبض باطلًا
    إلى الأبد فتختفي الإشارة والتنبيهات حتى تُعاد العمليتان)."""
    dll, h = _wlan["dll"], _wlan["h"]
    _wlan["h"] = None
    if dll is not None and h is not None:
        try:
            dll.WlanCloseHandle(h, None)
        except Exception:   # noqa: BLE001 (المقبض باطل أصلًا)
            pass


def _query(dll, h, guid, op, ctype):
    size, data = W.DWORD(), ctypes.c_void_p()
    if dll.WlanQueryInterface(h, ctypes.byref(guid), op, None, ctypes.byref(size), ctypes.byref(data), None) != 0 or not data.value:
        return None
    try:
        if size.value < ctypes.sizeof(ctype):
            return None
        return ctypes.cast(data, ctypes.POINTER(ctype)).contents.__class__.from_buffer_copy(
            ctypes.string_at(data.value, ctypes.sizeof(ctype)))
    finally:
        dll.WlanFreeMemory(data)


def band_of(freq_khz, channel):
    """النطاق من التردد إن عُرف (الأدق)، وإلا من رقم القناة (يخطئ في 6 GHz لأن قنواتها تتداخل مع 2.4)."""
    if freq_khz:
        mhz = freq_khz / 1000
        return "2.4 GHz" if mhz < 3000 else "5 GHz" if mhz < 5925 else "6 GHz"
    if channel:
        return "2.4 GHz" if channel <= 14 else "5 GHz"
    return None


def _bss_freq(dll, h, guid, ssid_struct, bssid, secured=True):
    """تردد المحطة من قائمة BSS. secured من bSecurityEnabled للاتصال الحالي (مراجعة 07/12): القائمة تُصفّى به، فتثبيته
    True كان يُسقط محطة الشبكة المفتوحة فلا يُخزَّن ترددها ويتكرّر الاستدعاء المكلف كل قراءة."""
    lst = ctypes.c_void_p()
    if dll.WlanGetNetworkBssList(h, ctypes.byref(guid), ctypes.byref(ssid_struct), 1, bool(secured), None, ctypes.byref(lst)) != 0 or not lst.value:
        return None
    try:
        hdr = WLAN_BSS_LIST.from_address(lst.value)
        base = lst.value + WLAN_BSS_LIST.wlanBssEntries.offset
        for i in range(hdr.dwNumberOfItems):
            e = WLAN_BSS_ENTRY.from_address(base + i * ctypes.sizeof(WLAN_BSS_ENTRY))
            if bytes(e.dot11Bssid) == bssid:
                return int(e.ulChCenterFrequency)
    finally:
        dll.WlanFreeMemory(lst)
    return None


def wifi():
    """الشبكة المتصلة الآن أو None (لا بطاقة، أو غير متصلة)."""
    with _wlan_lock:
        dll, h = _wlan_handle()
        if not dll:
            return None
        lst = ctypes.c_void_p()
        rc = dll.WlanEnumInterfaces(h, None, ctypes.byref(lst))
        if rc in WLAN_STALE:   # مقبض من جلسة خدمة سابقة: يُفتح جديد مرة واحدة
            _wlan_reset()
            dll, h = _wlan_handle()
            if not dll:
                return None
            rc = dll.WlanEnumInterfaces(h, None, ctypes.byref(lst))
        if rc != 0 or not lst.value:
            return None
        try:
            hdr = WLAN_INTERFACE_INFO_LIST.from_address(lst.value)
            base = lst.value + WLAN_INTERFACE_INFO_LIST.InterfaceInfo.offset
            infos = [WLAN_INTERFACE_INFO.from_buffer_copy(ctypes.string_at(base + i * ctypes.sizeof(WLAN_INTERFACE_INFO), ctypes.sizeof(WLAN_INTERFACE_INFO)))
                     for i in range(hdr.dwNumberOfItems)]
        finally:
            dll.WlanFreeMemory(lst)
        for info in infos:
            if info.isState != 1:          # wlan_interface_state_connected
                continue
            ca = _query(dll, h, info.InterfaceGuid, OP_CURRENT_CONNECTION, WLAN_CONNECTION_ATTRIBUTES)
            if ca is None:
                continue
            aa, sa = ca.wlanAssociationAttributes, ca.wlanSecurityAttributes
            ch = _query(dll, h, info.InterfaceGuid, OP_CHANNEL, ctypes.c_ulong)
            rs = _query(dll, h, info.InterfaceGuid, OP_RSSI, ctypes.c_long)
            bssid = bytes(aa.dot11Bssid)
            freq = _freq_cache.get(bssid)
            if freq is None:      # قائمة المحطات تكلّف مئات الميلي ثانية؛ تردد المحطة لا يتغيّر ما دام BSSID نفسه
                try:
                    freq = _bss_freq(dll, h, info.InterfaceGuid, aa.dot11Ssid, bssid, sa.bSecurityEnabled)
                except Exception:
                    errlog.swallowed()
                    freq = None
                if freq:
                    _freq_cache[bssid] = freq
            chan = int(ch.value) if ch is not None else None
            phy = PHY.get(aa.dot11PhyType, "غير معروف")
            return {
                "iface": info.strInterfaceDescription,
                "guid": "{%08X-%04X-%04X-%s-%s}" % (info.InterfaceGuid.Data1, info.InterfaceGuid.Data2, info.InterfaceGuid.Data3,
                                                     bytes(info.InterfaceGuid.Data4[:2]).hex().upper(), bytes(info.InterfaceGuid.Data4[2:]).hex().upper()),
                "ssid": bytes(aa.dot11Ssid.ucSSID[:aa.dot11Ssid.uSSIDLength]).decode("utf-8", "replace"),
                "bssid": ":".join("%02x" % b for b in bssid),
                "profile": ca.strProfileName,
                "phy": phy, "gen": GEN.get(phy),
                "signal": int(aa.wlanSignalQuality),
                "rssi": int(rs.value) if rs is not None else None,
                "rxMbps": aa.ulRxRate / 1000, "txMbps": aa.ulTxRate / 1000,
                "channel": chan, "freqMHz": freq / 1000 if freq else None, "band": band_of(freq, chan),
                "auth": AUTH.get(sa.dot11AuthAlgorithm, str(sa.dot11AuthAlgorithm)),
                "cipher": CIPHER.get(sa.dot11CipherAlgorithm, str(sa.dot11CipherAlgorithm)),
                "weak": (sa.dot11AuthAlgorithm in WEAK_AUTH) or not sa.bSecurityEnabled,
            }
    return None


_caps = {"t": 0.0, "v": None}


def parse_radio_types(text):
    """`netsh wlan show drivers` → المعايير المدعومة. لا يعتمد على لغة النظام: أطول سطر فيه ثلاثة معايير 802.11 فأكثر."""
    best = []
    for line in (text or "").splitlines():
        found = re.findall(r"802\.11\w+", line)
        if len(found) >= 3 and len(found) > len(best):
            best = found
    return sorted(set(best), key=best.index) or None


def radio_caps():
    if 0 <= time.time() - _caps["t"] < 6 * 3600:   # مراجعة 07/12 البند 14: ختم في المستقبل (رجوع الساعة) يُعدّ منتهيًا
        return _caps["v"]
    _caps["t"] = time.time()
    try:
        r = subprocess.run(["netsh", "wlan", "show", "drivers"], capture_output=True, timeout=8, creationflags=CNW)
        _caps["v"] = parse_radio_types(r.stdout.decode("utf-8", "replace") if r.stdout else "")
    except Exception:
        errlog.swallowed()
        _caps["v"] = None
    return _caps["v"]


# ───────── IP Helper: المحوّلات والعدّادات ─────────
class SOCKET_ADDRESS(ctypes.Structure):
    _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]


class ADDR_NODE(ctypes.Structure):
    """البادئة المشتركة لعناصر القوائم المتصلة (unicast وDNS والبوابة): Length وFlags ثم Next ثم Address."""
    pass


ADDR_NODE._fields_ = [("Length", ctypes.c_ulong), ("Flags", W.DWORD), ("Next", ctypes.POINTER(ADDR_NODE)), ("Address", SOCKET_ADDRESS)]


class IP_ADAPTER_ADDRESSES(ctypes.Structure):
    pass


IP_ADAPTER_ADDRESSES._fields_ = [
    ("Length", ctypes.c_ulong), ("IfIndex", W.DWORD), ("Next", ctypes.POINTER(IP_ADAPTER_ADDRESSES)),
    ("AdapterName", ctypes.c_char_p), ("FirstUnicastAddress", ctypes.POINTER(ADDR_NODE)),
    ("FirstAnycastAddress", ctypes.c_void_p), ("FirstMulticastAddress", ctypes.c_void_p),
    ("FirstDnsServerAddress", ctypes.POINTER(ADDR_NODE)), ("DnsSuffix", ctypes.c_wchar_p),
    ("Description", ctypes.c_wchar_p), ("FriendlyName", ctypes.c_wchar_p), ("PhysicalAddress", ctypes.c_ubyte * 8),
    ("PhysicalAddressLength", ctypes.c_ulong), ("Flags", ctypes.c_ulong), ("Mtu", ctypes.c_ulong), ("IfType", W.DWORD),
    ("OperStatus", ctypes.c_int), ("Ipv6IfIndex", W.DWORD), ("ZoneIndices", W.DWORD * 16), ("FirstPrefix", ctypes.c_void_p),
    ("TransmitLinkSpeed", ctypes.c_ulonglong), ("ReceiveLinkSpeed", ctypes.c_ulonglong),
    ("FirstWinsServerAddress", ctypes.c_void_p), ("FirstGatewayAddress", ctypes.POINTER(ADDR_NODE)),
    ("Ipv4Metric", ctypes.c_ulong), ("Ipv6Metric", ctypes.c_ulong), ("Luid", ctypes.c_ulonglong),
    ("Dhcpv4Server", SOCKET_ADDRESS)]

IF_TYPE = {6: "إيثرنت", 71: "واي فاي", 24: "داخلي", 53: "افتراضي", 131: "نفق", 243: "خلوي", 244: "خلوي"}
GAA_FLAG_INCLUDE_GATEWAYS = 0x80
GAA_SKIP = 0x2 | 0x4   # بلا anycast ولا multicast


def _ip(sa):
    if not sa.lpSockaddr:
        return None
    fam = ctypes.c_ushort.from_address(sa.lpSockaddr).value
    if fam == socket.AF_INET:
        return socket.inet_ntop(socket.AF_INET, ctypes.string_at(sa.lpSockaddr + 4, 4))
    if fam == socket.AF_INET6:
        return socket.inet_ntop(socket.AF_INET6, ctypes.string_at(sa.lpSockaddr + 8, 16))
    return None


def _walk(node):
    out = []
    while node:
        ip = _ip(node.contents.Address)
        if ip:
            out.append(ip)
        node = node.contents.Next
    return out


def adapters():
    """كل المحوّلات (عدا loopback) بعناوينها. GetAdaptersAddresses يُستدعى مرتين: الحجم ثم القراءة."""
    fn = ctypes.windll.iphlpapi.GetAdaptersAddresses
    size = ctypes.c_ulong(16384)
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value)
        rc = fn(socket.AF_UNSPEC, GAA_FLAG_INCLUDE_GATEWAYS | GAA_SKIP, None, buf, ctypes.byref(size))
        if rc == 0:
            break
        if rc != 111:            # ERROR_BUFFER_OVERFLOW
            return []
    else:
        return []
    out, p = [], ctypes.cast(buf, ctypes.POINTER(IP_ADAPTER_ADDRESSES))
    while p:
        a = p.contents
        if a.IfType != 24:
            ips = _walk(a.FirstUnicastAddress)
            out.append({
                "index": int(a.IfIndex), "name": a.FriendlyName, "desc": a.Description,
                "type": IF_TYPE.get(a.IfType, str(a.IfType)), "ifType": int(a.IfType), "up": a.OperStatus == 1,
                "ipv4": [x for x in ips if ":" not in x], "ipv6": [x for x in ips if ":" in x and not x.startswith("fe80")],
                "gateway": [x for x in _walk(a.FirstGatewayAddress) if ":" not in x],
                "dns": [x for x in _walk(a.FirstDnsServerAddress) if ":" not in x],
                "dhcp": _ip(a.Dhcpv4Server), "mac": "-".join("%02X" % b for b in a.PhysicalAddress[:a.PhysicalAddressLength]),
                "linkMbps": a.ReceiveLinkSpeed / 1e6 if a.ReceiveLinkSpeed and a.ReceiveLinkSpeed < 2**63 else None,
                "metric": int(a.Ipv4Metric),
            })
        p = a.Next
    return out


def primary(ads):
    """المحوّل الذي يحمل الطريق الافتراضي: له بوابة IPv4 وأقل metric (كما يختار ويندوز)."""
    cands = [a for a in ads if a["up"] and a["gateway"]]
    return min(cands, key=lambda a: a["metric"]) if cands else None


class MIB_IF_ROW2(ctypes.Structure):
    _fields_ = [("InterfaceLuid", ctypes.c_ulonglong), ("InterfaceIndex", ctypes.c_ulong), ("InterfaceGuid", GUID),
                ("Alias", ctypes.c_wchar * 257), ("Description", ctypes.c_wchar * 257),
                ("PhysicalAddressLength", ctypes.c_ulong), ("PhysicalAddress", ctypes.c_ubyte * 32),
                ("PermanentPhysicalAddress", ctypes.c_ubyte * 32), ("Mtu", ctypes.c_ulong), ("Type", ctypes.c_ulong),
                ("TunnelType", ctypes.c_int), ("MediaType", ctypes.c_int), ("PhysicalMediumType", ctypes.c_int),
                ("AccessType", ctypes.c_int), ("DirectionType", ctypes.c_int), ("InterfaceAndOperStatusFlags", ctypes.c_ubyte),
                ("OperStatus", ctypes.c_int), ("AdminStatus", ctypes.c_int), ("MediaConnectState", ctypes.c_int),
                ("NetworkGuid", GUID), ("ConnectionType", ctypes.c_int),
                ("TransmitLinkSpeed", ctypes.c_ulonglong), ("ReceiveLinkSpeed", ctypes.c_ulonglong),
                ("InOctets", ctypes.c_ulonglong), ("InUcastPkts", ctypes.c_ulonglong), ("InNUcastPkts", ctypes.c_ulonglong),
                ("InDiscards", ctypes.c_ulonglong), ("InErrors", ctypes.c_ulonglong), ("InUnknownProtos", ctypes.c_ulonglong),
                ("InUcastOctets", ctypes.c_ulonglong), ("InMulticastOctets", ctypes.c_ulonglong), ("InBroadcastOctets", ctypes.c_ulonglong),
                ("OutOctets", ctypes.c_ulonglong), ("OutUcastPkts", ctypes.c_ulonglong), ("OutNUcastPkts", ctypes.c_ulonglong),
                ("OutDiscards", ctypes.c_ulonglong), ("OutErrors", ctypes.c_ulonglong), ("OutUcastOctets", ctypes.c_ulonglong),
                ("OutMulticastOctets", ctypes.c_ulonglong), ("OutBroadcastOctets", ctypes.c_ulonglong), ("OutQLen", ctypes.c_ulonglong)]


def octets(index):
    """(بايتات واردة، صادرة) للمحوّل أو None."""
    row = MIB_IF_ROW2()
    row.InterfaceIndex = index
    if ctypes.windll.iphlpapi.GetIfEntry2(ctypes.byref(row)) != 0:
        return None
    return int(row.InOctets), int(row.OutOctets)


def rate(prev, cur):
    """بايت/ث بين قراءتين (t, in, out)؛ None عند أول قراءة أو تغيّر المحوّل أو التفاف العدّاد."""
    if not prev or not cur or cur[0] <= prev[0] or cur[1] < prev[1] or cur[2] < prev[2]:
        return None, None
    dt = cur[0] - prev[0]
    return (cur[1] - prev[1]) / dt, (cur[2] - prev[2]) / dt


# ───────── القياس: ping وDNS ─────────
class ICMP_ECHO_REPLY(ctypes.Structure):
    _fields_ = [("Address", ctypes.c_ulong), ("Status", ctypes.c_ulong), ("RoundTripTime", ctypes.c_ulong),
                ("DataSize", ctypes.c_ushort), ("Reserved", ctypes.c_ushort), ("Data", ctypes.c_void_p),
                ("Ttl", ctypes.c_ubyte), ("Tos", ctypes.c_ubyte), ("Flags", ctypes.c_ubyte), ("OptionsSize", ctypes.c_ubyte),
                ("OptionsData", ctypes.c_void_p)]


def ping(host, timeout_ms=1000):
    """زمن الرحلة بالميلي ثانية (دقة ويندوز 1 ms؛ ما دونها يُقاس بالساعة الدقيقة) أو None عند الفقد."""
    try:
        addr = struct.unpack("<L", socket.inet_aton(host))[0]
    except OSError:
        return None
    ip = ctypes.windll.iphlpapi
    ip.IcmpCreateFile.restype = W.HANDLE
    h = ip.IcmpCreateFile()
    if not h or h == W.HANDLE(-1).value:
        return None
    try:
        data = b"azkia-net"
        buf = ctypes.create_string_buffer(ctypes.sizeof(ICMP_ECHO_REPLY) + len(data) + 8 + 64)
        t0 = time.perf_counter()
        n = ip.IcmpSendEcho(W.HANDLE(h), ctypes.c_ulong(addr), data, len(data), None, buf, len(buf), timeout_ms)
        el = (time.perf_counter() - t0) * 1000
        if not n:
            return None
        r = ICMP_ECHO_REPLY.from_buffer_copy(buf.raw[:ctypes.sizeof(ICMP_ECHO_REPLY)])
        if r.Status != 0:
            return None
        return float(r.RoundTripTime) if r.RoundTripTime >= 2 else round(min(el, 2.0), 2)
    finally:
        ip.IcmpCloseHandle(W.HANDLE(h))


def dns_packet(name, qid):
    q = b"".join(bytes([len(p)]) + p.encode("ascii") for p in name.split(".")) + b"\0"
    return struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0) + q + struct.pack(">HH", 1, 1)


def dns_ok(resp, qid):
    """ردّ صالح لاستعلامنا: المعرّف نفسه، علم الرد، ورمز NOERROR أو NXDOMAIN (الخادم أجاب على أي حال)."""
    if len(resp) < 12:
        return False
    rid, flags = struct.unpack(">HH", resp[:4])
    return rid == qid and flags & 0x8000 and (flags & 0xF) in (0, 3)


def dns_time(server, name=DNS_PROBE_NAME, timeout=2.0):
    qid = random.randint(1, 0xFFFF)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        t0 = time.perf_counter()
        s.sendto(dns_packet(name, qid), (server, 53))
        while True:
            resp, _ = s.recvfrom(1500)
            if dns_ok(resp, qid):
                return round((time.perf_counter() - t0) * 1000, 2)
    except OSError:
        return None
    finally:
        s.close()


# ───────── الحلقة والتلخيص ─────────
_ring = deque()
_ring_lock = threading.Lock()
_last_oct = {"v": None}


def snapshot():
    """قراءة حية كاملة (wifi + المحوّل الأساسي + عدّاداته)؛ رخيصة (~ms)."""
    ads = adapters()
    pa = primary(ads)
    w = wifi()
    oc = octets(pa["index"]) if pa else None
    return w, ads, pa, oc


def tick():
    """مهمة 10 ث: ping للراوتر + الإشارة + العدّادات إلى الحلقة."""
    w, _ads, pa, oc = snapshot()
    gw = pa["gateway"][0] if pa and pa["gateway"] else None
    ms = ping(gw, 1000) if gw else None
    now = time.time()
    with _ring_lock:
        _ring.append({"t": now, "gw": gw, "ms": ms, "sig": w["signal"] if w else None, "rssi": w.get("rssi") if w else None,
                      "oct": (now, oc[0], oc[1], pa["index"]) if oc else None})
        while _ring and not 0 <= now - _ring[0]["t"] <= RING_S:   # مراجعة 07/12 البند 14: ختم في المستقبل (رجوع الساعة) يُعدّ منتهيًا
            _ring.popleft()
    return "gw=%s ms=%s" % (gw, ms)


def _mean(v):
    v = [x for x in v if x is not None]
    return sum(v) / len(v) if v else None


def jitter(v):
    """تذبذب RFC 3550 مبسّط: متوسط الفرق المطلق بين قياسين متتاليين ناجحين."""
    v = [x for x in v if x is not None]
    return sum(abs(b - a) for a, b in zip(v, v[1:])) / (len(v) - 1) if len(v) > 1 else None


def summarize(ticks):
    """صف الدقيقة من قراءات الحلقة: متوسط زمن الراوتر وتذبذبه ونسبة فقده، والإشارة، ومعدل البايتات من أول وآخر عدّاد."""
    tried = [x for x in ticks if x.get("gw")]
    ms = [x["ms"] for x in tried]
    loss = 100.0 * sum(1 for x in ms if x is None) / len(ms) if ms else None
    ocs = [x["oct"] for x in ticks if x.get("oct")]
    down = up = None
    if len(ocs) >= 2 and ocs[0][3] == ocs[-1][3]:
        down, up = rate(ocs[0][:3], ocs[-1][:3])
    return {"gw_ms": _mean(ms), "gw_jit": jitter(ms), "gw_loss": loss, "signal": _mean([x["sig"] for x in ticks]),
            "rssi": _mean([x["rssi"] for x in ticks]), "down_bps": down, "up_bps": up}


_inited = {"v": False}


def init(c=None):
    """الجدول بـ DDL متكرّر بلا أثر (نمط health.init)، مرة واحدة لكل عملية."""
    if _inited["v"] and c is None:
        return
    c = c or db.conn()
    with db._lock:
        c.executescript(SCHEMA)
        c.commit()
    _inited["v"] = True


_inet = {"down_since": None, "pending": None, "last": None}


def job():
    """مهمة الدقيقة: تلخيص الحلقة + استعلام DNS + ping الإنترنت (الطلبان الخارجيان الوحيدان) ← صف في net_samples."""
    init()
    now = time.time()
    with _ring_lock:
        recent = [x for x in _ring if 0 <= now - x["t"] <= INTERVAL + 5]
    w, _ads, pa, oc = snapshot()
    s = summarize(recent)
    dns_srv = pa["dns"][0] if pa and pa["dns"] else None
    dns = dns_time(dns_srv) if dns_srv else None
    inet = ping(INET_HOST, 2000) if pa else None
    online = 1 if (inet is not None or dns is not None) else 0
    row = (int(now), (w or {}).get("iface") or (pa or {}).get("desc"), (w or {}).get("ssid"), (w or {}).get("bssid"),
           (w or {}).get("band"), (w or {}).get("channel"), (w or {}).get("phy"),
           s["signal"] if s["signal"] is not None else (w or {}).get("signal"), s["rssi"] if s["rssi"] is not None else (w or {}).get("rssi"),
           (w or {}).get("rxMbps"), (w or {}).get("txMbps"),
           s["gw_ms"], s["gw_jit"], s["gw_loss"], dns, inet, 0.0 if inet is not None else 100.0,
           s["down_bps"], s["up_bps"], online)
    with db._lock:
        c = db.conn()
        c.execute("INSERT OR REPLACE INTO net_samples VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
        c.commit()
    _outage_event(online, now)
    netextra.run(w, pa, oc, dns is not None, inet is not None, now)   # الدفعة د: الاستهلاك والتنبيهات والبوابة
    return "gw=%s dns=%s inet=%s" % (s["gw_ms"], dns, inet)


def _outage_event(online, now):
    """حدث «الشبكة» عند انقطاع الإنترنت (دقيقة بلا ردّ) وعند عودته بمدته؛ مرة لكل انتقال، لا كل دقيقة.

    مراجعة 07/12 (منخفضة): فجوة بين دورتين أطول من netextra.GAP_S (سكون الجهاز أو توقّف الوكيل) تقطع السلسلة كما في
    netextra.outage_runs: انقطاع مفتوح قبلها يُهمل بلا حدث عودة (مدته مجهولة)، وأول دقيقة بلا ردّ بعدها لا تُعلن حتى
    تتبعها ثانية (بعد الاستيقاظ لا يكون الواي فاي قد اتصل بعد)؛ فلا حدث «انقطع» بعد كل استيقاظ."""
    try:
        last, _inet["last"] = _inet.get("last"), now
        if last is None or not (0 <= now - last <= netextra.GAP_S):
            _inet["down_since"] = None
            _inet["pending"] = None if online else now
            return
        if not online and _inet["down_since"] is None:
            _inet["down_since"] = _inet.get("pending") or now
            _inet["pending"] = None
            db.add_event(int(now), "net", "warn", "انقطع الإنترنت", "لا ردّ من DNS ولا من %s" % INET_HOST)
        elif online:
            _inet["pending"] = None
        if online and _inet["down_since"] is not None:
            secs = int(now - _inet["down_since"])
            _inet["down_since"] = None
            db.add_event(int(now), "net", "info", "عاد الإنترنت", "بعد انقطاع نحو %d دقيقة" % max(1, round(secs / 60)))
    except Exception:
        errlog.swallowed()


# ───────── حمولة الصفحة ─────────
def _pct(v, p):
    v = sorted(x for x in v if x is not None)
    if not v:
        return None
    k = (len(v) - 1) * p / 100
    f = math.floor(k)
    return v[f] + (v[min(f + 1, len(v) - 1)] - v[f]) * (k - f)


def _stat(v):
    w = [x for x in v if x is not None]
    return {"avg": _mean(w), "p95": _pct(w, 95), "min": min(w) if w else None, "max": max(w) if w else None, "n": len(w)}


def ladder(last):
    """درجات السلّم من آخر صف: لكل درجة قيمة وحالة (ok/warn/bad/none). الحدود مرجعية للواي فاي المنزلي."""
    def lv(v, warn, bad):
        return "none" if v is None else "bad" if v >= bad else "warn" if v >= warn else "ok"
    gl = last.get("gw_loss")
    gw_state = "bad" if gl is not None and gl >= netextra.LOSS_BAD else lv(last.get("gw_ms"), 20, 60)
    if gw_state == "ok" and gl is not None and gl > 0:
        gw_state = "warn"
    return [
        {"key": "gw", "name": "الراوتر", "ms": last.get("gw_ms"), "loss": gl, "jit": last.get("gw_jit"), "state": gw_state},
        {"key": "dns", "name": "DNS", "ms": last.get("dns_ms"), "state": "bad" if last.get("dns_ms") is None and last.get("online") == 0 else lv(last.get("dns_ms"), 80, 250)},
        {"key": "inet", "name": "الإنترنت", "ms": last.get("inet_ms"), "loss": last.get("inet_loss"),
         "state": "bad" if last.get("inet_ms") is None else lv(last.get("inet_ms"), 80, 200)},
    ]


def notes(w, pa, caps, st, last, ads):
    """ملاحظات بلغة واضحة مرتّبة بالأهمية: (lvl, نص)."""
    out = []
    gl, il = st.get("gw_loss", {}), st.get("inet_ms", {})
    if pa is None:
        return [("bad", "لا يوجد اتصال بشبكة: لا محوّل يحمل طريقًا افتراضيًا.")]
    if w:
        if w["signal"] < netextra.SIG_BAD:
            out.append(("bad", "الإشارة ضعيفة جدًا (%d%%): اقترب من الراوتر أو أزل العوائق بينكما." % w["signal"]))
        elif w["signal"] < 60:
            out.append(("warn", "الإشارة متوسطة (%d%%): قد تنخفض السرعة ويزيد التذبذب." % w["signal"]))
        if w["weak"]:
            out.append(("bad", "تشفير الشبكة ضعيف أو معدوم (%s): بياناتك قابلة للالتقاط." % w["auth"]))
        if w.get("band") == "2.4 GHz":
            out.append(("info", "متصل على نطاق 2.4 GHz: أبطأ وأكثر ازدحامًا من 5 GHz إن كان الراوتر يدعمه."))
        if caps and w.get("phy") in PHY.values():
            order = ["802.11b", "802.11g", "802.11a", "802.11n", "802.11ac", "802.11ax", "802.11be"]
            best = max((x for x in caps if x in order), key=order.index, default=None)
            if best and w["phy"] in order and order.index(best) > order.index(w["phy"]):
                out.append(("info", "بطاقتك تدعم %s (%s) لكن الاتصال يعمل بـ %s (%s): الحدّ من الراوتر غالبًا لا من جهازك."
                            % (best, GEN.get(best, best), w["phy"], GEN.get(w["phy"], w["phy"]))))
    lossavg = (st.get("gw_loss") or {}).get("avg")
    if lossavg is not None and lossavg >= netextra.LOSS_OK:
        out.append(("warn", "فقد حزم إلى الراوتر بمتوسط %.1f%%: المشكلة في الواي فاي نفسه (الإشارة أو التداخل) لا في المزوّد." % lossavg))
    g95, i95 = (st.get("gw_ms") or {}).get("p95"), (il or {}).get("p95")
    if g95 is not None and i95 is not None and g95 < 20 and i95 > 150:
        out.append(("warn", "الراوتر سريع الاستجابة والإنترنت بطيء: الاختناق عند مزوّد الخدمة أو خطه."))
    d95 = (st.get("dns_ms") or {}).get("p95")
    if d95 is not None and d95 > 150 and (i95 is None or i95 < 100):
        out.append(("warn", "استعلامات DNS بطيئة (P95 %d ms) والإنترنت سليم: خادم DNS هو الاختناق." % d95))
    vpn = [a for a in ads if a["up"] and re.search(r"tap|tun|vpn|wireguard|openvpn", (a["desc"] or "") + " " + (a["name"] or ""), re.I)]
    if vpn:
        out.append(("info", "محوّل VPN يعمل (%s): يمرّر الحركة عبر خادم بعيد فيزيد التأخير." % vpn[0]["name"]))
    if last and last.get("online") == 0:
        out.insert(0, ("bad", "لا ردّ من الإنترنت في آخر قياس."))
    if not out:
        out.append(("ok", "الاتصال سليم: لا فقد ولا تأخير لافت في الفترة."))
    return out


_live_cache = {"t": 0.0, "v": None}


def live_view():
    """القراءة الحية للصفحة (مخزّنة 3 ث)، وسرعة الحركة من الفرق بين طلبين متتاليين."""
    now = time.time()
    if 0 <= now - _live_cache["t"] < 3 and _live_cache["v"]:
        return _live_cache["v"]
    w, ads, pa, oc = snapshot()
    cur = (now, oc[0], oc[1]) if oc else None
    prev = _last_oct["v"]
    down, up = rate(prev[:3], cur) if prev and cur and pa and prev[3] == pa["index"] else (None, None)
    _last_oct["v"] = (now, oc[0], oc[1], pa["index"]) if oc and pa else None
    v = {"wifi": w, "adapters": ads, "primary": pa, "downBps": down, "upBps": up, "caps": radio_caps() if w else None}
    _live_cache.update(t=now, v=v)
    return v


COLS = ["ts", "signal", "rssi", "gw_ms", "gw_jit", "gw_loss", "dns_ms", "inet_ms", "inet_loss", "down_bps", "up_bps", "online", "rx_mbps"]


def _rows(span):
    init()
    with db.ro() as c:
        rows = c.execute("SELECT %s FROM net_samples WHERE ts>=? ORDER BY ts" % ",".join(COLS), (int(time.time() - span),)).fetchall()
        last = c.execute("SELECT * FROM net_samples ORDER BY ts DESC LIMIT 1").fetchone()
    return [dict(zip(COLS, r)) for r in rows], dict(last) if last else {}


def downsample(rows, n=MAX_POINTS):
    """تقليص بالمتوسط لكل دلو زمني (لا بأخذ نقطة واحدة): ذروة الفقد لا تضيع، فالفقد يُؤخذ أقصاه في الدلو."""
    if len(rows) <= n:
        return rows
    step = len(rows) / n
    out = []
    for i in range(n):
        b = rows[int(i * step):int((i + 1) * step)] or [rows[min(int(i * step), len(rows) - 1)]]
        r = {"ts": b[-1]["ts"]}
        for k in COLS[1:]:
            vals = [x[k] for x in b if x[k] is not None]
            r[k] = (max(vals) if k in ("gw_loss", "inet_loss") else min(vals) if k == "online" else sum(vals) / len(vals)) if vals else None
        out.append(r)
    return out


def score(last, w):
    """درجة جودة 0-100 شفافة: تبدأ من 100 وتُخصم لكل سبب بقدر أثره، مع الأسباب."""
    if not last:
        return None, []
    pts, why = 100.0, []
    def cut(n, reason):
        nonlocal pts
        if n > 0:
            pts -= n
            why.append("%s (−%d)" % (reason, round(n)))
    if last.get("online") == 0:
        cut(100, "لا إنترنت")
    sig = (w or {}).get("signal") if w else None
    if sig is not None:
        cut(max(0, (70 - sig) * 0.6), "الإشارة")
    cut(min(30, (last.get("gw_loss") or 0) * 3), "فقد إلى الراوتر")
    cut(min(15, max(0, ((last.get("gw_ms") or 0) - 10) * 0.3)), "تأخير الراوتر")
    cut(min(20, max(0, ((last.get("inet_ms") or 0) - 40) * 0.15)), "تأخير الإنترنت")
    cut(min(10, max(0, ((last.get("dns_ms") or 0) - 50) * 0.05)), "بطء DNS")
    return max(0, round(pts)), why


def api_payload(rng="24h"):
    span = RANGES.get(rng, 86400)
    lv = live_view()
    rows, last = _rows(span)
    st = {k: _stat([r[k] for r in rows]) for k in ("signal", "gw_ms", "gw_jit", "gw_loss", "dns_ms", "inet_ms", "down_bps", "up_bps")}
    ds = downsample(rows)
    sc, why = score(last, lv["wifi"])
    ex = netextra.payload([(r["ts"], r["online"]) for r in rows], time.time())
    nt = [{"lvl": a, "text": b} for a, b in notes(lv["wifi"], lv["primary"], lv["caps"], st, last, lv["adapters"])]
    if ex["portal"]["state"] == "portal" and lv["primary"]:
        nt.insert(0, {"lvl": "bad", "text": "الشبكة تطلب تسجيل الدخول: افتح المتصفح لإكمال الدخول، فالإنترنت محجوب حتى ذلك."})
    return {
        "ts": int(time.time()), "range": rng, "live": lv, "last": last, "lastAge": int(time.time() - last["ts"]) if last else None,
        "ladder": ladder(last) if last else [], "stats": st, "score": sc, "scoreWhy": why, **ex, "notes": nt,
        "series": {k: [r[k] for r in ds] for k in COLS},
    }
