param([string]$Op, [string]$Path, [string]$Name)
$env:PSModulePath = [string]::Join(';', @([IO.Path]::Combine($PSHOME, 'Modules'), [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'PowerShell\Modules'), [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'WindowsPowerShell\Modules'), [IO.Path]::Combine([Environment]::SystemDirectory, 'WindowsPowerShell\v1.0\Modules')))   # مراجعة 07/12 البند 4: لا وحدات من مجلدات المستخدم (OneDrive\Documents وAppData) في عملية قد تكون مرتفعة
# Whitelist is enforced by server.py; this script only executes one task operation.
$ErrorActionPreference = 'Stop'
try {
    switch ($Op) {
        'enable'  { Enable-ScheduledTask  -TaskPath $Path -TaskName $Name | Out-Null }
        'disable' { Disable-ScheduledTask -TaskPath $Path -TaskName $Name | Out-Null }
        'run'     { Start-ScheduledTask   -TaskPath $Path -TaskName $Name }
        default   { throw "unknown op $Op" }
    }
    Write-Output 'ok'
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
