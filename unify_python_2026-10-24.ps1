# Run as Administrator (prepared, NOT run by the assistant). Repoints the two Python tasks from 3.13 to 3.12
# (the project is stdlib-only; widget.ps1 and the shortcut already use 3.12). Re-run is harmless.
$env:PSModulePath = [string]::Join(';', @([IO.Path]::Combine($PSHOME, 'Modules'), [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'PowerShell\Modules'), [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'WindowsPowerShell\Modules'), [IO.Path]::Combine([Environment]::SystemDirectory, 'WindowsPowerShell\v1.0\Modules')))   # مراجعة 07/12 البند 4: لا وحدات من مجلدات المستخدم (OneDrive\Documents وAppData) في عملية قد تكون مرتفعة
$py = "$env:LOCALAPPDATA\Programs\Python\Python312\pythonw.exe"
if (-not (Test-Path $py)) { throw "missing $py" }
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
foreach ($t in @(@{ n = 'MonitorWidget-Agent'; s = 'agent.py' }, @{ n = 'MonitorWidget-Collector'; s = 'collector.py' })) {
    $act = New-ScheduledTaskAction -Execute $py -Argument ('"' + (Join-Path $root $t.s) + '"') -WorkingDirectory $root
    Set-ScheduledTask -TaskName $t.n -Action $act | Out-Null
    "{0} -> {1}" -f $t.n, $py
}
