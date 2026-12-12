# Removes Kodi X-Ray Server: the startup task, the firewall rule and the program.
# Asks before deleting the saved data (cast photos, database, keys).
$ErrorActionPreference = "Stop"

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
  [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
  Start-Process powershell.exe -Verb RunAs -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
  exit
}

$name = "Kodi X-Ray Server"
$app = Join-Path $env:ProgramFiles $name
$data = Join-Path $env:ProgramData $name
$exe = Join-Path $app "xray-engine\xray-engine.exe"
Set-Location $env:TEMP  # the program folder can't be removed while it is the current folder

try {
  if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
  }
  Get-Process xray-engine -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | Stop-Process -Force
  Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  Start-Sleep -Seconds 1
  Remove-Item -Recurse -Force $app -ErrorAction SilentlyContinue
  Write-Host "Kodi X-Ray Server removed." -ForegroundColor Green
  if (Test-Path $data) {
    $answer = Read-Host "Also delete its saved data (cast photos, database and keys in $data)? [y/N]"
    if ($answer -match "^[yY]") {
      Remove-Item -Recurse -Force $data
      Write-Host "Saved data deleted."
    } else {
      Write-Host "Saved data kept: $data"
    }
  }
} catch {
  Write-Host "Uninstall failed: $($_.Exception.Message)" -ForegroundColor Red
}
Read-Host "Press Enter to close"
