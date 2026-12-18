# قراءة فقط: يقرأ سجل أداء الإقلاع (يحتاج مسؤولًا) ويكتب النتيجة بجواره. لا يغيّر شيئًا.
$ErrorActionPreference = 'SilentlyContinue'
$log = 'Microsoft-Windows-Diagnostics-Performance/Operational'
$out = Join-Path $PSScriptRoot 'bootcheck.out'
$r = @()
$r += 'measured=' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
$r += 'lastboot=' + (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToString('yyyy-MM-dd HH:mm:ss')
$r += '== boots (100)'
$ev = Get-WinEvent -LogName $log -FilterXPath '*[System[(EventID=100)]]' -MaxEvents 10
if (-not $ev) { $r += 'unreadable or empty: ' + $Error[0].Exception.Message }
foreach ($e in $ev) {
    $x = [xml]$e.ToXml(); $d = @{}; foreach ($n in $x.Event.EventData.Data) { $d[$n.Name] = $n.'#text' }
    $r += '{0:yyyy-MM-dd HH:mm} BootTime={1}ms MainPath={2}ms PostBoot={3}ms UserProfile={4}ms Explorer={5}ms Degraded={6}' -f $e.TimeCreated, $d.BootTime, $d.MainPathBootTime, $d.BootPostBootTime, $d.BootUserProfileProcessingTime, $d.BootExplorerInitTime, $d.BootIsDegradation
}
$r += '== degradation causes (101-110), last 3 days'
$deg = Get-WinEvent -LogName $log -FilterXPath '*[System[(EventID>=101 and EventID<=110)]]' -MaxEvents 80 | Where-Object { $_.TimeCreated -gt (Get-Date).AddDays(-3) }
foreach ($e in $deg) {
    $x = [xml]$e.ToXml(); $d = @{}; foreach ($n in $x.Event.EventData.Data) { $d[$n.Name] = $n.'#text' }
    $r += '{0:MM-dd HH:mm} id={1} {2} | {3} total={4}ms degr={5}ms' -f $e.TimeCreated, $e.Id, $d.FileName, $d.FriendlyName, $d.TotalTime, $d.DegradationTime
}
$r += '== disks (SMART)'
Get-PhysicalDisk | ForEach-Object {
    $c = $_ | Get-StorageReliabilityCounter
    $r += '{0} | health={1} op={2} temp={3}C wear={4}% readErr={5} writeErr={6} powerOnH={7}' -f $_.FriendlyName, $_.HealthStatus, ($_.OperationalStatus -join ','), $c.Temperature, $c.Wear, $c.ReadErrorsTotal, $c.WriteErrorsTotal, $c.PowerOnHours
}
$r += '== hardware errors and unexpected shutdowns (7d)'
$since = (Get-Date).AddDays(-7)
$r += 'WHEA=' + @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-WHEA-Logger'; StartTime = $since }).Count
$r += 'KernelPower41=' + @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-Kernel-Power'; Id = 41; StartTime = $since }).Count
$r += 'BugCheck1001=' + @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; ProviderName = 'Microsoft-Windows-WER-SystemErrorReporting'; Id = 1001; StartTime = $since }).Count
$r += '== System log errors since last boot, by source'
$boot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime
Get-WinEvent -FilterHashtable @{ LogName = 'System'; Level = 1, 2; StartTime = $boot } | Group-Object ProviderName, Id | Sort-Object Count -Descending | Select-Object -First 12 | ForEach-Object { $r += '{0,3} x {1}' -f $_.Count, $_.Name }
$r += '== battery'
$fc = (Get-CimInstance -Namespace root\wmi -ClassName BatteryFullChargedCapacity).FullChargedCapacity
$dc = (Get-CimInstance -Namespace root\wmi -ClassName BatteryStaticData).DesignedCapacity
$cy = (Get-CimInstance -Namespace root\wmi -ClassName BatteryCycleCount).CycleCount
$r += 'full={0}mWh design={1}mWh cycles={2}' -f $fc, $dc, $cy
$r += '== defender'
$mp = Get-MpComputerStatus
$r += 'realtime={0} sigAgeDays={1} lastQuickScanDays={2} tamper={3}' -f $mp.RealTimeProtectionEnabled, $mp.AntivirusSignatureAge, $mp.QuickScanAge, $mp.IsTamperProtected
$r += '== pending reboot'
$r += 'CBS=' + (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') + ' WU=' + (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired')
$r | Set-Content -LiteralPath $out -Encoding utf8
