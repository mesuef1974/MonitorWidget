"""صفحة الشبكة (الدفعة د-2): «فحص التسريع» قراءةً فقط، بالزر وحده.

قرار المالك 06/12: لا تعديل آلي. الفحص يقيس ويقارن ويوصي بخطوات يدوية، ولا يوصي إلا بما يظهر له مكسب مقيس:
    DNS        خوادم المسار الأساسي مقابل قائمة ثابتة قصيرة (لا عناوين مخمّنة لمزوّد). «دافئ» = اسم شائع بعد تهيئته (زمن
               الذهاب والإياب)، و«بارد» = اسم عشوائي تحت نطاق حقيقي فيضطر الخادم إلى الحلّ من جديد (NXDOMAIN ردّ صالح).
               لا يوصى بالتبديل إلا إن تفوّق البديل في البارد بهامش ثابت في جولتين مستقلتين. نحو 120 استعلامًا صغيرًا.
    المحوّل    إعدادات بطاقة الواي فاي المتقدمة بالمفتاح والقيمة الخام (RegistryKeyword/RegistryValue) لا النص المعروض
               (مترجم وقد يصل مشوّهًا). الحكم لمفاتيح معروفة المعنى فقط، والباقي يُعرض خامًا. وخيار «محوّل الشبكة
               اللاسلكية» في خطة الطاقة (0 = أقصى أداء).
    الخلفية    ما يُقاس فقط: رفع Delivery Optimization هذا الشهر ووضعه وتنزيلاته الجارية، ومهام BITS النشطة، وحالة خدمات
               التحديث. لا أرقام لكل عملية (ويندوز لا يعطيها بلا تتبّع ETW)، فوجود OneDrive يعمل ليس دليل استهلاك.
كل مسبار PowerShell معزول: فشل أحدها يظهر «غير متاح» لا ملاحظةً. استدعاء واحد مخفي بترميز UTF-8 ومهلة، في خيط الخادم.
"""
import base64
import json
import random
import statistics
import string
import subprocess
import threading
import time
import pssafe

import errlog
import netwatch

CNW = 0x08000000
COOLDOWN_S = 60
PS_TIMEOUT = 45
CANDIDATES = (("1.1.1.1", "Cloudflare"), ("9.9.9.9", "Quad9"), ("8.8.8.8", "Google"))
WARM_NAMES = ("www.google.com", "www.microsoft.com", "www.wikipedia.org", "github.com", "www.youtube.com", "www.apple.com")
COLD_PARENTS = ("google.com", "microsoft.com", "wikipedia.org")
COLD_PER_PARENT = 3
GAIN_MS, GAIN_PCT = 15.0, 0.30
DNS_BUDGET_S = 120   # مهلة كلية لقياس DNS: بلا إنترنت كان يبلغ 4-8 دقائق من مهلات الاستعلامات (مراجعة 07/12)
ROUTES = ("/api/net-audit",)

# مفاتيح Realtek المتحقَّق من معنى قيمها (ValidRegistryValues مقابل ValidDisplayValues على 8852CE، 06/12/2026)
PREFER_BAND = {"0": "بلا تفضيل", "1": "2.4 GHz أولًا", "2": "5 GHz أولًا", "3": "6 GHz أولًا"}
ROAM_LEVEL = {"127": "معطّل", "50": "عالٍ", "60": "متوسط", "80": "منخفض"}
WLAN_POWER = {0: "أقصى أداء", 1: "توفير منخفض", 2: "توفير متوسط", 3: "أقصى توفير"}
DO_MODE = {0: "HTTP فقط", 1: "الشبكة المحلية", 2: "مجموعة", 3: "الإنترنت (يرفع لأجهزة غريبة)", 99: "بسيط", 100: "تجاوز"}

PS = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$ErrorActionPreference = 'Stop'
$o = [ordered]@{}
try {
    $w = Get-NetAdapter -Physical | Where-Object { $_.NdisPhysicalMedium -eq 9 } | Select-Object -First 1
    if ($w) {
        $o.wifi = [ordered]@{ name = $w.Name; desc = $w.InterfaceDescription; up = ($w.Status -eq 'Up')
            props = @(Get-NetAdapterAdvancedProperty -Name $w.Name | ForEach-Object { [ordered]@{ kw = $_.RegistryKeyword; val = ($_.RegistryValue -join ','); disp = [string]$_.DisplayValue } }) }
    }
} catch { $o.wifiErr = [string]$_ }
try {
    $t = (powercfg /qh SCHEME_CURRENT 19cbb8fa-5279-450e-9fac-8a3d5fedd0c1 12bbebe6-58d6-4636-95bb-3217ef867c1a) -join "`n"
    $ac = [regex]::Match($t, 'Current AC Power Setting Index: 0x([0-9a-fA-F]+)'); $dc = [regex]::Match($t, 'Current DC Power Setting Index: 0x([0-9a-fA-F]+)')
    if ($ac.Success -and $dc.Success) { $o.wlanPower = [ordered]@{ ac = [Convert]::ToInt32($ac.Groups[1].Value, 16); dc = [Convert]::ToInt32($dc.Groups[1].Value, 16) } }
} catch { $o.wlanPowerErr = [string]$_ }
try {
    $d = Get-DeliveryOptimizationPerfSnapThisMonth
    $o.do = [ordered]@{ upInet = [int64]$d.UploadInternetBytes; upLan = [int64]$d.UploadLanBytes; downHttp = [int64]$d.DownloadHttpBytes
        downPeers = [int64]$d.DownloadLanBytes + [int64]$d.DownloadInternetBytes; limitReached = [bool]$d.UploadLimitReached
        active = @(Get-DeliveryOptimizationStatus | Where-Object { $_.Status -eq 'Downloading' }).Count }
    $pol = Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\DeliveryOptimization' -ErrorAction SilentlyContinue
    $cfg = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\DeliveryOptimization\Config' -ErrorAction SilentlyContinue
    $o.do.mode = if ($pol -and $null -ne $pol.DODownloadMode) { [int]$pol.DODownloadMode } elseif ($cfg -and $null -ne $cfg.DODownloadMode) { [int]$cfg.DODownloadMode } else { $null }
} catch { $o.doErr = [string]$_ }
try {
    $b = @(Get-BitsTransfer -AllUsers | Where-Object { [string]$_.JobState -in 'Transferring', 'Connecting', 'Queued', 'TransientError' })
    $o.bits = [ordered]@{ n = $b.Count; left = [int64](($b | ForEach-Object { if ($_.BytesTotal -lt [uint64]::MaxValue) { $_.BytesTotal - $_.BytesTransferred } else { 0 } } | Measure-Object -Sum).Sum)
        names = @($b | Select-Object -First 5 | ForEach-Object { [string]$_.DisplayName }) }
} catch { $o.bitsErr = [string]$_ }
$o.svc = [ordered]@{}
foreach ($n in 'wuauserv', 'BITS', 'DoSvc') { $s = Get-Service $n -ErrorAction SilentlyContinue; $o.svc[$n] = if ($s) { [string]$s.Status } else { $null } }
$o | ConvertTo-Json -Depth 5 -Compress
"""


# ───────── PowerShell (مسبار واحد) ─────────
def run_probe():
    """dict من المسبار، أو {"err": نص} إن فشل كله (المهلة أو JSON غير صالح)."""
    enc = base64.b64encode(pssafe.wrap(PS).encode("utf-16-le")).decode("ascii")
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
                           capture_output=True, timeout=PS_TIMEOUT, creationflags=CNW, check=False)
        return parse_probe(r.stdout)
    except subprocess.TimeoutExpired:
        return {"err": "انتهت المهلة"}
    except OSError as e:
        return {"err": str(e)[:120]}


def parse_probe(raw):
    """بايتات المسبار ← dict (خالصة): يتحمّل BOM وأسطرًا قبل JSON."""
    txt = (raw or b"").decode("utf-8-sig", "replace").strip()
    i = txt.find("{")
    try:
        d = json.loads(txt[i:]) if i >= 0 else None
    except ValueError:
        d = None
    return d if isinstance(d, dict) else {"err": "ردّ غير مفهوم"}


# ───────── DNS ─────────
def _median(v):
    v = [x for x in v if x is not None]
    return round(statistics.median(v), 1) if v else None


def _rand_label(n=12):
    return "mw" + "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(n))


def _late(deadline):
    return deadline is not None and time.monotonic() >= deadline


def bench_one(server, dns_time=None, deadline=None):
    """{warm, cold, fail, partial} لخادم واحد: الدافئ يهيّئ الاسم ثم يقيسه، والبارد اسم عشوائي جديد كل مرة.
    deadline (time.monotonic) يوقف الاستعلامات الباقية ويعلّم النتيجة جزئية."""
    dns_time = dns_time or netwatch.dns_time
    warm, cold, fail = [], [], 0
    for n in WARM_NAMES:
        if _late(deadline):
            return {"warm": _median(warm), "cold": _median(cold), "fail": fail, "n": len(warm) + len(cold), "partial": True}
        dns_time(server, n, 2.0)
        v = dns_time(server, n, 2.0)
        fail += v is None
        warm.append(v)
    for p in COLD_PARENTS:
        for _ in range(COLD_PER_PARENT):
            if _late(deadline):
                return {"warm": _median(warm), "cold": _median(cold), "fail": fail, "n": len(warm) + len(cold), "partial": True}
            v = dns_time(server, "%s.%s" % (_rand_label(), p), 2.5)
            fail += v is None
            cold.append(v)
    return {"warm": _median(warm), "cold": _median(cold), "fail": fail, "n": len(warm) + len(cold), "partial": False}


def better(cand, cur):
    """البديل أسرع من الحالي في البارد بهامش ثابت (مطلق ونسبي معًا).
    مراجعة 07/12 (منخفضة): لا توصية بلا قياس الحالي (cur=None: لا خادم IPv4 حالي أو لم يُقس)؛ أما حالي قيس ففشل كله
    (cold=None مع fail) فالبديل الناجح أفضل منه."""
    if cand is None or cand.get("cold") is None or cand.get("fail") or cand.get("partial"):
        return False
    if cur is None or cur.get("partial") or (cur.get("cold") is None and not cur.get("fail")):
        return False
    if cur.get("cold") is None:
        return True
    return cur["cold"] - cand["cold"] >= GAIN_MS and cand["cold"] <= cur["cold"] * (1 - GAIN_PCT)


def bench(current, dns_time=None, deadline=None):
    """جولتان مستقلتان للخوادم الحالية والبديلة ← [{ip, name, current, passes:[..], warm, cold, fail, partial}]، والتوصية.
    بعد deadline (time.monotonic) لا استعلامات أخرى: الصفوف الناقصة partial ولا توصية."""
    servers = [(ip, "الحالي") for ip in current] + [c for c in CANDIDATES if c[0] not in current]
    rows = {ip: {"ip": ip, "name": name, "current": ip in current, "passes": []} for ip, name in servers}
    for _ in range(2):
        for ip, _n in servers:
            rows[ip]["passes"].append(bench_one(ip, dns_time, deadline))
    out = []
    for r in rows.values():
        p = r["passes"]
        r.update(warm=_median([x["warm"] for x in p]), cold=_median([x["cold"] for x in p]), fail=sum(x["fail"] for x in p),
                 partial=any(x.get("partial") for x in p))
        out.append(r)
    cur = [r for r in out if r["current"]]
    best_cur = min(cur, key=lambda r: (r["cold"] is None, r["cold"] or 0)) if cur else None
    wins = [r for r in out if not r["current"]
            and all(better(r["passes"][i], best_cur["passes"][i] if best_cur else None) for i in range(2))]
    pick = min(wins, key=lambda r: r["cold"]) if wins and not any(r["partial"] for r in out) else None
    return out, pick


# ───────── الأحكام (خالصة) ─────────
def _prop(props, kw):
    return next((p.get("val") for p in props or [] if p.get("kw") == kw), None)


def judge(probe, dns_rows, pick, wifi_primary):
    """الملاحظات (lvl, text) والأقسام المعروضة من المسبار وقياس DNS."""
    out = []
    cur = [r for r in dns_rows if r["current"]]
    if any(r.get("partial") for r in dns_rows):
        out.append(("info", "توقّف قياس DNS عند المهلة الكلية (%d ث) قبل اكتماله (الإنترنت بطيء أو منقطع)؛ لا حكم على الخادم الحالي. أعد الفحص لاحقًا."
                    % DNS_BUDGET_S))
    elif pick:
        c = min((r["cold"] for r in cur if r["cold"] is not None), default=None)
        out.append(("warn", "خادم %s (%s) أسرع في الحلّ من خادمك الحالي في جولتين: %s ms مقابل %s ms. غيّره يدويًا من إعدادات المحوّل ثم أعد الفحص."
                    % (pick["name"], pick["ip"], pick["cold"], c if c is not None else "—")))
    elif cur:
        out.append(("ok", "خادم DNS الحالي سريع ولا بديل يتفوّق عليه بهامش ثابت؛ لا تغيّره."))
    w = probe.get("wifi")
    if w:
        tag = "" if wifi_primary else " (الواي فاي ليس مسار حركتك الآن)"
        pb = _prop(w.get("props"), "PreferBand")
        if pb in ("0", "1"):
            out.append(("warn", "البطاقة تفضّل %s: اجعل «Preferred Band» على 5 GHz أولًا من خصائص المحوّل.%s" % (PREFER_BAND[pb], tag)))
        elif pb in ("2", "3"):
            out.append(("ok", "البطاقة تفضّل %s.%s" % (PREFER_BAND[pb], tag)))
    wp = probe.get("wlanPower")
    if wp:
        if wp.get("ac", 0) > 0:
            out.append(("warn", "خطة الطاقة توفّر طاقة الواي فاي على الشاحن (%s): اجعلها «أقصى أداء» من خيارات الطاقة المتقدمة."
                        % WLAN_POWER.get(wp["ac"], wp["ac"])))
        else:
            out.append(("ok", "خطة الطاقة على «أقصى أداء» للواي فاي على الشاحن."))
    do = probe.get("do")
    if do:
        if do.get("upInet", 0) > 50 * 1048576:
            out.append(("warn", "Delivery Optimization رفع %.0f MB هذا الشهر لأجهزة على الإنترنت: اقصره على الشبكة المحلية من إعدادات Windows Update."
                        % (do["upInet"] / 1048576)))
        if do.get("mode") == 3:
            out.append(("info", "Delivery Optimization مضبوط على الرفع لأجهزة الإنترنت."))
        if do.get("active"):
            out.append(("info", "Delivery Optimization ينزّل الآن %d ملفًّا: قد يبطئ التصفح مؤقتًا." % do["active"]))
    b = probe.get("bits")
    if b and b.get("n"):
        out.append(("info", "%d مهمة BITS نشطة في الخلفية (باقٍ نحو %.0f MB)." % (b["n"], (b.get("left") or 0) / 1048576)))
    if not [x for x in out if x[0] == "warn"]:
        out.append(("ok", "لا شيء يحتاج تغييرًا: الإعدادات المقيسة في أفضل حالاتها."))
    return out


def wifi_rows(w):
    """إعدادات المحوّل للعرض: المعروفة بمعناها، والباقي خام بالنص المعروض."""
    rows = []
    for p in (w or {}).get("props") or []:
        kw, val = p.get("kw"), p.get("val")
        known = PREFER_BAND.get(val) if kw == "PreferBand" else ROAM_LEVEL.get(val) if kw == "RegROAMSensitiveLevel" else None
        rows.append({"kw": kw, "val": val, "text": known or p.get("disp"), "known": known is not None})
    return rows


# ───────── الحالة والمسارات ─────────
_lock = threading.Lock()
AUDIT = {"running": False, "ts": None, "err": None, "dns": [], "pick": None, "probe": None, "notes": [], "wifiPrimary": None,
         "partial": False}
_last = {"t": 0.0}


def run():
    try:
        pa = netwatch.primary(netwatch.adapters())
        current = [s for s in (pa or {}).get("dns", []) if "." in s][:2]
        rows, pick = bench(current, deadline=time.monotonic() + DNS_BUDGET_S)
        probe = run_probe()
        wp = bool(pa) and pa.get("ifType") == 71 and bool(netwatch.wifi())
        notes = judge(probe, rows, pick, wp)
        res = dict(dns=rows, pick=pick and {"ip": pick["ip"], "name": pick["name"]}, probe=probe, wifiPrimary=wp,
                   partial=any(r.get("partial") for r in rows),
                   notes=[{"lvl": a, "text": b} for a, b in notes], err=probe.get("err"))
    except Exception as e:  # noqa: BLE001 — فشل الفحص يُعرض نصًا ولا يُسقط الخادم
        errlog.swallowed()
        res = {"err": str(e)[:160]}
    with _lock:
        AUDIT.update(res, running=False, ts=int(time.time()))


def view():
    with _lock:
        a = dict(AUDIT)
    p = a.get("probe") or {}
    return dict(a, wifi=(p.get("wifi") or {}) and {"name": p["wifi"].get("name"), "desc": p["wifi"].get("desc"), "up": p["wifi"].get("up"),
                                                   "rows": wifi_rows(p["wifi"])},
                unavailable=[k[:-3] for k in p if k.endswith("Err")])


def post(route, body, invalidate=lambda: None):
    if route not in ROUTES:
        return None
    with _lock:
        if AUDIT["running"]:
            return 409, {"error": "net audit already running"}
        if 0 <= time.time() - _last["t"] < COOLDOWN_S:   # مراجعة 07/12 البند 14: ختم في المستقبل (رجوع الساعة) يُعدّ منتهيًا
            return 429, {"error": "net audit cooldown"}
        AUDIT.update(running=True, err=None)
        _last["t"] = time.time()
    threading.Thread(target=run, daemon=True).start()
    return 200, {"ok": True}
