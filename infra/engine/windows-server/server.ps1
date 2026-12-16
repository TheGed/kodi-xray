# Kodi X-Ray Server for Windows: sets up and controls the face engine's background task.
# Setup runs preflight, setup, upgrade and remove. The elevated native manager
# runs start, stop, update, password and tmdb without a PowerShell window.
param(
  [Parameter(Position = 0, Mandatory)][ValidateSet("preflight", "upgrade", "setup", "start", "stop", "remove", "update", "password", "tmdb")][string]$Action,
  [string]$InstallDir = "",
  [int]$WaitForManagerPid,
  [switch]$Quiet
)
# After server 11: a PowerShell 7 parent can put incompatible modules ahead of
# Windows PowerShell's own Get-Acl. Set this before the first command autoloads.
if ($PSEdition -eq "Desktop") { $env:PSModulePath = "$PSHOME\Modules" }
$ErrorActionPreference = "Stop"

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
  [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin -or ($Action -in @("password", "tmdb") -and -not $Quiet)) { exit 1 }

$name = "Kodi X-Ray Server"
$app = if ($InstallDir -and $Action -in @("preflight", "upgrade")) { $InstallDir } else { $PSScriptRoot }
$data = Join-Path $env:ProgramData $name
$exe = Join-Path $app "xray-engine\xray-engine.exe"
$envFile = Join-Path $data "server.env"
$manager = Join-Path $app "XRayServer.exe"
$port = 8787

$script:admins = $null

function Get-AdministratorSids {
  if ($null -eq $script:admins) {
    # ADSI rather than Get-LocalGroupMember, which fails when the group holds an orphaned account.
    $script:admins = @()
    if ($admin) { $script:admins += [Security.Principal.WindowsIdentity]::GetCurrent().User.Value }
    try {
      $group = ([Security.Principal.SecurityIdentifier]"S-1-5-32-544").Translate([Security.Principal.NTAccount]).Value.Split("\")[-1]
      foreach ($member in ([ADSI]"WinNT://./$group,group").Invoke("Members")) {
        $bytes = $member.GetType().InvokeMember("objectSid", "GetProperty", $null, $member, $null)
        $script:admins += (New-Object Security.Principal.SecurityIdentifier($bytes, 0)).Value
      }
    } catch { }  # Keep the elevated caller even if the local group cannot be listed.
  }
  return $script:admins
}

function Test-TrustedOwner($path) {
  # Owned by SYSTEM, the Administrators group or an administrator: not planted by a standard user.
  $sid = (Get-Acl -LiteralPath $path).GetOwner([Security.Principal.SecurityIdentifier]).Value
  return $sid -in (@("S-1-5-18", "S-1-5-32-544") + @(Get-AdministratorSids))
}

function Read-Saved {
  $saved = @{}
  if ((Test-Path -LiteralPath $envFile) -and -not (Test-TrustedOwner $envFile)) { return $saved }  # never import untrusted settings
  if (Test-Path -LiteralPath $envFile) {
    foreach ($line in Get-Content -LiteralPath $envFile) {
      $key, $value = $line -split "=", 2
      if ($value) { $saved[$key.Trim()] = $value.Trim() }
    }
  }
  return $saved
}

function Stop-Server {
  if (Get-ScheduledTask -TaskName $name -TaskPath "\" -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $name -TaskPath "\" -ErrorAction SilentlyContinue
  }
  Get-Process xray-engine -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | Stop-Process -Force
  Start-Sleep -Seconds 1
}

function Get-PortOwners {
  # The programs listening where http://127.0.0.1:<port> connects (0.0.0.0 or 127.0.0.1); none yet: empty.
  $listeners = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue |
    Where-Object { $_.LocalAddress -in @("0.0.0.0", "127.0.0.1") }
  foreach ($id in @($listeners | ForEach-Object OwningProcess | Sort-Object -Unique)) {
    $process = Get-CimInstance Win32_Process -Filter "ProcessId = $id" -ErrorAction SilentlyContinue
    if ($process -and $process.ExecutablePath) { $process.ExecutablePath } else { "process $id" }
  }
}

function Wait-Ready {
  for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 1
    # Only the expected local program can satisfy the installer readiness check.
    $owners = @(Get-PortOwners)
    if (-not $owners) { continue }
    $other = $owners | Where-Object { $_ -ne $exe } | Select-Object -First 1
    if ($other) { throw "Port $port is used by another program ($other). Close it and run Setup again." }
    if (Test-Path -LiteralPath (Join-Path $data "private\server-admin.json")) {
      & $exe --data-dir $data --port $port --check-server 2>$null
      if ($LASTEXITCODE -eq 0) { return $true }
      continue
    }
    # Only when rolling back to an earlier server without a private identity.
    try {
      $reply = Invoke-RestMethod "http://127.0.0.1:$port/api/v1/ready" -MaximumRedirection 0 -TimeoutSec 2
      if ($reply.status -eq "ready" -and $reply.checks.db -and $reply.checks.model.ready) { return $true }
    } catch { }
  }
  return $false
}

function Test-WriteGrant($path) {
  # An account other than Windows itself and the administrators that may change, delete or
  # re-permission $path: its name, else $null. The SYSTEM task works in this folder, so an owner
  # check alone is not enough (review #3: a protected folder that still let Users modify passed).
  # OWNER RIGHTS (S-1-3-4) grants only the owner, which Test-Untrusted checks first. Python 3.13 adds
  # it to folders the engine makes with mode 0o700 (device-activity): server 17 could not update.
  $trusted = @("S-1-5-18", "S-1-5-32-544", "S-1-3-0", "S-1-3-4",
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464") + @(Get-AdministratorSids)  # + TrustedInstaller
  # Write/append data, extended attributes, attributes, delete child, delete, change permissions,
  # take ownership, generic write and generic all.
  $writes = 0x2 -bor 0x4 -bor 0x10 -bor 0x40 -bor 0x100 -bor 0x10000 -bor 0x40000 -bor 0x80000 -bor 0x40000000 -bor 0x10000000
  foreach ($rule in (Get-Acl -LiteralPath $path).GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
    if ($rule.AccessControlType -ne "Allow") { continue }
    if ($rule.IdentityReference.Value -in $trusted) { continue }
    if ([int64]$rule.FileSystemRights -band $writes) { return $rule.IdentityReference.Value }
  }
  return $null
}

function Test-Untrusted($path) {
  # A link (it could lead anywhere), something a standard user made, or something a standard
  # user may change: the reason, else $null.
  if ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    return "$path is a link"
  }
  if (-not (Test-TrustedOwner $path)) { return "$path was made by another user account" }
  $who = Test-WriteGrant $path
  if ($who) { return "$path can be changed by another account ($who)" }
  return $null
}

function Set-DataAcl($folder) {
  # The whole list of permissions, written every time (review #3): SYSTEM and administrators
  # full control, users read; nothing inherited from ProgramData and no other entry kept.
  # Windows passes the inheritable entries on to what is inside.
  $acl = New-Object Security.AccessControl.DirectorySecurity
  $acl.SetAccessRuleProtection($true, $false)
  foreach ($grant in @(@("S-1-5-18", "FullControl"), @("S-1-5-32-544", "FullControl"), @("S-1-5-32-545", "ReadAndExecute"))) {
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
      [Security.Principal.SecurityIdentifier]$grant[0], $grant[1], "ContainerInherit,ObjectInherit", "None", "Allow")))
  }
  # Only the permission list is written (Set-Acl would also try the audit list: a privilege error).
  (Get-Item -LiteralPath $folder -Force).SetAccessControl($acl)
}

function Find-Untrusted($folder) {
  # Never follows a link: a link is reported, not entered.
  foreach ($item in Get-ChildItem -LiteralPath $folder -Force) {
    $why = Test-Untrusted $item.FullName
    if ($why) { return $why }
    if ($item.PSIsContainer) {
      $why = Find-Untrusted $item.FullName
      if ($why) { return $why }
    }
  }
  return $null
}

function Initialize-Data {
  # Only Windows itself (SYSTEM) and administrators may change the data folder; everyone may read
  # it (server.log, control.log). Up to 1.0.3 it took ProgramData's permissions, where every user
  # can add files and folders: anything there that a standard user made, and any link, stops Setup.
  if (Test-Path -LiteralPath $data) {
    $why = Test-Untrusted $data
    if ($why) { throw "$why. Delete it and run Setup again." }
  } else {
    New-Item -ItemType Directory $data | Out-Null
  }
  # Every time, not only on the first setup: a folder whose inheritance was turned off can still
  # carry an entry that lets users change it (review #3). The folder only, never /T.
  icacls $data /setowner "*S-1-5-32-544" /Q | Out-Null
  if ($LASTEXITCODE) { throw "Could not set the owner of $data." }
  try { Set-DataAcl $data } catch { throw "Could not set the permissions of $data." }
  # Checked once nobody else can add anything: the folder too, and every entry inside.
  $why = Test-Untrusted $data
  if (-not $why) { $why = Find-Untrusted $data }
  if ($why) { throw "$why. Delete it and run Setup again." }
}

function Hide-TokenInLog($token) {
  # 1.0.2 and 1.0.3 wrote the token to control.log when Start showed it: take it out.
  $log = Join-Path $data "control.log"
  if (-not $token -or -not (Test-Path -LiteralPath $log)) { return }
  try {
    $text = [IO.File]::ReadAllText($log)
    if ($text.Contains($token)) {
      [IO.File]::WriteAllText($log, $text.Replace($token, "[token removed]"), (New-Object Text.UTF8Encoding $true))
    }
  } catch {
    Write-Host "  Could not clean control.log: $($_.Exception.Message)" -ForegroundColor Yellow
  }
}

function Set-PrivateDirectoryAcl($folder) {
  $acl = New-Object Security.AccessControl.DirectorySecurity
  $acl.SetAccessRuleProtection($true, $false)
  foreach ($id in @("S-1-5-18", "S-1-5-32-544")) {
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule(
      [Security.Principal.SecurityIdentifier]$id, "FullControl", "ContainerInherit,ObjectInherit", "None", "Allow")))
  }
  (Get-Item -LiteralPath $folder -Force).SetAccessControl($acl)
}

function Assert-PrivatePath($path) {
  if ((Test-Untrusted $path) -or ((Get-Acl -LiteralPath $path).GetAccessRules(
      $true, $true, [Security.Principal.SecurityIdentifier]) | Where-Object {
        $_.AccessControlType -eq "Allow" -and $_.IdentityReference.Value -notin @("S-1-5-18", "S-1-5-32-544")
      })) {
    throw "Could not verify administrator-only access to the server setup input."
  }
}

function New-PrivateInput($path) {
  # The caller chooses a new directory. Never accept a planted directory or parent link.
  if (-not [IO.Path]::IsPathRooted($path) -or (Test-Path -LiteralPath $path) -or
      (Test-Untrusted (Split-Path -Parent $path))) { throw "Could not prepare protected setup input." }
  New-Item -ItemType Directory -Path $path | Out-Null
  try {
    Set-PrivateDirectoryAcl $path
    Assert-PrivatePath $path
  } catch {
    Remove-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
    throw
  }
}

function Assert-SecretInput($path) {
  if (-not $path -or -not [IO.Path]::IsPathRooted($path) -or
      -not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Could not read protected setup input." }
  Assert-PrivatePath (Split-Path -Parent $path)
  Assert-PrivatePath $path
  if ((Get-Item -LiteralPath $path).Length -gt 1027) { throw "Server setup input exceeds 1024 UTF-8 bytes." }
}

function Write-PrivateFile($path, [byte[]]$content) {
  # Protect the empty next file first. Replace the destination only after the write succeeds.
  $next = $path + ".new-" + [guid]::NewGuid().ToString("N")
  New-Item -ItemType File -Path $next | Out-Null
  try {
    icacls $next /inheritance:r /grant:r "*S-1-5-18:F" "*S-1-5-32-544:F" /Q | Out-Null
    if ($LASTEXITCODE) { throw "Could not protect the server settings." }
    [IO.File]::WriteAllBytes($next, $content)
    if (Test-Path -LiteralPath $path) { [IO.File]::Replace($next, $path, [NullString]::Value) }
    else { [IO.File]::Move($next, $path) }
  } finally {
    Remove-Item -LiteralPath $next -Force -ErrorAction SilentlyContinue
  }
}

function Write-ServerKeys {
  $tmdbFile = Join-Path $data "private\tmdb.key"
  if (-not (Test-Path -LiteralPath $tmdbFile)) {
    $saved = (Read-Saved)["XRAY_TMDB_TOKEN"]
    if ($saved) { Write-PrivateFile $tmdbFile ([Text.Encoding]::UTF8.GetBytes($saved)) }
  }
  # A private setting takes precedence, including an existing explicit empty override.
  Write-PrivateFile $envFile ([Text.Encoding]::ASCII.GetBytes("XRAY_TMDB_TOKEN="))
}

function Initialize-PrivateDirectory {
  $folder = Join-Path $data "private"
  if (-not (Test-Path -LiteralPath $folder)) {
    New-Item -ItemType Directory -Path $folder | Out-Null
  }
  $why = Test-Untrusted $folder
  if ($why) { throw $why }
  Set-PrivateDirectoryAcl $folder
  Assert-PrivatePath $folder
  foreach ($name in @("server-admin.json", "tmdb.key", "server-identity.pem", "start-after-setup")) {
    $path = Join-Path $folder $name
    if (Test-Path -LiteralPath $path) { Assert-PrivatePath $path }
  }
}

function Read-ManagerInput {
  # Passwords and TMDb values must never appear in arguments, logs or error text.
  if (-not [Console]::IsInputRedirected) { throw "Protected server input is required." }
  $line = [Console]::In.ReadLine()
  if ($null -eq $line -or $line.Length -gt 1368) { throw "Could not read protected server input." }
  try {
    return (New-Object Text.UTF8Encoding($false, $true)).GetString([Convert]::FromBase64String($line))
  } catch { throw "Could not read protected server input." }
}

function Invoke-PasswordChange([string]$password) {
  if ([string]::IsNullOrWhiteSpace($password) -or [Text.Encoding]::UTF8.GetByteCount($password) -gt 1024) {
    throw "Enter a server password of up to 1024 UTF-8 bytes."
  }
  $folder = Join-Path $data "private"
  $record = Join-Path $folder "server-admin.json"
  if (-not (Test-Path -LiteralPath $exe -PathType Leaf) -or
      -not (Test-Path -LiteralPath $folder -PathType Container)) { throw "Open Kodi X-Ray Server Setup first." }
  $why = Test-Untrusted $data
  if ($why) { throw $why }
  Assert-PrivatePath $folder
  $reset = Test-Path -LiteralPath $record -PathType Leaf
  $mode = "--init-admin-file"
  if ($reset) {
    Assert-PrivatePath $record
    $mode = "--reset-admin-file"
  }
  $work = Join-Path $folder ("password-" + [guid]::NewGuid().ToString("N"))
  $inputFile = Join-Path $work "password"
  New-PrivateInput $work
  try {
    [IO.File]::WriteAllBytes($inputFile, [Text.Encoding]::UTF8.GetBytes($password))
    Assert-SecretInput $inputFile
    & $exe $mode $inputFile --data-dir $data *> $null
    if ($LASTEXITCODE -or -not (Test-Path -LiteralPath $record -PathType Leaf)) {
      throw "Could not save the server password."
    }
  } finally {
    try {
      [IO.File]::Delete($inputFile)
      [IO.Directory]::Delete($work)
    } catch {
      throw "Could not remove the protected password input."
    }
  }
}

function Test-ServerRunning($task) {
  return $task.State -eq "Running" -or [bool](Get-Process xray-engine -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq $exe })
}

function Set-TmdbKey([string]$value) {
  $value = $value.Trim()
  if ($value -and $value -notmatch '^[A-Za-z0-9_.=-]{12,1024}$') {
    throw "Enter a TMDb API key or read access token, or leave it empty."
  }
  $folder = Join-Path $data "private"
  $path = Join-Path $folder "tmdb.key"
  $why = Test-Untrusted $data
  if ($why) { throw $why }
  Assert-PrivatePath $folder
  $previous = $null
  if (Test-Path -LiteralPath $path) {
    Assert-PrivatePath $path
    $previous = [IO.File]::ReadAllBytes($path)
  }
  $task = Get-ScheduledTask -TaskName $name -TaskPath "\"
  $running = Test-ServerRunning $task
  Write-PrivateFile $path ([Text.Encoding]::ASCII.GetBytes($value))
  if (-not $running) { return }

  # The running engine reads its key at startup. Leave a stopped server stopped.
  try {
    Stop-Server
    Start-CheckedServer
  } catch {
    $failure = $_
    Stop-Server
    if ($null -eq $previous) { Remove-Item -LiteralPath $path -Force }
    else { Write-PrivateFile $path $previous }
    Start-CheckedServer
    throw $failure
  }
}

function Set-ServerFirewall([switch]$KeepExisting) {
  $existing = Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue
  if ($existing) {
    if ($KeepExisting) { return }
    $existing | Remove-NetFirewallRule
  }
  New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Program $exe -Protocol TCP `
    -LocalPort $port -RemoteAddress LocalSubnet -Profile Private | Out-Null
}

function Prepare-ServerTask([bool]$startAfterSetup) {
  Initialize-PrivateDirectory
  Write-ServerKeys
  $folder = Join-Path $data "private"
  $marker = Join-Path $folder "start-after-setup"
  if (Test-Path -LiteralPath (Join-Path $folder "server-admin.json") -PathType Leaf) {
    Register-Server
    Start-CheckedServer
    return
  }

  if ($startAfterSetup) { Write-PrivateFile $marker ([byte[]]@()) }
  Register-Server -Disabled
}

function Install-Server {
  # Only this program, with inbound access from the local subnet on Private networks.
  Set-ServerFirewall
  Prepare-ServerTask $true
}

function Register-Server([switch]$Disabled) {
  # Start with Windows, before anyone signs in; restart if it stops.
  # 1.2.0: on demand. Only a small listener while nothing is asked; the engine starts at a request.
  $arguments = "--data-dir `"$data`" --listen 0.0.0.0 --port $port --env-file `"$envFile`" --log-file `"$data\server.log`" --on-demand 120"
  $action = New-ScheduledTaskAction -Execute $exe -Argument $arguments -WorkingDirectory $data
  $trigger = New-ScheduledTaskTrigger -AtStartup
  $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
  $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -Disable:$Disabled
  Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description "Face engine for Kodi X-Ray (https://github.com/TheGed/kodi-xray)" -Force | Out-Null
}

function Start-CheckedServer {
  Start-ScheduledTask -TaskName $name -TaskPath "\"
  if (-not (Wait-Ready)) { throw "The server did not start. See $data\server.log" }
}

function Test-Setup {
  # Read-only, also run from the private copy in Setup before it writes anything.
  Get-Command Get-Acl, Get-ScheduledTask, Stop-ScheduledTask, Start-ScheduledTask, Register-ScheduledTask,
    Export-ScheduledTask, Disable-ScheduledTask, Get-NetTCPConnection, Get-CimInstance, Invoke-RestMethod | Out-Null
  if (Test-Path -LiteralPath $data) {
    $why = Test-Untrusted $data
    if (-not $why) { $why = Find-Untrusted $data }
    if ($why) { throw $why }
  }
  if (Get-PortOwners | Where-Object { $_ -ne $exe }) { throw "Another program is using port $port." }
  if (Test-Path -LiteralPath $exe) {
    # A first install interrupted before task registration must still be repairable.
    $task = Get-ScheduledTask -TaskPath "\" | Where-Object { $_.TaskName -eq $name }
    if (-not $task -and
        -not (Get-Process xray-engine -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe })) {
      return
    }
    if ($task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne $exe) {
      throw "The scheduled task does not point to this server."
    }
  }
}

function Update-Installation {
  # Only the staged copy runs this. Keep the old firewall rule (same program and port).
  $stage = $PSScriptRoot
  $payload = @("xray-engine", "server.ps1", "XRayServer.exe")
  if ((Split-Path -Parent $stage) -ne $app -or -not (Test-Path -LiteralPath $exe) -or
      -not (Test-Path -LiteralPath "$stage\xray-engine\xray-engine.exe") -or
      -not (Test-Path -LiteralPath "$stage\server.ps1") -or
      -not (Test-Path -LiteralPath "$stage\XRayServer.exe")) { throw "Incomplete server update." }
  $task = Get-ScheduledTask -TaskName $name -TaskPath "\" -ErrorAction SilentlyContinue
  if ($task) {
    $xml = Export-ScheduledTask -TaskName $name -TaskPath "\"
    if (-not $xml) { throw "Could not save the server task." }
  }
  $disabled = $task.State -eq "Disabled"
  $running = Test-ServerRunning $task
  $id = [guid]::NewGuid().ToString("N")
  $old = Join-Path $app "previous-$id"
  $snapshot = Join-Path $data "previous-$id"
  $privateFiles = @("server.env", "private\server-admin.json", "private\tmdb.key", "private\server-identity.pem",
    "private\start-after-setup")
  $files = @("xray.db", "xray.db-wal", "xray.db-shm", "xray.db-journal", "engine.yaml") + $privateFiles
  $hadPrivate = Test-Path -LiteralPath (Join-Path $data "private")
  $configured = Test-Path -LiteralPath (Join-Path $data "private\server-admin.json") -PathType Leaf
  $stopping = $replaced = $taskChanged = $registered = $keep = $false
  $installed = @()
  try {
    New-Item -ItemType Directory $old | Out-Null
    New-Item -ItemType Directory $snapshot | Out-Null
    icacls $snapshot /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" /Q | Out-Null
    if ($LASTEXITCODE) { throw "Could not protect the recovery folder." }
    $stopping = $true
    if ($task -and -not $disabled) {
      $taskChanged = $true
      Disable-ScheduledTask -TaskName $name -TaskPath "\" | Out-Null
    }
    Stop-Server
    # SQLite and its journal must be copied together with both processes stopped.
    if (Get-Process xray-engine -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }) {
      throw "The previous engine is still running."
    }
    foreach ($file in $files) {
      if (Test-Path -LiteralPath "$data\$file") {
        $backup = Join-Path $snapshot $file
        New-Item -ItemType Directory -Path (Split-Path -Parent $backup) -Force | Out-Null
        Copy-Item -LiteralPath "$data\$file" -Destination $backup
      }
    }
    foreach ($file in $payload) {
      if (Test-Path -LiteralPath "$app\$file") { Move-Item -LiteralPath "$app\$file" -Destination $old }
      Move-Item -LiteralPath "$stage\$file" -Destination $app
      $installed += $file
    }
    $replaced = $true
    $taskChanged = $registered = $true
    Prepare-ServerTask (-not $task -or ($running -and -not $disabled))
    if ($configured -and $task) {
      if ($disabled) { Disable-ScheduledTask -TaskName $name -TaskPath "\" | Out-Null }
      if ($disabled -or -not $running) { Stop-Server }
    }
    if (-not $task) { Set-ServerFirewall -KeepExisting }
  } catch {
    $failure = $_
    if (-not $stopping) { throw }
    try {
      if ($registered) { Stop-Server }
      foreach ($file in $payload) {
        if ($file -in $installed) { Move-Item -LiteralPath "$app\$file" -Destination $stage }
        if (Test-Path -LiteralPath "$old\$file") { Move-Item -LiteralPath "$old\$file" -Destination $app }
      }
      if ($replaced) {
        foreach ($file in $files) {
          if (Test-Path -LiteralPath "$snapshot\$file") {
            if ($file -in $privateFiles) {
              Write-PrivateFile "$data\$file" ([IO.File]::ReadAllBytes("$snapshot\$file"))
            } else {
              Copy-Item -LiteralPath "$snapshot\$file" -Destination "$data\$file" -Force
            }
          } elseif (Test-Path -LiteralPath "$data\$file") {
            Remove-Item -LiteralPath "$data\$file" -Force
          }
        }
        $private = Join-Path $data "private"
        if (-not $hadPrivate -and (Test-Path -LiteralPath $private) -and
            -not (Get-ChildItem -LiteralPath $private -Force)) {
          Remove-Item -LiteralPath $private -Force
        }
      }
      if ($taskChanged) {
        if ($task) { Register-ScheduledTask -TaskName $name -TaskPath "\" -Xml $xml -Force | Out-Null }
        elseif (Get-ScheduledTask -TaskName $name -TaskPath "\" -ErrorAction SilentlyContinue) {
          Unregister-ScheduledTask -TaskName $name -TaskPath "\" -Confirm:$false
        }
      }
      if ($running -and -not $disabled) { Start-CheckedServer }
    } catch {
      $keep = $true
      throw "Recovery failed. Check $old and $snapshot. $($_.Exception.Message)"
    }
    throw "Restored the previous server. $($failure.Exception.Message)"
  } finally {
    if (-not $keep) {
      Remove-Item -LiteralPath $old, $snapshot -Recurse -Force -ErrorAction SilentlyContinue
    }
  }
}

function ConvertTo-Version($text) {
  # "2" or "2.1" (the N of server-vN) as a comparable version; anything else: 0.
  if ("$text" -notmatch '^\d+(\.\d+){0,2}$') { return [version]"0.0" }
  if ("$text".Contains(".")) { return [version]"$text" }
  return [version]"$text.0"
}

function Get-InstalledVersion {
  # What Setup recorded: its AppVersion, as text.
  $key = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\{5B7E0C4A-8F21-4D3B-9A6E-2C1F0D9E7A41}_is1"
  return "$((Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue).DisplayVersion)"
}

function Update-Server {
  # The newest KodiXRayServerSetup.exe is GitHub's "latest" release of this project.
  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
  $ProgressPreference = "SilentlyContinue"
  Write-Host ""
  Write-Host "  Checking for a new Kodi X-Ray Server..."
  $release = Invoke-RestMethod "https://api.github.com/repos/TheGed/kodi-xray/releases/latest" -TimeoutSec 30
  if ("$($release.tag_name)" -notmatch '^server-v(\d+(\.\d+)*)$') { throw "No server release found on GitHub." }
  $latest = ConvertTo-Version $Matches[1]
  $installed = Get-InstalledVersion
  $setupAsset = $release.assets | Where-Object { $_.name -eq "KodiXRayServerSetup.exe" } | Select-Object -First 1
  $sumAsset = $release.assets | Where-Object { $_.name -eq "KodiXRayServerSetup.exe.sha256" } | Select-Object -First 1
  if ((ConvertTo-Version $installed) -ge $latest) {
    Write-Host ""
    Write-Host "  You have the newest version ($($release.tag_name))." -ForegroundColor Green
    Write-Host ""
    return
  }
  if (-not $setupAsset -or -not $sumAsset) { throw "$($release.tag_name) has no setup to download yet. Try again later." }
  Write-Host ""
  Write-Host "  $($release.tag_name) is available (installed: server-v$installed)." -ForegroundColor Yellow
  # A new folder of its own, readable and writable by administrators only.
  $work = Join-Path $env:TEMP ("KodiXRayServerUpdate-" + [guid]::NewGuid().ToString("N"))
  New-Item -ItemType Directory $work | Out-Null
  try {
    icacls $work /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" /Q | Out-Null
    if ($LASTEXITCODE) { throw "Could not protect the update folder." }
    $setup = Join-Path $work "KodiXRayServerSetup.exe"
    Write-Host "  Downloading..."
    Invoke-WebRequest $setupAsset.browser_download_url -OutFile $setup -UseBasicParsing -TimeoutSec 600
    $want = "$(Invoke-RestMethod $sumAsset.browser_download_url -TimeoutSec 30)".Trim().Split(" ")[0].ToLower()
    if ((Get-FileHash $setup -Algorithm SHA256).Hash.ToLower() -ne $want) { throw "The download is damaged (checksum). Try again." }
    Write-Host "  Installing..."
    $arguments = @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
    $process = Start-Process -FilePath $setup -ArgumentList $arguments -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Setup ended with code $($process.ExitCode). See $data\control.log" }
    if ((ConvertTo-Version (Get-InstalledVersion)) -ne $latest) { throw "Setup did not install the requested version." }
  } finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
  }
  Write-Host ""
  Write-Host "  Updated to $($release.tag_name)." -ForegroundColor Green
  Write-Host ""
}

function Remove-Server {
  Stop-Server
  if (Get-ScheduledTask -TaskName $name -TaskPath "\" -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
  }
  Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
}

if ($Action -eq "preflight") {
  try { Test-Setup; exit 0 } catch { Write-Host "Failed: $($_.Exception.Message)"; exit 1 }
}
if ($Action -in @("password", "tmdb")) {
  try {
    $inputValue = Read-ManagerInput
    if ($Action -eq "password") { Invoke-PasswordChange $inputValue }
    else { Set-TmdbKey $inputValue }
    exit 0
  } catch { Write-Host "Failed: $($_.Exception.Message)"; exit 1 }
}

$code = 0
$transcript = $false
$reopenManager = $false
try {
  if ($Action -eq "update" -and $WaitForManagerPid) {
    $parent = Get-Process -Id $WaitForManagerPid -ErrorAction SilentlyContinue
    if ($parent -and -not $parent.HasExited) {
      if (($parent.Path -ne $manager -and -not $parent.HasExited) -or -not $parent.WaitForExit(30000)) {
        throw "Close Kodi X-Ray Server before installing the update."
      }
    }
    $reopenManager = $true
  }
  if ($Action -eq "upgrade") { Test-Setup }
  if ($Action -eq "setup" -or ($Action -eq "upgrade" -and -not (Test-Path -LiteralPath $data))) {
    Initialize-Data
  }
  if ($Action -in @("setup", "upgrade")) { Hide-TokenInLog (Read-Saved)["XRAY_API_TOKEN"] }
  if ($Action -ne "update" -and (Test-Path -LiteralPath $data)) {
    $why = Test-Untrusted $data
    if ($why) { throw $why }
    $log = Join-Path $data "control.log"
    if (Test-Path -LiteralPath $log) {
      $why = Test-Untrusted $log
      if ($why) { throw $why }
    }
    Start-Transcript -Path $log -Append | Out-Null
    $transcript = $true
  }

  switch ($Action) {
    "setup" { Install-Server }
    "upgrade" { Update-Installation }
    "remove" { Remove-Server }
    "stop" {
      Disable-ScheduledTask -TaskName $name -TaskPath "\" | Out-Null
      Stop-Server
      $startMarker = Join-Path $data "private\start-after-setup"
      if (Test-Path -LiteralPath $startMarker) { Remove-Item -LiteralPath $startMarker -Force }
    }
    "start" {
      $folder = Join-Path $data "private"
      $record = Join-Path $folder "server-admin.json"
      if (-not (Test-Path -LiteralPath $record -PathType Leaf)) {
        throw "Set the server password before starting Kodi X-Ray Server."
      }
      Assert-PrivatePath $folder
      Assert-PrivatePath $record
      $task = Get-ScheduledTask -TaskName $name -TaskPath "\"
      if ($task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne $exe) {
        throw "The scheduled task does not point to this server."
      }
      Enable-ScheduledTask -TaskName $name -TaskPath "\" | Out-Null
      try {
        Start-CheckedServer
      } catch {
        if ($task.State -eq "Disabled") {
          Disable-ScheduledTask -TaskName $name -TaskPath "\" | Out-Null
        }
        Stop-Server
        throw
      }
      $startMarker = Join-Path $folder "start-after-setup"
      if (Test-Path -LiteralPath $startMarker) { Remove-Item -LiteralPath $startMarker -Force }
    }
    "update" { Update-Server }
  }
} catch {
  $code = 1
  Write-Host "Failed: $($_.Exception.Message)"
} finally {
  if ($transcript) { Stop-Transcript | Out-Null }
}
if ($reopenManager) {
  $argument = if ($code) { "--update-failed" } else { "--updated" }
  try {
    if ((Test-Untrusted $app) -or (Test-Untrusted $manager)) { throw "Untrusted manager path." }
    Start-Process -FilePath $manager -ArgumentList $argument -WorkingDirectory $app
  }
  catch { Write-Host "Failed: Could not open Kodi X-Ray Server."; $code = 1 }
}
exit $code
