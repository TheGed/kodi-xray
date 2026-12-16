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
function Assert-SecretInput($path) {
  if ($case -eq "bad_acl" -or (Split-Path -Parent $path) -ne $PSScriptRoot) {
    throw "Could not verify administrator-only access to the server setup input."
  }
}
function Initialize-ServerAdmin {
  New-Item -ItemType Directory -Path "$data\private" -Force | Out-Null
  if (-not (Test-Path -LiteralPath "$data\private\server-admin.json")) {
    [IO.File]::WriteAllText("$data\private\server-admin.json", "created-admin")
  }
}
function Register-Server { $script:trace += "register" }
function Disable-ScheduledTask { $script:trace += "disable" }
function Stop-ScheduledTask { throw "unexpected task access" }
function Stop-Server { $script:trace += "stop" }
function Get-Process {}
function Start-ScheduledTask { $script:trace += [IO.File]::ReadAllText($exe) }
function Wait-Ready {
  if ($args.Count) { throw "unexpected credentials" }
  if ([IO.File]::ReadAllText($exe) -eq "new" -and $case -like "failed*") {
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
  if ($case -eq "repair") { exit 0 }
  $Action = "upgrade"
  if ($case -ne "no_password") {
    $PasswordFile = Join-Path $PSScriptRoot "password"
    [IO.File]::WriteAllText($PasswordFile, "synthetic-password")
  }
  if ($case -in "replace", "blank", "noapi", "noenv", "bad_acl", "bad_key", "private_replace",
      "failed_noenv", "failed_private") {
    $TmdbKeyFile = Join-Path $PSScriptRoot "key.txt"
    $value = switch ($case) {
      "blank" { " " }
      "bad_key" { "invalid key with spaces" }
      default { "replacement-fixture" }
    }
    [IO.File]::WriteAllText($TmdbKeyFile, $value)
  }
  Test-Setup
  Update-Installation
  "ok"
} catch {
  "failed"
  if ($case -in "ok", "replace", "blank", "missing", "noapi", "noenv", "private", "private_empty", "private_replace") { throw }
  if ($case -like "failed*" -and $_.Exception.Message -notlike "Restored the previous server.*") { throw }
  if ($case -eq "bad_acl" -and $_.Exception.Message -notlike "*administrator-only*") { throw }
  if ($case -eq "bad_key" -and $_.Exception.Message -notlike "Enter a TMDb*") { throw }
  if ($case -eq "no_password" -and $_.Exception.Message -notlike "*choose a server password*") { throw }
  if ($case -eq "conflict" -and $_.Exception.Message -notlike "Another program*") { throw }
  if ($case -eq "acl" -and $_.Exception.Message -notlike "*another account*") { throw }
}
$script:trace -join ","
"""


@pytest.mark.parametrize("case,state,trace", [
    ("repair", "Missing", ""),
    ("replace", "Running", "stop,register,new"),
    ("blank", "Running", "stop,register,new"),
    ("noapi", "Running", "stop,register,new"),
    ("noenv", "Running", "stop,register,new"),
    ("missing", "Running", "stop,register,new"),
    ("private", "Running", "stop,register,new"),
    ("private_empty", "Running", "stop,register,new"),
    ("private_replace", "Running", "stop,register,new"),
    ("no_password", "Running", ""),
    ("bad_acl", "Running", ""),
    ("bad_key", "Running", ""),
    ("acl", "Running", ""),
    ("conflict", "Running", ""),
    ("failed", "Running", "stop,register,new,stop,restore,old"),
    ("failed", "Disabled", "stop,register,new,stop,restore"),
    ("failed", "Ready", "stop,register,new,stop,restore"),
    ("failed_noenv", "Running", "stop,register,new,stop,restore,old"),
    ("failed_private", "Running", "stop,register,new,stop,restore,old"),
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
    original = {"server.env": "XRAY_API_TOKEN=fixture\nXRAY_TMDB_TOKEN=legacy-fixture",
                "xray.db": "db", "xray.db-wal": "wal"}
    if case in ("replace", "blank", "missing"):
        original["server.env"] = "XRAY_API_TOKEN=fixture"
    if case == "noapi":
        original["server.env"] = "XRAY_TMDB_TOKEN=legacy-fixture"
    if case in ("noenv", "failed_noenv"):
        del original["server.env"]
    if case in ("private", "private_empty", "private_replace", "failed_private"):
        original.update({"private/tmdb.key": "" if case == "private_empty" else "existing-fixture",
                         "private/server-admin.json": "existing-admin",
                         "private/server-identity.pem": "existing-identity",
                         "private/linked-devices.json": "existing-devices"})
    for file, value in original.items():
        (data / file).parent.mkdir(exist_ok=True)
        (data / file).write_text(value)
    if case == "acl":
        subprocess.run(["icacls", data / "xray.db", "/grant", "*S-1-5-32-545:M"], check=True)

    source = (SERVER / "server.ps1").read_text()
    # Exclude elevation and the real command dispatcher. Exercise the same module bootstrap.
    bootstrap = source[source.index("if ($PSEdition"):source.index("$admin =")]
    functions = source[source.index("function Get-AdministratorSids"):source.index("function ConvertTo-Version")]
    script = stage / "fixture.ps1"
    script.write_text(bootstrap + functions + f'$case = "{case}"\n$state = "{state}"\n' + HARNESS)
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
        env={**os.environ, "PSMODULEPATH": str(tmp_path / "empty")}, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    success = case in ("ok", "replace", "blank", "missing", "noapi", "noenv", "private",
                       "private_empty", "private_replace")
    if case == "repair":
        assert result.stdout.splitlines() == ["No previous server task"]
    else:
        assert result.stdout.splitlines() == ["ok" if success else "failed", trace]
    expected = "new" if success else "old"
    assert (app / "server.ps1").read_text() == (app / "xray-engine/xray-engine.exe").read_text() == expected
    if success:
        original["server.env"] = "XRAY_TMDB_TOKEN="
        original.setdefault("private/server-admin.json", "created-admin")
        if case in ("replace", "noapi", "noenv", "private_replace"):
            original["private/tmdb.key"] = "replacement-fixture"
        if case == "ok":
            original["private/tmdb.key"] = "legacy-fixture"
    assert {p.relative_to(data).as_posix(): p.read_text() for p in data.rglob("*") if p.is_file()} == original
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


@pytest.mark.parametrize("has_admin", [False, True])
def test_update_requires_visible_setup_only_for_first_password(tmp_path, has_admin):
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
    options = "/SILENT,/SUPPRESSMSGBOXES,/NORESTART" if has_admin else "/NORESTART"
    assert f"installer={options}" in result.stdout.splitlines()
    assert ("Setup will ask you to choose your server password." in result.stdout) == (not has_admin)


@pytest.mark.parametrize("case", ["fresh", "existing", "writable", "junction"])
def test_setup_input_uses_protected_server_data(tmp_path, case):
    source = (SERVER / "server.ps1").read_text(encoding="utf-8")
    admin = source.index("$admin =")
    elevation = source.index("if (-not $admin)", admin)
    dispatch = source.index('if ($Action -eq "preflight") {\n  try')
    script = tmp_path / "server.ps1"
    # Exercise the native Windows ACL checks under the test runner's identity.
    # Model the elevated token and the last ACL operation, which would revoke this runner's access.
    stubs = r"""
$data = Join-Path $PSScriptRoot "protected data"
$caller = [Security.Principal.WindowsIdentity]::GetCurrent().User
function Set-FixtureAcl($path, [switch]$Writable) {
  $acl = Get-Acl -LiteralPath $path
  $acl.SetAccessRuleProtection($true, $false)
  $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
    $caller, "FullControl", "ContainerInherit,ObjectInherit", "None", "Allow")))
  if ($Writable) {
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
      [Security.Principal.SecurityIdentifier]"S-1-5-32-545", "Modify", "None", "None", "Allow")))
  }
  (Get-Item -LiteralPath $path).SetAccessControl($acl)
}
function Initialize-Data {
  New-Item -ItemType Directory -Path $data | Out-Null
  Set-FixtureAcl $data
  Write-Host "initialized"
}
function Set-PrivateDirectoryAcl($path) {
  if ((Split-Path -Parent $path) -ne $data) { throw "Unexpected setup input parent" }
  if (Get-ChildItem -LiteralPath $path -Force) { throw "Setup input directory was not empty" }
  Write-Host "protected"
  $script:protected = $path
}
function Assert-PrivatePath($path) {
  if ($path -ne $script:protected) { throw "Setup input was not protected" }
  Write-Host "verified"
}
switch ($env:XRAY_TEST_INPUT_CASE) {
  "existing" { New-Item -ItemType Directory -Path $data | Out-Null; Set-FixtureAcl $data }
  "writable" { New-Item -ItemType Directory -Path $data | Out-Null; Set-FixtureAcl $data -Writable }
  "junction" { New-Item -ItemType Junction -Path $data -Target $PSScriptRoot | Out-Null }
}
"""
    script.write_text(source[:admin] + "$admin = $true\n" + source[elevation:dispatch] + stubs +
                      source[dispatch:], encoding="utf-8")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", script, "prepare-input"],
        env={**os.environ, "XRAY_TEST_INPUT_CASE": case}, capture_output=True, text=True, timeout=20)
    data = tmp_path / "protected data"
    if case == "junction":
        data.rmdir()
    lines = result.stdout.splitlines()
    if case in ("writable", "junction"):
        assert result.returncode == 1, result.stdout + result.stderr
        assert lines == ["Failed: Could not prepare protected setup input."]
        assert not list(data.glob("setup-input-*"))
        return
    assert result.returncode == 0, result.stdout + result.stderr
    assert lines[:-1] == (["initialized"] if case == "fresh" else []) + ["protected", "verified"]
    assert lines[-1].startswith("Input directory: ")
    actual = Path(lines[-1].removeprefix("Input directory: "))
    assert actual.parent == data and actual.name.startswith("setup-input-")
    assert actual.is_dir() and not list(actual.iterdir())


@pytest.mark.parametrize("case", ["success", "native_error", "untrusted_input", "blank", "oversize"])
def test_reset_hands_only_a_protected_path_to_packaged_engine(tmp_path, case):
    source = (SERVER / "server.ps1").read_text(encoding="utf-8")
    reset = source[source.index("function Invoke-PasswordReset"):source.index("function Show-PasswordReset")]
    script = tmp_path / "test-reset.ps1"
    script.write_text(f'$case = "{case}"\n' + reset + r"""
$ErrorActionPreference = "Stop"
$data = $PSScriptRoot
$exe = "fixture-engine"
$private = Join-Path $data "private"
New-Item -ItemType Directory -Path $private | Out-Null
[IO.File]::WriteAllText((Join-Path $private "server-admin.json"), "fixture")
$script:trace = @()
function Test-Path($LiteralPath, $PathType) {
  if ($LiteralPath -eq $exe -and $PathType -eq "Leaf") { return $true }
  Microsoft.PowerShell.Management\Test-Path -LiteralPath $LiteralPath -PathType $PathType
}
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
  if ($trace[-1] -ne "verified" -or $args.Count -ne 4 -or $args[0] -ne "--reset-admin-file" -or
      (Split-Path -Leaf $args[1]) -ne "password" -or $args[2] -ne "--data-dir" -or $args[3] -ne $data) {
    throw "Unexpected engine arguments"
  }
  $script:trace += "engine"
  $script:LASTEXITCODE = [int]($case -eq "native_error")
}
$value = switch ($case) {
  "oversize" { [string][char]241 * 513 }
  "blank" { " " }
  default { "fixture value" }
}
try {
  Invoke-PasswordReset $value
  if ($case -ne "success") { throw "Unexpected success" }
} catch {
  $expected = @{native_error="Could not reset*"; untrusted_input="unexpected ACL";
                blank="Enter a server password*"; oversize="Enter a server password*"}
  if ($case -eq "success" -or $_.Exception.Message -notlike $expected[$case]) { throw }
}
if (Get-ChildItem -LiteralPath $private -Directory) { throw "Reset left its protected directory behind" }
$trace -join ","
""", encoding="utf-8")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", script],
        capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fixture value" not in result.stdout + result.stderr
    expected = {"success": "private,server-admin.json,protected,verified,engine",
                "native_error": "private,server-admin.json,protected,verified,engine",
                "untrusted_input": "private,server-admin.json,protected", "blank": "", "oversize": ""}
    assert result.stdout.strip() == expected[case]
