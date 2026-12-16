"""Review #3: the Windows server's data folder. A protected folder that still let ordinary users
modify it passed Setup (only owners and links were checked). Runs the functions from
server.ps1 in Windows PowerShell 5.1, the one Setup uses."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "infra" / "engine" / "windows-server" / "server.ps1"
HARNESS = r"""
param($Script, $Dir)
$ErrorActionPreference = "Stop"
$errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($Script, [ref]$null, [ref]$errors)
if ($errors) { throw "server.ps1 does not parse: $errors" }
foreach ($f in $ast.FindAll({ $args[0] -is [Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
  if ($f.Name -in @("Get-AdministratorSids", "Test-WriteGrant", "Set-DataAcl")) { . ([scriptblock]::Create($f.Extent.Text)) }
}
$script:admins = @()
New-Item -ItemType Directory $Dir | Out-Null
icacls $Dir /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-32-545:(OI)(CI)M" /Q | Out-Null
New-Item -ItemType File (Join-Path $Dir "child.txt") | Out-Null
"before=" + (Test-WriteGrant $Dir)
Set-DataAcl $Dir
"after=" + (Test-WriteGrant $Dir)
"child=" + (Test-WriteGrant (Join-Path $Dir "child.txt"))
icacls $Dir /grant "${env:USERNAME}:(OI)(CI)F" /Q | Out-Null  # the test's own clean-up (we own it)
"""


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("powershell.exe"), reason="Windows only")
def test_a_folder_users_may_change_is_caught_and_set_right(tmp_path):
    harness = tmp_path / "harness.ps1"
    harness.write_text(HARNESS, encoding="utf-8")
    out = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness),
         "-Script", str(SCRIPT), "-Dir", str(tmp_path / "data")],
        capture_output=True, text=True, timeout=60,
    )
    lines = dict(line.split("=", 1) for line in out.stdout.split() if "=" in line)
    assert lines == {"before": "S-1-5-32-545", "after": "", "child": ""}, out.stdout + out.stderr


OWNER_HARNESS = r"""
param($Script, $Dir)
$ErrorActionPreference = "Stop"
$errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($Script, [ref]$null, [ref]$errors)
if ($errors) { throw "server.ps1 does not parse: $errors" }
foreach ($f in $ast.FindAll({ $args[0] -is [Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
  if ($f.Name -in @("Get-AdministratorSids", "Test-WriteGrant")) { . ([scriptblock]::Create($f.Extent.Text)) }
}
$script:admins = @()
"grant=" + (Test-WriteGrant $Dir)
"""


@pytest.mark.skipif(sys.platform != "win32" or not shutil.which("powershell.exe"), reason="Windows only")
def test_a_folder_the_engine_made_with_mode_700_passes(tmp_path):
    """Server 18 setup stopped on device-activity: Python 3.13 gives a 0o700 folder SYSTEM,
    administrators and OWNER RIGHTS (the owner, checked on its own), nobody else."""
    import os

    folder = tmp_path / "device-activity"
    os.mkdir(folder, mode=0o700)  # what server_auth.note_activity does
    acl = subprocess.run(["icacls", str(folder)], capture_output=True, text=True).stdout
    assert "OWNER RIGHTS" in acl or "S-1-3-4" in acl, acl
    harness = tmp_path / "harness.ps1"
    harness.write_text(OWNER_HARNESS, encoding="utf-8")
    out = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(harness),
         "-Script", str(SCRIPT), "-Dir", str(folder)],
        capture_output=True, text=True, timeout=60,
    )
    lines = dict(line.split("=", 1) for line in out.stdout.split() if "=" in line)
    assert lines == {"grant": ""}, out.stdout + out.stderr
