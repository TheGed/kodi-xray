# Kodi X-Ray Server for Windows: installs the face engine as a background task
# that starts with Windows, so Kodi devices on your home network can use it.
# Started by "Install X-Ray Server.cmd". Run it again to update or to change the TMDb key.
param([string]$TmdbKey = "")
$ErrorActionPreference = "Stop"

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
  [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
  # Windows asks once (UAC): the firewall rule and the startup task need it.
  $relaunch = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
  if ($TmdbKey) { $relaunch += @("-TmdbKey", "`"$TmdbKey`"") }
  Start-Process powershell.exe -Verb RunAs -ArgumentList $relaunch
  exit
}

$name = "Kodi X-Ray Server"
$app = Join-Path $env:ProgramFiles $name
$data = Join-Path $env:ProgramData $name
$exe = Join-Path $app "xray-engine\xray-engine.exe"
$envFile = Join-Path $data "server.env"
$port = 8787

function Stop-Server {
  if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
  }
  Get-Process xray-engine -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | Stop-Process -Force
  Start-Sleep -Seconds 1
}

try {
  Write-Host ""
  Write-Host "  $name setup" -ForegroundColor Cyan
  Write-Host ""

  # 1. Program files
  Write-Host "Installing the face engine..."
  Stop-Server
  New-Item -ItemType Directory -Force $app, $data | Out-Null
  Remove-Item -Recurse -Force (Join-Path $app "xray-engine") -ErrorAction SilentlyContinue
  Copy-Item -Recurse (Join-Path $PSScriptRoot "xray-engine") (Join-Path $app "xray-engine")
  Copy-Item (Join-Path $PSScriptRoot "uninstall.ps1"), (Join-Path $PSScriptRoot "Uninstall X-Ray Server.cmd") $app -Force
  Get-ChildItem -Recurse -File $app | Unblock-File

  # 2. Keys: a new access token on the first install, the same one on updates
  $saved = @{}
  if (Test-Path $envFile) {
    foreach ($line in Get-Content $envFile) {
      $key, $value = $line -split "=", 2
      if ($value) { $saved[$key.Trim()] = $value.Trim() }
    }
  }
  $token = $saved["XRAY_API_TOKEN"]
  if (-not $token) {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $token = [Convert]::ToBase64String($bytes).TrimEnd("=").Replace("+", "-").Replace("/", "_")
  }
  $tmdb = $TmdbKey.Trim()
  if (-not $tmdb -and $saved["XRAY_TMDB_TOKEN"]) {
    $tmdb = (Read-Host "TMDb key: press Enter to keep the saved one, or paste a new one").Trim()
    if (-not $tmdb) { $tmdb = $saved["XRAY_TMDB_TOKEN"] }
  }
  while (-not $tmdb) {
    Write-Host "X-Ray needs a free TMDb key for cast lists and photos:"
    Write-Host "  https://www.themoviedb.org/settings/api  (the API key or the read access token)"
    $tmdb = (Read-Host "Paste your TMDb key").Trim()
  }
  Set-Content -Path $envFile -Value "XRAY_API_TOKEN=$token`r`nXRAY_TMDB_TOKEN=$tmdb" -NoNewline -Encoding ascii
  # Only Windows itself (SYSTEM) and administrators can read the keys.
  icacls $envFile /inheritance:r /grant:r "*S-1-5-18:F" "*S-1-5-32-544:F" | Out-Null

  # 3. Firewall: only this program, only from your home network
  Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  New-NetFirewallRule -DisplayName $name -Direction Inbound -Action Allow -Program $exe -Protocol TCP `
    -LocalPort $port -RemoteAddress LocalSubnet -Profile Private, Domain | Out-Null

  # 4. Start with Windows, before anyone signs in; restart if it stops
  $arguments = "--data-dir `"$data`" --listen 0.0.0.0 --port $port --env-file `"$envFile`" --log-file `"$data\server.log`""
  $action = New-ScheduledTaskAction -Execute $exe -Argument $arguments -WorkingDirectory $data
  $trigger = New-ScheduledTaskTrigger -AtStartup
  $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
  $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
  Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings `
    -Description "Face engine for Kodi X-Ray (https://github.com/TheGed/kodi-xray)" -Force | Out-Null
  Start-ScheduledTask -TaskName $name

  # 5. Wait until it answers with our token
  Write-Host "Starting..."
  $ready = $false
  for ($i = 0; $i -lt 60 -and -not $ready; $i++) {
    Start-Sleep -Seconds 1
    try {
      Invoke-RestMethod "http://127.0.0.1:$port/api/v1/ping" -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 2 | Out-Null
      $ready = $true
    } catch { }
  }
  if (-not $ready) { throw "The server did not start. See $data\server.log" }

  $ip = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq "Up" } |
    ForEach-Object { $_.IPv4Address.IPAddress } | Select-Object -First 1
  $public = Get-NetConnectionProfile | Where-Object { $_.NetworkCategory -eq "Public" -and $_.IPv4Connectivity -ne "Disconnected" }
  Set-Clipboard -Value $token

  Write-Host ""
  Write-Host "  The X-Ray server is running and starts with Windows." -ForegroundColor Green
  Write-Host ""
  Write-Host "  In Kodi: X-Ray > Settings > Setup"
  Write-Host "    Where faces are checked:  On my home network"
  Write-Host "    Server address:           http://${ip}:$port" -ForegroundColor Yellow
  Write-Host "    Server access token:      $token" -ForegroundColor Yellow
  Write-Host "  (The token is also on the clipboard.)"
  Write-Host ""
  Write-Host "  This PC must be on, not asleep, when you press the X-Ray key."
  if ($public) {
    Write-Host ""
    Write-Host "  Your network is set to Public, so other devices can't reach the server." -ForegroundColor Red
    Write-Host "  Windows Settings > Network & internet > your connection > Private network."
  }
  Write-Host ""
} catch {
  Write-Host ""
  Write-Host "Setup failed: $($_.Exception.Message)" -ForegroundColor Red
}
Read-Host "Press Enter to close"
