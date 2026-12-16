# النشر المحمي لمرصد الجهاز: الخلفية المرتفعة لا تشغّل شيئًا يكتبه المستخدم العادي (مجلس 19/11/2026، البنود الحرجة 1-3).
#
# المشكلة: مهام الخادم والوكيل والويدجت تعمل بصلاحية مسؤول (قرار المالك 13/11) لكنها كانت تشغّل pythonw من AppData
# والكود من Documents، ورمز ‎.token‎ يقرؤه كل برنامج عادي، وسياسة التنظيف المرتفع في Documents. فأي برنامج بصلاحية
# عادية يعدّل ملفًا منها يعمل مسؤولًا.
#
# ما يفعله (بطلب UAC واحد بلا نافذة، ويشغّله المالك بعد كل دمج بدل restart_agent.ps1):
#   1. يرفض نشر ما لم يُدمج: HEAD يجب أن يكون ضمن origin/main، والكود يُؤخذ من الالتزام (git archive) لا من الشجرة.
#   2. مفسّر Python معزول في ProgramData\MonitorWidget\python: نسخة من المفسّر المثبّت بلا site-packages، بملف ._pth
#      يثبّت sys.path (لا PYTHONPATH ولا site للمستخدم)، وموقّع من PSF.
#   3. الكود في ProgramData\MonitorWidget\app (المسؤولون والنظام: كامل؛ المستخدمون: قراءة وتنفيذ). يُحذف منه ما حُذف
#      من المستودع وفق بيان النشر السابق فقط، فلا تُمسّ البيانات أبدًا.
#   4. أول مرة: تُنقل البيانات (القاعدة والإعدادات والسجلات والحجر والنسخ) من مجلد المستودع إلى app، ويُدوَّر الرمز:
#      ‎.token‎ جديد لا يقرؤه إلا المسؤولون والنظام، و‎.token.read‎ للبرامج العادية يقبله الخادم في GET القرائية وحدها.
#   5. سياسة التنظيف: نسخة محمية في ProgramData\MonitorWidget\cleanup ومهام Cleanup_v2_* تقرؤها هي.
#   6. المهام: الوكيل والخادم من المفسّر والكود المحميين، والمجمّع يعمل داخل الوكيل (تُعطَّل مهمته)، والويدجت من app،
#      ومهمة المجس المحدودة MonitorWidget-CommitProbe (docker وgit وgh بصلاحية المستخدم).
#   7. يعيد التشغيل ويتحقق: الخادم الجديد من المسار المحمي ويجيب admin=true بالرمز الجديد، والويدجت ظهر من app.
#
#   -Rollback : يعيد تعريفات المهام الأصلية وينقل البيانات إلى مجلد المستودع (الرمز المدوَّر يبقى).
#   -RefreshPython : يعيد نسخ المفسّر ولو لم يتغيّر إصداره.
param([switch]$Rollback, [switch]$RefreshPython, [string]$PythonHome = '')
$env:PSModulePath = [string]::Join(';', @([IO.Path]::Combine($PSHOME, 'Modules'), [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'PowerShell\Modules'), [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'WindowsPowerShell\Modules'), [IO.Path]::Combine([Environment]::SystemDirectory, 'WindowsPowerShell\v1.0\Modules')))   # مراجعة 07/12 البند 4: لا وحدات من مجلدات المستخدم (OneDrive\Documents وAppData) في عملية قد تكون مرتفعة
$ErrorActionPreference = 'Stop'
$src = $PSScriptRoot
$secure = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'MonitorWidget'
$app = Join-Path $secure 'app'
$py = Join-Path $secure 'python'
$cleanupDir = Join-Path $secure 'cleanup'
$state = Join-Path $secure 'deploy'
$resultFile = Join-Path $state 'last_result.txt'   # في مجلد محمي لا في مجلد المستخدم (لا يكتب المسؤول عبر وصلة زرعها غيره)
$port = 47832
$userPolicy = Join-Path ([Environment]::GetFolderPath('UserProfile')) 'Documents\Scripts\Cleanup\v2\cleanup-policy.json'
$protPolicy = Join-Path $cleanupDir 'cleanup-policy.json'
$backendTasks = @('MonitorWidget-Agent', 'MonitorWidget-Server-Logon', 'MonitorWidget-Collector', 'MonitorWidget-Launch')
$probeTask = 'MonitorWidget-CommitProbe'
$policyTasks = @('Cleanup_v2_Daily', 'Cleanup_v2_Weekly', 'Cleanup_v2_Monthly', 'Cleanup_v2_Quarterly')
# ما لا يُنقل من مجلد المستودع أبدًا: أدوات التطوير، وملفات المالك غير المتتبَّعة، ونسخ التحرير، والرموز القديمة (تُحذف).
$keepInSource = @('.git', '.claude', '.ruff_cache', '__pycache__', 'tests', 'docs', 'data', 'web', '.github',
    '.token', '.token.old', '.token.read', '.protected-launch', 'crash.dmp', 'crash_analysis.txt', 'proc_report.txt',
    'purge.exe', 'purge_mode.txt', 'install_purge.ok')
# ما لا يُنسخ من الالتزام إلى app: ليس جزءًا من التطبيق الحي. أدوات التثبيت والتشخيص لمرة واحدة يشغّلها المالك من المستودع،
# وملاحظات التطوير لا يقرؤها التطبيق (البند 37 من المجلس 19/11)؛ وما نُشر منها قبلًا يحذفه بيان النشر في Install-Code.
$notShipped = '^((tests|docs|\.github|\.claude)/|(install_secure_[^/]*\.ps1|unify_python_[^/]*\.ps1|register_boot_trace\.ps1|_register_admin_probe\.ps1|build_secure_install\.py|restore_test\.py|analyze_dump\.ps1|proc_report\.ps1|CLAUDE\.md|CHANGES_[^/]*\.md)$)'

$id = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $id.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $exe = (Get-Process -Id $PID).Path
    $argv = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', ('"' + $PSCommandPath + '"'))
    if ($Rollback) { $argv += '-Rollback' }
    if ($RefreshPython) { $argv += '-RefreshPython' }
    if ($PythonHome) { $argv += @('-PythonHome', ('"' + $PythonHome + '"')) }
    $t0 = Get-Date
    try { $p = Start-Process $exe -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList $argv }
    catch { Write-Error 'رُفض طلب صلاحية المسؤول؛ لم يتغيّر شيء.' -ErrorAction Continue; exit 1 }
    # نتيجة هذا التشغيل وحده: ملف أقدم من بدء الطلب نتيجةُ تشغيل سابق (السكربت المرتفع سقط قبل أن يكتب)
    if ((Test-Path -LiteralPath $resultFile) -and (Get-Item -LiteralPath $resultFile).LastWriteTime -ge $t0) { Get-Content -LiteralPath $resultFile -Encoding UTF8 }
    else { 'لم يكتب السكربت المرتفع نتيجة هذا التشغيل (سقط قبل البدء؛ رمز الخروج ' + $p.ExitCode + ').' }
    exit $p.ExitCode
}

# git بمساره الثابت في Program Files (لا يكتبه إلا المسؤولون)، لا من PATH: على PATH الجهاز C:\tools\git قبله ويكتبه
# المستخدمون المصادَقون، فكان git المزروع هناك يُشغَّل مسؤولًا (مراجعة 07/12). والمسار الكامل يتجنّب أيضًا دالة باسم git
# تستدعي نفسها (فشل النشر الأول 19/11: call depth overflow).
$gitExe = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'Git\cmd\git.exe'
if (-not (Test-Path -LiteralPath $gitExe -PathType Leaf)) { Set-Content -LiteralPath $resultFile -Value "لا git في $gitExe؛ ثبّت Git for Windows." -Encoding UTF8; exit 1 }
# git بلا إعدادات النظام ولا المستخدم ولا كائنات بديلة ولا مطالبة: الإعدادات العامة يكتبها المستخدم (مرشّحات وأوامر تُنفَّذ)
$env:GIT_CONFIG_NOSYSTEM = '1'; $env:GIT_CONFIG_GLOBAL = '/dev/null'; $env:GIT_NO_REPLACE_OBJECTS = '1'; $env:GIT_TERMINAL_PROMPT = '0'
$gitSafe = @('-c', 'core.quotePath=false', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=NUL', '-c', 'http.sslBackend=schannel',
    '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always', '-c', 'protocol.file.allow=always')
# مراجعة 07/12 البند 3: المستودع يكتبه المستخدم العادي، فمرجعه origin/main المحلي وكائناته لا يُوثق بها. الكود يُؤخذ من مرآة
# محمية يجلبها النشر من GitHub مباشرة (index-pack يتحقق من بصمة كل كائن)، والمستودع المحلي يعطي رقم الالتزام وحده.
$mirror = Join-Path $state 'repo.git'
$upstream = 'https://github.com/mesuef1974/MonitorWidget.git'
$log = New-Object System.Collections.Generic.List[string]
function Say([string]$m) { $log.Add(('{0:HH:mm:ss} {1}' -f (Get-Date), $m)) }
$admins = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')
$system = New-Object Security.Principal.SecurityIdentifier('S-1-5-18')

function Invoke-Git([string[]]$Where, [string[]]$GitArgs, [switch]$Test) {
    # Continue محليًا: في Windows PowerShell 5.1 يرمي Stop على أي سطر في stderr من أمر أصلي
    $ErrorActionPreference = 'Continue'
    if ($Test) { & $gitExe @gitSafe @Where @GitArgs 2>$null | Out-Null; return ($LASTEXITCODE -eq 0) }
    # الأسماء غير اللاتينية: core.quotePath=false يمنع git من اقتباسها بثمانيات ("docs\330\245...")، وناتجه UTF-8
    # يُفكّ بـ UTF-8 لا بصفحة الرموز الافتراضية للطرفية (فشل النشر الثاني 19/11 عند docs/<اسم عربي>).
    $enc = [Console]::OutputEncoding
    [Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
    try { $out = @(& $gitExe @gitSafe @Where @GitArgs 2>&1) }
    finally { [Console]::OutputEncoding = $enc }
    if ($LASTEXITCODE -ne 0) { throw ('git ' + ($GitArgs -join ' ') + ': ' + ($out -join ' ')) }
    $out | Where-Object { $_ -is [string] -and $_ -ne '' }   # بلا مخرجات = لا عناصر (لا $null واحد يُعدّ عنصرًا)
}
# المستودع يملكه المستخدم والعملية مسؤول: safe.directory لهذا المجلد وحده
function Invoke-RepoGit([string[]]$GitArgs) { Invoke-Git @('-c', ('safe.directory=' + ($src -replace '\\', '/')), '-C', $src) $GitArgs }
function Test-RepoGit([string[]]$GitArgs) { Invoke-Git @('-c', ('safe.directory=' + ($src -replace '\\', '/')), '-C', $src) $GitArgs -Test }
function Invoke-MirrorGit([string[]]$GitArgs) { Invoke-Git @('--git-dir=' + $mirror) $GitArgs }
function Test-MirrorGit([string[]]$GitArgs) { Invoke-Git @('--git-dir=' + $mirror) $GitArgs -Test }

function Sync-Mirror {
    # مرآة عارية في deploy المحمي، تُجلب main إليها من GitHub في كل نشر (تزايديًّا بعد الأول)
    if ((Test-Path -LiteralPath $mirror) -and ((Get-Item -LiteralPath $mirror -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw "$mirror وصلة لا مجلد." }
    if (-not (Test-Path -LiteralPath (Join-Path $mirror 'HEAD'))) {
        Remove-Item -LiteralPath $mirror -Recurse -Force -ErrorAction SilentlyContinue
        Invoke-Git @() @('init', '--quiet', '--bare', $mirror) | Out-Null
    }
    Invoke-MirrorGit @('fetch', '--quiet', '--no-tags', '--no-recurse-submodules', $upstream, '+refs/heads/main:refs/remotes/upstream/main') | Out-Null
    [string](Invoke-MirrorGit @('rev-parse', 'refs/remotes/upstream/main'))
}

$icacls = Join-Path ([Environment]::SystemDirectory) 'icacls.exe'
function Invoke-Icacls([string[]]$IcArgs, [switch]$WarnOnly) {
    # مراجعة 07/12 البند 11: كان رمز خروج icacls يُهمل فيُعلن «حُصّنت» ولو فشل نقل الملكية
    $out = @(& $icacls @IcArgs 2>&1)
    if ($LASTEXITCODE -ne 0) {
        $msg = 'icacls ' + ($IcArgs -join ' ') + ': ' + ((@($out) | Select-Object -Last 2) -join ' ')
        if ($WarnOnly) { Say ('تحذير: ' + $msg) } else { throw $msg }
    }
}

function Get-Listeners {
    # كل العمليات المستمعة على منفذ الخادم (لا PID يعلنه المستجيب نفسه في /api/healthz)
    @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object { [int]$_.OwningProcess } | Sort-Object -Unique)
}

function Test-OurServer([int]$ProcId) {
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$ProcId"
    return [bool]($proc -and ([string]$proc.ExecutablePath).StartsWith($py, [StringComparison]::OrdinalIgnoreCase) -and
        [string]$proc.CommandLine -match [regex]::Escape((Join-Path $app 'server.py')))
}

function Get-ServerPid {
    try { [int](Invoke-RestMethod "http://127.0.0.1:$port/api/healthz" -TimeoutSec 3).pid }
    catch { if ($_.Exception.Response) { -1 } else { 0 } }
}

function Set-AdminOnly([string]$Path) {
    # ملف لا يقرؤه إلا المسؤولون والنظام، مالكه المسؤولون، بلا وراثة
    $acl = New-Object Security.AccessControl.FileSecurity
    $acl.SetOwner($admins)
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($s in @($admins, $system)) {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($s, 'FullControl', 'Allow')))
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
}

function Write-Secret([string]$Path, [switch]$AdminOnly) {
    # الملف يُنشأ فارغًا ويُقفل قبل كتابة القيمة، فلا تمرّ لحظة يكون فيها مقروءًا بالوراثة
    $bytes = New-Object byte[] 24
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $value = [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    Remove-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    [IO.File]::WriteAllText($Path, '')
    if ($AdminOnly) { Set-AdminOnly $Path }
    [IO.File]::WriteAllText($Path, $value, (New-Object Text.UTF8Encoding($false)))
    $value
}

function Reset-Tree([string]$Path) {
    # الملكية للمسؤولين ثم الصلاحيات موروثة من المجلد المحمي (المستخدم المالك يستطيع تغيير صلاحيات ملفه، فلا يبقى مالكًا)
    Invoke-Icacls @($Path, '/setowner', '*S-1-5-32-544', '/T', '/C', '/Q')
    Invoke-Icacls @($Path, '/reset', '/T', '/C', '/Q')
}

function Set-TaskExecXml([string]$Xml, [string]$Command, [string]$Arguments, [string]$WorkDir) {
    # يبدّل الأمر ووسائطه ومجلد العمل وحدها؛ المشغّلات والمبدأ والإعدادات تبقى كما هي
    $doc = New-Object System.Xml.XmlDocument
    $doc.PreserveWhitespace = $true
    $doc.LoadXml($Xml)
    $ns = $doc.DocumentElement.NamespaceURI
    $m = New-Object System.Xml.XmlNamespaceManager($doc.NameTable)
    $m.AddNamespace('t', $ns)
    $execs = @($doc.SelectNodes('/t:Task/t:Actions/t:Exec', $m))
    if ($execs.Count -ne 1) { throw 'تعريف المهمة بلا أمر واحد واضح؛ لم يُعدَّل.' }
    foreach ($pair in @(@('Command', $Command), @('Arguments', $Arguments), @('WorkingDirectory', $WorkDir))) {
        if ([string]::IsNullOrEmpty($pair[1])) { continue }   # $null الممرَّر إلى [string] يصل ''؛ الفارغ = لا تبديل
        $node = $execs[0].SelectSingleNode('t:' + $pair[0], $m)
        if (-not $node) { $node = $execs[0].AppendChild($doc.CreateElement($pair[0], $ns)) }
        $node.InnerText = $pair[1]
    }
    $doc.OuterXml
}

function Stop-Backend {
    foreach ($n in $backendTasks) { Stop-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue }
    $roots = '(' + [regex]::Escape($src) + '|' + [regex]::Escape($app) + ')'
    $pyRx = $roots + '[\\/](agent|server|collector)\.py'
    $psRx = $roots + '[\\/](widget|app_shell)\.ps1'
    $all = Get-CimInstance Win32_Process
    $victims = @($all | Where-Object {
            ($_.Name -in 'python.exe', 'pythonw.exe' -and $_.CommandLine -match $pyRx) -or
            ($_.Name -in 'pwsh.exe', 'powershell.exe' -and $_.CommandLine -match $psRx -and $_.ProcessId -ne $PID) })
    $victims | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    for ($i = 0; $i -lt 30 -and (Get-ServerPid) -ne 0; $i++) { Start-Sleep -Milliseconds 500 }
    if ((Get-ServerPid) -ne 0) { throw 'ما زال خادم يستمع على المنفذ بعد الإيقاف؛ لم يُنشر شيء.' }
    Say ('أُوقفت الخلفية والويدجت (' + $victims.Count + ' عملية).')
}

function Save-TaskXml([string]$Dir) {
    New-Item -ItemType Directory -Force -Path $Dir | Out-Null
    foreach ($n in ($backendTasks + $policyTasks)) {
        if (Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue) {
            Set-Content -LiteralPath (Join-Path $Dir ($n + '.xml')) -Value (Export-ScheduledTask -TaskName $n) -Encoding Unicode
        }
    }
}

function Restore-TaskXml([string]$Dir) {
    foreach ($f in Get-ChildItem -LiteralPath $Dir -Filter '*.xml') {
        Register-ScheduledTask -TaskName $f.BaseName -Xml (Get-Content -LiteralPath $f.FullName -Raw) -Force | Out-Null
    }
}

function Set-PythonPath([string]$Dir) {
    # ._pth يجعل sys.path هذه الأسطر وحدها ويعطّل site وPYTHON* (عزل تام عن مجلدات المستخدم). app أولًا: مع ._pth لا يُضاف
    # مجلد السكربت إلى sys.path، فلو سبقته Lib لحُمّلت sched القياسية بدل sched.py في المشروع (فشل النشر الثالث 19/11:
    # /api/mini يعيد 500 بـ module 'sched' has no attribute 'next_run'؛ صارت mwsched.py في البند 19 من المجلس، وcheck_all يمنع
    # أي اسم قياسي، فالترتيب الآن عزل لا شرط استيراد). يُكتب في كل تشغيل لأن نسخ المفسّر يُتخطّى إن طابق.
    $dll = Get-ChildItem -LiteralPath $Dir -Filter 'python3*.dll' | Where-Object Name -ne 'python3.dll' | Select-Object -First 1
    if (-not $dll) { throw "لا مكتبة python3XX.dll في $Dir." }
    $pth = Join-Path $Dir ($dll.BaseName + '._pth')
    $want = [string[]]@('..\app', 'Lib', 'DLLs')
    $have = if (Test-Path -LiteralPath $pth) { [string[]]@([IO.File]::ReadAllLines($pth)) } else { @() }
    if (($have -join '|') -ne ($want -join '|')) {
        [IO.File]::WriteAllLines($pth, $want, (New-Object Text.UTF8Encoding($false)))
        Say ('ترتيب sys.path في المفسّر المحمي: ' + ($want -join '، '))
    }
    # ForEach-Object يفكّ المصفوفة: في PowerShell 5.1 يُخرج ConvertFrom-Json مصفوفة JSON كائنًا واحدًا، فتصل المسارات كلها
    # نصًّا واحدًا إلى GetFullPath ويرفضه (فشل نشر 01/12 حين شُغّل السكربت بـ powershell.exe).
    $paths = @(& (Join-Path $Dir 'python.exe') -c 'import sys,json,sqlite3,ctypes;print(json.dumps(sys.path))' | ConvertFrom-Json | ForEach-Object { $_ })
    $bad = @($paths | Where-Object { $_ -and -not ([IO.Path]::GetFullPath($_)).StartsWith($secure, [StringComparison]::OrdinalIgnoreCase) })
    if ($bad.Count) { throw ('المفسّر المحمي يبحث خارج المجلد المحمي: ' + ($bad -join '; ')) }
    if (-not $paths.Count -or ([IO.Path]::GetFullPath($paths[0])).TrimEnd('\') -ne ([IO.Path]::GetFullPath((Join-Path $Dir '..\app'))).TrimEnd('\')) {
        throw ('أول sys.path في المفسّر المحمي ليس app: ' + ($paths -join '; '))
    }
}

function Install-Python {
    $srcHome = $PythonHome
    if (-not $srcHome) {
        $t = Get-ScheduledTask -TaskName 'MonitorWidget-Agent' -ErrorAction SilentlyContinue
        $exe = if ($t) { [string]$t.Actions[0].Execute } else { '' }
        if ($exe -and -not $exe.StartsWith($secure, [StringComparison]::OrdinalIgnoreCase)) { $srcHome = Split-Path -Parent $exe }
    }
    $have = Join-Path $py 'pythonw.exe'
    if (-not $srcHome) {
        if (Test-Path -LiteralPath $have) { Say 'المفسّر المحمي موجود؛ لم يُنسخ.'; return }
        throw 'لا مفسّر محمي ولا مصدر له؛ مرّر -PythonHome.'
    }
    $srcExe = Join-Path $srcHome 'python.exe'
    if (-not (Test-Path -LiteralPath $srcExe)) { throw "لا python.exe في $srcHome" }
    $sig = Get-AuthenticodeSignature -LiteralPath $srcExe
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'Python Software Foundation') { throw 'مفسّر المصدر غير موقّع من PSF توقيعًا صالحًا.' }
    $want = (Get-Item -LiteralPath $srcExe).VersionInfo.FileVersion
    $cur = if (Test-Path -LiteralPath (Join-Path $py 'python.exe')) { (Get-Item -LiteralPath (Join-Path $py 'python.exe')).VersionInfo.FileVersion } else { '' }
    if ($cur -eq $want -and -not $RefreshPython) { Say "المفسّر المحمي $cur مطابق؛ لم يُنسخ."; return }
    $tmp = $py + '.new'
    if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }
    $skip = @('Lib\site-packages', 'Lib\test', 'Lib\idlelib', 'Lib\tkinter', 'Lib\turtledemo', 'Lib\ensurepip', 'Scripts', 'Doc', 'include', 'libs', 'tcl', 'Tools', 'share') |
        ForEach-Object { Join-Path $srcHome $_ }
    & robocopy $srcHome $tmp /E /COPY:DAT /R:1 /W:1 /NFL /NDL /NJH /NJS /NP /XD @skip | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "فشل نسخ المفسّر (robocopy $LASTEXITCODE)." }
    $dll = Get-ChildItem -LiteralPath $tmp -Filter 'python3*.dll' | Where-Object Name -ne 'python3.dll' | Select-Object -First 1
    if (-not $dll) { throw 'لا مكتبة python3XX.dll في النسخة.' }
    # مراجعة 07/12 البند 20: كل ثنائي في النسخة (لا python.exe وحده) موقّع من PSF أو Microsoft، ويُفحص المنسوخ لا المصدر
    $unsigned = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Include '*.exe', '*.dll', '*.pyd' | Where-Object {
            $sg = Get-AuthenticodeSignature -LiteralPath $_.FullName
            -not (($sg.Status -eq 'Valid' -and $sg.SignerCertificate.Subject -match 'Python Software Foundation') -or (Test-MicrosoftSigned $_.FullName)) })
    if ($unsigned.Count) {
        Remove-Item -LiteralPath $tmp -Recurse -Force
        throw ('ثنائيات غير موقّعة من PSF أو Microsoft في المفسّر المصدر: ' + (($unsigned | Select-Object -First 5 | ForEach-Object { $_.Name }) -join '، '))
    }
    Set-PythonPath $tmp
    if (Test-Path -LiteralPath $py) { Remove-Item -LiteralPath $py -Recurse -Force }
    Move-Item -LiteralPath $tmp -Destination $py
    Reset-Tree $py
    Say "نُسخ المفسّر المحمي $want من $srcHome (sys.path محصور في $secure)."
}

function Install-Code([string]$Commit) {
    $stage = Join-Path $state 'staging'
    $zip = Join-Path $state 'release.zip'
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
    Invoke-MirrorGit @('archive', '--format=zip', '-o', $zip, $Commit) | Out-Null   # من المرآة المحمية لا من المستودع
    Expand-Archive -LiteralPath $zip -DestinationPath $stage
    Remove-Item -LiteralPath $zip -Force
    $files = @(Invoke-MirrorGit @('ls-tree', '-r', '--name-only', $Commit) | Where-Object { $_ -notmatch $notShipped })
    New-Item -ItemType Directory -Force -Path $app | Out-Null
    $manifestPath = Join-Path $app '.deployment\manifest.json'
    $rolledBack = Join-Path $app '.deployment\manifest.rolledback.json'   # بيان نُحّي بالتراجع: قائمة الحذف وحدها
    $old = @()
    if (Test-Path -LiteralPath $manifestPath) { $old = @((Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json).files) }
    elseif (Test-Path -LiteralPath $rolledBack) { $old = @((Get-Content -LiteralPath $rolledBack -Raw | ConvertFrom-Json).files) }
    foreach ($rel in $files) {
        $from = Join-Path $stage ($rel -replace '/', '\')
        $to = Join-Path $app ($rel -replace '/', '\')
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $to) | Out-Null
        Copy-Item -LiteralPath $from -Destination $to -Force
    }
    $gone = @($old | Where-Object { $_ -notin $files })
    foreach ($rel in $gone) { Remove-Item -LiteralPath (Join-Path $app ($rel -replace '/', '\')) -Force -ErrorAction SilentlyContinue }
    Remove-Item -LiteralPath $stage -Recurse -Force
    Remove-Item -LiteralPath (Join-Path $app '.protected-launch') -Force -ErrorAction SilentlyContinue   # في app يشغّل الويدجت مباشرة
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $manifestPath) | Out-Null
    [ordered]@{ destination = $app; commit = $Commit; deployedAt = (Get-Date).ToString('o'); files = $files } |
        ConvertTo-Json -Depth 3 | Set-Content -LiteralPath $manifestPath -Encoding UTF8
    Remove-Item -LiteralPath $rolledBack -Force -ErrorAction SilentlyContinue
    foreach ($rel in $files) { Invoke-Icacls @((Join-Path $app ($rel -replace '/', '\')), '/setowner', '*S-1-5-32-544', '/C', '/Q') }
    Say ('نُشر الالتزام ' + $Commit.Substring(0, 7) + ' إلى app: ' + $files.Count + ' ملفًا، وحُذف ' + $gone.Count + '.')
}

function Update-Bin {
    # مراجعة 16/12: سكربتات bin المرتفعة كانت تبقى قديمة بعد كل نشر (إصلاح PSModulePath لم يصلها) ولا يكشف ذلك شيء. تُحدَّث هنا
    # من app، أي من الالتزام نفسه الذي جاء من المرآة المحمية؛ وأول تثبيت ومهامه يبقيان لـ install_secure.
    $bin = Join-Path $secure 'bin'
    if (-not (Test-Path -LiteralPath (Join-Path $bin 'healthprobe.ps1') -PathType Leaf)) { Say 'مجلد bin غير مثبّت؛ لم يُحدَّث (شغّل install_secure).'; return }
    $done = @()
    foreach ($n in 'healthprobe.ps1', 'winold_delete.ps1', 'elevated_clean.ps1', 'gpu_dwm_restart.ps1', 'net_maint.ps1', 'mwsafedel.cs') {
        $from = Join-Path $app $n; $to = Join-Path $bin $n
        $want = (Get-FileHash -Algorithm SHA256 -LiteralPath $from).Hash
        if ((Test-Path -LiteralPath $to -PathType Leaf) -and (Get-FileHash -Algorithm SHA256 -LiteralPath $to).Hash -eq $want) { continue }
        Copy-Item -LiteralPath $from -Destination $to -Force
        if ((Get-FileHash -Algorithm SHA256 -LiteralPath $to).Hash -ne $want) { throw "تعذّر تحديث $to." }
        Invoke-Icacls @($to, '/setowner', '*S-1-5-32-544', '/C', '/Q')
        $done += $n
    }
    Say $(if ($done.Count) { 'حُدّثت سكربتات bin المرتفعة: ' + ($done -join '، ') } else { 'سكربتات bin مطابقة للالتزام.' })
}

function Set-AdminProbeTask {
    # المسبار المرتفع كل 30 دقيقة: pwsh -WindowStyle Hidden يومض نافذة قبل أن يختفي؛ conhost --headless لا نافذة له
    $n = 'MonitorWidget-AdminProbe'
    $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
    if (-not $t) { return }
    $a = @($t.Actions)[0]
    if ((Split-Path -Leaf ([string]$a.Execute)) -ne 'pwsh.exe') { return }
    $xml = Export-ScheduledTask -TaskName $n
    Set-Content -LiteralPath (Join-Path $runBackup ($n + '.xml')) -Value $xml -Encoding Unicode
    $arg = '--headless "' + $a.Execute + '" ' + $a.Arguments
    Register-ScheduledTask -TaskName $n -Xml (Set-TaskExecXml $xml (Join-Path ([Environment]::SystemDirectory) 'conhost.exe') $arg '') -Force | Out-Null
    Say "$n تعمل بلا نافذة (conhost --headless)."
}

function Update-QuarantinePaths([string]$Db, [string]$From, [string]$To) {
    # الحجر يخزّن مسار كل عنصر مطلقًا (quarantine.qpath)، والمخزن يرفض ما خرج عن جذره: بعد النقل يُبدَّل البادئ القديم
    # بالجديد، وإلا تعذّر استرجاع المحجوز قبل النشر وتفريغه.
    if (-not (Test-Path -LiteralPath $Db)) { return }
    $fix = Join-Path $state 'fix_qpath.py'
    $code = @'
import sqlite3, sys
db, old, new = sys.argv[1:4]
sep = "\\"
old, new = old.rstrip(sep) + sep, new.rstrip(sep) + sep
c = sqlite3.connect(db, timeout=30)
has = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='quarantine'").fetchone()
n = 0
if has:
    n = c.execute("UPDATE quarantine SET qpath = ? || substr(qpath, ?) WHERE lower(substr(qpath, 1, ?)) = lower(?)",
                  (new, len(old) + 1, len(old), old)).rowcount
    c.commit()
c.close()
print(n)
'@
    [IO.File]::WriteAllText($fix, $code, (New-Object Text.UTF8Encoding($false)))
    $n = & (Join-Path $py 'python.exe') $fix $Db $From $To
    if ($LASTEXITCODE -ne 0) { throw 'تعذّر تحديث مسارات الحجر في القاعدة.' }
    Remove-Item -LiteralPath $fix -Force
    Say ('حُدّثت مسارات الحجر في القاعدة: ' + (($n | Select-Object -Last 1) -as [string]) + ' عنصرًا.')
}

function Move-Data {
    $marker = Join-Path $state 'migrated.json'
    $moved = New-Object System.Collections.Generic.List[string]
    # العلامة تُكتب بعد كل عنصر (complete=false) لا في النهاية وحدها: إن فشل نقلٌ في المنتصف عرف الإرجاع أن بعض البيانات
    # صار في app فلا يعيد المهام القديمة (تنشئ قاعدة فارغة في المستودع)، والتشغيل التالي يستأنف، و-Rollback يعيد ما نُقل.
    if (Test-Path -LiteralPath $marker) {
        $prev = Get-Content -LiteralPath $marker -Raw | ConvertFrom-Json
        if ($prev.complete -ne $false) { return $false }   # علامة قديمة بلا الحقل = نقل مكتمل
        foreach ($n in @($prev.items)) { $moved.Add([string]$n) }
        Say ('استئناف نقل بيانات لم يكتمل (' + $moved.Count + ' عنصرًا نُقل سابقًا).')
    }
    $writeMarker = {
        param([bool]$Done)
        [IO.File]::WriteAllText($marker, ([ordered]@{ at = (Get-Date).ToString('o'); complete = $Done; items = $moved.ToArray() } | ConvertTo-Json),
            (New-Object Text.UTF8Encoding($false)))
    }
    foreach ($item in Get-ChildItem -LiteralPath $src -Force) {
        $n = $item.Name
        if ($n -in $keepInSource -or $n -like '*.bak*' -or $n -like '*.edit_pending_*') { continue }
        if (@(Invoke-RepoGit @('ls-files', '--', $n)).Count) { continue }            # متتبَّع: كود لا بيانات
        if (-not (Test-RepoGit @('check-ignore', '-q', '--', $n))) { continue }   # غير متتبَّع وغير متجاهَل: ملفات المالك، تُترك
        $to = Join-Path $app $n
        if (Test-Path -LiteralPath $to) {
            if ($item.PSIsContainer) {
                & robocopy $item.FullName $to /E /MOVE /COPY:DAT /R:1 /W:1 /NFL /NDL /NJH /NJS /NP | Out-Null
                if ($LASTEXITCODE -ge 4) { throw "فشل دمج المجلد $n (robocopy $($LASTEXITCODE): 4 تعارض بين ملف ومجلد، 8 فأكثر خطأ نسخ)." }
            }
            else { Move-Item -LiteralPath $item.FullName -Destination $to -Force }
        }
        else { Move-Item -LiteralPath $item.FullName -Destination $to }   # القرص نفسه: إعادة تسمية فورية حتى للحجر الكبير
        if ($n -notin $moved) { $moved.Add($n) }
        & $writeMarker $false
    }
    Reset-Tree $app
    Update-QuarantinePaths (Join-Path $app 'monitor.db') (Join-Path $src 'quarantine') (Join-Path $app 'quarantine')
    & $writeMarker $true
    Say ('نُقلت البيانات إلى app: ' + ($moved -join '، '))
    $true
}

function Set-Tokens([bool]$Rotate) {
    $full = Join-Path $app '.token'
    $read = Join-Path $app '.token.read'
    if ($Rotate -or -not (Test-Path -LiteralPath $full)) { Write-Secret $full -AdminOnly | Out-Null; Say 'دُوِّر الرمز الكامل (لا يقرؤه إلا المسؤولون والنظام).' }
    else { Set-AdminOnly $full }
    if ($Rotate -or -not (Test-Path -LiteralPath $read)) { Write-Secret $read | Out-Null; Say 'أُنشئ رمز القراءة (GET القرائية وحدها).' }
    foreach ($n in '.token', '.token.old') { Remove-Item -LiteralPath (Join-Path $src $n) -Force -ErrorAction SilentlyContinue }
}

function Set-PolicyTasks {
    if (-not (Test-Path -LiteralPath $protPolicy)) {
        if (-not (Test-Path -LiteralPath $userPolicy)) { throw "لا سياسة تنظيف في $userPolicy لزرع نسختها المحمية." }
        Copy-Item -LiteralPath $userPolicy -Destination $protPolicy
        Invoke-Icacls @($protPolicy, '/setowner', '*S-1-5-32-544', '/C', '/Q')
        Invoke-Icacls @($protPolicy, '/reset', '/C', '/Q')
        Say 'زُرعت النسخة المحمية من سياسة التنظيف.'
    }
    foreach ($n in $policyTasks) {
        $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
        if (-not $t) { continue }
        $a = [string]$t.Actions[0].Arguments
        $fixed = [regex]::Replace($a, '-PolicyPath\s+("[^"]*"|\S+)', ('-PolicyPath "' + $protPolicy + '"'))
        if ($fixed -eq $a) { continue }
        $xml = Set-TaskExecXml (Export-ScheduledTask -TaskName $n) $null $fixed $null
        Register-ScheduledTask -TaskName $n -Xml $xml -Force | Out-Null
        Say "$n تقرأ السياسة المحمية."
    }
}

function Set-BackendTasks {
    $pyw = Join-Path $py 'pythonw.exe'
    $map = @{
        'MonitorWidget-Agent'        = @($pyw, ('"' + (Join-Path $app 'agent.py') + '"'), $app)
        'MonitorWidget-Server-Logon' = @($pyw, ('"' + (Join-Path $app 'server.py') + '"'), $app)
        'MonitorWidget-Launch'       = @((Join-Path ([Environment]::SystemDirectory) 'wscript.exe'), ('"' + (Join-Path $app 'launch_mini.vbs') + '"'), $app)
    }
    foreach ($n in $map.Keys) {
        if (-not (Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue)) { throw "المهمة $n غير مسجّلة." }
        $v = $map[$n]
        Register-ScheduledTask -TaskName $n -Xml (Set-TaskExecXml (Export-ScheduledTask -TaskName $n) $v[0] $v[1] $v[2]) -Force | Out-Null
    }
    # النشر المحمي يجمع داخل الوكيل المرتفع (agent.register_protected_collector)؛ مهمة المجمّع المستقلة (Highest على pythonw
    # في مجلد المستخدم) يُلغى تسجيلها لا تعطيلها فقط (البند 4 من المجلس 19/11). تعريفها محفوظ في tasks-original للتراجع.
    if (Get-ScheduledTask -TaskName 'MonitorWidget-Collector' -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName 'MonitorWidget-Collector' -Confirm:$false }
    # البند 24 من المجلس 19/11 حذف تفريغ قائمة الانتظار ومجموعات العمل، وقرار المالك 20/11/2026 حذف التفريغ الخفيف (يحرّر نحو 3 MB)
    foreach ($n in 'MemoryPurge-Standby', 'MemoryPurge-Deep', 'MemoryPurge-Light') {
        if (Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName $n -Confirm:$false }
    }
    # نسخة المستودع من launch_mini.vbs تحيل إلى المهمة بدل تشغيل ويدجت من مجلد يكتبه المستخدم
    [IO.File]::WriteAllText((Join-Path $src '.protected-launch'), '')
    Say 'المهام تشغّل المفسّر والكود المحميين؛ المجمّع داخل الوكيل.'
}

function Set-ProbeTask {
    # البند 9 من المجلس 19/11: docker وgit وgh في مستودعات المستخدم لا تعمل مرتفعة (إعداداتها وإضافاتها يكتبها المستخدم).
    # مهمة ثابتة بصلاحية محدودة يُطلقها الخادم عند فتح صفحة الذاكرة (commitmap.PROBE_TASK)، من المفسّر والكود المحميين،
    # وتكتب نتيجتها في LOCALAPPDATA للمستخدم فيقرؤها الخادم بتحقق صارم. حساب المهمة حساب الوكيل نفسه.
    $user = (Get-ScheduledTask -TaskName 'MonitorWidget-Agent').Principal.UserId
    $a = New-ScheduledTaskAction -Execute (Join-Path $py 'pythonw.exe') -Argument ('"' + (Join-Path $app 'commitmap.py') + '" --probe') -WorkingDirectory $app
    $p = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $probeTask -Action $a -Principal $p -Settings $s -Description 'Monitor: docker/git/gh read at limited user privilege, on demand from the server' -Force | Out-Null
    if ((Get-ScheduledTask -TaskName $probeTask).Principal.RunLevel -ne 'Limited') { throw "$probeTask ليست محدودة الصلاحية." }
    Say "$probeTask مسجّلة بصلاحية محدودة (docker وgit وgh بصلاحية المستخدم)."
}

function Start-AndVerify {
    Start-ScheduledTask -TaskName 'MonitorWidget-Server-Logon'
    Start-ScheduledTask -TaskName 'MonitorWidget-Agent'
    # مراجعة 07/12 البند 12: الرمز الكامل لا يُرسل إلا إلى خادمنا: كل مستمع على المنفذ يجب أن يكون المفسّر المحمي بـ app\server.py
    $srvPid = 0
    for ($i = 0; $i -lt 60 -and -not $srvPid; $i++) {
        Start-Sleep 1
        $ls = Get-Listeners
        if (-not $ls.Count) { continue }
        $strange = @($ls | Where-Object { -not (Test-OurServer $_) })
        if ($strange.Count) { throw ('عملية غريبة تستمع على المنفذ ' + $port + ' (PID ' + ($strange -join '، ') + ')؛ لم يُرسل الرمز.') }
        $srvPid = $ls[0]
    }
    if (-not $srvPid) { throw 'لم يستمع الخادم المحمي خلال 60 ثانية؛ راجع logs\server.log في app.' }
    $tok = [IO.File]::ReadAllText((Join-Path $app '.token')).Trim()
    $m = $null
    for ($i = 0; $i -lt 60 -and -not $m; $i++) {
        Start-Sleep 1
        try { $m = Invoke-RestMethod "http://127.0.0.1:$port/api/mini" -Headers @{ 'X-Token' = $tok } -TimeoutSec 3 } catch {}
    }
    if (-not $m) { throw 'لم يستجب الخادم المحمي خلال 60 ثانية؛ راجع monitor.log في app.' }
    $after = Get-Listeners
    if ($after.Count -ne 1 -or $after[0] -ne $srvPid -or -not (Test-OurServer $srvPid)) { throw ('تغيّر المستمع على المنفذ أثناء التحقق: ' + ($after -join '، ')) }
    if (-not [bool]$m.admin) { throw 'الخادم المحمي يجيب admin=false.' }
    $rtok = [IO.File]::ReadAllText((Join-Path $app '.token.read')).Trim()
    try { Invoke-RestMethod "http://127.0.0.1:$port/api/mini" -Headers @{ 'X-Token' = $rtok } -TimeoutSec 5 | Out-Null } catch { throw 'رمز القراءة رُفض في GET.' }
    $postRejected = $false
    # مسار غير موجود عمدًا: المصادقة تسبق التوجيه، فالرفض 401 لا 404، ولا يُنفَّذ أي فعل حتى لو قُبل الرمز خطأً
    try { Invoke-RestMethod "http://127.0.0.1:$port/api/auth-probe-none" -Method Post -ContentType 'application/json' -Body '{}' -Headers @{ 'X-Token' = $rtok } -TimeoutSec 5 | Out-Null }
    catch { $postRejected = ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 401) }
    if (-not $postRejected) { throw 'رمز القراءة قُبل في POST؛ يجب أن يُرفض بـ 401.' }
    Say "الخادم المحمي يعمل (PID $srvPid، admin=true)، ورمز القراءة يُقبل في GET ويُرفض في POST."
    Start-ScheduledTask -TaskName 'MonitorWidget-Launch'
    $w = $null
    for ($i = 0; $i -lt 30 -and -not $w; $i++) {
        Start-Sleep 1
        $w = Get-CimInstance Win32_Process | Where-Object { $_.Name -in 'pwsh.exe', 'powershell.exe' -and $_.CommandLine -match ([regex]::Escape((Join-Path $app 'widget.ps1'))) } | Select-Object -First 1
    }
    if ($w) { Say ('الويدجت يعمل من app (PID ' + $w.ProcessId + ').') } else { Say 'تحذير: لم تظهر عملية الويدجت من app خلال 30 ثانية.' }
}

function Invoke-Rollback {
    $orig = Join-Path $state 'tasks-original'
    if (-not (Test-Path -LiteralPath $orig)) { throw 'لا نسخة أصلية من تعريفات المهام؛ لا تراجع.' }
    Stop-Backend
    Restore-TaskXml $orig
    # المجمّع يعود بصلاحية محدودة: مفسّره في مجلد المستخدم، فـ Highest عليه تنفيذ مسؤول لما يزرعه المستخدم (البند 4)
    $col = Get-ScheduledTask -TaskName 'MonitorWidget-Collector' -ErrorAction SilentlyContinue
    if ($col) {
        $col.Principal.RunLevel = 'Limited'
        Set-ScheduledTask -InputObject $col | Out-Null
        Enable-ScheduledTask -TaskName 'MonitorWidget-Collector' | Out-Null
    }
    $marker = Join-Path $state 'migrated.json'
    if (Test-Path -LiteralPath $marker) {
        $left = New-Object System.Collections.Generic.List[string]
        foreach ($n in @((Get-Content -LiteralPath $marker -Raw | ConvertFrom-Json).items)) {
            $from = Join-Path $app $n
            if (-not (Test-Path -LiteralPath $from)) { continue }
            if (Test-Path -LiteralPath (Join-Path $src $n)) { $left.Add($n); continue }   # لا يُطغى على نسخة المستودع
            Move-Item -LiteralPath $from -Destination (Join-Path $src $n)
        }
        # مراجعة 07/12 الصف 29: كان التخطي صامتًا؛ ما بقي في app لأن له نظيرًا في المستودع يُعلن ليُدمج يدويًا
        if ($left.Count) { Say ('تنبيه: بقي في app لأن له نظيرًا في مجلد المستودع (ادمجه يدويًا): ' + ($left -join '، ')) }
        Update-QuarantinePaths (Join-Path $src 'monitor.db') (Join-Path $app 'quarantine') (Join-Path $src 'quarantine')
        if (Test-Path -LiteralPath (Join-Path $app '.token')) {   # نقل لم يكتمل قد يسبق إنشاء الرمز المحمي
            Copy-Item -LiteralPath (Join-Path $app '.token') -Destination (Join-Path $src '.token') -Force
            Invoke-Icacls @((Join-Path $src '.token'), '/reset', '/C', '/Q') -WarnOnly
        }
        Remove-Item -LiteralPath $marker -Force
    }
    else { Say 'لا علامة نقل بيانات (migrated.json)؛ لم يُنقل شيء إلى المستودع.' }
    # مراجعة 07/12 الصف 29: وجود manifest.json علامة «app هو الحي» عند restart_* وshow_widget وset_backend_privilege وsecure.py،
    # فبقاؤه بعد التراجع يعيد تشغيل الويدجت والوكيل من app. يُنحّى باسم آخر لا يُحذف: النشر التالي يحذف به ما حُذف من المستودع.
    $manifestPath = Join-Path $app '.deployment\manifest.json'
    if (Test-Path -LiteralPath $manifestPath) {
        Move-Item -LiteralPath $manifestPath -Destination (Join-Path $app '.deployment\manifest.rolledback.json') -Force
        Say 'نُحّي بيان النشر (manifest.rolledback.json): app لم يعد الشجرة الحية.'
    }
    # المجس يشغّل الكود المحمي؛ بعد التراجع يجمع الخادم غير المرتفع بنفسه (commitmap.collect_docker)
    if (Get-ScheduledTask -TaskName $probeTask -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName $probeTask -Confirm:$false }
    Remove-Item -LiteralPath (Join-Path $src '.protected-launch') -Force -ErrorAction SilentlyContinue
    Start-ScheduledTask -TaskName 'MonitorWidget-Agent'
    Start-ScheduledTask -TaskName 'MonitorWidget-Launch'
    Say 'تراجع: المهام بتعريفاتها الأصلية والبيانات في مجلد المستودع.'
}

function Test-SecureRootAcl {
    # الجذر كما يضبطه install_secure: محميّ من الوراثة، مالكه المسؤولون أو النظام، وقيوده الصريحة أربعة فقط تورَّث للأبناء
    # (النظام والمسؤولون: كامل؛ المستخدمون وOWNER RIGHTS: قراءة وتنفيذ). OWNER RIGHTS اختياري هنا: الجذر الحي بدونه ومالكه
    # المسؤولون، وProtect-SecureTree يمنحه بعد قليل؛ فلا يُعاد حساب صلاحيات الشجرة كلها في كل نشر لأجله.
    $want = @{ 'S-1-5-18' = 0x1F01FF; 'S-1-5-32-544' = 0x1F01FF; 'S-1-5-32-545' = 0x1200A9; 'S-1-3-4' = 0x1200A9 }
    $acl = Get-Acl -LiteralPath $secure
    if (-not $acl.AreAccessRulesProtected) { return $false }
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin @('S-1-5-32-544', 'S-1-5-18')) { return $false }
    $have = @{}
    foreach ($r in @($acl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]))) {
        $s = $r.IdentityReference.Value
        if ($r.AccessControlType -ne 'Allow' -or -not $want.ContainsKey($s) -or [int]$r.InheritanceFlags -ne 3 -or [int]$r.PropagationFlags -ne 0) { return $false }
        $have[$s] = [int]$have[$s] -bor [int]$r.FileSystemRights
    }
    foreach ($s in $want.Keys) { if ($have[$s] -ne $want[$s] -and -not ($s -eq 'S-1-3-4' -and $null -eq $have[$s])) { return $false } }
    return $true
}

function Protect-SecureRoot {
    # مراجعة 07/12 الصف 29: كان ACL الجذر يأتي من install_secure وحده؛ إن لم يسبق النشرَ ورث الجذر صلاحيات ProgramData (يُنشئ
    # فيها المستخدمون ويصيرون «منشئ المالك»)، وقد يكون المستخدم أنشأه قبلنا بقيود صريحة. يُفرض هنا قبل أن يُكتب فيه شيء.
    # الجذر وحده بلا /T: الأبناء يرثون، و‎.token‎ وshell بصلاحيات محمية لا تمسّها الوراثة.
    if (-not (Test-Path -LiteralPath $secure)) { New-Item -ItemType Directory -Force -Path $secure | Out-Null }
    if ((Get-Item -LiteralPath $secure -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "$secure وصلة لا مجلد؛ أزلها يدويًا ثم أعد النشر." }
    if (Test-SecureRootAcl) { return }
    Invoke-Icacls @($secure, '/setowner', '*S-1-5-32-544', '/C', '/Q')
    Invoke-Icacls @($secure, '/inheritance:r', '/grant:r', '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F', '*S-1-5-32-545:(OI)(CI)RX', '*S-1-3-4:(OI)(CI)RX', '/C', '/Q')
    # /grant:r يستبدل قيود هذه الأربعة وحدها: أي قيد صريح لغيرها (زرعه من أنشأ المجلد قبلنا) يُزال
    $keep = @('S-1-5-18', 'S-1-5-32-544', 'S-1-5-32-545', 'S-1-3-4')
    $extra = @((Get-Acl -LiteralPath $secure).GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]) | ForEach-Object { $_.IdentityReference.Value } | Where-Object { $_ -notin $keep } | Sort-Object -Unique)
    foreach ($s in $extra) { Invoke-Icacls @($secure, '/remove', ('*' + $s), '/C', '/Q') }
    if (-not (Test-SecureRootAcl)) { throw "تعذّر فرض صلاحيات الجذر المحمي $secure." }
    Say ('فُرضت صلاحيات الجذر المحمي (المسؤولون والنظام: كامل؛ المستخدمون: قراءة وتنفيذ)' + $(if ($extra.Count) { '، وأُزيلت قيود غريبة: ' + ($extra -join '، ') } else { '' }) + '.')
}

function Protect-SecureTree {
    # ثغرة كُشفت 19/11 أثناء البند 1: ما أنشأه مسؤول بحساب المالك يملكه حساب المالك نفسه (المالك الافتراضي «منشئ الكائن»)،
    # والمالك يملك ضمنًا تغيير الصلاحيات (WRITE_DAC) حتى من عملية غير مرتفعة؛ فأي برنامج عادي كان يستطيع أن يمنح نفسه الكتابة على
    # bin\elevated_clean.ps1 وCleanupEngine.ps1 وجذر المجلد نفسه ثم يُنفَّذ ما كتبه مرتفعًا. العلاج: عنصر OWNER RIGHTS (S-1-3-4)
    # موروث بقراءة وتنفيذ فقط يلغي الحق الضمني للمالك، على الجذر وعلى كل مجلد فرعي صلاحياته لا ترث؛ ثم الملكية للمسؤولين في الشجرة كلها.
    $dirs = @($secure) + @(Get-ChildItem -LiteralPath $secure -Directory -Force | Where-Object {
            -not ($_.Attributes -band [IO.FileAttributes]::ReparsePoint) -and (Get-Acl -LiteralPath $_.FullName).AreAccessRulesProtected
        } | ForEach-Object { $_.FullName })
    foreach ($d in $dirs) {
        Invoke-Icacls @($d, '/grant', '*S-1-3-4:(OI)(CI)(RX)', '/C', '/Q')
    }
    Invoke-Icacls @($secure, '/setowner', '*S-1-5-32-544', '/T', '/C', '/Q') -WarnOnly   # ملفات Edge المفتوحة قد تُرفض؛ Assert-SecureTree يحكم
    Say ('حُصّنت ملكية المجلد المحمي: OWNER RIGHTS على ' + $dirs.Count + ' مجلدًا، والملكية للمسؤولين في الشجرة كلها.')
}

function Assert-SecureTree {
    # مراجعة 07/12 البند 11: النشر لا يُعلن النجاح إلا والشجرة المحمية فعلًا للمسؤولين: كل مجلد (عدا البيانات الضخمة وملفات
    # تعريف المتصفح) وكل ملف كود منشور وملفات المفسّر والمحرّك، مالكه المسؤولون أو النظام ولا يكتب فيه غيرهما. المجلد يكفي
    # للملفات الجديدة (لا زرع json.py في app)، والملف للاستبدال. القيود الموروثة للأبناء وحدها (InheritOnly) لا تُحتسب على الكائن نفسه.
    . (Join-Path $app 'shellpaths.ps1')   # Test-MwAdminOnlyAcl من الكود المنشور للتو
    $sid = [Security.Principal.SecurityIdentifier]
    $skip = @((Join-Path $app 'cleanup_apps'), (Join-Path $app 'quarantine'), (Join-Path $secure 'shell\profiles')) | ForEach-Object { $_.TrimEnd('\') + '\' }
    $bad = New-Object System.Collections.Generic.List[string]
    $test = {
        param([string]$P)
        try {
            $acl = Get-Acl -LiteralPath $P
            $rules = @($acl.GetAccessRules($true, $true, $sid) | Where-Object { -not ($_.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly) } |
                ForEach-Object { [pscustomobject]@{ Sid = $_.IdentityReference.Value; Allow = ($_.AccessControlType -eq 'Allow'); Rights = [long][int]$_.FileSystemRights } })
            if (-not (Test-MwAdminOnlyAcl $acl.GetOwner($sid).Value $rules)) { $bad.Add($P) }
        } catch { $bad.Add($P + ' (' + $_.Exception.Message + ')') }
    }
    $stack = New-Object System.Collections.Generic.Stack[string]
    $stack.Push($secure)
    $n = 0
    while ($stack.Count) {
        $d = $stack.Pop()
        if (@($skip | Where-Object { ($d.TrimEnd('\') + '\').StartsWith($_, [StringComparison]::OrdinalIgnoreCase) }).Count) { continue }
        & $test $d; $n++
        foreach ($c in Get-ChildItem -LiteralPath $d -Directory -Force -ErrorAction SilentlyContinue) {
            if ($c.Attributes -band [IO.FileAttributes]::ReparsePoint) { $bad.Add($c.FullName + ' (وصلة)'); continue }
            $stack.Push($c.FullName)
        }
    }
    $files = @((Get-Content -LiteralPath (Join-Path $app '.deployment\manifest.json') -Raw | ConvertFrom-Json).files | ForEach-Object { Join-Path $app ($_ -replace '/', '\') }) +
        @(Get-ChildItem -LiteralPath $py, (Join-Path $secure 'bin'), $cleanupDir -File -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName }) +
        @((Join-Path $app '.token'))
    foreach ($f in $files) { if (Test-Path -LiteralPath $f) { & $test $f; $n++ } }
    if ($bad.Count) { throw ('في المجلد المحمي ما يكتبه أو يملكه غير المسؤولين (' + $bad.Count + '): ' + (($bad | Select-Object -First 5) -join '؛ ')) }
    Say ('الشجرة المحمية سليمة: ' + $n + ' عنصرًا مالكه المسؤولون أو النظام ولا يكتب فيه غيرهما.')
}

function Test-MicrosoftSigned([string]$Path) {
    # توقيع صالح من Microsoft Corporation، وجذر سلسلته في مخزن الجهاز لا مخزن المستخدم (المستخدم يستطيع زرع جذر في مخزنه هو)
    $sig = Get-AuthenticodeSignature -LiteralPath $Path
    if ($sig.Status -ne 'Valid' -or -not $sig.SignerCertificate) { return $false }
    if ($sig.SignerCertificate.Subject -notmatch '(^|,\s*)O=Microsoft Corporation(,|$)') { return $false }
    $chain = New-Object Security.Cryptography.X509Certificates.X509Chain
    $chain.ChainPolicy.RevocationMode = 'NoCheck'
    # توقيع مختوم زمنيًّا: Valid من WinVerifyTrust يعني أن الشهادة كانت سارية وقت الختم، فانتهاؤها بعده لا يُسقطه
    # (مكتبات Teams موقّعة بشهادة انتهت 20/8/2025). بلا ختم زمني تبقى الشهادة المنتهية مرفوضة.
    if ($sig.TimeStamperCertificate) { $chain.ChainPolicy.VerificationFlags = [Security.Cryptography.X509Certificates.X509VerificationFlags]::IgnoreNotTimeValid }
    if (-not $chain.Build($sig.SignerCertificate)) { return $false }
    $root = $chain.ChainElements[$chain.ChainElements.Count - 1].Certificate
    if ($root.Subject -notmatch 'Microsoft') { return $false }
    return (Test-Path -LiteralPath ('Cert:\LocalMachine\Root\' + $root.Thumbprint)) -or (Test-Path -LiteralPath ('Cert:\LocalMachine\AuthRoot\' + $root.Thumbprint))
}

function Install-ShellDir {
    # البند 1 من المجلس 19/11: نافذة التطبيق تعمل مرتفعة، فمكتباتها وملفا تعريف متصفحها وحالتها في مجلد للمسؤولين والنظام وحدهم
    # (عدا مجلد ملف تعريف WebView2: يُمنح للمستخدم عند تشغيل الغلاف لأن متصفح WebView2 يعمل بلا ارتفاع؛ Grant-MwShellProfileUser). المكتبات تُنسخ من نسخة الجهاز (إضافة Teams أو النسخة المحلية القديمة)
    # ثم يُفحص توقيع النسخ المنسوخة نفسها قبل اعتمادها. غيابها لا يُفشل النشر: الغلاف يسقط إلى Edge بملف تعريف محمي.
    $shellDir = Join-Path $secure 'shell'
    if ((Test-Path -LiteralPath $shellDir) -and ((Get-Item -LiteralPath $shellDir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "$shellDir وصلة لا مجلد؛ أزلها يدويًا ثم أعد النشر."
    }
    New-Item -ItemType Directory -Force -Path $shellDir | Out-Null
    if (Get-ChildItem -LiteralPath $shellDir -Force -ErrorAction SilentlyContinue) {
        Invoke-Icacls @($shellDir, '/setowner', '*S-1-5-32-544', '/T', '/C', '/Q') -WarnOnly
        Invoke-Icacls @((Join-Path $shellDir '*'), '/reset', '/T', '/C', '/Q') -WarnOnly   # المحتوى يرث من الجذر المحمي أدناه
    }
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetOwner($admins)
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($s in @($admins, $system)) {
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($s, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')))
    }
    Set-Acl -LiteralPath $shellDir -AclObject $acl
    New-Item -ItemType Directory -Force -Path (Join-Path $shellDir 'profiles') | Out-Null

    $need = @('Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.Wpf.dll', 'WebView2Loader.dll')
    $sources = @()
    $teams = Join-Path $env:LOCALAPPDATA 'Microsoft\TeamsMeetingAdd-in'
    foreach ($d in (Get-ChildItem -LiteralPath $teams -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending)) {
        $x64 = Join-Path $d.FullName 'x64'
        $sources += , @{ (Join-Path $x64 $need[0]) = $need[0]; (Join-Path $x64 $need[1]) = $need[1]; (Join-Path $x64 'runtimes\win-x64\native\WebView2Loader.dll') = $need[2] }
    }
    $old = Join-Path $env:LOCALAPPDATA 'MonitorWidget\webview2'
    $sources += , @{ (Join-Path $old $need[0]) = $need[0]; (Join-Path $old $need[1]) = $need[1]; (Join-Path $old $need[2]) = $need[2] }
    $vendor = Join-Path $shellDir 'webview2'
    $stage = Join-Path $shellDir 'webview2.new'
    foreach ($set in $sources) {
        if (@($set.Keys | Where-Object { -not (Test-Path -LiteralPath $_ -PathType Leaf) }).Count) { continue }
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
        New-Item -ItemType Directory -Force -Path $stage | Out-Null
        foreach ($k in $set.Keys) { Copy-Item -LiteralPath $k -Destination (Join-Path $stage $set[$k]) -Force }
        if (@($need | Where-Object { -not (Test-MicrosoftSigned (Join-Path $stage $_)) }).Count) { Say ('مكتبات WebView2 في ' + (Split-Path (@($set.Keys)[0]) -Parent) + ' ليست موقّعة من Microsoft؛ تُتجاوز.'); continue }
        Remove-Item -LiteralPath $vendor -Recurse -Force -ErrorAction SilentlyContinue
        Move-Item -LiteralPath $stage -Destination $vendor
        Say ('زُرعت مكتبات WebView2 الموقّعة في المجلد المحمي ' + $vendor + '.')
        return
    }
    Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath (Join-Path $vendor $need[1])) { Say 'مكتبات WebView2 المحمية باقية كما هي (لا مصدر أحدث موقّع).' }
    else { Say 'تنبيه: لا مكتبات WebView2 موقّعة على الجهاز؛ نافذة التطبيق ستفتح في Edge بملف تعريف محمي.' }
}

$code = 1
$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$runBackup = Join-Path $state ('tasks-' + $stamp)
$stopped = $false; $migrated = $false; $registered = $false
try {
    if (-not $Rollback) { Protect-SecureRoot }   # قبل أي كتابة في المجلد المحمي (deploy والمرآة والمفسّر)
    New-Item -ItemType Directory -Force -Path $state | Out-Null
    if ($Rollback) { Invoke-Rollback; $code = 0 }
    else {
        if (-not (Test-Path -LiteralPath (Join-Path $src '.git'))) { throw "$src ليس مستودع المرصد." }
        $commit = [string](Invoke-RepoGit @('rev-parse', 'HEAD'))
        if ($commit -notmatch '^[0-9a-f]{40}$') { throw "رقم الالتزام من المستودع غير صالح: $commit" }
        $tip = Sync-Mirror
        if (-not (Test-MirrorGit @('merge-base', '--is-ancestor', $commit, 'refs/remotes/upstream/main'))) {
            throw ('HEAD ' + $commit.Substring(0, 7) + ' ليس ضمن main على GitHub (' + $tip.Substring(0, 7) + '): لا يُنشر إلا ما دُمج.')
        }
        Say ('الالتزام ' + $commit.Substring(0, 7) + ' ضمن main على GitHub (' + $tip.Substring(0, 7) + ')؛ الكود من المرآة المحمية.')
        Install-Python
        Set-PythonPath $py
        Save-TaskXml $runBackup
        if (-not (Test-Path -LiteralPath (Join-Path $state 'tasks-original'))) { Copy-Item -LiteralPath $runBackup -Destination (Join-Path $state 'tasks-original') -Recurse }
        Stop-Backend; $stopped = $true
        Install-Code $commit
        Update-Bin
        Install-ShellDir
        $migrated = Move-Data
        Set-Tokens $migrated
        Set-PolicyTasks
        Set-BackendTasks; $registered = $true
        Set-ProbeTask
        Set-AdminProbeTask
        Protect-SecureTree
        Assert-SecureTree
        Start-AndVerify
        $code = 0
    }
}
catch {
    Say ('فشل: ' + $_.Exception.Message)
    if ($stopped -and -not $migrated -and -not (Test-Path -LiteralPath (Join-Path $state 'migrated.json'))) {
        try { Restore-TaskXml $runBackup; Start-ScheduledTask -TaskName 'MonitorWidget-Agent'; Start-ScheduledTask -TaskName 'MonitorWidget-Launch'; Say 'أُعيدت المهام كما كانت وشُغّلت.' }
        catch { Say ('تعذّر إرجاع المهام: ' + $_.Exception.Message) }
    }
    elseif ($stopped -and (Get-ServerPid) -eq 0) {
        # البيانات صارت في app: لا تُشغَّل المهام بتعريفها القديم (تنشئ قاعدة فارغة في مجلد المستودع)
        if (-not $registered) { try { Set-BackendTasks; $registered = $true } catch { Say ('تعذّر تسجيل المهام المحمية: ' + $_.Exception.Message) } }
        try { Start-ScheduledTask -TaskName 'MonitorWidget-Agent'; Start-ScheduledTask -TaskName 'MonitorWidget-Launch'; Say ('شُغّل الوكيل بتعريفه الحالي (المهام مسجّلة: ' + $registered + '). للتراجع: -Rollback') }
        catch { Say ('تعذّر تشغيل الوكيل: ' + $_.Exception.Message) }
    }
}
Set-Content -LiteralPath $resultFile -Value $log -Encoding UTF8
$log
exit $code
