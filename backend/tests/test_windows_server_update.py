"""Windows Setup transactions in an ordinary temporary folder. No system task or server."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SERVER = Path(__file__).parents[2] / "infra/engine/windows-server"
pytestmark = pytest.mark.skipif(sys.platform != "win32" or not shutil.which("powershell.exe"),
                                reason="Windows PowerShell only")

# Exercise the actual file swap and rollback. Stub only machine services, identity and
# the task action. Throw on any unexpected access to a real machine resource.
HARNESS = r"""
$ErrorActionPreference = "Stop"
$app = Split-Path -Parent $PSScriptRoot
$data = Join-Path $app "data"
$envFile = Join-Path $data "server.env"
$exe = Join-Path $app "xray-engine\xray-engine.exe"
$name = "fixture-" + [guid]::NewGuid()
$port = 0
$script:admins = @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
$script:trace = @()
function Get-PortOwners { if ($case -eq "conflict") { "another program" } }
function Get-ScheduledTask {
  if ($case -eq "repair") { return }
  [pscustomobject]@{ TaskName=$name; State=$state; Actions=@([pscustomobject]@{Execute=$exe}) }
}
function Export-ScheduledTask { "previous" }
function Register-ScheduledTask {
  param($TaskName,$TaskPath,$Xml,[switch]$Force)
  if ($Xml -ne "previous") { throw "wrong task" }
  $script:trace += "restore"
}
function Register-Server { $script:trace += "register" }
function Disable-ScheduledTask { $script:trace += "disable" }
function Stop-ScheduledTask { throw "unexpected task access" }
function Stop-Server { $script:trace += "stop" }
function Get-Process {}
function Start-ScheduledTask { $script:trace += [IO.File]::ReadAllText($exe) }
function Wait-Ready($token) {
  if ($token -ne "fixture") { throw "unexpected credentials" }
  if ([IO.File]::ReadAllText($exe) -eq "new" -and $case -eq "failed") {
    [IO.File]::WriteAllText("$data\xray.db","changed")
    [IO.File]::Delete("$data\xray.db-wal")
    [IO.File]::WriteAllText("$data\xray.db-shm","new")
    return $false
  }
  return $true
}
function icacls { $script:LASTEXITCODE = 0 }
try {
  $Action = "preflight"
  $ReplacingTmdb = $case -in "replace", "blank", "noapi"
  Test-Setup
  if ($case -eq "repair") { exit 0 }
  $Action = "upgrade"
  if ($ReplacingTmdb) {
    $TmdbKeyFile = Join-Path $PSScriptRoot "key.txt"
    $value = if ($case -eq "blank") { " " } else { "replacement" }
    [IO.File]::WriteAllText($TmdbKeyFile, $value)
  }
  Test-Setup
  Update-Installation
  "ok"
} catch {
  "failed"
  if ($case -in "ok", "replace") { throw }
  if ($case -in "blank", "missing", "noapi" -and $_.Exception.Message -notlike "Could not read*") { throw }
  if ($case -eq "failed" -and $_.Exception.Message -notlike "Restored the previous server.*") { throw }
  if ($case -eq "conflict" -and $_.Exception.Message -notlike "Another program*") { throw }
  if ($case -eq "acl" -and $_.Exception.Message -notlike "*another account*") { throw }
}
$script:trace -join ","
"""


@pytest.mark.parametrize("case,state,trace", [
    ("repair", "Missing", ""),
    ("replace", "Running", "stop,register,new"),
    ("blank", "Running", ""),
    ("noapi", "Running", ""),
    ("missing", "Running", ""),
    ("acl", "Running", ""),
    ("conflict", "Running", ""),
    ("failed", "Running", "stop,register,new,stop,restore,old"),
    ("failed", "Disabled", "stop,register,new,stop,restore"),
    ("failed", "Ready", "stop,register,new,stop,restore"),
    ("ok", "Running", "stop,register,new"),
    ("ok", "Disabled", "stop,register,new,stop,disable"),
])
def test_setup_transaction(tmp_path, case, state, trace):
    app = tmp_path / "test install"
    stage = app / "update"
    data = app / "data"
    for path, version in [(app, "old"), (stage, "new")]:
        (path / "xray-engine").mkdir(parents=True)
        (path / "xray-engine/xray-engine.exe").write_text(version)
        (path / "server.ps1").write_text(version)
    data.mkdir()
    subprocess.run(["icacls", data, "/inheritance:r", "/grant:r", os.environ["USERNAME"] + ":(OI)(CI)F",
                    "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F"], check=True)
    original = {"server.env": "XRAY_API_TOKEN=fixture\nXRAY_TMDB_TOKEN=fixture",
                "xray.db": "db", "xray.db-wal": "wal"}
    if case in ("replace", "blank", "missing"):
        original["server.env"] = "XRAY_API_TOKEN=fixture"
    if case == "noapi":
        original["server.env"] = "XRAY_TMDB_TOKEN=fixture"
    for file, value in original.items():
        (data / file).write_text(value)
    if case == "acl":
        subprocess.run(["icacls", data / "xray.db", "/grant", "*S-1-5-32-545:M"], check=True)

    source = (SERVER / "server.ps1").read_text()
    # Exclude elevation and the real command dispatcher. Exercise the same module bootstrap.
    bootstrap = source[source.index("if ($PSEdition"):source.index("$admin =")]
    functions = source[source.index("function Test-TrustedOwner"):source.index("function ConvertTo-Version")]
    script = stage / "fixture.ps1"
    script.write_text(bootstrap + functions + f'$case = "{case}"\n$state = "{state}"\n' + HARNESS)
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
        env={**os.environ, "PSMODULEPATH": str(tmp_path / "empty")}, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    if case == "repair":
        assert result.stdout.splitlines() == ["No previous server task"]
    else:
        assert result.stdout.splitlines() == ["ok" if case in ("ok", "replace") else "failed", trace]
    expected = "new" if case in ("ok", "replace") else "old"
    assert (app / "server.ps1").read_text() == (app / "xray-engine/xray-engine.exe").read_text() == expected
    if case == "replace":
        original["server.env"] += "\nXRAY_TMDB_TOKEN=replacement"
    assert {p.name: p.read_text() for p in data.iterdir()} == original
    assert not list(app.glob("previous-*"))
