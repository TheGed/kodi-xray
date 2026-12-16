# Build with Windows' .NET Framework compiler and WPF. No SDK or extra runtime download.
param([Parameter(Mandatory)][string]$Destination)
$ErrorActionPreference = 'Stop'
$fx = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$csc = Join-Path $fx 'csc.exe'
$references = @('WPF\WindowsBase', 'WPF\PresentationCore', 'WPF\PresentationFramework',
                'System.Xaml', 'System.Web.Extensions') | ForEach-Object { "/reference:$fx\$_.dll" }
$files = @('Program.cs','Manager.cs','Actions.cs','Server.cs') | ForEach-Object { Join-Path $PSScriptRoot $_ }
$null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Destination)
& $csc /nologo /optimize+ /platform:x64 /target:winexe /codepage:65001 /warnaserror+ $references `
    "/win32manifest:$PSScriptRoot\manager.manifest" "/win32icon:$PSScriptRoot\..\xray.ico" `
    "/resource:$PSScriptRoot\Manager.xaml,Manager.xaml" "/out:$Destination" $files
if ($LASTEXITCODE -or -not (Test-Path -LiteralPath $Destination -PathType Leaf)) { throw 'Manager build failed' }
