"""صفحة الشبكة، الدفعة ج (netscan وnetsec): محلّل عناصر الإشارة يتحمّل البتر، والهندسة (مركز القناة وعرضها) من عناصر
HT وVHT وHE بمتجهات بايتات مأخوذة من مسح حقيقي (بلا SSID ولا BSSID)، والأمان من RSN، وجمع المحطات الافتراضية للراديو
الواحد، والازدحام بالقدرة الخطية المرجّحة بالتداخل لا بالعدد، واقتراح القناة وDFS، ومسار POST بالفاصل ورفض التزامن.
والأمان: ملف الشبكة لا يُقرأ منه إلا ثلاثة حقول، وجدول ARP بلا بث، والمنافذ بلا loopback، واختيار ملف الشبكة الأحدث،
ومحلّل ردّ DNS وحكم التلاعب، وترتيب الملاحظات. معزول: لا WLAN ولا شبكة حقيقية.

Run: python -X utf8 -B tests/netscan_check.py
"""
import os
import struct
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import netscan as ns
import netsec as sc

# عناصر حقيقية من مسح 06/12/2026 (راوتر 5 GHz بعرض 80 MHz على 36-48، وآخر على 149-161، وثالث على 100-112 بعنصر HE)
HT36 = bytes.fromhex("24050400000000000000000000000000000000000000")
VHT42 = bytes.fromhex("012a00fcff")
VHT155 = bytes.fromhex("019b00fcff")
VHT106 = bytes.fromhex("016a00fcff")
HE_NO6G = bytes.fromhex("24f43f0003fcff")          # ext 36، بلا معلومات 6 GHz
RSN_PSK = bytes.fromhex("0100000fac040100000fac040100000fac020000")
RSN_SAE_PSK = bytes.fromhex("0100000fac040100000fac040200000fac02000fac080000")
RSN_SAE = bytes.fromhex("0100000fac040100000fac040100000fac080000")
RSN_TKIP = bytes.fromhex("0100000fac020100000fac020100000fac020000")
RSN_OWE = bytes.fromhex("0100000fac040100000fac040100000fac120000")


def ie(*parts):
    return b"".join(bytes([t, len(b)]) + b for t, b in parts)


def raw(bssid="001122334455", rssi=-60, f=5180, ies=(), ssid="N", priv=True, age=2):
    return {"ssid": ssid, "bssid": bytes.fromhex(bssid), "rssi": rssi, "quality": 50, "freqMHz": f, "phy": "802.11ac",
            "privacy": priv, "ie": ie(*ies), "age": age}


class Channels(unittest.TestCase):
    def test_chan_of(self):
        self.assertEqual(ns.chan_of(2412), ("2.4 GHz", 1))
        self.assertEqual(ns.chan_of(2484), ("2.4 GHz", 14))
        self.assertEqual(ns.chan_of(5180), ("5 GHz", 36))
        self.assertEqual(ns.chan_of(5785), ("5 GHz", 157))
        self.assertEqual(ns.chan_of(5955), ("6 GHz", 1))
        self.assertEqual(ns.chan_of(None), (None, None))

    def test_dfs(self):
        self.assertFalse(ns.is_dfs("5 GHz", 42, 80))      # 36-48
        self.assertTrue(ns.is_dfs("5 GHz", 58, 80))       # 52-64
        self.assertTrue(ns.is_dfs("5 GHz", 50, 160))      # 36-64 يشمل DFS
        self.assertFalse(ns.is_dfs("5 GHz", 155, 80))
        self.assertTrue(ns.is_dfs("5 GHz", 100, 20))
        self.assertFalse(ns.is_dfs("2.4 GHz", 6, 20))


class Ies(unittest.TestCase):
    def test_walk_truncated_never_overreads(self):
        good = ie((61, HT36))
        self.assertEqual(len(ns.walk_ies(good + b"\x30\x40\x01")), 1)     # طول يتجاوز النهاية: يتوقف
        self.assertEqual(ns.walk_ies(b"\x30"), [])
        self.assertEqual(ns.walk_ies(b""), [])
        self.assertEqual(ns.walk_ies(bytes([255, 0])), [])                # ممتد بلا معرّف

    def test_geometry_from_real_vectors(self):
        g = lambda f, *p: ns.geometry(*ns.chan_of(f), ns.walk_ies(ie(*p)))
        self.assertEqual(g(5180, (61, HT36), (192, VHT42)), (42, 80))
        self.assertEqual(g(5785, (192, VHT155)), (155, 80))
        self.assertEqual(g(5560, (61, bytes.fromhex("70070000000000000000000000000000000000000000")), (192, VHT106), (255, HE_NO6G)), (106, 80))
        self.assertEqual(g(5180, (61, HT36)), (38, 40))                   # HT وحده: 40 فوق القناة الأساسية
        self.assertEqual(g(5200), (40, 20))
        self.assertEqual(g(2437, (61, bytes([6, 0]))), (6, 20))

    def test_geometry_160_and_6ghz(self):
        self.assertEqual(ns.geometry("5 GHz", 36, ns.walk_ies(ie((192, bytes([1, 42, 50, 0, 0]))))), (50, 160))
        # HE: معاملات بالبت 17 (معلومات 6 GHz)، لون، MCS، ثم: أساسية 37، تحكم 2 (80)، مركز 39
        he = bytes([36]) + (1 << 17).to_bytes(3, "little") + b"\x01" + b"\xfc\xff" + bytes([37, 2, 39, 0, 0])
        self.assertEqual(ns.geometry("6 GHz", 37, ns.walk_ies(ie((255, he)))), (39, 80))
        self.assertEqual(ns.geometry("6 GHz", 37, ns.walk_ies(ie((255, he[:8])))), (37, 20))   # مبتور: الافتراضي

    def test_security(self):
        s = lambda *p, priv=True: ns.security_of(ns.walk_ies(ie(*p)), priv)
        self.assertEqual(s((48, RSN_PSK)), ("WPA2-Personal", False))
        self.assertEqual(s((48, RSN_SAE_PSK)), ("WPA2/WPA3-Personal", False))
        self.assertEqual(s((48, RSN_SAE)), ("WPA3-Personal", False))
        self.assertEqual(s((48, RSN_OWE)), ("OWE", False))
        self.assertEqual(s((48, RSN_TKIP)), ("WPA2-Personal (TKIP)", True))
        self.assertEqual(s((221, b"\x00\x50\xf2\x01\x01\x00")), ("WPA", True))
        self.assertEqual(s(), ("WEP", True))
        self.assertEqual(s(priv=False), ("مفتوحة", True))
        self.assertEqual(s((48, b"\x01\x00\x00")), ("WPA2-Personal", False))  # RSN مبتور لا يرمي


class Grouping(unittest.TestCase):
    def test_virtual_bssids_grouped_and_mine(self):
        a = ns.describe(raw("38aaaa000001", -52, ies=[(61, HT36), (192, VHT42), (48, RSN_PSK)], ssid="Home"))
        b = ns.describe(raw("3caaaa000001", -53, ies=[(61, HT36), (192, VHT42), (48, RSN_PSK)], ssid=""))
        c = ns.describe(raw("001122334455", -61, ies=[(61, HT36), (192, VHT42), (48, RSN_PSK)]))
        g = ns.group([a, b, c], "3c:aa:aa:00:00:01")
        self.assertEqual(len(g), 2)
        home = next(x for x in g if x["ssid"] == "Home")
        self.assertTrue(home["mine"])
        self.assertEqual(len(home["bssids"]), 2)

    def test_describe_hidden(self):
        d = ns.describe(raw(ssid="", ies=[(48, RSN_PSK)]))
        self.assertTrue(d["hidden"])


def net(band, center, width, rssi, bssid="001122334455", mine=False, ssid="X"):
    return {"band": band, "center": center, "width": width, "rssi": rssi, "bssid": ":".join(bssid[i:i + 2] for i in range(0, 12, 2)),
            "mine": mine, "ssid": ssid, "weak": False, "security": "WPA2-Personal"}


class Congestion(unittest.TestCase):
    MINE = net("5 GHz", 42, 80, -50, "38aaaa000001", mine=True, ssid="Home")

    def test_linear_power_not_count(self):
        # شبكة واحدة قوية أسوأ من ثلاث ضعيفة
        strong = [net("5 GHz", 36, 20, -50, "0000000000a1")]
        weak3 = [net("5 GHz", 36, 20, -80, f"0000000000b{i}") for i in range(3)]
        d1, n1 = ns.interference(strong, "5 GHz", 42, 80)
        d3, n3 = ns.interference(weak3, "5 GHz", 42, 80)
        self.assertGreater(d1, d3)
        self.assertEqual((n1, n3), (1, 3))
        self.assertAlmostEqual(d3, -80 + 10 * __import__("math").log10(3), places=1)

    def test_partial_overlap_weighted(self):
        n40 = [net("5 GHz", 46, 40, -60)]          # 44-48: نصفه داخل 36-48 بعرض 80؟ 40 MHz كاملة داخل
        full, _ = ns.interference(n40, "5 GHz", 42, 80)
        half, _ = ns.interference([net("5 GHz", 50, 80, -60)], "5 GHz", 42, 80)   # 160 تمتد... 80 على 50: نصف متداخل
        self.assertAlmostEqual(full, -60, places=1)
        self.assertAlmostEqual(half, -63, places=0)

    def test_own_radio_not_interference_and_suggest(self):
        nets = [self.MINE, net("5 GHz", 42, 80, -51, "3caaaa000001"), net("5 GHz", 36, 20, -55, "001122334455"), net("5 GHz", 155, 80, -85, "665544332211")]
        c = ns.congestion(nets, self.MINE)
        self.assertEqual(c["n"], 1)                 # الراديو الافتراضي للراوتر نفسه مستبعد
        self.assertEqual(c["suggest"]["center"], 155)
        self.assertIn("155", c["text"])
        self.assertFalse(c["suggest"]["dfs"])

    def test_quiet_no_suggestion(self):
        c = ns.congestion([self.MINE, net("5 GHz", 155, 80, -90)], self.MINE)
        self.assertIsNone(c["suggest"])
        self.assertIn("هادئة", c["text"])

    def test_dfs_never_suggested(self):
        nets = [self.MINE, net("5 GHz", 42, 80, -50, "0011223344aa"), net("5 GHz", 155, 80, -52, "0011223344bb")]
        c = ns.congestion(nets, self.MINE)
        self.assertTrue(c["suggest"] is None or not c["suggest"]["dfs"])

    def test_no_wifi(self):
        self.assertIsNone(ns.congestion([], None))

    def test_notes(self):
        nets = [dict(net("2.4 GHz", 6, 20, -50, "38aaaa000001", mine=True, ssid="Home")), net("5 GHz", 42, 80, -60, "38aaaa000002", ssid="Home"),
                dict(net("5 GHz", 149, 20, -80, "aabbccddeeff", ssid="Cafe"), weak=True, security="مفتوحة")]
        txt = " ".join(t for _l, t in ns.neighbor_notes(nets, nets[0]))
        self.assertIn("5 GHz", txt)
        self.assertIn("مفتوحة", txt)


class ScanRoute(unittest.TestCase):
    def setUp(self):
        ns.SCAN.update(running=False, ts=None)
        ns._last_trigger["t"] = 0.0

    def test_post_cooldown_and_running(self):
        with mock.patch.object(ns.threading, "Thread") as T:
            self.assertEqual(ns.post("/api/net-scan", {})[0], 200)
            T.return_value.start.assert_called_once()
            self.assertEqual(ns.post("/api/net-scan", {})[0], 409)        # جارٍ
            ns.SCAN["running"] = False
            self.assertEqual(ns.post("/api/net-scan", {})[0], 429)        # الفاصل
        self.assertIsNone(ns.post("/api/other", {}))

    def test_location_denied(self):
        with mock.patch.object(ns, "trigger_scan", return_value=(ns.ERROR_ACCESS_DENIED, True)), mock.patch.object(ns.time, "sleep"):
            ns.SCAN["running"] = True
            ns.scan_now()
        self.assertEqual(ns.SCAN["state"], "location")
        self.assertFalse(ns.SCAN["running"])

    def test_view_passive_first_read(self):
        st = [raw("38aaaa000001", -50, ies=[(61, HT36), (192, VHT42)], ssid="Home"), raw("001122334455", -70, ies=[(48, RSN_PSK)], age=999)]
        with mock.patch.object(ns, "raw_bss", return_value=("ok", st)), mock.patch.object(ns.netwatch, "wifi", return_value={"bssid": "38:aa:aa:00:00:01"}):
            v = ns.view()
        self.assertEqual(len(v["networks"]), 1)                 # القديمة (999 ث) أُسقطت
        self.assertEqual(v["mine"], "38:aa:aa:00:00:01")
        self.assertFalse(v["fresh"])
        self.assertIsNotNone(v["congestion"])


class Security(unittest.TestCase):
    def test_profile_reads_three_fields_only(self):
        xml = ("<WLANProfile><name>X</name><connectionMode>auto</connectionMode><MSM><security><authEncryption>"
               "<authentication>open</authentication><encryption>none</encryption></authEncryption>"
               "<sharedKey><keyMaterial>SECRET</keyMaterial></sharedKey></security></MSM></WLANProfile>")
        p = sc.parse_profile(xml)
        self.assertEqual(p, {"auth": "open", "enc": "none", "auto": True, "open": True, "weak": True})
        self.assertNotIn("SECRET", repr(p))
        self.assertFalse(sc.parse_profile("<authentication>WPA3SAE</authentication><encryption>AES</encryption>")["weak"])
        self.assertTrue(sc.parse_profile("<authentication>WPA2PSK</authentication><encryption>TKIP</encryption>")["weak"])

    def test_devices_filter(self):
        rows = [(7, "192.168.1.1", "38-AA-AA-00-00-01", 3), (7, "192.168.1.9", "5A-11-22-33-44-55", 3), (7, "192.168.1.255", "FF-FF-FF-FF-FF-FF", 4),
                (7, "224.0.0.22", "01-00-5E-00-00-16", 4), (9, "10.0.0.2", "00-11-22-33-44-55", 3), (7, "192.168.1.7", "00-00-00-00-00-00", 2),
                (7, "192.168.1.10", "70-1A-2B-3C-4D-5E", 3)]
        d = sc.devices(rows, 7, "192.168.1.1", {"192.168.1.10"})
        self.assertEqual([x["ip"] for x in d], ["192.168.1.1", "192.168.1.9", "192.168.1.10"])
        self.assertTrue(d[0]["gateway"] and d[1]["random"] and d[2]["me"])

    def test_listeners(self):
        rows = [("TCP", "0.0.0.0:5432", "0.0.0.0:0", "LISTENING", 10), ("TCP", "127.0.0.1:47832", "0.0.0.0:0", "LISTENING", 11),
                ("TCP", "[::1]:9000", "[::]:0", "LISTENING", 12), ("TCP", "[::]:5432", "[::]:0", "LISTENING", 10),
                ("TCP", "192.168.1.5:139", "0.0.0.0:0", "LISTENING", 4), ("TCP", "192.168.1.5:5000", "1.2.3.4:80", "ESTABLISHED", 13),
                ("UDP", "0.0.0.0:5353", "*:*", None, 14)]
        L = sc.listeners(rows, namer=lambda p: f"p{p}")
        self.assertEqual([(x["port"], x["all"]) for x in L], [(5432, True), (139, False)])
        self.assertTrue(L[0]["db"])

    def test_pick_category_latest(self):
        t = lambda y, mo, d: struct.pack("<8H", y, mo, 0, d, 10, 0, 0, 0)
        hits = [("Home", 1, t(2025, 1, 1)), ("Home 2", 1, t(2026, 3, 1)), ("Home 3", 0, t(2026, 12, 6)), ("Homer", 1, t(2027, 1, 1)), (None, 1, None)]
        self.assertEqual(sc.pick_category(hits, "Home"), "public")
        self.assertIsNone(sc.pick_category(hits, "Other"))

    def test_parse_a(self):
        q = struct.pack(">HHHHHH", 77, 0x8180, 1, 1, 0, 0) + b"\x03one\x03one\x03one\x03one\x00" + struct.pack(">HH", 1, 1)
        ans = b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + bytes([1, 1, 1, 1])
        self.assertEqual(sc.parse_a(q + ans, 77), (0, ["1.1.1.1"]))
        self.assertIsNone(sc.parse_a(q + ans, 78))
        self.assertEqual(sc.parse_a((q + ans)[:-3], 77), (0, []))        # مبتور: لا يقرأ خارج الحدود
        nx = struct.pack(">HHHHHH", 5, 0x8183, 1, 0, 0, 0) + b"\x01x\x00" + struct.pack(">HH", 1, 1)
        self.assertEqual(sc.parse_a(nx, 5), (3, []))

    def test_judge_dns(self):
        self.assertEqual(sc.judge_dns("s", (3, []), (0, ["1.1.1.1", "1.0.0.1"]))["state"], "ok")
        self.assertEqual(sc.judge_dns("s", (0, ["9.9.9.9"]), (0, ["1.1.1.1"]))["state"], "bad")
        self.assertEqual(sc.judge_dns("s", (3, []), (0, ["10.0.0.1"]))["state"], "bad")
        self.assertEqual(sc.judge_dns("s", (3, []), (0, []))["state"], "warn")
        self.assertEqual(sc.judge_dns("s", None, None)["state"], "none")

    def test_findings_sorted_and_clean(self):
        f = sc.findings([{"weak": True, "auto": True}], [], [{"port": 3389, "system": True, "all": True}], {"public": False, "private": True},
                        "public", {"state": "bad", "text": "تلاعب"}, {"weak": False})
        lv = [x[0] for x in f]
        self.assertEqual(lv, sorted(lv, key=["bad", "warn", "info", "ok"].index))
        self.assertEqual(lv[:2], ["bad", "bad"])
        ok = sc.findings([], [], [], {"public": True}, "public", None, {"weak": False})
        self.assertEqual(ok[0][0], "ok")

    def test_sec_post(self):
        pa = {"dns": ["192.168.1.1"]}
        sc._last["t"] = 0.0
        sc.DNS["running"] = False
        with mock.patch.object(sc.netwatch, "adapters", return_value=[]), mock.patch.object(sc.netwatch, "primary", return_value=pa), \
                mock.patch.object(sc.threading, "Thread"):
            self.assertEqual(sc.post("/api/net-sec", {})[0], 200)
            self.assertEqual(sc.post("/api/net-sec", {})[0], 409)
        with mock.patch.object(sc.netwatch, "adapters", return_value=[]), mock.patch.object(sc.netwatch, "primary", return_value=None):
            self.assertEqual(sc.post("/api/net-sec", {})[0], 409)
        self.assertIsNone(sc.post("/api/x", {}))


if __name__ == "__main__":
    unittest.main(verbosity=1)
