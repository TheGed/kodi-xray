# Kodi X-Ray Server for Windows: sets up and controls the face engine's background task.
# The setup program (KodiXRayServerSetup.exe) runs "setup" and "remove"; the Start menu
# shortcuts run "start", "stop" and "info".
param(
  [Parameter(Position = 0)][ValidateSet("setup", "start", "stop", "info", "remove")][string]$Action = "info",
  [string]$TmdbKeyFile = "",
  [switch]$Quiet
)
$ErrorActionPreference = "Stop"

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
  [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
  # The task runs as SYSTEM and the keys are readable by administrators only: Windows asks once (UAC).
  Start-Process powershell.exe -Verb RunAs -ArgumentList @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", $Action)
  exit
}

$name = "Kodi X-Ray Server"
$app = $PSScriptRoot
$data = Join-Path $env:ProgramData $name
$exe = Join-Path $app "xray-engine\xray-engine.exe"
$envFile = Join-Path $data "server.env"
$port = 8787

function Read-Saved {
  $saved = @{}
  if (Test-Path $envFile) {
    foreach ($line in Get-Content $envFile) {
      $key, $value = $line -split "=", 2
      if ($value) { $saved[$key.Trim()] = $value.Trim() }
    }
  }
  return $saved
}

function Stop-Server {
  if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
  }
  Get-Process xray-engine -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | Stop-Process -Force
  Start-Sleep -Seconds 1
}

function Wait-Ready($token) {
  for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 1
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
  $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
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

function Install-Server {
  New-Item -ItemType Directory -Force $data | Out-Null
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
  Set-Content -Path $envFile -Value "XRAY_API_TOKEN=$token`r`nXRAY_TMDB_TOKEN=$tmdb" -NoNewline -Encoding ascii
  # Only Windows itself (SYSTEM) and administrators can read the keys.
  icacls $envFile /inheritance:r /grant:r "*S-1-5-18:F" "*S-1-5-32-544:F" | Out-Null

  # Firewall: only this program, only from your home network.
  Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Program $exe -Protocol TCP `
    -LocalPort $port -RemoteAddress LocalSubnet -Profile Private, Domain | Out-Null

  # Start with Windows, before anyone signs in; restart if it stops.
  $arguments = "--data-dir `"$data`" --listen 0.0.0.0 --port $port --env-file `"$envFile`" --log-file `"$data\server.log`""
  $action = New-ScheduledTaskAction -Execute $exe -Argument $arguments -WorkingDirectory $data
  $trigger = New-ScheduledTaskTrigger -AtStartup
  $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
  $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
  Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description "Face engine for Kodi X-Ray (https://github.com/TheGed/kodi-xray)" -Force | Out-Null
  Start-ScheduledTask -TaskName $name
  if (-not (Wait-Ready $token)) { throw "The server did not start. See $data\server.log" }
}

function Remove-Server {
  Stop-Server
  if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
  }
  Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
}

$code = 0
if ($Action -ne "info") {
  # What setup, start, stop and remove did, for when something doesn't work.
  New-Item -ItemType Directory -Force $data | Out-Null
  Start-Transcript -Path (Join-Path $data "control.log") -Append | Out-Null
}
try {
  switch ($Action) {
    "setup" { Stop-Server; Install-Server }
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
      Start-ScheduledTask -TaskName $name
      Write-Host "Starting..."
      if (-not (Wait-Ready (Read-Saved)["XRAY_API_TOKEN"])) { throw "The server did not start. See $data\server.log" }
      Show-Info
    }
    "info" { Show-Info }
  }
} catch {
  $code = 1
  Write-Host ""
  Write-Host "  Failed: $($_.Exception.Message)" -ForegroundColor Red
  Write-Host ""
}
if ($Action -ne "info") { Stop-Transcript | Out-Null }
if (-not $Quiet) { Read-Host "Press Enter to close" | Out-Null }
exit $code
