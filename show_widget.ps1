# Shows the monitor widget through the local server (works when the widget is hidden or was closed).
# بعد النشر المحمي لا يقرأ الرمز الكامل إلا المسؤولون: من جلسة عادية تُشغَّل مهمة الويدجت بدلًا من الطلب.
$env:PSModulePath = [string]::Join(';', @([IO.Path]::Combine($PSHOME, 'Modules'), [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'PowerShell\Modules'), [IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'WindowsPowerShell\Modules'), [IO.Path]::Combine([Environment]::SystemDirectory, 'WindowsPowerShell\v1.0\Modules')))   # مراجعة 07/12 البند 4: لا وحدات من مجلدات المستخدم (OneDrive\Documents وAppData) في عملية قد تكون مرتفعة
$root = $PSScriptRoot
$live = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'MonitorWidget\app'
if (Test-Path -LiteralPath (Join-Path $live '.deployment\manifest.json')) { $root = $live }
try { $t = (Get-Content -LiteralPath (Join-Path $root '.token') -Raw -ErrorAction Stop).Trim() } catch { $t = $null }
if (-not $t) { Start-ScheduledTask -TaskName 'MonitorWidget-Launch' -ErrorAction SilentlyContinue; return }
try { Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:47832/api/widget' -Headers @{ 'X-Token' = $t } -ContentType 'application/json' -Body '{"show":true}' -TimeoutSec 30 | Out-Null } catch { }
