"""استعلام التحديثات في healthprobe.ps1: تعريفات Defender لا تُعدّ «تحديثًا معلّقًا»، وغيرها يُعدّ.

Run: python -X utf8 -B tests/updates_query_check.py
"""
import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PWSH = shutil.which("pwsh")

# يستخرج كتلة $UpdatesQuery من السكربت ويشغّلها على جلسة Windows Update وهمية
SCRIPT = r"""
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:MW_PROBE, [ref]$null, [ref]$null)
$a = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -eq '$UpdatesQuery' }, $true)
$query = [scriptblock]::Create($a.Right.Extent.Text.Trim().TrimStart('{').TrimEnd('}'))
function U($title, $auto, $cat) { [pscustomobject]@{ Title = $title; AutoSelectOnWebSites = $auto; Categories = @([pscustomobject]@{ CategoryID = $cat }) } }
$global:fake = @(
    (U 'definitions' $true 'E0789628-CE08-4437-BE74-2495B842F43B'),
    (U 'security' $true '0fa1201d-4330-4fa8-8ae9-b877473b6441'),
    (U 'driver' $false 'ebfc1fc5-71a4-4f7b-9aca-3b9a503104a0'))
function New-Object {
    $s = [pscustomobject]@{}
    $s | Add-Member -PassThru -MemberType ScriptMethod -Name CreateUpdateSearcher -Value {
        [pscustomobject]@{} | Add-Member -PassThru -MemberType ScriptMethod -Name Search -Value { [pscustomobject]@{ Updates = $global:fake } } }
}
& $query | ConvertTo-Json -Compress
"""


@unittest.skipUnless(PWSH, "pwsh غير متاح")
class UpdatesQuery(unittest.TestCase):
    def test_defender_definitions_are_not_pending(self):
        env = dict(os.environ, MW_PROBE=os.path.join(ROOT, "healthprobe.ps1"))
        r = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-Command", SCRIPT],
                           capture_output=True, timeout=60, env=env, check=True)
        out = json.loads(r.stdout.decode("utf-8", "replace"))
        self.assertEqual((out["n"], out["titles"]), (1, ["security"]))
        self.assertEqual((out["optional"], out["optionalTitles"]), (1, ["driver"]))


if __name__ == "__main__":
    unittest.main()
