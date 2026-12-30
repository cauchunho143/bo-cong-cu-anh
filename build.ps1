# Builds BoCongCuAnh.zip. Needs Python 3.14 (64-bit) on Windows. Keep the folder path short.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Set-Location $PSScriptRoot
$models = @(
  @('clothes.onnx', 'https://huggingface.co/Xenova/segformer_b2_clothes/resolve/main/onnx/model.onnx', '12AEE5578C95CD43706062D9A37E7359B320C147C92C437681C730A580716EF4'),
  @('face.onnx', 'https://huggingface.co/opencv/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx', '8F2383E4DD3CFBB4553EA8718107FC0423210DC964F9F4280604804ED2552FA4')
)
New-Item -ItemType Directory -Force model | Out-Null
foreach ($m in $models) {
  $f = "model\$($m[0])"
  if (-not (Test-Path $f)) { Invoke-WebRequest $m[1] -OutFile $f -UseBasicParsing }
  if ((Get-FileHash $f).Hash -ne $m[2]) { throw "Wrong checksum: $f" }
}
if (-not (Test-Path .venv)) { python -m venv .venv }
$py = '.venv\Scripts\python.exe'
& $py -m pip install -q --disable-pip-version-check --only-binary :all: -r requirements.txt
if ($LASTEXITCODE) { throw 'pip failed' }
# bin: ffmpeg, the JPG engine and the libheif DLLs
New-Item -ItemType Directory -Force bin\heif | Out-Null
Copy-Item (Get-Item '.venv\Lib\site-packages\imageio_ffmpeg\binaries\ffmpeg*.exe').FullName bin\ffmpeg.exe
if (-not (Test-Path bin\heif\libheif.dll)) {
  Invoke-WebRequest 'https://github.com/cauchunho143/ImgToJpg/releases/download/v1.2.1/ImgToJpg.zip' -OutFile heif.zip -UseBasicParsing
  if ((Get-FileHash heif.zip).Hash -ne '81CB20A34890ADADE38A1632403565C0539D62BA313D6C6C5635501252170623') { throw 'Wrong checksum: heif.zip' }
  Expand-Archive heif.zip heif_tmp -Force
  Copy-Item heif_tmp\ImgToJpg\heif\* bin\heif
}
$fw = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319"
& "$fw\csc.exe" /nologo /target:exe /platform:x64 /optimize+ /unsafe /codepage:65001 /out:bin\JpgEngine.exe /win32manifest:engine\app.manifest `
  "/lib:$fw\WPF" /r:PresentationCore.dll /r:PresentationFramework.dll /r:WindowsBase.dll /r:System.Xaml.dll engine\Engine.cs engine\Heif.cs engine\Cli.cs
if ($LASTEXITCODE) { throw 'csc failed' }
& $py -m PyInstaller --noconfirm --log-level ERROR --windowed --onedir --name BoCongCuAnh --icon icon.ico --add-data 'model;model' --add-data 'bin;bin' --add-data 'ui;ui' --add-data 'icon.ico;.' --add-data 'THIRD_PARTY.md;.' --add-data 'LICENSE;.' main.py
if ($LASTEXITCODE) { throw 'PyInstaller failed' }
if (Test-Path BoCongCuAnh.zip) { Remove-Item BoCongCuAnh.zip }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::CreateFromDirectory("$PSScriptRoot\dist\BoCongCuAnh", "$PSScriptRoot\BoCongCuAnh.zip", 'Optimal', $true)