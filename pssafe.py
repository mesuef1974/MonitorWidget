"""سطر PowerShell يحصر PSModulePath في مجلدات النظام (مراجعة 07/12 البند 4). الخادم والوكيل مرتفعان، وpwsh 7 يضع مجلد
وحدات المستخدم (OneDrive\\Documents\\PowerShell\\Modules) أولًا عند كل إقلاع مهما كانت البيئة الموروثة؛ فوحدة مزروعة هناك
باسم CimCmdlets أو ScheduledTasks أو NetAdapter تُحمَّل تلقائيًّا مسؤولًا. لذلك يُضبط داخل الأمر نفسه قبل أي cmdlet، بـ .NET خالص.
السطر نفسه أول كل سكربت ps1 في المستودع (check_all يتحقق)."""

PREFIX = (r"$env:PSModulePath = [string]::Join(';', @([IO.Path]::Combine($PSHOME, 'Modules'), "
          r"[IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'PowerShell\Modules'), "
          r"[IO.Path]::Combine([Environment]::GetFolderPath('ProgramFiles'), 'WindowsPowerShell\Modules'), "
          r"[IO.Path]::Combine([Environment]::SystemDirectory, 'WindowsPowerShell\v1.0\Modules')))")


def wrap(script):
    """script بعد سطر الحصر، لـ -Command و-EncodedCommand."""
    return PREFIX + "\n" + script
