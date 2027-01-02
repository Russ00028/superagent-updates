$ErrorActionPreference = "Stop"
$name = "Master"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $root

function New-ZipArchive {
    param([string]$SourceDir, [string]$ZipPath)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    for ($attempt = 1; $attempt -le 5; $attempt++) {
        if (Test-Path $ZipPath) { Remove-Item $ZipPath -Force -ErrorAction SilentlyContinue }
        try {
            [System.IO.Compression.ZipFile]::CreateFromDirectory($SourceDir, $ZipPath, [System.IO.Compression.CompressionLevel]::Optimal, $false)
            return
        } catch {
            if ($attempt -eq 5) { throw "Could not create $ZipPath after 5 attempts: $_" }
            Start-Sleep -Seconds 2
        }
    }
}

Write-Host "Building MPOMaster v2..." -ForegroundColor Cyan

$python = "python"
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    if (Get-Command py -ErrorAction SilentlyContinue) { $python = "py" }
    else { Write-Host "Python not found." -ForegroundColor Red; exit 1 }
}

Write-Host "[1/5] Running PyInstaller..." -ForegroundColor Yellow
$icon = Join-Path $root "MPOMaster.ico"
$pyiArgs = @("--onedir","--name",$name)
if (Test-Path -LiteralPath $icon) { $pyiArgs += @("--icon", $icon) }
$pyiArgs += @(
    "--collect-all","cryptography",
    "--hidden-import","flask","--hidden-import","flask_limiter","--hidden-import","flask_limiter.util",
    "--hidden-import","werkzeug","--hidden-import","werkzeug.serving","--hidden-import","werkzeug.middleware",
    "--hidden-import","werkzeug.security","--hidden-import","jinja2","--hidden-import","certifi",
    "--hidden-import","psutil","--hidden-import","sqlite3",
    "--exclude-module","MasterDashboard","--exclude-module","auth","--exclude-module","updater",
    "--exclude-module","Mpobot","--exclude-module","wd_agent","--exclude-module","launcher",
    "--exclude-module","remote_config","--exclude-module","device_hints","--exclude-module","node_identity",
    "--exclude-module","sheet_logger","--exclude-module","config","--exclude-module","server",
    "--exclude-module","flows","--exclude-module","banks","--exclude-module","core","--exclude-module","utils",
    "--distpath","dist\master",
    "--workpath","build\master",
    "--specpath","build\master",
    "--clean","--noconfirm",
    "master_launcher.py"
)
& $python -m PyInstaller @pyiArgs
if ($LASTEXITCODE -ne 0) { Write-Host "PyInstaller FAILED ($LASTEXITCODE)" -ForegroundColor Red; exit $LASTEXITCODE }

$dist = "dist\master\$name"
Write-Host "[2/5] Copying core files..." -ForegroundColor Yellow
$legacy = Join-Path $dist "MPOMasterv2.exe"
if (Test-Path (Join-Path $dist "$name.exe")) { Copy-Item (Join-Path $dist "$name.exe") $legacy -Force; Write-Host "  ~ legacy copy MPOMasterv2.exe" -ForegroundColor DarkGray }

foreach ($f in "MasterDashboard.py","auth.py","updater.py","master_launcher.py") {
    if (Test-Path $f) { Copy-Item $f "$dist\$f" -Force; Write-Host "  + $f" -ForegroundColor Green }
    else { Write-Host "  ! MISSING $f" -ForegroundColor Yellow }
}
if (Test-Path "core") {
    New-Item -ItemType Directory -Force "$dist\core" | Out-Null
    Copy-Item "core\*.py" "$dist\core\" -Force
    Write-Host "  + core/" -ForegroundColor Green
} else { Write-Host "  ! MISSING core folder" -ForegroundColor Yellow }
$bootstrapHelper = Join-Path $root "LegacyBootstrap.exe"
if (Test-Path -LiteralPath $bootstrapHelper) {
    Copy-Item $bootstrapHelper (Join-Path $dist "LegacyBootstrap.exe") -Force
    Write-Host "  + LegacyBootstrap.exe" -ForegroundColor Green
} else { Write-Host "  ! MISSING LegacyBootstrap.exe (run build-legacy-bootstrap.ps1 first)" -ForegroundColor Yellow }
if (Test-Path "ui") {
    New-Item -ItemType Directory -Force "$dist\ui" | Out-Null
    Copy-Item "ui\*" "$dist\ui\" -Recurse -Force
    Write-Host "  + ui/" -ForegroundColor Green
}
foreach ($opt in "assets") {
    if (Test-Path $opt) {
        New-Item -ItemType Directory -Force "$dist\$opt" | Out-Null
        Copy-Item "$opt\*" "$dist\$opt\" -Recurse -Force
        Write-Host "  + $opt/" -ForegroundColor Green
    }
}

Write-Host "[3/5] Configuring updater..." -ForegroundColor Yellow
$seedUpdater = @{
    enabled=$true; app_name="MPOMaster"
    manifest_url="https://raw.githubusercontent.com/Russ00028/superagent-updates/main/master-v2-version.json"
    github_repo="Russ00028/superagent-updates"; branch="main"
    check_on_start=$false; check_interval_hours=6
    auto_download=$false; auto_apply_code=$false; auto_apply_full=$false; channel="stable"
} | ConvertTo-Json
[System.IO.File]::WriteAllText((Join-Path $dist "master_updater_settings.json"), $seedUpdater, (New-Object System.Text.UTF8Encoding($false)))
[System.IO.File]::WriteAllText((Join-Path $dist "updater_settings.json"), $seedUpdater, (New-Object System.Text.UTF8Encoding($false)))

$readme = @"
MPO MASTER V2
First run creates master_data and asks for admin setup.
Use Settings > Download node_config.json to pair Nodes.
Dashboard: http://MASTER-IP:9091
"@
[System.IO.File]::WriteAllText((Join-Path $dist "README.txt"), $readme, (New-Object System.Text.UTF8Encoding($false)))

Write-Host "[4/5] Creating release packages..." -ForegroundColor Yellow
$release = "release"
New-Item -ItemType Directory -Force $release | Out-Null

$versionSource = $null
if (Test-Path "master-v2-version.json") { $versionSource = "master-v2-version.json" }
elseif (Test-Path "master-version.json") { $versionSource = "master-version.json" }
$versionManifest = $null
if ($versionSource) { $versionManifest = Get-Content $versionSource -Raw | ConvertFrom-Json }
$releaseVersion = if ($versionManifest -and $versionManifest.version) { [string]$versionManifest.version } else { "0.0.0" }
$releaseTag = "v$releaseVersion"
$releaseBaseUrl = "https://github.com/Russ00028/superagent-updates/releases/download/$releaseTag"

$stage = "$release\master-code-staging"
if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force $stage | Out-Null
foreach ($f in "MasterDashboard.py","auth.py","updater.py","master_launcher.py") { if (Test-Path $f) { Copy-Item $f "$stage\$f" -Force } }
if (Test-Path "core") { New-Item -ItemType Directory -Force "$stage\core" | Out-Null; Copy-Item "core\*.py" "$stage\core\" -Force }
if (Test-Path "ui") { New-Item -ItemType Directory -Force "$stage\ui" | Out-Null; Copy-Item "ui\*" "$stage\ui\" -Recurse -Force }
if (Test-Path "assets") { New-Item -ItemType Directory -Force "$stage\assets" | Out-Null; Copy-Item "assets\*" "$stage\assets\" -Recurse -Force }
$codeZip = "$release\MPOMasterv2-code.zip"
New-ZipArchive -SourceDir (Join-Path $root $stage) -ZipPath (Join-Path $root $codeZip)
Write-Host "  + code package" -ForegroundColor Green

$fullStage = "$release\master-full-staging"
if (Test-Path $fullStage) { Remove-Item $fullStage -Recurse -Force }
New-Item -ItemType Directory -Force $fullStage | Out-Null
$protectedNames = @("master_updater_settings.json","updater_settings.json","node_config.json","master_config.json","users.json","audit.log","secret.key","flask_secret.key","_apply_update.bat","auth_data","master_data","config","data","data_files","configs","logs","screenshots","thumbnails","backup","archive","bankup","updates","__pycache__")
$protectedPatterns = @("*.bak","*.bak_*","*.backup","*.db","*.db-wal","*.db-shm","*.log","master_config.json*","users.json*","secret.key*")
foreach ($item in (Get-ChildItem "$dist" -Force)) {
    $skip = $protectedNames -contains $item.Name
    if (-not $skip) { foreach ($pattern in $protectedPatterns) { if ($item.Name -like $pattern) { $skip=$true; break } } }
    if (-not $skip) { Copy-Item $item.FullName "$fullStage\" -Recurse -Force }
}
Get-ChildItem -LiteralPath $fullStage -Recurse -Force -Directory | Where-Object { $protectedNames -contains $_.Name } | Sort-Object { $_.FullName.Length } -Descending | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }
Get-ChildItem -LiteralPath $fullStage -Recurse -Force -File | Where-Object { $n=$_.Name; ($protectedNames -contains $n) -or ($protectedPatterns | Where-Object { $n -like $_ }) } | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue }
[System.IO.File]::WriteAllText((Join-Path $fullStage "master_updater_settings.json"), $seedUpdater, (New-Object System.Text.UTF8Encoding($false)))
[System.IO.File]::WriteAllText((Join-Path $fullStage "updater_settings.json"), $seedUpdater, (New-Object System.Text.UTF8Encoding($false)))

if ($versionManifest) {
    $localVersion = [ordered]@{
        version = [string]$versionManifest.version
        released = [string]$versionManifest.released
        notes = [string]$versionManifest.notes
        full_version = [string]$versionManifest.version
    } | ConvertTo-Json -Depth 5
    [System.IO.File]::WriteAllText((Join-Path $fullStage "master_version.json"), $localVersion, (New-Object System.Text.UTF8Encoding($false)))
    [System.IO.File]::WriteAllText((Join-Path $fullStage "version.json"), $localVersion, (New-Object System.Text.UTF8Encoding($false)))
}
$fullZip = "$release\MPOMasterv2-full.zip"
New-ZipArchive -SourceDir (Join-Path $root $fullStage) -ZipPath (Join-Path $root $fullZip)
Write-Host "  + full package" -ForegroundColor Green

Write-Host "[5/5] Updating manifests..." -ForegroundColor Yellow
$codeHash = (Get-FileHash $codeZip -Algorithm SHA256).Hash
$fullHash = (Get-FileHash $fullZip -Algorithm SHA256).Hash
$codeSize = (Get-Item $codeZip).Length
$fullSize = (Get-Item $fullZip).Length
if ($versionManifest) {
    $fullRequired = $false
    if ($null -ne $versionManifest.PSObject.Properties['full_required']) {
        $fullRequired = [bool]$versionManifest.full_required
    }
    $outManifest = [ordered]@{
        version = [string]$versionManifest.version
        released = [string]$versionManifest.released
        notes = [string]$versionManifest.notes
        full_required = $fullRequired
        code = [ordered]@{ url="$releaseBaseUrl/MPOMasterv2-code.zip"; sha256=$codeHash; size=$codeSize }
        full = [ordered]@{ url="$releaseBaseUrl/MPOMasterv2-full.zip"; sha256=$fullHash; size=$fullSize }
    }
    $json = $outManifest | ConvertTo-Json -Depth 10
    [System.IO.File]::WriteAllText((Join-Path $root "master-v2-version.json"), $json, (New-Object System.Text.UTF8Encoding($false)))
    [System.IO.File]::WriteAllText((Join-Path $root "master-version.json"), $json, (New-Object System.Text.UTF8Encoding($false)))
    [System.IO.File]::WriteAllText((Join-Path $release "master-v2-version.json"), $json, (New-Object System.Text.UTF8Encoding($false)))
    [System.IO.File]::WriteAllText((Join-Path $release "master-version.json"), $json, (New-Object System.Text.UTF8Encoding($false)))
    if ($localVersion) {
        [System.IO.File]::WriteAllText((Join-Path $dist "version.json"), $localVersion, (New-Object System.Text.UTF8Encoding($false)))
        [System.IO.File]::WriteAllText((Join-Path $dist "master_version.json"), $localVersion, (New-Object System.Text.UTF8Encoding($false)))
    }
    Copy-Item (Join-Path $root "master-v2-version.json") (Join-Path $dist "master-v2-version.json") -Force
}
Write-Host "BUILD COMPLETE" -ForegroundColor Green
Write-Host "  $codeZip"
Write-Host "  $fullZip"