# Kodi X-Ray Server for Windows: sets up and controls the face engine's background task.
# The setup program (KodiXRayServerSetup.exe) runs "preflight", "setup", "upgrade" and "remove"; the Start menu
# shortcuts run "start", "stop", "info" and "update".
param(
  [Parameter(Position = 0)][ValidateSet("preflight", "upgrade", "setup", "start", "stop", "info", "remove", "update")][string]$Action = "info",
  [string]$InstallDir = "",
  [string]$TmdbKeyFile = "",
  [switch]$ReplacingTmdb,
  [switch]$Quiet
)
# After server 11: a PowerShell 7 parent can put incompatible modules ahead of
# Windows PowerShell's own Get-Acl. Set this before the first command autoloads.
if ($PSEdition -eq "Desktop") { $env:PSModulePath = "$PSHOME\Modules" }
$ErrorActionPreference = "Stop"

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
  [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
  if ($Action -in @("preflight", "setup", "upgrade")) { exit 1 }  # Setup itself must already be elevated.
  # The task runs as SYSTEM and the keys are readable by administrators only: Windows asks once (UAC).
  $elevationArguments = @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", $Action)
  # 1.3.1: keep unattended updates quiet after the UAC relaunch.
  if ($Quiet) { $elevationArguments += "-Quiet" }
  Start-Process powershell.exe -Verb RunAs -ArgumentList $elevationArguments
  exit
}

$name = "Kodi X-Ray Server"
$app = if ($InstallDir -and $Action -in @("preflight", "upgrade")) { $InstallDir } else { $PSScriptRoot }
$data = Join-Path $env:ProgramData $name
$exe = Join-Path $app "xray-engine\xray-engine.exe"
$envFile = Join-Path $data "server.env"
$port = 8787

$script:admins = $null

function Test-TrustedOwner($path) {
  # Owned by SYSTEM, the Administrators group or an administrator: not planted by a standard user.
  $sid = (Get-Acl -LiteralPath $path).GetOwner([Security.Principal.SecurityIdentifier]).Value
  if ($sid -in @("S-1-5-18", "S-1-5-32-544")) { return $true }
  if ($null -eq $script:admins) {
    # ADSI rather than Get-LocalGroupMember, which fails when the group holds an orphaned account.
    $script:admins = @()
    try {
      $group = ([Security.Principal.SecurityIdentifier]"S-1-5-32-544").Translate([Security.Principal.NTAccount]).Value.Split("\")[-1]
      foreach ($member in ([ADSI]"WinNT://./$group,group").Invoke("Members")) {
        $bytes = $member.GetType().InvokeMember("objectSid", "GetProperty", $null, $member, $null)
        $script:admins += (New-Object Security.Principal.SecurityIdentifier($bytes, 0)).Value
      }
    } catch { }  # not known: only SYSTEM and the Administrators group count
  }
  return $sid -in $script:admins
}

function Read-Saved {
  $saved = @{}
  if ((Test-Path $envFile) -and -not (Test-TrustedOwner $envFile)) { return $saved }  # a new token, a new key
  if (Test-Path $envFile) {
    foreach ($line in Get-Content $envFile) {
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

function Wait-Ready($token) {
  for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 1
    # The token goes only to our own engine: another program on the port would receive it.
    $owners = @(Get-PortOwners)
    if (-not $owners) { continue }
    $other = $owners | Where-Object { $_ -ne $exe } | Select-Object -First 1
    if ($other) { throw "Port $port is used by another program ($other). Close it and run Setup again." }
    try {
      Invoke-RestMethod "http://127.0.0.1:$port/api/v1/ping" -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 2 | Out-Null
      return $true
    } catch { }
  }
  return $false
}

function Show-Info {
  $token = (Read-Saved)["XRAY_API_TOKEN"]
  $ip = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq "Up" } |
    ForEach-Object { $_.IPv4Address.IPAddress } | Select-Object -First 1
  $task = Get-ScheduledTask -TaskName $name -TaskPath "\" -ErrorAction SilentlyContinue
  $running = [bool](Get-Process xray-engine -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe })
  Write-Host ""
  if ($running) {
    Write-Host "  The X-Ray server is running." -ForegroundColor Green
  } else {
    Write-Host "  The X-Ray server is stopped. Start it from the Start menu: Start Kodi X-Ray Server." -ForegroundColor Red
  }
  if ($task -and -not $running) {
    $last = Get-ScheduledTaskInfo -TaskName $name -ErrorAction SilentlyContinue
    if ($last) { Write-Host ("  Last start: {0}, result {1}." -f $last.LastRunTime, $last.LastTaskResult) }
  }
  if ($task -and $task.State -eq "Disabled") {
    Write-Host "  It does not start with Windows until you start it again."
  } elseif ($task) {
    Write-Host "  It starts with Windows, before anyone signs in."
  }
  Write-Host ""
  Write-Host "  In Kodi: X-Ray > Settings > Setup"
  Write-Host "    Where faces are checked:  On my home network"
  Write-Host "    Server address:           http://${ip}:$port" -ForegroundColor Yellow
  Write-Host "    Server access token:      $token" -ForegroundColor Yellow
  if ($token) {
    Set-Clipboard -Value $token
    Write-Host "  (The token is also on the clipboard.)"
  }
  Write-Host ""
  Write-Host "  This PC must be on, not asleep, when you press the X-Ray key."
  $public = Get-NetConnectionProfile | Where-Object { $_.NetworkCategory -eq "Public" -and $_.IPv4Connectivity -ne "Disconnected" }
  if ($public) {
    Write-Host ""
    Write-Host "  Your network is set to Public, so other devices can't reach the server." -ForegroundColor Red
    Write-Host "  Windows Settings > Network & internet > your connection > Private network."
  }
  Write-Host ""
}

function Test-WriteGrant($path) {
  # An account other than Windows itself and the administrators that may change, delete or
  # re-permission $path: its name, else $null. The SYSTEM task works in this folder, so an owner
  # check alone is not enough (review #3: a protected folder that still let Users modify passed).
  $trusted = @("S-1-5-18", "S-1-5-32-544", "S-1-3-0",
    "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464") + $script:admins  # + TrustedInstaller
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

function Write-ServerKeys {
  # Keys: a new access token on the first install, the same one on updates.
  $saved = Read-Saved
  $token = $saved["XRAY_API_TOKEN"]
  if (-not $token) {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $token = [Convert]::ToBase64String($bytes).TrimEnd("=").Replace("+", "-").Replace("/", "_")
  }
  $tmdb = ""
  if ($TmdbKeyFile -and (Test-Path $TmdbKeyFile)) { $tmdb = "$(Get-Content $TmdbKeyFile -Raw)".Trim() }  # empty: keep
  if (-not $tmdb) { $tmdb = $saved["XRAY_TMDB_TOKEN"] }
  if (-not $tmdb) { throw "No TMDb key." }
  # Only Windows itself (SYSTEM) and administrators can read the keys: a new, empty file gets
  # those permissions before the keys go in. Written beside the old file and checked, then put in
  # its place: a full disk or a failure halfway never loses the keys that work (review #18).
  $content = "XRAY_API_TOKEN=$token`r`nXRAY_TMDB_TOKEN=$tmdb"
  $next = "$envFile.new"
  Remove-Item -LiteralPath $next -Force -ErrorAction SilentlyContinue
  New-Item -ItemType File $next | Out-Null
  icacls $next /inheritance:r /grant:r "*S-1-5-18:F" "*S-1-5-32-544:F" /Q | Out-Null
  if ($LASTEXITCODE) { Remove-Item -LiteralPath $next -Force; throw "Could not protect $envFile." }
  Set-Content -LiteralPath $next -Value $content -NoNewline -Encoding ascii
  if ([IO.File]::ReadAllText($next) -ne $content) { Remove-Item -LiteralPath $next -Force; throw "Could not write $envFile." }
  Move-Item -LiteralPath $next -Destination $envFile -Force

  return $token
}

function Install-Server {
  $token = Write-ServerKeys
  # Firewall: only this program, only from your home network.
  Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Program $exe -Protocol TCP `
    -LocalPort $port -RemoteAddress LocalSubnet -Profile Private | Out-Null

  Register-Server
  Start-CheckedServer $token
}

function Register-Server {
  # Start with Windows, before anyone signs in; restart if it stops.
  # 1.2.0: on demand. Only a small listener while nothing is asked; the engine starts at a request.
  $arguments = "--data-dir `"$data`" --listen 0.0.0.0 --port $port --env-file `"$envFile`" --log-file `"$data\server.log`" --on-demand 120"
  $action = New-ScheduledTaskAction -Execute $exe -Argument $arguments -WorkingDirectory $data
  $trigger = New-ScheduledTaskTrigger -AtStartup
  $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
  $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
  Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description "Face engine for Kodi X-Ray (https://github.com/TheGed/kodi-xray)" -Force | Out-Null
}

function Start-CheckedServer($token) {
  Start-ScheduledTask -TaskName $name -TaskPath "\"
  if (-not (Wait-Ready $token)) { throw "The server did not start. See $data\server.log" }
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
    if (-not $task -and $Action -eq "preflight" -and
        -not (Get-Process xray-engine -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe })) {
      Write-Host "No previous server task"
      return
    }
    $saved = Read-Saved
    # Setup can repair a missing TMDb key. Validate the private input again
    # on upgrade, before stopping the task. Never replace the server token.
    $replacement = ($Action -eq "preflight" -and $ReplacingTmdb) -or
      ($Action -eq "upgrade" -and $TmdbKeyFile -and [IO.File]::ReadAllText($TmdbKeyFile).Trim())
    if (-not $saved["XRAY_API_TOKEN"] -or (-not $saved["XRAY_TMDB_TOKEN"] -and -not $replacement)) {
      throw "Could not read the saved server keys."
    }
    if ($task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne $exe) {
      throw "The scheduled task does not point to this server."
    }
  }
}

function Update-Installation {
  # Only the staged copy runs this. Keep the old firewall rule (same program and port).
  $stage = $PSScriptRoot
  if ((Split-Path -Parent $stage) -ne $app -or -not (Test-Path -LiteralPath "$stage\xray-engine\xray-engine.exe") -or
      -not (Test-Path -LiteralPath $exe)) { throw "Incomplete server update." }
  $task = Get-ScheduledTask -TaskName $name -TaskPath "\"
  $xml = Export-ScheduledTask -TaskName $name -TaskPath "\"
  if (-not $xml) { throw "Could not save the server task." }
  $disabled = $task.State -eq "Disabled"
  $running = $task.State -eq "Running" -or [bool](Get-Process xray-engine -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq $exe })
  $token = (Read-Saved)["XRAY_API_TOKEN"]
  $id = [guid]::NewGuid().ToString("N")
  $old = Join-Path $app "previous-$id"
  $snapshot = Join-Path $data "previous-$id"
  $files = @("xray.db", "xray.db-wal", "xray.db-shm", "xray.db-journal", "engine.yaml")
  $stopping = $replaced = $keysSaved = $registered = $keep = $false
  try {
    New-Item -ItemType Directory $old | Out-Null
    New-Item -ItemType Directory $snapshot | Out-Null
    icacls $snapshot /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" /Q | Out-Null
    if ($LASTEXITCODE) { throw "Could not protect the recovery folder." }
    $stopping = $true
    Stop-Server
    # SQLite and its journal must be copied together with both processes stopped.
    if (Get-Process xray-engine -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }) {
      throw "The previous engine is still running."
    }
    foreach ($file in $files) {
      if (Test-Path -LiteralPath "$data\$file") { Copy-Item -LiteralPath "$data\$file" -Destination $snapshot }
    }
    foreach ($file in @("xray-engine", "server.ps1")) {
      Move-Item -LiteralPath "$app\$file" -Destination $old
      Move-Item -LiteralPath "$stage\$file" -Destination $app
    }
    $replaced = $true
    if ($TmdbKeyFile -and [IO.File]::ReadAllText($TmdbKeyFile).Trim()) {
      Copy-Item -LiteralPath $envFile -Destination $snapshot
      $keysSaved = $true
      $token = Write-ServerKeys
    }
    $registered = $true
    Register-Server
    Start-CheckedServer $token
    if ($disabled -or -not $running) { Stop-Server }
    if ($disabled) {
      Disable-ScheduledTask -TaskName $name -TaskPath "\" | Out-Null
    }
  } catch {
    $failure = $_
    if (-not $stopping) { throw }
    try {
      if ($registered) { Stop-Server }
      foreach ($file in @("xray-engine", "server.ps1")) {
        if (Test-Path -LiteralPath "$old\$file") {
          if (Test-Path -LiteralPath "$app\$file") { Move-Item -LiteralPath "$app\$file" -Destination $stage }
          Move-Item -LiteralPath "$old\$file" -Destination $app
        }
      }
      if ($replaced) {
        foreach ($file in $files) {
          if (Test-Path -LiteralPath "$snapshot\$file") {
            Copy-Item -LiteralPath "$snapshot\$file" -Destination $data -Force
          } elseif (Test-Path -LiteralPath "$data\$file") {
            Remove-Item -LiteralPath "$data\$file" -Force
          }
        }
        if ($keysSaved) {
          [IO.File]::Replace("$snapshot\server.env", $envFile, "$snapshot\failed.env")
        }
      }
      if ($registered) { Register-ScheduledTask -TaskName $name -TaskPath "\" -Xml $xml -Force | Out-Null }
      if ($running) { Start-CheckedServer (Read-Saved)["XRAY_API_TOKEN"] }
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
  Write-Host "  It keeps your TMDb key, access token and saved data; Kodi needs no change."
  if (-not $Quiet) {
    $answer = Read-Host "  Download ($([math]::Round($setupAsset.size / 1MB)) MB) and install it now? [Y/n]"
    if ($answer -and $answer -notmatch '^(y|yes)$') { Write-Host "  Not updated."; return }
  }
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
    # Silent with a saved TMDb key (Setup keeps it); otherwise Setup asks for the key.
    $arguments = @("/NORESTART")
    if ((Read-Saved)["XRAY_TMDB_TOKEN"]) { $arguments = @("/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART") }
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
$code = 0
$transcript = $false
if ($Action -ne "info") {
  # What setup, start, stop and remove did, for when something doesn't work. Never with the token
  # on screen: Show-Info runs only after the transcript stops.
  try {
    if ($Action -eq "setup") { Initialize-Data }
    if ($Action -eq "upgrade") { Test-Setup }
    Hide-TokenInLog (Read-Saved)["XRAY_API_TOKEN"]
  } catch {
    Write-Host ""
    Write-Host "  Failed: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host ""
    if (-not $Quiet) { Read-Host "Press Enter to close" | Out-Null }
    exit 1
  }
  if (Test-Path $data) {
    Start-Transcript -Path (Join-Path $data "control.log") -Append | Out-Null
    $transcript = $true
  }
}
try {
  switch ($Action) {
    "setup" { Install-Server }
    "upgrade" { Update-Installation }
    "remove" { Remove-Server }
    "stop" {
      Stop-Server
      Disable-ScheduledTask -TaskName $name | Out-Null
      Write-Host ""
      Write-Host "  The X-Ray server is stopped and won't start with Windows." -ForegroundColor Yellow
      Write-Host "  Start menu: Start Kodi X-Ray Server turns it back on."
      Write-Host ""
    }
    "start" {
      Enable-ScheduledTask -TaskName $name | Out-Null
      Start-ScheduledTask -TaskName $name -TaskPath "\"
      Write-Host "Starting..."
      if (-not (Wait-Ready (Read-Saved)["XRAY_API_TOKEN"])) { throw "The server did not start. See $data\server.log" }
      if ($transcript) {
        Stop-Transcript | Out-Null
        $transcript = $false
      }
      if (-not $Quiet) { Show-Info }
    }
    "info" { Show-Info }
    "update" {
      # Setup writes control.log itself: this transcript stops first.
      if ($transcript) {
        Stop-Transcript | Out-Null
        $transcript = $false
      }
      Update-Server
    }
  }
} catch {
  $code = 1
  Write-Host ""
  Write-Host "  Failed: $($_.Exception.Message)" -ForegroundColor Red
  Write-Host ""
}
if ($transcript) { Stop-Transcript | Out-Null }
if (-not $Quiet) { Read-Host "Press Enter to close" | Out-Null }
exit $code
