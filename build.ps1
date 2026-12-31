# Build NVBiosPowerTool.exe (single file, Windows GUI, requests UAC admin)
# Usage:  powershell -ExecutionPolicy Bypass -File .\build.ps1
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot

foreach ($name in @('nvbios.exe', 'vbios-loader.exe')) {
    $p = Join-Path $root "third_party\bin\$name"
    if (-not (Test-Path -LiteralPath $p)) {
        throw "Missing third_party\bin\$name"
    }
}

$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { throw 'Python 3 not found in PATH. Install Python 3.9+ first.' }

$work = Join-Path $root 'build_tmp'
$dist = Join-Path $root 'dist'
New-Item -ItemType Directory -Force -Path $work, $dist | Out-Null
$env:TMP = $work
$env:TEMP = $work

Push-Location $root
try {
    & $py.Source -m PyInstaller --noconfirm --clean --distpath $dist --workpath $work (Join-Path $root 'NVBiosPowerTool.spec')
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }
}
finally {
    Pop-Location
}

$exe = Join-Path $dist 'NVBiosPowerTool.exe'
if (-not (Test-Path -LiteralPath $exe)) { throw 'Build finished but dist\NVBiosPowerTool.exe was not produced.' }
Write-Host "Built: $exe"
