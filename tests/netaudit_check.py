"""صفحة الشبكة، الدفعة د-2 (netaudit): قراءة مسبار PowerShell (BOM وقيم عربية وفشل جزئي)، وقياس DNS بجولتين لا
يوصي إلا بهامش ثابت في كلتيهما، والأحكام من القيم الخام لا النص المعروض، وبوابة الزر (تشغيل واحد وفاصل).
معزول: لا DNS ولا PowerShell حقيقيان.

Run: python -X utf8 -B tests/netaudit_check.py
"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import netaudit as na  # noqa: E402
import netextra as nx  # noqa: E402

RAW = open(os.path.join(ROOT, "tests", "fixtures", "netaudit_probe_raw.json"), "rb").read()


def fake_dns(times):
    """dns_time وهمي: الزمن حسب الخادم ونوع الاسم (العشوائي يبدأ بـ mw)."""
    def f(server, name, timeout=2.0):
        warm, cold = times[server]
        return cold if name.startswith("mw") else warm
    return f


class Probe(unittest.TestCase):
    def test_parse_real_capture_with_bom_and_arabic(self):
        d = na.parse_probe(b"\xef\xbb\xbfWARNING: noise\r\n" + RAW)
        self.assertEqual(d["wifi"]["name"], "Wi-Fi")
        self.assertIn({"kw": "LpsEn", "val": "2", "disp": "تلقائي"}, d["wifi"]["props"])
        self.assertEqual(d["wlanPower"], {"ac": 0, "dc": 0})
        self.assertIn("bitsErr", d)

    def test_parse_garbage(self):
        self.assertEqual(na.parse_probe(b""), {"err": "ردّ غير مفهوم"})
        self.assertEqual(na.parse_probe(b"{broken"), {"err": "ردّ غير مفهوم"})

    def test_failed_probe_is_unavailable_not_a_finding(self):
        d = na.parse_probe(RAW)
        notes = na.judge(d, [], None, False)
        self.assertFalse(any("BITS" in t for _, t in notes))
        na.AUDIT.update(probe=d)
        self.assertIn("bits", na.view()["unavailable"])


class Dns(unittest.TestCase):
    def test_no_switch_when_current_is_as_fast(self):
        rows, pick = na.bench(["192.168.100.1"], fake_dns({"192.168.100.1": (1, 88), "1.1.1.1": (3, 86), "9.9.9.9": (13, 130), "8.8.8.8": (30, 170)}))
        self.assertIsNone(pick)
        self.assertEqual([r["ip"] for r in rows], ["192.168.100.1", "1.1.1.1", "9.9.9.9", "8.8.8.8"])
        self.assertEqual(rows[0]["cold"], 88)
        self.assertEqual(len(rows[0]["passes"]), 2)

    def test_switch_needs_margin_in_both_passes(self):
        rows, pick = na.bench(["192.168.100.1"], fake_dns({"192.168.100.1": (1, 150), "1.1.1.1": (3, 80), "9.9.9.9": (13, 90), "8.8.8.8": (30, 170)}))
        self.assertEqual(pick["ip"], "1.1.1.1")
        calls = {"n": 0}
        def flaky(server, name, timeout=2.0):   # الجولة الثانية لا يتفوّق فيها البديل: لا توصية
            calls["n"] += 1
            if server == "1.1.1.1" and name.startswith("mw"):
                return 80 if calls["n"] < 60 else 149
            return {"192.168.100.1": 150, "9.9.9.9": 140, "8.8.8.8": 170}.get(server, 3) if name.startswith("mw") else 2
        self.assertIsNone(na.bench(["192.168.100.1"], flaky)[1])

    def test_failing_candidate_never_picked(self):
        self.assertFalse(na.better({"cold": 10, "fail": 1}, {"cold": 200}))
        self.assertTrue(na.better({"cold": 10, "fail": 0}, {"cold": 200}))
        self.assertFalse(na.better({"cold": 190, "fail": 0}, {"cold": 200}))   # 10 ms فقط
        self.assertFalse(na.better({"cold": 160, "fail": 0}, {"cold": 180}))   # 20 ms لكن 11% فقط

    def test_no_pick_without_measuring_current(self):
        """مراجعة 07/12: لا توصية بلا قياس الخادم الحالي؛ وحالي قيس ففشل كله يُتفوّق عليه."""
        self.assertFalse(na.better({"cold": 10, "fail": 0}, None))
        self.assertTrue(na.better({"cold": 10, "fail": 0}, {"cold": None, "fail": 9}))
        self.assertIsNone(na.bench([], fake_dns({"1.1.1.1": (3, 20), "9.9.9.9": (13, 90), "8.8.8.8": (30, 170)}))[1])

    def test_total_deadline_stops_and_marks_partial(self):
        calls = {"n": 0}
        def slow(server, name, timeout=2.0):
            calls["n"] += 1
            return {"192.168.100.1": 150}.get(server, 80) if name.startswith("mw") else 2
        import time as _t
        rows, pick = na.bench(["192.168.100.1"], slow, deadline=_t.monotonic() - 1)
        self.assertEqual(calls["n"], 0)
        self.assertIsNone(pick)
        self.assertTrue(all(r["partial"] for r in rows))
        notes = na.judge({}, rows, pick, False)
        self.assertTrue(any("المهلة الكلية" in t for _, t in notes))
        self.assertFalse(any("لا تغيّره" in t for _, t in notes))

    def test_current_list_dedup(self):
        rows, _ = na.bench(["1.1.1.1"], fake_dns({"1.1.1.1": (1, 20), "9.9.9.9": (1, 20), "8.8.8.8": (1, 20)}))
        self.assertEqual([r["ip"] for r in rows], ["1.1.1.1", "9.9.9.9", "8.8.8.8"])
        self.assertTrue(rows[0]["current"])


class Judge(unittest.TestCase):
    def setUp(self):
        self.p = na.parse_probe(RAW)

    def test_all_good_says_nothing_to_change(self):
        notes = na.judge(self.p, [{"current": True, "cold": 88}], None, True)
        self.assertEqual(notes[-1][0], "ok")
        self.assertFalse([n for n in notes if n[0] == "warn"])
        self.assertFalse(any("ليس مسار" in t for _, t in notes))

    def test_raw_values_drive_verdicts(self):
        p = json.loads(json.dumps(self.p))
        for x in p["wifi"]["props"]:
            if x["kw"] == "PreferBand":
                x["val"], x["disp"] = "1", "????"   # النص المعروض المشوّه لا يؤثر
        p["wlanPower"] = {"ac": 3, "dc": 3}
        p["do"]["upInet"] = 300 * 1048576
        txt = " ".join(t for lvl, t in na.judge(p, [], None, False) if lvl == "warn")
        self.assertIn("2.4 GHz أولًا", txt)
        self.assertIn("أقصى توفير", txt)
        self.assertIn("300 MB", txt)

    def test_wifi_rows_known_and_raw(self):
        rows = {r["kw"]: r for r in na.wifi_rows(self.p["wifi"])}
        self.assertEqual(rows["PreferBand"]["text"], "5 GHz أولًا")
        self.assertTrue(rows["RegROAMSensitiveLevel"]["known"])
        self.assertFalse(rows["LpsEn"]["known"])
        self.assertEqual(rows["LpsEn"]["text"], "تلقائي")


class Gate(unittest.TestCase):
    def test_single_run_and_cooldown(self):
        na.threading.Thread = lambda target, daemon: type("T", (), {"start": lambda self: None})()
        na.AUDIT["running"], na._last["t"] = False, 0
        self.assertIsNone(na.post("/api/other", {}))
        self.assertEqual(na.post("/api/net-audit", {})[0], 200)
        self.assertEqual(na.post("/api/net-audit", {})[0], 409)
        na.AUDIT["running"] = False
        self.assertEqual(na.post("/api/net-audit", {})[0], 429)


class WifiPrimary(unittest.TestCase):
    def test_signal_alert_only_when_wifi_carries_traffic(self):
        self.assertTrue(nx.wifi_primary({"ssid": "x"}, {"ifType": 71}))
        self.assertFalse(nx.wifi_primary({"ssid": "x"}, {"ifType": 6}))   # كابل أساسي وواي فاي جانبي
        self.assertFalse(nx.wifi_primary(None, {"ifType": 71}))
        self.assertFalse(nx.wifi_primary({"ssid": "x"}, None))


if __name__ == "__main__":
    unittest.main(verbosity=1)
