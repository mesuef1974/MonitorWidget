"""صفحة الشبكة (netwatch): أحجام البنى الأصلية تطابق ويندوز x64، وتمييز النطاق، وقراءة قدرات البطاقة بلا اعتماد على لغة
النظام، وحزمة DNS وتحقّق ردّها، وحساب المعدّل والتذبذب وتلخيص الدقيقة، والتقليص يحفظ ذروة الفقد، والسلّم والملاحظات
والدرجة، وحدث الانقطاع مرة لكل انتقال، والدورة الكاملة tick ← job ← api_payload على قاعدة مؤقتة بقراءات وهمية.
معزول: لا ping ولا DNS ولا WLAN حقيقية.

Run: python -X utf8 -B tests/netwatch_check.py
"""
import ctypes
import os
import struct
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import db  # noqa: E402

db.DB_PATH = os.path.join(tempfile.mkdtemp(), "net_check.db")
EVENTS = []
db.add_event = lambda *a: EVENTS.append(a)
import netwatch as nw  # noqa: E402

nw.netextra.probe_portal = lambda: ("ok", None)   # الدفعة د: لا طلب HTTP حقيقي من job()
REAL_WIFI = nw.wifi   # يُستبدل في اختبار الدورة الكاملة

WIFI = {"iface": "Card", "ssid": "Home", "bssid": "02:00:00:00:00:01", "phy": "802.11ac", "gen": "WiFi 5", "signal": 80, "rssi": -55,
        "rxMbps": 866.7, "txMbps": 866.7, "channel": 36, "freqMHz": 5180, "band": "5 GHz", "auth": "WPA2-Personal", "cipher": "CCMP", "weak": False}
PA = {"index": 7, "name": "Wi-Fi", "desc": "Card", "type": "واي فاي", "up": True, "ipv4": ["192.168.1.5"], "ipv6": [], "gateway": ["192.168.1.1"],
      "dns": ["192.168.1.1"], "metric": 35, "linkMbps": 866.7}


class WlanHandle(unittest.TestCase):
    def test_stale_handle_is_reopened_once(self):
        # مراجعة 07/12 البند 13: بعد إعادة تشغيل Wlansvc يُرجع WlanEnumInterfaces خطأ RPC؛ يُغلق المقبض ويُفتح جديد
        calls = {"open": 0, "close": 0, "enum": []}

        class Dll:
            def WlanOpenHandle(self, *a):
                calls["open"] += 1
                return 0

            def WlanCloseHandle(self, *a):
                calls["close"] += 1
                return 0

            def WlanEnumInterfaces(self, h, _r, _lst):
                calls["enum"].append(calls["open"])
                return 1717 if calls["open"] == 1 else 0   # المقبض الأول باطل، والجديد سليم بلا بطاقات (lst فارغ)
        saved = dict(nw._wlan)
        nw._wlan.update(h=None, dll=None)
        orig = ctypes.WinDLL
        ctypes.WinDLL = lambda name: Dll()
        try:
            self.assertIsNone(REAL_WIFI())
        finally:
            ctypes.WinDLL = orig
            nw._wlan.clear(); nw._wlan.update(saved)
        self.assertEqual((calls["open"], calls["close"], calls["enum"]), (2, 1, [1, 2]))


class Structs(unittest.TestCase):
    @unittest.skipUnless(struct.calcsize("P") == 8, "x64 only")
    def test_sizes_match_windows_headers(self):
        self.assertEqual(ctypes.sizeof(nw.MIB_IF_ROW2), 1352)
        self.assertEqual(ctypes.sizeof(nw.WLAN_CONNECTION_ATTRIBUTES), 604)
        self.assertEqual(ctypes.sizeof(nw.WLAN_BSS_ENTRY), 360)
        self.assertEqual(ctypes.sizeof(nw.ICMP_ECHO_REPLY), 40)


class Pure(unittest.TestCase):
    def test_band(self):
        self.assertEqual(nw.band_of(2437000, 6), "2.4 GHz")
        self.assertEqual(nw.band_of(5180000, 36), "5 GHz")
        self.assertEqual(nw.band_of(5955000, 1), "6 GHz")      # قناة 1 في 6 GHz: التردد يحسم لا رقم القناة
        self.assertEqual(nw.band_of(None, 11), "2.4 GHz")
        self.assertIsNone(nw.band_of(None, None))

    def test_radio_types_any_locale(self):
        en = "Driver : Realtek\n    Radio types supported     : 802.11b 802.11g 802.11n 802.11ac 802.11ax 802.11a\n    FIPS 140-2 mode supported : Yes"
        ar = "    أنواع الراديو المدعومة : 802.11n 802.11ac 802.11ax\n"
        self.assertEqual(nw.parse_radio_types(en), ["802.11b", "802.11g", "802.11n", "802.11ac", "802.11ax", "802.11a"])
        self.assertEqual(nw.parse_radio_types(ar), ["802.11n", "802.11ac", "802.11ax"])
        self.assertIsNone(nw.parse_radio_types("There is no wireless interface on the system."))

    def test_dns_packet_and_reply(self):
        pkt = nw.dns_packet("www.example.com", 0x1234)
        self.assertEqual(pkt[:2], b"\x12\x34")
        self.assertIn(b"\x03www\x07example\x03com\x00", pkt)
        self.assertTrue(nw.dns_ok(struct.pack(">HH", 0x1234, 0x8180) + b"\0" * 8, 0x1234))
        self.assertTrue(nw.dns_ok(struct.pack(">HH", 0x1234, 0x8183) + b"\0" * 8, 0x1234))     # NXDOMAIN: الخادم أجاب
        self.assertFalse(nw.dns_ok(struct.pack(">HH", 0x1234, 0x8182) + b"\0" * 8, 0x1234))    # SERVFAIL
        self.assertFalse(nw.dns_ok(struct.pack(">HH", 0x9999, 0x8180) + b"\0" * 8, 0x1234))    # معرّف آخر
        self.assertFalse(nw.dns_ok(struct.pack(">HH", 0x1234, 0x0100) + b"\0" * 8, 0x1234))    # ليس ردًّا

    def test_rate_and_jitter(self):
        self.assertEqual(nw.rate((0, 100, 50), (10, 1100, 150)), (100.0, 10.0))
        self.assertEqual(nw.rate((10, 100, 50), (10, 200, 60)), (None, None))
        self.assertEqual(nw.rate((0, 500, 50), (10, 100, 60)), (None, None))   # التفاف العدّاد أو إعادة ضبطه
        self.assertEqual(nw.rate(None, (10, 1, 1)), (None, None))
        self.assertAlmostEqual(nw.jitter([2, 4, None, 3]), 1.5)
        self.assertIsNone(nw.jitter([5]))

    def test_summarize(self):
        ticks = [{"t": 0, "gw": "g", "ms": 2.0, "sig": 80, "rssi": -50, "oct": (0, 0, 0, 7)},
                 {"t": 10, "gw": "g", "ms": None, "sig": 70, "rssi": -60, "oct": (10, 1000, 100, 7)},
                 {"t": 20, "gw": "g", "ms": 4.0, "sig": 75, "rssi": -55, "oct": (20, 3000, 300, 7)}]
        s = nw.summarize(ticks)
        self.assertAlmostEqual(s["gw_loss"], 100 / 3)
        self.assertEqual(s["gw_ms"], 3.0)
        self.assertEqual(s["signal"], 75)
        self.assertEqual((s["down_bps"], s["up_bps"]), (150.0, 15.0))
        ticks[-1]["oct"] = (20, 3000, 300, 9)      # المحوّل تغيّر وسط الدقيقة: لا معدّل مضلِّل
        self.assertIsNone(nw.summarize(ticks)["down_bps"])
        self.assertIsNone(nw.summarize([{"t": 0, "gw": None, "ms": None, "sig": None, "rssi": None, "oct": None}])["gw_loss"])

    def test_downsample_keeps_loss_peak(self):
        rows = [{k: 0.0 for k in nw.COLS} | {"ts": i, "online": 1} for i in range(1000)]
        rows[503]["gw_loss"] = 50.0
        rows[504]["online"] = 0
        ds = nw.downsample(rows, 100)
        self.assertEqual(len(ds), 100)
        self.assertEqual(max(r["gw_loss"] for r in ds), 50.0)
        self.assertEqual(min(r["online"] for r in ds), 0)

    def test_ladder_states(self):
        L = {x["key"]: x["state"] for x in nw.ladder({"gw_ms": 3, "gw_loss": 0, "dns_ms": 20, "inet_ms": 15, "online": 1})}
        self.assertEqual(L, {"gw": "ok", "dns": "ok", "inet": "ok"})
        L = {x["key"]: x["state"] for x in nw.ladder({"gw_ms": 3, "gw_loss": 10, "dns_ms": 300, "inet_ms": None, "online": 0})}
        self.assertEqual(L, {"gw": "bad", "dns": "bad", "inet": "bad"})
        self.assertEqual(nw.ladder({"gw_ms": 3, "gw_loss": 1, "dns_ms": 20, "inet_ms": 15})[0]["state"], "warn")

    def test_notes(self):
        st = {"gw_loss": {"avg": 0}, "gw_ms": {"p95": 3}, "inet_ms": {"p95": 20}, "dns_ms": {"p95": 20}}
        n = nw.notes(WIFI, PA, ["802.11n", "802.11ac", "802.11ax"], st, {"online": 1}, [PA])
        self.assertTrue(any("802.11ax" in t and "الراوتر" in t for _, t in n))
        n = nw.notes(dict(WIFI, signal=30, weak=True, auth="مفتوحة", band="2.4 GHz"), PA, None,
                     {"gw_loss": {"avg": 5}, "gw_ms": {"p95": 3}, "inet_ms": {"p95": 300}, "dns_ms": {}}, {"online": 1},
                     [PA, dict(PA, name="VPN", desc="VeePN-TAP")])
        txt = " ".join(t for _, t in n)
        for needle in ("ضعيفة جدًا", "تشفير", "2.4 GHz", "فقد حزم", "مزوّد", "VPN"):
            self.assertIn(needle, txt)
        self.assertEqual(nw.notes(None, None, None, {}, {}, [])[0][0], "bad")
        self.assertEqual(nw.notes(WIFI, PA, None, st, {"online": 1}, [PA]), [("ok", "الاتصال سليم: لا فقد ولا تأخير لافت في الفترة.")])

    def test_score(self):
        self.assertEqual(nw.score({"online": 1, "gw_ms": 3, "gw_loss": 0, "inet_ms": 10, "dns_ms": 20}, WIFI), (100, []))
        sc, why = nw.score({"online": 0}, WIFI)
        self.assertEqual(sc, 0)
        sc, why = nw.score({"online": 1, "gw_ms": 3, "gw_loss": 5, "inet_ms": 10}, dict(WIFI, signal=50))
        self.assertLess(sc, 100)
        self.assertEqual(len(why), 2)
        self.assertEqual(nw.score({}, WIFI), (None, []))

    def test_outage_event_once_per_transition(self):
        EVENTS.clear()
        nw._inet.update(down_since=None, pending=None, last=940)
        nw._outage_event(0, 1000)
        nw._outage_event(0, 1060)
        nw._outage_event(0, 1120)
        nw._outage_event(1, 1300)
        nw._outage_event(1, 1360)
        self.assertEqual([e[3] for e in EVENTS], ["انقطع الإنترنت", "عاد الإنترنت"])
        self.assertIn("5 دقيقة", EVENTS[1][4])

    def test_outage_event_ignores_sleep(self):
        """مراجعة 07/12: دقيقة بلا ردّ بعد الاستيقاظ لا تُعلن؛ دقيقتان متتاليتان تُعلنان من أولاهما؛ وانقطاع قبل السكون لا يُحسب معه."""
        EVENTS.clear()
        nw._inet.update(down_since=None, pending=None, last=1000)
        nw._outage_event(0, 5000)    # استيقاظ بعد سكون: الواي فاي لم يتصل بعد
        nw._outage_event(1, 5060)
        self.assertEqual(EVENTS, [])
        nw._outage_event(0, 9000)    # استيقاظ آخر ثم انقطاع حقيقي يستمر
        nw._outage_event(0, 9060)
        nw._outage_event(0, 9120)
        nw._outage_event(1, 9300)
        self.assertEqual([e[3] for e in EVENTS], ["انقطع الإنترنت", "عاد الإنترنت"])
        self.assertIn("5 دقيقة", EVENTS[1][4])
        EVENTS.clear()
        nw._outage_event(0, 9360)
        nw._outage_event(0, 9420)    # انقطاع مفتوح ثم سكون ساعات ثم عودة: لا مدة تشمل السكون
        nw._outage_event(1, 20000)
        self.assertEqual([e[3] for e in EVENTS], ["انقطع الإنترنت"])

    def test_cipher_map(self):
        self.assertEqual(nw.CIPHER[0x101], "WEP")
        self.assertEqual(nw.CIPHER[0x0A], "CCMP-256")
        self.assertNotEqual(nw.CIPHER[0x100], "WEP")


class Cycle(unittest.TestCase):
    def test_tick_job_payload(self):
        nw.wifi = lambda: dict(WIFI)
        nw.adapters = lambda: [dict(PA)]
        seq = iter((n * 60000 + 1000, n * 6000 + 100) for n in range(100))   # tick ×3 ثم job ثم القراءة الحية
        nw.octets = lambda i: next(seq)
        nw.ping = lambda host, t=1000: 2.0 if host == "192.168.1.1" else 12.0
        nw.dns_time = lambda srv, name=None, timeout=2.0: 15.0
        nw.radio_caps = lambda: ["802.11ac", "802.11ax"]
        import time as _t
        import types
        clock = {"t": _t.time() - 40}
        nw.time = types.SimpleNamespace(time=lambda: clock["t"], perf_counter=_t.perf_counter)   # الدقات متتالية بلا انتظار: ساعة وهمية تتقدّم 10 ث
        for _ in range(3):
            nw.tick()
            clock["t"] += 10
        self.assertIn("inet=12.0", nw.job())
        p = nw.api_payload("1h")
        self.assertEqual(p["last"]["gw_ms"], 2.0)
        self.assertEqual(p["last"]["online"], 1)
        self.assertEqual([x["state"] for x in p["ladder"]], ["ok", "ok", "ok"])
        self.assertEqual(p["score"], 100)
        self.assertEqual(len(p["series"]["ts"]), 1)
        self.assertGreater(p["last"]["down_bps"], 0)
        self.assertIn("net_samples", db.RETENTION)


if __name__ == "__main__":
    unittest.main(verbosity=1)
