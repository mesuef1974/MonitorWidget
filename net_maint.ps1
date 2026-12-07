# net_maint.ps1 — صيانة الشبكة من مهام مجدولة مرتفعة ثابتة فقط (MonitorWidget-Net-Dns / -Renew / -Adapter / -Reset).
# يُنسخ إلى المجلد المحمي بواسطة install_secure_*.ps1 ويعمل من هناك؛ الخادم يطلق المهمة بـ schtasks /run ويقرأ ملف النتيجة.
# القائمة البيضاء: النوع من أربعة فقط مثبَّت في وسيطة المهمة، ولا وسيطة من الخادم: المحوّل يختاره السكربت نفسه
# (صاحب الطريق الافتراضي، وإلا بطاقة الواي فاي الفعلية)، فلا يمسّ VPN ولا المحوّلات الافتراضية.
#   netdns     مسح ذاكرة DNS المؤقتة (Clear-DnsClientCache)
#   netrenew   تحرير عنوان IP وتجديده للمحوّل وحده (يُرفض إن لم يكن DHCP: العنوان الثابت لا يُجدَّد)
#   netadapter إعادة تشغيل المحوّل (تعطيل ثم تفعيل) وانتظار عودة الربط
#   netreset   إعادة ضبط Winsock وTCP/IP (netsh)؛ لا يعيد تشغيل الجهاز بل يعيد rebootRequired
param([Parameter(Mandatory)][ValidateSet('netdns', 'netrenew', 'netadapter', 'netreset')][string]$Kind,
      [string]$Result = 'C:\ProgramData\MonitorWidget\out\clean_net_result.json')
$env:PSModulePath = [string]::Join(';', @([IO.Path]::Combine($PSHOME, 'Modules'), [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'PowerShell\Modules'), [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'WindowsPowerShell\Modules'), [IO.Path]::Combine([Environment]::SystemDirectory, 'WindowsPowerShell\v1.0\Modules')))   # مراجعة 07/12 البند 4: لا وحدات من مجلدات المستخدم (OneDrive\Documents وAppData) في عملية قد تكون مرتفعة
$ErrorActionPreference = 'Stop'
# أقل فاصل بين تشغيلين ناجحين للنوع نفسه (ثوانٍ): يمنع تكرار قطع الاتصال بنقرات متتالية
$MinGapS = @{ netdns = 0; netrenew = 60; netadapter = 60; netreset = 600 }
$t0 = Get-Date
$o = [ordered]@{ ts = [int][DateTimeOffset]::UtcNow.ToUnixTimeSeconds(); kind = $Kind; state = 'error'; ok = $false; adapter = $null;
                 before = $null; after = $null; entries = $null; rebootRequired = $false; lastDone = $null; error = $null }
function Save { $o | ConvertTo-Json -Compress | Set-Content -LiteralPath $Result -Encoding UTF8 }

function Target {
    # المحوّل الفعلي صاحب الطريق الافتراضي بأقل مقياس، وإلا بطاقة الواي فاي الفعلية (قد تكون منفصلة أو معطّلة).
    # مراجعة 07/12 (منخفضة): تُفحص الطرق كلها بترتيب المقياس لا الأولى وحدها؛ فحين يعلو VPN (محوّل افتراضي بلا عتاد) يُتخطّى
    # إلى المحوّل الفعلي الذي يحمل نفقه (إيثرنت مثلًا) بدل القفز إلى الواي فاي. ويلزم بوّابة فعلية (لا 0.0.0.0 الخاصة بالنفق).
    $routes = @(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Where-Object { $_.NextHop -and $_.NextHop -ne '0.0.0.0' } |
                Sort-Object { $_.RouteMetric + $_.InterfaceMetric })
    foreach ($r in $routes) {
        $a = Get-NetAdapter -InterfaceIndex $r.ifIndex -ErrorAction SilentlyContinue
        if ($a -and $a.HardwareInterface -and -not $a.Virtual) { return $a }
    }
    Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Where-Object { $_.NdisPhysicalMedium -eq 9 } | Select-Object -First 1
}
function IPv4([int]$ix) { @(Get-NetIPAddress -InterfaceIndex $ix -AddressFamily IPv4 -ErrorAction SilentlyContinue | ForEach-Object IPAddress) -join ', ' }
function RunHidden([string]$exe, [string[]]$argv, [int]$timeoutS) {
    $p = Start-Process -FilePath $exe -ArgumentList $argv -PassThru -WindowStyle Hidden
    if (-not $p.WaitForExit($timeoutS * 1000)) { try { $p.Kill() } catch { }; throw ('انتهت مهلة {0} ({1} ث)' -f (Split-Path $exe -Leaf), $timeoutS) }
    $p.ExitCode
}
function WaitUp([int]$ix, [int]$timeoutS) {
    # الربط عاد حين يصبح المحوّل Up ويحمل عنوان IPv4 غير 169.254 (عنوان من الراوتر)
    $deadline = (Get-Date).AddSeconds($timeoutS)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 700
        $a = Get-NetAdapter -InterfaceIndex $ix -ErrorAction SilentlyContinue
        $ip = IPv4 $ix
        if ($a -and $a.Status -eq 'Up' -and $ip -and $ip -notmatch '^169\.254\.') { return $true }
    }
    $false
}

try {
    $id = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not $id.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'يلزم تشغيل مرتفع (المهمة المجدولة)' }
    $prev = $null
    if (Test-Path -LiteralPath $Result) { try { $prev = Get-Content -LiteralPath $Result -Raw | ConvertFrom-Json } catch { $prev = $null } }
    if ($prev -and $prev.lastDone) { $o.lastDone = [int]$prev.lastDone }
    $gap = $MinGapS[$Kind]
    if ($gap -gt 0 -and $o.lastDone -and ($o.ts - $o.lastDone) -lt $gap) { throw ('نُفّذ هذا الإجراء قبل أقل من {0} ث؛ انتظر قليلًا' -f $gap) }
    $o.state = 'running'; Save

    if ($Kind -eq 'netdns') {
        $o.entries = @(Get-DnsClientCache -ErrorAction SilentlyContinue).Count
        Clear-DnsClientCache
        $o.ok = $true
    } elseif ($Kind -eq 'netreset') {
        # يمسح طبقات Winsock المضافة (LSP) ويعيد إعدادات TCP/IP إلى الافتراضي؛ العناوين الثابتة تضيع، وVPN قد يحتاج إعادة تثبيت
        $w = RunHidden "$env:SystemRoot\System32\netsh.exe" @('winsock', 'reset') 60
        $i = RunHidden "$env:SystemRoot\System32\netsh.exe" @('int', 'ip', 'reset') 60
        # netsh int ip reset يعيد 1 حين يتعذّر ضبط مفتاح محمي وينجح الباقي؛ Winsock هو الأصل
        $o.ok = ($w -eq 0)
        $o.rebootRequired = $true
        if (-not $o.ok) { $o.error = ('netsh winsock reset أعاد الرمز {0}' -f $w) }
        elseif ($i -ne 0) { $o.error = ('netsh int ip reset أعاد الرمز {0}؛ Winsock أُعيد ضبطه' -f $i) }
    } else {
        $a = Target
        if (-not $a) { throw 'لا محوّل شبكة فعلي (لا طريق افتراضي ولا بطاقة واي فاي)' }
        $o.adapter = $a.Name; $o.before = IPv4 $a.ifIndex
        if ($Kind -eq 'netrenew') {
            if ($a.Status -ne 'Up') { throw ('المحوّل {0} غير متصل؛ جرّب إعادة تشغيله' -f $a.Name) }
            $ipif = Get-NetIPInterface -InterfaceIndex $a.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue
            if (-not $ipif -or $ipif.Dhcp -ne 'Enabled') { throw ('عنوان {0} ثابت (لا DHCP)؛ لا يُجدَّد' -f $a.Name) }
            # باسم المحوّل وحده: ipconfig /renew بلا اسم ينتظر المحوّلات المنفصلة دقائق
            $null = RunHidden "$env:SystemRoot\System32\ipconfig.exe" @('/release', ('"{0}"' -f $a.Name)) 30
            $rc = RunHidden "$env:SystemRoot\System32\ipconfig.exe" @('/renew', ('"{0}"' -f $a.Name)) 60
            $o.ok = (WaitUp $a.ifIndex 20)
            if (-not $o.ok) { $o.error = ('لم يحصل المحوّل على عنوان من الراوتر (ipconfig أعاد {0})' -f $rc) }
        } else {
            Restart-NetAdapter -Name $a.Name -Confirm:$false
            $o.ok = (WaitUp $a.ifIndex 45)
            if (-not $o.ok) { $o.error = 'أُعيد تشغيل المحوّل لكن الربط لم يعد خلال 45 ث' }
        }
        $o.after = IPv4 $a.ifIndex
    }
    $o.state = if ($o.ok) { 'done' } else { 'error' }
    if ($o.ok) { $o.lastDone = $o.ts }
} catch {
    $msg = '' + $_.Exception.Message
    $o.state = 'error'; $o.ok = $false; $o.error = $msg.Substring(0, [Math]::Min(160, $msg.Length))
}
$o.secs = [int]((Get-Date) - $t0).TotalSeconds
Save
