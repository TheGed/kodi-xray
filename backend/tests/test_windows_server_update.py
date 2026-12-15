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


@pytest.mark.parametrize("elevated", [False, True], ids=["direct", "relaunch"])
@pytest.mark.parametrize("quiet", [False, True], ids=["interactive", "quiet"])
def test_update_prompts_after_elevation(tmp_path, elevated, quiet):
    script = tmp_path / "test server.ps1"
    source = (SERVER / "server.ps1").read_text(encoding="utf-8")
    admin_start = source.index("$admin =")
    admin_end = source.index("if (-not $admin)", admin_start)
    # Replace the admin check and UAC. Keep the real command line and parameter binding.
    stubs = r'''
$admin = $env:XRAY_TEST_ADMIN -eq "1"
function Start-Process($FilePath, $Verb, $ArgumentList) {
  if ($FilePath -ne "powershell.exe" -or $Verb -ne "RunAs") { throw "Unexpected launch" }
  Write-Host "relaunch"
  $env:XRAY_TEST_ADMIN = "1"
  $child = Microsoft.PowerShell.Management\Start-Process -FilePath $FilePath `
    -ArgumentList $ArgumentList -NoNewWindow -Wait -PassThru
  exit $child.ExitCode
}
'''
    dispatch = source.index('if ($Action -eq "preflight") {\n  try')
    # Run the real prompt paths with a synthetic release. Stop before any download or Setup.
    update_stubs = r'''
$data = $PSScriptRoot
function Read-Saved { @{} }
function Start-Transcript {}
function Stop-Transcript {}
function Get-InstalledVersion { "13" }
function Invoke-RestMethod {
  @{tag_name="server-v14"; assets=@(
    @{name="KodiXRayServerSetup.exe"; size=1MB},
    @{name="KodiXRayServerSetup.exe.sha256"})}
}
function Read-Host($Prompt) {
  if ($Prompt -like "*and install it now?*") { Write-Host "confirm prompt"; return "n" }
  if ($Prompt -eq "Press Enter to close") { Write-Host "close prompt"; return }
  throw "Unexpected prompt"
}
function New-Item { throw "reached download preparation" }
function Invoke-WebRequest { throw "Unexpected download" }
'''
    script.write_text(source[:admin_start] + stubs + source[admin_end:dispatch] +
                      update_stubs + source[dispatch:], encoding="utf-8")
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(script), "update"]
    if quiet:
        args.append("-Quiet")
    result = subprocess.run(
        args, env={**os.environ, "XRAY_TEST_ADMIN": "0" if elevated else "1"},
        capture_output=True, text=True, timeout=15,
    )
    assert ("relaunch" in result.stdout.splitlines()) == elevated
    if quiet:
        assert result.returncode == 1, result.stdout + result.stderr
        assert "reached download preparation" in result.stdout
        assert "confirm prompt" not in result.stdout
        assert "close prompt" not in result.stdout
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert "confirm prompt" in result.stdout
        assert "Not updated." in result.stdout
        assert "close prompt" in result.stdout


@pytest.mark.parametrize("action,marker", [("start", "show-info"), ("update", "update-server")])
@pytest.mark.parametrize("data_exists,parent_transcript", [(False, False), (False, True), (True, True)])
def test_actions_stop_only_their_own_transcript(tmp_path, action, marker, data_exists, parent_transcript):
    source = (SERVER / "server.ps1").read_text(encoding="utf-8")
    admin_start = source.index("$admin =")
    dispatch = source.index('if ($Action -eq "preflight") {\n  try')
    params = source[:admin_start]
    stubs = r'''
$data = Join-Path $PSScriptRoot "data"
$envFile = Join-Path $data "server.env"
function Read-Saved { @{} }
function Hide-TokenInLog {}
function Enable-ScheduledTask {}
function Start-ScheduledTask {}
function Wait-Ready { $true }
function Show-Info { Write-Host "show-info" }
function Update-Server { Write-Host "update-server" }
function Read-Host {}
'''
    script = tmp_path / "server.ps1"
    script.write_text(params + stubs + source[dispatch:], encoding="utf-8")
    if data_exists:
        (tmp_path / "data").mkdir()
    wrapper = tmp_path / "wrapper.ps1"
    wrapper.write_text(r'''
param($Action, [switch]$ParentTranscript)
$ErrorActionPreference = "Stop"
if ($ParentTranscript) { Start-Transcript -Path (Join-Path $PSScriptRoot "parent.log") | Out-Null }
& (Join-Path $PSScriptRoot "server.ps1") $Action
$childCode = $LASTEXITCODE
if ($ParentTranscript) {
  Write-Host "parent after dispatch"
  Stop-Transcript | Out-Null
}
exit $childCode
''', encoding="utf-8")
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(wrapper), action]
    if parent_transcript:
        args.append("-ParentTranscript")
    result = subprocess.run(args, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker in result.stdout.splitlines()
    control_log = tmp_path / "data" / "control.log"
    assert control_log.exists() == data_exists
    if data_exists:
        control_text = control_log.read_text(encoding="utf-8-sig")
        assert marker not in control_text
        assert "parent after dispatch" not in control_text
    if parent_transcript:
        assert "parent after dispatch" in (tmp_path / "parent.log").read_text(encoding="utf-8-sig")


def test_update_aborts_if_download_folder_acl_cannot_be_set(tmp_path):
    source = (SERVER / "server.ps1").read_text(encoding="utf-8")
    bootstrap = source[source.index("if ($PSEdition"):source.index("$admin =")]
    version = source[source.index("function ConvertTo-Version"):source.index("function Get-InstalledVersion")]
    update = source[source.index("function Update-Server"):source.index("function Remove-Server")]
    script = tmp_path / "test-update-acl.ps1"
    script.write_text(bootstrap + version + update + r"""
$env:TEMP = $PSScriptRoot
$Quiet = $true
function Get-InstalledVersion { "14" }
function Invoke-RestMethod($Uri, $TimeoutSec) {
  if ($Uri -notlike "*/releases/latest") { throw "Unexpected checksum request" }
  @{tag_name="server-v15"; assets=@(
    @{name="KodiXRayServerSetup.exe"; browser_download_url="fixture:installer"},
    @{name="KodiXRayServerSetup.exe.sha256"; browser_download_url="fixture:checksum"})}
}
function icacls { $script:LASTEXITCODE = 5 }
function Invoke-WebRequest { throw "Reached download" }
function Start-Process { throw "Reached Setup" }
try {
  Update-Server
  throw "Update unexpectedly succeeded"
} catch {
  if ($_.Exception.Message -ne "Could not protect the update folder.") { throw }
}
if (Get-ChildItem -LiteralPath $PSScriptRoot -Directory) { throw "Update folder was left behind" }
""", encoding="utf-8")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script],
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Downloading..." not in result.stdout
