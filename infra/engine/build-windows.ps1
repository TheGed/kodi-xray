# Builds the Windows engine (Python + OpenCV + PyAV + the two face models in one folder).
# OpenCV and PyAV are the slim wheels of the deps-v2 release (infra/deps).
# build-windows-setup.ps1 wraps it in the Windows server installer. Run from the
# repository root with Python 3.12 on PATH as `python`; the GitHub "Engine" workflow runs it on windows-latest.
#
# Output in .\out:
#   xray-engine-windows-x86_64.tar.gz (+ .sha256)  what the Kodi add-on downloads
$ErrorActionPreference = "Stop"
$root = (Get-Location).Path
$work = Join-Path $root "build-windows"
$out = Join-Path $root "out"
Remove-Item -Recurse -Force $work, $out -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $work, $out, "$work\models" | Out-Null

python -m venv "$work\venv"
& "$work\venv\Scripts\python.exe" -I "$root\infra\deps\install_wheels.py"
if ($LASTEXITCODE) { throw "slim wheels failed" }
& "$work\venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check . "pyinstaller==6.*"
if ($LASTEXITCODE) { throw "pip install failed" }

$models = @{
  "face_detection_yunet_2023mar.onnx" = @("https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
                                          "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4")
  "face_recognition_sface_2021dec.onnx" = @("https://huggingface.co/opencv/opencv_zoo/resolve/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
                                            "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79")
}
foreach ($name in $models.Keys) {
  $file = "$work\models\$name"
  Invoke-WebRequest $models[$name][0] -OutFile $file -TimeoutSec 120 -MaximumRetryCount 4 -RetryIntervalSec 15  # PowerShell 7
  if ((Get-FileHash $file -Algorithm SHA256).Hash.ToLower() -ne $models[$name][1]) { throw "checksum mismatch: $name" }
}

Push-Location $work
& "$work\venv\Scripts\pyinstaller.exe" --noconfirm --clean --onedir --name xray-engine `
  --add-data "$work\models;models" --collect-submodules xray --collect-submodules uvicorn --collect-submodules av `
  --exclude-module tkinter "$root\infra\engine\entry.py"
if ($LASTEXITCODE) { throw "pyinstaller failed" }
Pop-Location

# For the add-on: the same tar.gz layout as the Linux build (an xray-engine folder).
& "$work\venv\Scripts\python.exe" -I "$root\infra\engine\plain_files.py" --fix "$work\dist\xray-engine"
if ($LASTEXITCODE) { throw "the engine folder holds a link or a special file" }
& "$work\venv\Scripts\python.exe" -I "$root\infra\engine\check_libs.py" "$work\dist\xray-engine"
if ($LASTEXITCODE) { throw "a library the engine needs is missing" }
tar -C "$work\dist" -czf "$out\xray-engine-windows-x86_64.tar.gz" xray-engine
if ($LASTEXITCODE) { throw "tar failed" }
& "$work\venv\Scripts\python.exe" -I "$root\infra\engine\plain_files.py" --archive "$out\xray-engine-windows-x86_64.tar.gz"
if ($LASTEXITCODE) { throw "the engine archive holds a link or a special file" }

foreach ($file in Get-ChildItem $out -File) {
  $hash = (Get-FileHash $file.FullName -Algorithm SHA256).Hash.ToLower()
  # sha256sum format, LF only: the add-on reads the first word.
  [IO.File]::WriteAllText("$($file.FullName).sha256", "$hash  $($file.Name)`n")
}
Get-ChildItem $out | Select-Object Name, Length
