$ErrorActionPreference = "Stop"
$name = "LegacyBootstrap"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $root

Write-Host "Building LegacyBootstrap helper..." -ForegroundColor Cyan

$python = "python"
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    if (Get-Command py -ErrorAction SilentlyContinue) { $python = "py" }
    else { Write-Host "Python not found." -ForegroundColor Red; exit 1 }
}

$pyiArgs = @(
    "--onefile",
    "--name", $name,
    "--noconsole",
    "--collect-data", "certifi",
    "--hidden-import", "certifi",
    "--distpath", "dist\legacy_bootstrap",
    "--workpath", "build\legacy_bootstrap",
    "--specpath", "build\legacy_bootstrap",
    "--clean", "--noconfirm",
    "legacy_bootstrap.py"
)
& $python -m PyInstaller @pyiArgs
if ($LASTEXITCODE -ne 0) {
    Write-Host "PyInstaller FAILED ($LASTEXITCODE)" -ForegroundColor Red
    exit $LASTEXITCODE
}

$exe = Join-Path $root "dist\legacy_bootstrap\LegacyBootstrap.exe"
if (-not (Test-Path -LiteralPath $exe)) {
    Write-Host "Expected output missing: $exe" -ForegroundColor Red
    exit 1
}
Copy-Item $exe (Join-Path $root "LegacyBootstrap.exe") -Force
New-Item -ItemType Directory -Force (Join-Path $root "release") | Out-Null
Copy-Item $exe (Join-Path $root "release\LegacyBootstrap.exe") -Force
$hash = (Get-FileHash $exe -Algorithm SHA256).Hash
Write-Host "LegacyBootstrap helper built: $exe" -ForegroundColor Green
Write-Host "SHA256: $hash" -ForegroundColor Gray
