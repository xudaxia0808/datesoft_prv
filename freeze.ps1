param([string]$Work = "$PSScriptRoot\build")
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$null = New-Item -ItemType Directory -Force -Path $Work
$env:PYINSTALLER_CONFIG_DIR = Join-Path $Work 'pibuild'
$env:PYTHONNOUSERSITE='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$icon = Join-Path $Work 'cabinet.ico'
& .\icon.ps1 -Path $icon
$version = python -c "from common import VERSION; print(VERSION)"
if ($LASTEXITCODE -ne 0 -or $version -notmatch '^\d+\.\d+\.\d+$') { throw 'Invalid DataCabinet version' }
$numeric = $version.Replace('.',',') + ',0'
$metadata = Join-Path $Work 'version.txt'
@"
VSVersionInfo(
  ffi=FixedFileInfo(filevers=($numeric), prodvers=($numeric), mask=63, flags=0,
                    OS=0x40004, fileType=1, subtype=0, date=(0,0)),
  kids=[StringFileInfo([StringTable('040904b0', [
    StringStruct('FileDescription', 'DataCabinet'),
    StringStruct('ProductName', 'DataCabinet'),
    StringStruct('FileVersion', '$version.0'),
    StringStruct('ProductVersion', '$version')])]),
    VarFileInfo([VarStruct('Translation', [1033,1200])])])
"@ | Set-Content -LiteralPath $metadata -Encoding ascii
$skip='numpy scipy IPython PyQt5 matplotlib pandas sqlalchemy pytest win32com jinja2 setuptools psutil lxml brotli OpenSSL zstandard zmq pygments yaml notebook pydoc tornado PIL.ImageQt pygame'
$flags=foreach ($name in $skip.Split(' ')) { '--exclude-module'; $name }
python -m PyInstaller --name DataCabinet --version-file $metadata --icon $icon --add-data "$icon;." --noconfirm --onedir --windowed --noupx --log-level WARN --specpath $Work --workpath "$Work\build" --distpath "$Work\dist" --paths $PSScriptRoot @flags app.py
if ($LASTEXITCODE -ne 0) { throw 'Freezing failed' }
