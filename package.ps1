param([string]$Work = "$PSScriptRoot\build", [string]$Destination = "$PSScriptRoot\dist")
$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$program=Join-Path $Work "dist\DataCabinet"
if (-not (Test-Path -LiteralPath "$program\DataCabinet.exe")) { throw 'Run freeze.ps1 first' }
python .\notices.py $program
if ($LASTEXITCODE -ne 0) { throw 'Failed to package notices' }
$null=New-Item -ItemType Directory -Force -Path $Destination
$payload=Join-Path $Work ("payload-"+[guid]::NewGuid().ToString('N')+'.zip')
[IO.Compression.ZipFile]::CreateFromDirectory($program,$payload)
$compiler=Join-Path $env:SystemRoot "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$setup=Join-Path $Destination 'DataCabinet-Setup-x64.exe'
if (Test-Path -LiteralPath $setup) { throw "Choose a new destination to keep existing builds" }
& $compiler /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 "/win32icon:$Work\cabinet.ico" /reference:System.IO.Compression.dll /reference:System.IO.Compression.FileSystem.dll /reference:Microsoft.CSharp.dll /reference:System.Windows.Forms.dll /reference:System.Drawing.dll "/resource:$payload,cabinet.zip" "/out:$setup" .\Setup.cs
if ($LASTEXITCODE -ne 0) { throw 'Installer compile failed' }
$appVersion = (Get-Item -LiteralPath "$program\DataCabinet.exe").VersionInfo.FileVersion
if (-not $appVersion -or (Get-Item -LiteralPath $setup).VersionInfo.FileVersion -ne $appVersion) {
    throw 'Version mismatch between installer and app'
}
$testFolder=Join-Path $Work ("verify-"+[guid]::NewGuid().ToString('N'))
$proc=Start-Process -FilePath $setup -ArgumentList @('--verify',('"{0}"' -f $testFolder)) -PassThru -Wait -WindowStyle Hidden
if ($proc.ExitCode -ne 0) { throw "Cannot unpack installer" }
$report=Join-Path $testFolder 'report.json'
$proc=Start-Process -FilePath (Join-Path $testFolder 'DataCabinet.exe') -ArgumentList @('--self-test',('"{0}"' -f $report)) -PassThru -WindowStyle Hidden
if (-not $proc.WaitForExit(90000)) { throw "Self-test timed out in $testFolder" }
Get-Content -LiteralPath $report -Encoding UTF8
if ($proc.ExitCode -ne 0 -or (Get-Content $report -Raw | ConvertFrom-Json).steps[-1] -ne 'passed') { throw 'Packaged self-test failed' }
$hash=(Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash
Set-Content -LiteralPath "$setup.sha256" -Value "$hash  DataCabinet-Setup-x64.exe" -Encoding ascii
Get-Item -LiteralPath $setup | Select-Object Name,Length
