"""صفحة الشبكة، الدفعة ب (netfix): حكم المُشخِّص على أول حلقة مكسورة لكل حالة معروفة وزر الإصلاح الذي يسمّيه، وجمع
الحقائق من قياسات وهمية، ومسار الصيانة: نوع من القائمة البيضاء فقط، ومفتاح المالك قبل أي تأكيد، ثم 428، ثم مهمة النوع
الثابتة وحدها مقيسة قبلها وبعدها ومسجّلة في actions، ورفض التشغيل المتزامن. والمهام الأربع في المثبّت المحمي بنوع مثبَّت.
معزول: لا ping ولا DNS ولا schtasks حقيقية.

Run: python -X utf8 -B tests/netfix_check.py
"""
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import db  # noqa: E402

db.DB_PATH = os.path.join(tempfile.mkdtemp(), "netfix_check.db")
import netfix as nf  # noqa: E402

OK = {"adapter": "Wi-Fi", "apipa": False, "signal": 80, "ssid": "Home", "gw": "192.168.1.1", "gw_ms": 2.0, "gw_loss": 0,
      "dns": "192.168.1.1", "dns_ms": 9.0, "pub_dns_ms": 15.0, "inet_ms": 20.0, "inet_loss": 0}


def F(**kw):
    d = dict(OK)
    d.update(kw)
    return d


class Verdict(unittest.TestCase):
    def v(self, **kw):
        return nf.verdict(F(**kw))

    def test_healthy_chain(self):
        r = self.v()
        self.assertEqual(r["verdict"]["state"], "ok")
        self.assertIsNone(r["verdict"]["fix"])
        self.assertEqual([s["key"] for s in r["steps"]], ["adapter", "gw", "dns", "inet"])
        self.assertTrue(all(s["state"] == "ok" for s in r["steps"]))

    def test_no_adapter_stops_at_first_link(self):
        r = nf.verdict(dict(OK, adapter=None, gw=None))
        self.assertEqual((r["verdict"]["state"], r["verdict"]["fix"]), ("bad", "adapter"))
        self.assertEqual(len(r["steps"]), 1)

    def test_apipa_suggests_renew(self):
        r = self.v(apipa=True, gw=None)
        self.assertEqual(r["verdict"]["fix"], "renew")
        self.assertIn("169.254", r["steps"][0]["text"])

    def test_gateway_silent(self):
        r = self.v(gw_ms=None, gw_loss=100, signal=30)
        self.assertEqual((r["verdict"]["title"], r["verdict"]["fix"]), ("الراوتر لا يجيب", "adapter"))
        self.assertIn("الإشارة ضعيفة", r["verdict"]["detail"])
        self.assertEqual(len(r["steps"]), 2)

    def test_gateway_loss_blames_wifi_not_isp(self):
        r = self.v(gw_loss=50, gw_ms=8.0, inet_ms=None, dns_ms=None, pub_dns_ms=None)
        self.assertEqual(r["verdict"]["title"], "الواي فاي نفسه غير مستقر")
        self.assertEqual(r["verdict"]["fix"], "adapter")

    def test_local_dns_dead_public_alive(self):
        r = self.v(dns_ms=None, pub_dns_ms=15.0)
        self.assertEqual(r["verdict"]["title"], "خادم DNS في الراوتر لا يجيب")
        self.assertIsNone(r["verdict"]["fix"])   # المسح لا يصلح خادمًا معطّلًا
        self.assertIn("1.1.1.1", r["steps"][2]["text"])

    def test_all_dns_dead_packets_flow_suggests_flush(self):
        r = self.v(dns_ms=None, pub_dns_ms=None)
        self.assertEqual((r["verdict"]["state"], r["verdict"]["fix"]), ("bad", "dns"))
        self.assertIn("Winsock", r["verdict"]["detail"])

    def test_nothing_past_router_is_isp(self):
        r = self.v(dns_ms=None, pub_dns_ms=None, inet_ms=None, inet_loss=100)
        self.assertEqual(r["verdict"]["title"], "لا إنترنت بعد الراوتر")

    def test_ping_blocked_but_dns_works_is_warn(self):
        r = self.v(inet_ms=None, inet_loss=100)
        self.assertEqual(r["verdict"]["state"], "warn")

    def test_slow_dns_and_slow_isp(self):
        self.assertEqual(self.v(dns_ms=800.0)["verdict"]["fix"], "dns")
        r = self.v(inet_ms=450.0)
        self.assertEqual(r["verdict"]["title"], "الإنترنت بطيء والراوتر سليم")

    def test_weak_signal_alone_is_warn(self):
        r = self.v(signal=30)
        self.assertEqual(r["verdict"]["state"], "warn")
        self.assertEqual(r["steps"][0]["state"], "warn")

    def test_every_fix_is_a_known_kind(self):
        cases = [dict(adapter=None), dict(apipa=True, gw=None), dict(gw_ms=None), dict(gw_loss=50), dict(dns_ms=None, pub_dns_ms=None),
                 dict(dns_ms=800.0), dict(inet_ms=None), dict(inet_ms=500.0), dict(signal=10)]
        for c in cases:
            fix = nf.verdict(F(**c))["verdict"]["fix"]
            self.assertTrue(fix is None or fix in nf.KINDS, c)


class Facts(unittest.TestCase):
    def test_facts_from_fake_probes(self):
        pa = {"index": 7, "name": "Wi-Fi", "up": True, "ifType": 71, "ipv4": ["192.168.1.5"], "gateway": ["192.168.1.1"], "dns": ["192.168.1.1"]}
        pings = {"192.168.1.1": [2.0, None, 2.0, 2.0], "1.1.1.1": [20.0, 22.0, 21.0]}
        with mock.patch.object(nf.netwatch, "adapters", lambda: [pa]), mock.patch.object(nf.netwatch, "primary", lambda a: pa), \
                mock.patch.object(nf.netwatch, "wifi", lambda: {"signal": 70, "ssid": "Home"}), \
                mock.patch.object(nf.netwatch, "ping", lambda h, t=1000: pings[h].pop(0)), \
                mock.patch.object(nf.netwatch, "dns_time", lambda s, *a, **k: {"192.168.1.1": 9.0, "1.1.1.1": 15.0}[s]):
            f = nf.facts()
        self.assertEqual((f["gw_ms"], f["gw_loss"], f["inet_ms"], f["inet_loss"]), (2.0, 25, 21.0, 0))
        self.assertEqual((f["dns_ms"], f["pub_dns_ms"], f["signal"]), (9.0, 15.0, 70))

    def test_no_route_detects_apipa(self):
        ads = [{"index": 4, "name": "Ethernet", "up": True, "ifType": 6, "ipv4": ["169.254.41.17"], "gateway": [], "dns": []},
               {"index": 9, "name": "VPN", "up": True, "ifType": 53, "ipv4": ["10.0.0.2"], "gateway": [], "dns": []}]
        with mock.patch.object(nf.netwatch, "adapters", lambda: ads), mock.patch.object(nf.netwatch, "primary", lambda a: None), \
                mock.patch.object(nf.netwatch, "wifi", lambda: None):
            f = nf.facts()
        self.assertTrue(f["apipa"])
        self.assertEqual(f["adapter"], "Ethernet")
        self.assertEqual(nf.verdict(f)["verdict"]["fix"], "renew")


class Maint(unittest.TestCase):
    def setUp(self):
        nf.MAINT.update(running=False, ts=None)
        nf.DIAG.update(running=False)
        self.ran = []
        db.bootstrap()

    def _space(self, gate=None):
        return types.SimpleNamespace(
            elevated_gate=lambda k: gate,
            run_fixed_task=lambda task, res, t: (self.ran.append((task, os.path.basename(res), t)) or ({"ok": True, "state": "done", "entries": 12}, None)),
            get_elevated=lambda: {k: True for k in nf.KINDS.values()},
            elevated_state=lambda k: {"on": True, "ready": True, "why": None, "task": nf.secure.CLEAN_TASKS[k]})

    def test_unknown_kind_is_400_before_anything(self):
        with mock.patch.object(nf, "space", self._space()):
            self.assertEqual(nf.post("/api/net-maint", {"kind": "format-c"})[0], 400)
            self.assertEqual(nf.post("/api/net-maint", {"kind": "netdns"})[0], 400)   # الاسم الداخلي لا يُقبل من الطلب
            self.assertEqual(nf.post("/api/net-maint", "dns")[0], 400)
        self.assertEqual(self.ran, [])

    def test_owner_switch_refuses_before_confirm(self):
        with mock.patch.object(nf, "space", self._space({"ok": False, "error": "معطّل من الإعدادات", "disabled": True})):
            code, body = nf.post("/api/net-maint", {"kind": "reset"})
        self.assertEqual((code, body["error"]), (409, "معطّل من الإعدادات"))
        self.assertEqual(self.ran, [])

    def test_confirm_then_fixed_task_measured_and_recorded(self):
        import routes_destructive as rd
        q = iter([{"gw": 2.0, "dns": None, "inet": 20.0, "online": True}, {"gw": 1.0, "dns": 9.0, "inet": 19.0, "online": True}])
        with mock.patch.object(nf, "space", self._space()), mock.patch.object(nf, "quick", lambda: next(q)), \
                mock.patch.object(nf.threading, "Thread", lambda target, args=(), daemon=None: types.SimpleNamespace(start=lambda: target(*args))):
            code, body = nf.post("/api/net-maint", {"kind": "dns"})
            self.assertEqual(code, 428)
            self.assertEqual(self.ran, [])
            code, body = nf.post("/api/net-maint", {"kind": "dns", "confirm": body["confirm"]})
        self.assertEqual(code, 200)
        self.assertEqual(self.ran, [("MonitorWidget-Net-Dns", "clean_netdns_result.json", nf.TIMEOUT["dns"])])
        v = nf.MAINT
        self.assertTrue(v["ok"])
        self.assertIn("12 مدخلًا", v["text"])
        self.assertEqual((v["before"]["dns"], v["after"]["dns"]), (None, 9.0))
        with db.ro() as c:
            r = c.execute("SELECT ok,detail FROM actions WHERE kind='netmaint' ORDER BY ts DESC LIMIT 1").fetchone()
        self.assertEqual(r[0], 1)
        self.assertTrue(r[1].startswith("dns before[gw=2.0 dns=None inet=20.0] after[gw=1.0 dns=9.0 inet=19.0]"))
        self.assertIsNotNone(rd)

    def test_concurrent_run_is_409(self):
        nf.MAINT["running"] = True
        with mock.patch.object(nf, "space", self._space()):
            self.assertEqual(nf.post("/api/net-maint", {"kind": "dns"})[0], 409)
        nf.MAINT["running"] = False
        nf.DIAG["running"] = True
        self.assertEqual(nf.post("/api/net-diagnose", {})[0], 409)
        nf.DIAG["running"] = False

    def test_other_routes_are_not_ours(self):
        self.assertIsNone(nf.post("/api/gpu-purge", {}))


class Wiring(unittest.TestCase):
    def test_kinds_tasks_and_installer_agree(self):
        import secure
        import space
        inst = Path(ROOT, "install_secure_2026-10-24.ps1").read_text(encoding="utf-8-sig")
        ps = Path(ROOT, "net_maint.ps1").read_text(encoding="utf-8-sig")
        for kind in nf.KINDS.values():
            self.assertIn(kind, space.ELEVATED)
            self.assertIn(secure.CLEAN_TASKS[kind], inst)
            self.assertIn("'%s'" % kind, ps)
        self.assertIn("net_maint.ps1' = '", inst)
        self.assertIn("ValidateSet('netdns', 'netrenew', 'netadapter', 'netreset')", ps)
        self.assertNotIn("Restart-Computer", ps)   # إعادة الضبط تعيد rebootRequired ولا تعيد تشغيل الجهاز
        self.assertNotIn("$args", ps.lower().replace("$argv", ""))

    def test_space_page_does_not_list_net_kinds(self):
        src = Path(ROOT, "space.py").read_text(encoding="utf-8-sig")
        self.assertIn('for k in ELEVATED if not k.startswith("net")', src)


if __name__ == "__main__":
    t0 = time.time()
    unittest.main(verbosity=1)
