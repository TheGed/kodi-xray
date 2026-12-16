"""Windows Setup transactions in an ordinary temporary folder. No system task or server."""
import base64
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SERVER = Path(__file__).parents[2] / "infra/engine/windows-server"
pytestmark = pytest.mark.skipif(sys.platform != "win32" or not shutil.which("powershell.exe"),
                                reason="Windows PowerShell only")


# Exercise the real payload swap and recovery in an isolated folder.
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
$script:task = if ($state -ne "Missing") {
  [pscustomobject]@{ TaskName=$name; State=$state; Actions=@([pscustomobject]@{Execute=$exe}) }
}
function Get-PortOwners { if ($case -eq "conflict") { "another program" } }
function Get-ScheduledTask { $script:task }
function Export-ScheduledTask { "previous" }
function Register-ScheduledTask {
  param($TaskName,$TaskPath,$Xml,[switch]$Force)
  if ($Xml -ne "previous") { throw "wrong task" }
  $script:trace += "restore"
}
function Unregister-ScheduledTask { $script:trace += "unregister" }
function Initialize-PrivateDirectory {
  New-Item -ItemType Directory -Path "$data\private" -Force | Out-Null
}
function Register-Server([switch]$Disabled) {
  $script:trace += if ($Disabled) { "register-disabled" } else { "register" }
  $script:task = [pscustomobject]@{ TaskName=$name }
}
function Set-ServerFirewall { $script:trace += "firewall" }
function Disable-ScheduledTask { $script:trace += "disable" }
function Stop-ScheduledTask { throw "unexpected task access" }
function Stop-Server { $script:trace += "stop" }
function Get-Process {}
function Start-ScheduledTask { $script:trace += [IO.File]::ReadAllText($exe) }
function Move-Item($LiteralPath, $Destination) {
  if ($case -eq "failed_swap" -and $LiteralPath -eq "$PSScriptRoot\XRayServer.exe") {
    throw "manager locked"
  }
  Microsoft.PowerShell.Management\Move-Item -LiteralPath $LiteralPath -Destination $Destination
}
function Wait-Ready {
  if ($args.Count) { throw "unexpected credentials" }
  if ([IO.File]::ReadAllText($exe) -eq "new" -and $case -eq "failed_ready") {
    [IO.File]::WriteAllText("$data\xray.db","changed")
    [IO.File]::Delete("$data\xray.db-wal")
    [IO.File]::WriteAllText("$data\xray.db-shm","new")
    [IO.File]::WriteAllText("$data\private\server-identity.pem","new identity")
    return $false
  }
  return $true
}
function icacls { $script:LASTEXITCODE = 0 }
try {
  $Action = "preflight"
  Test-Setup
  if ($case -eq "fresh") { Install-Server }
  else {
    $Action = "upgrade"
    Test-Setup
    Update-Installation
  }
  "ok"
} catch {
  if ($case -like "failed*" -and $_.Exception.Message -like "Restored the previous server.*") { "failed" }
  elseif ($case -eq "acl" -and $_.Exception.Message -like "*another account*") { "failed" }
  elseif ($case -eq "conflict" -and $_.Exception.Message -like "Another program*") { "failed" }
  else { throw }
}
$script:trace -join ","
"""


@pytest.mark.parametrize("case,state,owner,previous_manager,trace", [
    ("fresh", "Missing", False, False, "firewall,register-disabled"),
    ("fresh", "Missing", True, False, "firewall,register,new"),
    ("legacy", "Running", False, False, "disable,stop,register-disabled"),
    ("legacy", "Ready", False, False, "disable,stop,register-disabled"),
    ("legacy", "Disabled", False, False, "stop,register-disabled"),
    ("pending", "Disabled", False, True, "stop,register-disabled"),
    ("pending", "Disabled", True, True, "stop,register,new,disable,stop"),
    ("missing_task", "Missing", False, True, "stop,register-disabled,firewall"),
    ("missing_task", "Missing", True, True, "stop,register,new,firewall"),
    ("configured", "Running", True, False, "disable,stop,register,new"),
    ("configured", "Ready", True, True, "disable,stop,register,new,stop"),
    ("empty_key", "Disabled", True, True, "stop,register,new,disable,stop"),
    ("failed_swap", "Running", False, False, "disable,stop,restore,old"),
    ("failed_swap", "Running", True, True, "disable,stop,restore,old"),
    ("failed_ready", "Running", True, False, "disable,stop,register,new,stop,restore,old"),
    ("failed_ready", "Disabled", True, True, "stop,register,new,stop,restore"),
    ("failed_ready", "Missing", True, True, "stop,register,new,stop,unregister"),
    ("acl", "Running", True, True, ""),
    ("conflict", "Running", False, False, ""),
])
def test_setup_transaction(tmp_path, case, state, owner, previous_manager, trace):
    app = tmp_path / "test install"
    stage = app / "update"
    data = app / "data"
    for path, version in [(app, "new" if case == "fresh" else "old"), (stage, "new")]:
        (path / "xray-engine").mkdir(parents=True)
        (path / "xray-engine/xray-engine.exe").write_text(version)
        (path / "server.ps1").write_text(version)
        if version == "new" or previous_manager:
            (path / "XRayServer.exe").write_text(version)
    data.mkdir()
    subprocess.run(["icacls", data, "/inheritance:r", "/grant:r", os.environ["USERNAME"] + ":(OI)(CI)F",
                    "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F"], check=True)
    original = {"server.env": "XRAY_API_TOKEN=fixture\nXRAY_TMDB_TOKEN=legacy-fixture",
                "xray.db": "db", "xray.db-wal": "wal"}
    if owner:
        original.update({"private/server-admin.json": "existing-admin",
                         "private/server-identity.pem": "existing-identity",
                         "private/linked-devices.json": "existing-devices"})
    if case == "empty_key":
        original["private/tmdb.key"] = ""
    if case == "pending":
        original["private/start-after-setup"] = ""
    for file, value in original.items():
        (data / file).parent.mkdir(exist_ok=True)
        (data / file).write_text(value)
    if case == "acl":
        subprocess.run(["icacls", data / "xray.db", "/grant", "*S-1-5-32-545:M"], check=True)

    source = (SERVER / "server.ps1").read_text()
    bootstrap = source[source.index("if ($PSEdition"):source.index("$admin =")]
    functions = source[source.index("function Get-AdministratorSids"):source.index("function ConvertTo-Version")]
    script = stage / "fixture.ps1"
    script.write_text(bootstrap + functions + f'$case = "{case}"\n$state = "{state}"\n' + HARNESS)
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script],
        env={**os.environ, "PSMODULEPATH": str(tmp_path / "empty")}, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    success = not (case.startswith("failed") or case in {"acl", "conflict"})
    assert result.stdout.splitlines() == ["ok" if success else "failed", trace]
    expected = "new" if success else "old"
    assert (app / "server.ps1").read_text() == (app / "xray-engine/xray-engine.exe").read_text() == expected
    manager = app / "XRayServer.exe"
    if success or previous_manager:
        assert manager.read_text() == expected
    else:
        assert not manager.exists()
    if success:
        original["server.env"] = "XRAY_TMDB_TOKEN="
        original.setdefault("private/tmdb.key", "legacy-fixture")
        if not owner and state in ("Running", "Missing"):
            original["private/start-after-setup"] = ""
    assert {p.relative_to(data).as_posix(): p.read_text() for p in data.rglob("*") if p.is_file()} == original
    assert not list(app.glob("previous-*"))
    assert not list(data.glob("previous-*"))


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


@pytest.mark.parametrize("has_admin", [False, True])
def test_update_runs_silently_regardless_of_owner(tmp_path, has_admin):
    source = (SERVER / "server.ps1").read_text(encoding="utf-8")
    version = source[source.index("function ConvertTo-Version"):source.index("function Get-InstalledVersion")]
    update = source[source.index("function Update-Server"):source.index("function Remove-Server")]
    private = tmp_path / "data" / "private"
    private.mkdir(parents=True)
    if has_admin:
        (private / "server-admin.json").write_text("fixture")
    script = tmp_path / "test-update-mode.ps1"
    script.write_text(version + update + r"""
$ErrorActionPreference = "Stop"
$env:TEMP = $PSScriptRoot
$data = Join-Path $PSScriptRoot "data"
$Quiet = $true
$script:installed = "15"
function Get-InstalledVersion { $script:installed }
function Invoke-RestMethod($Uri, $TimeoutSec) {
  if ($Uri -eq "fixture:checksum") { return $script:fixtureHash }
  if ($Uri -notlike "*/releases/latest") { throw "Unexpected request" }
  @{tag_name="server-v16"; assets=@(
    @{name="KodiXRayServerSetup.exe"; browser_download_url="fixture:installer"; size=32},
    @{name="KodiXRayServerSetup.exe.sha256"; browser_download_url="fixture:checksum"})}
}
function Invoke-WebRequest($Uri, $OutFile, [switch]$UseBasicParsing, $TimeoutSec) {
  if ($Uri -ne "fixture:installer") { throw "Unexpected installer request" }
  [IO.File]::WriteAllText($OutFile, "inert installer fixture")
  $script:fixtureHash = (Get-FileHash -LiteralPath $OutFile).Hash
}
function icacls { $script:LASTEXITCODE = 0 }
function Start-Process($FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru) {
  if ($FilePath -notlike "$PSScriptRoot\KodiXRayServerUpdate-*\KodiXRayServerSetup.exe") {
    throw "Unexpected installer path"
  }
  Write-Host ("installer=" + ($ArgumentList -join ","))
  $script:installed = "16"
  [pscustomobject]@{ExitCode=0}
}
Update-Server
if (Get-ChildItem $PSScriptRoot -Directory -Filter "KodiXRayServerUpdate-*") { throw "Staging remains" }
""", encoding="utf-8")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script],
        capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "installer=/VERYSILENT,/SUPPRESSMSGBOXES,/NORESTART" in result.stdout.splitlines()



@pytest.mark.parametrize("case", ["create", "reset", "native_error", "untrusted_input", "blank", "oversize"])
def test_password_hands_only_a_protected_path_to_packaged_engine(tmp_path, case):
    source = (SERVER / "server.ps1").read_text(encoding="utf-8")
    password = source[source.index("function Invoke-PasswordChange"):source.index("function Test-ServerRunning")]
    script = tmp_path / "test-password.ps1"
    script.write_text(f'$case = "{case}"\n' + password + r"""
$ErrorActionPreference = "Stop"
$data = $PSScriptRoot
$exe = "fixture-engine"
$private = Join-Path $data "private"
$record = Join-Path $private "server-admin.json"
New-Item -ItemType Directory -Path $private | Out-Null
[IO.File]::WriteAllText((Join-Path $private "start-after-setup"), "")
if ($case -ne "create") { [IO.File]::WriteAllText($record, "fixture") }
$script:trace = @()
function Test-Path($LiteralPath, $PathType) {
  if ($LiteralPath -eq $exe -and $PathType -eq "Leaf") { return $true }
  Microsoft.PowerShell.Management\Test-Path -LiteralPath $LiteralPath -PathType $PathType
}
function Test-Untrusted($path) { if ($path -ne $data) { throw "Wrong data path" } }
function Assert-PrivatePath($path) { $script:trace += (Split-Path -Leaf $path) }
function New-PrivateInput($path) {
  if ((Split-Path -Parent $path) -ne $private) { throw "Unexpected directory" }
  New-Item -ItemType Directory -Path $path | Out-Null
  $script:trace += "protected"
}
function Assert-SecretInput($path) {
  if ($case -eq "untrusted_input") { throw "unexpected ACL" }
  if ($trace[-1] -ne "protected" -or [IO.File]::ReadAllText($path) -cne $value) {
    throw "Wrong input file"
  }
  $script:trace += "verified"
}
function fixture-engine {
  $expected = if ($case -eq "create") { "--init-admin-file" } else { "--reset-admin-file" }
  if ($trace[-1] -ne "verified" -or $args.Count -ne 4 -or $args[0] -ne $expected -or
      (Split-Path -Leaf $args[1]) -ne "password" -or $args[2] -ne "--data-dir" -or $args[3] -ne $data) {
    throw "Unexpected engine arguments"
  }
  $script:trace += "engine"
  if ($case -eq "create") { [IO.File]::WriteAllText($record, "created") }
  $script:LASTEXITCODE = [int]($case -eq "native_error")
}
$value = switch ($case) {
  "oversize" { [string][char]241 * 513 }
  "blank" { " " }
  default { "fixture value" }
}
try {
  Invoke-PasswordChange $value
  if ($case -notin @("create", "reset")) { throw "Unexpected success" }
} catch {
  $expected = @{native_error="Could not save*"; untrusted_input="unexpected ACL";
                blank="Enter a server password*"; oversize="Enter a server password*"}
  if ($case -in @("create", "reset") -or $_.Exception.Message -notlike $expected[$case]) { throw }
}
if (Get-ChildItem -LiteralPath $private -Directory) { throw "Protected password directory was left behind" }
if (-not (Test-Path -LiteralPath (Join-Path $private "start-after-setup") -PathType Leaf)) {
  throw "Password should leave its start marker"
}
$trace -join ","
""", encoding="utf-8")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script],
        capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fixture value" not in result.stdout + result.stderr
    expected = {"create": "private,protected,verified,engine",
                "reset": "private,server-admin.json,protected,verified,engine",
                "native_error": "private,server-admin.json,protected,verified,engine",
                "untrusted_input": "private,server-admin.json,protected", "blank": "", "oversize": ""}
    assert result.stdout.strip() == expected[case]


@pytest.mark.parametrize("action,value,code", [
    ("password", "şifre fixture".encode(), 0),
    ("tmdb", b"", 0),
    ("password", b"\xff", 1),
    ("tmdb", None, 1),
])
def test_manager_secrets_enter_dispatch_through_stdin_without_transcript(tmp_path, action, value, code):
    source = (SERVER / "server.ps1").read_text(encoding="utf-8")
    dispatch = source.index('if ($Action -eq "preflight") {\n  try')
    stubs = r"""
$admin = $true
function Invoke-PasswordChange($value) {
  $expected = Join-Path $PSScriptRoot "expected"
  if ($value -cne [IO.File]::ReadAllText($expected)) { throw "Unexpected input" }
}
function Set-TmdbKey($value) { if ($value -cne "") { throw "Expected empty input" } }
function Start-Transcript { throw "Started a transcript during a manager secret action" }
"""
    script = tmp_path / "server.ps1"
    script.write_text(source[:source.index("$admin =")] + source[source.index("function Read-ManagerInput"):
                      source.index("function Invoke-PasswordChange")] + stubs + source[dispatch:], encoding="utf-8")
    if value and code == 0:
        (tmp_path / "expected").write_bytes(value)
    data = base64.b64encode(value) + b"\r\n" if value is not None else b""
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                             "Bypass", "-File", script, action, "-Quiet"], input=data,
                            capture_output=True, timeout=20)
    assert result.returncode == code, result.stdout + result.stderr
    expected = b"Failed: Could not read protected server input." if code else b""
    assert result.stdout.strip() == expected
    assert result.stderr == b""


@pytest.mark.parametrize("state,new_key,ready,code,trace,expected", [
    ("Running", "replacement-fixture", True, 0, "stop,start", "replacement-fixture"),
    ("Running", "replacement-fixture", False, 1, "stop,start,stop,start", "original-fixture"),
    ("Running", "", True, 0, "stop,start", ""),
    ("Ready", "replacement-fixture", True, 0, "", "replacement-fixture"),
    ("Disabled", "", True, 0, "", ""),
    ("Disabled", "bad invalid key", True, 1, "", "original-fixture"),
])
def test_manager_tmdb_edit_preserves_server_state(tmp_path, state, new_key, ready, code, trace, expected):
    source = (SERVER / "server.ps1").read_text(encoding="utf-8")
    functions = source[source.index("function Test-ServerRunning"):source.index("function Set-ServerFirewall")]
    script = tmp_path / "test-tmdb.ps1"
    script.write_text("param($State, $NewKey, $Ready)\n" + functions + r"""
$ErrorActionPreference = "Stop"
$script:trace = @()
$data = $PSScriptRoot
$path = Join-Path $data "private\tmdb.key"
function Test-Untrusted {}
function Assert-PrivatePath {}
function Get-ScheduledTask { [pscustomobject]@{State=$State} }
function Get-Process {}
function Write-PrivateFile($path, [byte[]]$content) { [IO.File]::WriteAllBytes($path, $content) }
function Stop-Server { $script:trace += "stop" }
function Start-CheckedServer {
  $script:trace += "start"
  if ($Ready -ne "ok" -and [IO.File]::ReadAllText($path) -ne "original-fixture") { throw "not ready" }
}
$code = 0
try {
  if ($NewKey -eq "<empty>") { $NewKey = "" }
  Set-TmdbKey $NewKey
} catch {
  if ($_.Exception.Message -notlike "Enter a TMDb*" -and $_.Exception.Message -ne "not ready") { throw }
  $code = 1
}
$trace -join ","
exit $code
""", encoding="utf-8")
    key = tmp_path / "private" / "tmdb.key"
    key.parent.mkdir()
    key.write_text("original-fixture")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script,
         state, new_key or "<empty>", "ok" if ready else "fail"],
        capture_output=True, text=True, timeout=20)
    assert result.returncode == code, result.stdout + result.stderr
    assert result.stdout.strip() == trace
    assert key.read_text() == expected


@pytest.mark.parametrize("action,with_owner,ready,expected_code,trace,marker", [
    ("start", False, True, 1, "", True),
    ("start", True, True, 0, "enable,start", False),
    ("start", True, False, 1, "enable,start,disable,stop", True),
    ("start", True, False, 1, "enable,start,stop", True),
    ("stop", False, True, 0, "disable,stop", False),
    ("stop", True, True, 0, "disable,stop", False),
])
def test_manager_consumes_start_marker_only_after_start_or_explicit_stop(
        tmp_path, action, with_owner, ready, expected_code, trace, marker):
    source = (SERVER / "server.ps1").read_text(encoding="utf-8")
    dispatch = source.index('if ($Action -eq "preflight") {\n  try')
    stubs = r"""
$data = $PSScriptRoot
$exe = "expected engine"
$script:trace = @()
function Test-Untrusted {}
function Assert-PrivatePath {}
function Start-Transcript {}
function Stop-Transcript { Write-Host ($trace -join ",") }
function Get-ScheduledTask { @{State=$env:XRAY_TEST_TASK; Actions=@(@{Execute=$exe})} }
function Enable-ScheduledTask { $script:trace += "enable" }
function Disable-ScheduledTask { $script:trace += "disable" }
function Start-CheckedServer {
  $script:trace += "start"
  if ($env:XRAY_TEST_READY -ne "1") { throw "not ready" }
}
function Stop-Server { $script:trace += "stop" }
"""
    script = tmp_path / "test-marker.ps1"
    script.write_text(source[:source.index("$admin =")] + stubs + source[dispatch:], encoding="utf-8")
    private = tmp_path / "private"
    private.mkdir()
    if with_owner:
        (private / "server-admin.json").write_text("fixture")
    mark = private / "start-after-setup"
    mark.touch()
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script,
         action, "-Quiet"], env={**os.environ, "XRAY_TEST_TASK": "Ready" if trace == "enable,start,stop" else "Disabled",
                                "XRAY_TEST_READY": "1" if ready else "0"},
        capture_output=True, text=True, timeout=20)
    assert result.returncode == expected_code, result.stdout + result.stderr
    lines = [line for line in result.stdout.splitlines() if not line.startswith("Failed: ")]
    assert lines == [trace]
    assert mark.exists() == marker


@pytest.mark.parametrize("manager_exited", [False, True])
@pytest.mark.parametrize("update_failed", [False, True])
def test_manager_updater_waits_then_reopens_installed_manager(tmp_path, update_failed, manager_exited):
    source = (SERVER / "server.ps1").read_text(encoding="utf-8")
    dispatch = source.index('if ($Action -eq "preflight") {\n  try')
    stubs = r"""
$app = $PSScriptRoot
$manager = Join-Path $app "XRayServer.exe"
function Test-Untrusted {}
function Get-Process($Id, $ErrorAction) {
  if ($Id -ne 42) { throw "Wrong manager process" }
  if ($env:XRAY_TEST_EXITED -eq "1") { return [pscustomobject]@{ HasExited = $true } }
  $parent = [pscustomobject]@{ Path = $manager }
  $parent | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value {
    param($Timeout)
    if ($Timeout -lt 1000) { throw "Wrong wait timeout" }
    $script:waited = $true
    Write-Host "waited"
    return $true
  }
  return $parent
}
function Update-Server {
  if (-not ($script:waited -or $env:XRAY_TEST_EXITED -eq "1")) { throw "Did not wait for manager" }
  Write-Host "update"
  if ($env:XRAY_TEST_FAILURE -eq "1") { throw "update error" }
}
function Start-Process($FilePath,$ArgumentList,$WorkingDirectory) {
  if ($FilePath -ne $manager -or $WorkingDirectory -ne $app) { throw "Reopening the wrong manager" }
  Write-Host "manager=$ArgumentList"
}
"""
    script = tmp_path / "test-update.ps1"
    script.write_text(source[:source.index("$admin =")] + stubs + source[dispatch:], encoding="utf-8")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script,
         "update", "-Quiet", "-WaitForManagerPid", "42"],
        env={**os.environ, "XRAY_TEST_FAILURE": str(int(update_failed)), "XRAY_TEST_EXITED": str(int(manager_exited))},
        capture_output=True, text=True, timeout=20)
    assert result.returncode == int(update_failed), result.stdout + result.stderr
    expected = ["update"] if manager_exited else ["waited", "update"]
    expected += ["Failed: update error", "manager=--update-failed"] if update_failed else ["manager=--updated"]
    assert result.stdout.splitlines() == expected
