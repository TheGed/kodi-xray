# Builds the slim OpenCV and PyAV wheels for Python 3.12 on Windows x64. Run after
# build-ffmpeg.sh (MSYS2 MINGW64) has installed FFmpeg in -FFmpeg, from a shell where MSVC
# is set up (deps.yml uses ilammy/msvc-dev-cmd) and Python 3.12 is `python`.
param(
  [Parameter(Mandatory)] [string] $FFmpeg,
  [Parameter(Mandatory)] [string] $Out,
  [string] $Work = "C:\deps\wheels"
)
$ErrorActionPreference = "Stop"
$here = $PSScriptRoot
$versions = @{}
foreach ($line in Get-Content "$here\versions.txt") {
  if ($line -match '^([A-Z0-9_]+)=(.*)$') { $versions[$Matches[1]] = $Matches[2].Trim() }
}
New-Item -ItemType Directory -Force $Out, $Work, "$Work\raw" | Out-Null
$Out = (Resolve-Path $Out).Path

python -m pip install -q --disable-pip-version-check delvewheel ninja setuptools wheel "cython>=3.3,<4"
if ($LASTEXITCODE) { throw "pip install failed" }

# PyAV, linked with MSVC against the MinGW-built FFmpeg (import libraries from dlltool);
# delvewheel copies the FFmpeg DLLs into av.libs.
$avSdist = python -I "$here\fetch_sdist.py" av $versions.AV_VERSION $versions.AV_SDIST_SHA256 "$Work\src"
if ($LASTEXITCODE) { throw "av source download failed" }
tar -C "$Work\src" -xzf $avSdist
Push-Location "$Work\src\av-$($versions.AV_VERSION)"
python setup.py -q bdist_wheel --ffmpeg-dir=$FFmpeg --dist-dir "$Work\raw"
if ($LASTEXITCODE) { throw "av build failed" }
Pop-Location
$avWheel = Get-ChildItem "$Work\raw\av-*.whl" | Select-Object -First 1
delvewheel repair --add-path "$FFmpeg\bin" -w $Out $avWheel.FullName
if ($LASTEXITCODE) { throw "delvewheel failed" }

# OpenCV with only the modules the engine uses (Ninja, with the MSVC set up by the caller).
$cvSdist = python -I "$here\fetch_sdist.py" opencv_python_headless $versions.OPENCV_VERSION $versions.OPENCV_SDIST_SHA256 "$Work\src"
if ($LASTEXITCODE) { throw "opencv source download failed" }
$env:CMAKE_ARGS = ((Get-Content "$here\opencv-cmake.txt") | Where-Object { $_ -and -not $_.StartsWith("#") }) -join " "
$env:ENABLE_HEADLESS = "1"
$env:CMAKE_GENERATOR = "Ninja"
$env:CMAKE_BUILD_PARALLEL_LEVEL = "$env:NUMBER_OF_PROCESSORS"
python -m pip install -q -r "$here\opencv-build-requirements.txt"
if ($LASTEXITCODE) { throw "pip install failed" }
# setup.py asks CMake for the Visual Studio platform x64, which Ninja refuses (the x64 MSVC is
# already set up by the caller): that request is taken out of the unpacked source.
tar -C "$Work\src" -xzf $cvSdist
$cvDir = "$Work\src\opencv_python_headless-$($versions.OPENCV_VERSION)"
$setup = Get-Content "$cvDir\setup.py" -Raw
$fixed = $setup.Replace('["-DCMAKE_GENERATOR_PLATFORM=x64"] if is64', '[] if is64')
# Nor is there a video reading DLL (opencv_videoio_ffmpeg) to package: no videoio.
$fixed = $fixed.Replace('[r"bin/opencv_videoio_ffmpeg\d{4}%s\.dll" % ("_64" if is64 else "")]', '[]')
if (-not $fixed.Contains("[] if is64") -or $fixed.Contains("opencv_videoio_ffmpeg")) { throw "setup.py changed: check the build" }
[IO.File]::WriteAllText("$cvDir\setup.py", $fixed)
python -m pip wheel --no-deps --no-build-isolation -w $Out $cvDir
if ($LASTEXITCODE) { throw "opencv build failed" }

Get-ChildItem $Out -Filter *.whl | Select-Object Name, Length
