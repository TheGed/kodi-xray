# Builds KodiXRayServerSetup.exe, the Windows server installer, around a built Windows
# engine. Run from the repository root. With no -EngineDir it downloads the engine of the
# newest engine-vN release (what the GitHub "Server setup" workflow does), so a new
# installer never needs a new engine build.
#
#   ./infra/engine/build-windows-setup.ps1 -Version 2 [-EngineDir build-windows\dist\xray-engine]
#
# Output in .\out: KodiXRayServerSetup.exe (+ .sha256 and the downloaded engine release marker)
param([Parameter(Mandatory = $true)][string]$Version, [string]$EngineDir = "")
$ErrorActionPreference = "Stop"
$root = (Get-Location).Path
$out = Join-Path $root "out"
New-Item -ItemType Directory -Force $out | Out-Null
$engineRelease = $null

if (-not $EngineDir) {
  $work = Join-Path $root "build-windows-setup"
  Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
  New-Item -ItemType Directory -Force $work | Out-Null
  $asset = "xray-engine-windows-x86_64.tar.gz"
  # The newest published engine release that already has the Windows build: an engine release
  # is published by whichever build job ends first, the Windows files can still be on their way.
  $tags = gh release list --repo TheGed/kodi-xray --limit 50 --exclude-drafts --exclude-pre-releases `
    --json tagName --jq ".[].tagName" |
    Where-Object { $_ -match "^engine-v(\d+)$" } | Sort-Object { [int]($_ -replace "engine-v", "") } -Descending
  if ($LASTEXITCODE) { throw "gh release list failed" }
  $tag = $null
  foreach ($candidate in $tags) {
    $names = gh release view $candidate --repo TheGed/kodi-xray --json assets --jq ".assets[].name"
    if ($LASTEXITCODE) { throw "gh release view $candidate failed" }
    if ($names -contains $asset -and $names -contains "$asset.sha256") { $tag = $candidate; break }
    Write-Host "$candidate has no Windows build yet"
  }
  if (-not $tag) { throw "no engine release with a Windows build found" }
  Write-Host "Engine from $tag"
  gh release download $tag --repo TheGed/kodi-xray --pattern "$asset*" --dir $work
  if ($LASTEXITCODE) { throw "download failed" }
  $want = (Get-Content "$work\$asset.sha256" -Raw).Split(" ")[0].Trim()
  if ((Get-FileHash "$work\$asset" -Algorithm SHA256).Hash.ToLower() -ne $want) { throw "checksum mismatch: $asset" }
  tar -C $work -xzf "$work\$asset"
  if ($LASTEXITCODE) { throw "tar failed" }
  $EngineDir = Join-Path $work "xray-engine"
  $engineRelease = $tag
  [IO.File]::WriteAllText((Join-Path $EngineDir "server-engine-release.txt"), "$engineRelease`n")
}
$EngineDir = (Resolve-Path $EngineDir).Path
if (-not (Test-Path "$EngineDir\xray-engine.exe")) { throw "no xray-engine.exe in $EngineDir" }

$iscc = (Get-Command iscc.exe -ErrorAction SilentlyContinue).Source
if (-not $iscc) {
  $iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
            "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $iscc) { throw "Inno Setup 6 (ISCC.exe) not found" }

$manager = Join-Path $root 'build-windows-setup\manager\XRayServer.exe'
& "$root\infra\engine\windows-server\manager\build.ps1" -Destination $manager
& $iscc /Q "/DAppVersion=$Version" "/DEngineDir=$EngineDir" "/DManagerExe=$manager" "/O$out" "$root\infra\engine\windows-server\setup.iss"
if ($LASTEXITCODE) { throw "ISCC failed" }

$file = Get-Item "$out\KodiXRayServerSetup.exe"
$hash = (Get-FileHash $file.FullName -Algorithm SHA256).Hash.ToLower()
[IO.File]::WriteAllText("$($file.FullName).sha256", "$hash  $($file.Name)`n")
if ($engineRelease) {
  [IO.File]::WriteAllText((Join-Path $out "windows-$engineRelease.txt"), "$engineRelease`n")
}
$file | Select-Object Name, Length
