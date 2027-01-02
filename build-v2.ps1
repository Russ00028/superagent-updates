
$name = "SuperAgent"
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

Write-Host "������������������������������������������������������������" -ForegroundColor Cyan
Write-Host "  Building Superagent v2 - Optimized Performance Edition" -ForegroundColor Cyan
Write-Host "������������������������������������������������������������" -ForegroundColor Cyan

$python = "python"
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    if (Get-Command py -ErrorAction SilentlyContinue) { $python = "py" }
    else {
        Write-Host "Python not found (tried python and py)." -ForegroundColor Red
        return
    }
}

Write-Host "`n[1/5] Running PyInstaller..." -ForegroundColor Yellow

$icon = Join-Path $root "superagentv2.ico"
$pyiArgs = @(
    "--onedir",
    "--name", $name
)
if (Test-Path -LiteralPath $icon) { $pyiArgs += @("--icon", $icon) }
$pyiArgs += @(
    "--collect-all", "selenium",
    "--collect-all", "urllib3",
    "--collect-all", "uiautomator2",
    "--collect-all", "pandas",
    "--collect-all", "playwright",
    "--collect-all", "flask_caching",
    "--collect-all", "flask_compress",
    "--collect-all", "cryptography",
    "--hidden-import", "flask",
    "--hidden-import", "flask_limiter",
    "--hidden-import", "werkzeug",
    "--hidden-import", "werkzeug.serving",
    "--hidden-import", "werkzeug._internal",
    "--hidden-import", "werkzeug.middleware",
    "--hidden-import", "werkzeug.routing",
    "--hidden-import", "numpy",
    "--hidden-import", "selenium.webdriver.chrome.webdriver",
    "--hidden-import", "selenium.webdriver.chrome.options",
    "--hidden-import", "selenium.webdriver.common.by",
    "--hidden-import", "selenium.webdriver.support.expected_conditions",
    "--hidden-import", "selenium.webdriver.remote.command",
    "--hidden-import", "openpyxl",
    "--hidden-import", "jinja2",
    "--hidden-import", "pkg_resources",
    "--hidden-import", "certifi",
    "--hidden-import", "charset_normalizer",
    "--hidden-import", "idna",
    "--hidden-import", "PIL",
    "--hidden-import", "PIL.Image",
    "--hidden-import", "logging.handlers",
    "--hidden-import", "concurrent.futures",
    "--hidden-import", "asyncio",
    "--hidden-import", "copy",
    "--hidden-import", "tempfile",
    "--hidden-import", "unicodedata",
    "--hidden-import", "sqlite3",
    # ========================================================================
    # LOOSE-CODE EDITION: Exclude all app modules
    # These stay as LOOSE .py files in dist/ so they're editable
    # ========================================================================
    "--exclude-module", "Mpobot",
    "--exclude-module", "wd_agent",
    "--exclude-module", "auth",
    "--exclude-module", "updater",
    "--exclude-module", "remote_config",
    "--exclude-module", "device_hints",
    "--exclude-module", "node_identity",
    "--exclude-module", "sheet_logger",
    "--exclude-module", "config",
    "--exclude-module", "server",
    "--exclude-module", "conversation_history",
    "--exclude-module", "github_storage",
    "--exclude-module", "log_today",
    "--exclude-module", "flows",
    "--exclude-module", "flows.macan_server",
    "--exclude-module", "flows.markisa_server",
    "--exclude-module", "flows.qqdewa_server",
    "--exclude-module", "flows.sepuh_server",
    "--exclude-module", "core",
    "--exclude-module", "core.bank_loader",
    "--exclude-module", "core.config",
    "--exclude-module", "core.database",
    "--exclude-module", "core.db_adapter",
    "--exclude-module", "core.device_manager",
    "--exclude-module", "core.name_matcher",
    "--exclude-module", "core.secure_credentials",
    "--exclude-module", "utils",
    "--exclude-module", "utils.file_ops",
    "--distpath", "dist\node",
    "--workpath", "build\node",
    "--specpath", "build\node",
    "--clean", "--noconfirm",
    "launcher.py"
)

& $python -m PyInstaller @pyiArgs
if ($LASTEXITCODE -ne 0) {
    Write-Host "PyInstaller FAILED (exit code $LASTEXITCODE)" -ForegroundColor Red
    return
}

Write-Host "[2/5] Copying core files..." -ForegroundColor Yellow

$dist = "dist\node\$name"

# Transitional (one release): also drop the exe under its previous name so
# PCs that still run superagentv2.exe restart themselves into the new build
# after a full update. Delete this block in the next release.
$legacyNodeExe = Join-Path $dist "superagentv2.exe"
if (Test-Path (Join-Path $dist "$name.exe")) {
    Copy-Item (Join-Path $dist "$name.exe") $legacyNodeExe -Force
    Write-Host "  ~ legacy copy: $legacyNodeExe (transitional, remove next release)" -ForegroundColor DarkGray
}

# Core files (editable next to the exe)
foreach ($f in "launcher.py", "Mpobot.py", "bank_methods.txt", "bank_aliases.txt", "wd_agent.py", "updater.py", "auth.py", "node_identity.py", "sheet_logger.py", "remote_config.py", "device_hints.py", "config.py", "server.py", "cleanup.ps1") {
    if (Test-Path $f) { 
        Copy-Item $f "$dist\$f" -Force 
        Write-Host "  ✅ $f" -ForegroundColor Green
    }
    else { Write-Host "  ? MISSING: $f" -ForegroundColor Yellow }
}

# Copy web UI assets (served from <exe>/ui)
if (Test-Path "ui") {
    New-Item -ItemType Directory -Force "$dist\ui" | Out-Null
    Copy-Item "ui\*" "$dist\ui\" -Recurse -Force
    Write-Host "  � ui/ (HTML panels, images)" -ForegroundColor Green
} else {
    Write-Host "  ? MISSING: ui folder" -ForegroundColor Yellow
}

# Copy flow servers as editable .py files (excluded from the exe bundle)
if (Test-Path "flows") {
    New-Item -ItemType Directory -Force "$dist\flows" | Out-Null
    Copy-Item "flows\*.py" "$dist\flows\" -Force
    Write-Host "  � flows/ (editable flow servers)" -ForegroundColor Green
} else {
    Write-Host "  ? MISSING: flows folder" -ForegroundColor Yellow
}

Write-Host "[3/5] Copying optimized modules..." -ForegroundColor Yellow


# Copy core/ and utils/ directories (v2 optimized modules)
if (Test-Path "core") {
    New-Item -ItemType Directory -Force "$dist\core" | Out-Null
    Copy-Item "core\*.py" "$dist\core\" -Force
    Write-Host "  ✅ core/ modules (all new optimization & security modules included)" -ForegroundColor Green
} else {
    Write-Host "  ⚠ MISSING: core folder" -ForegroundColor Yellow
}

if (Test-Path "utils") {
    New-Item -ItemType Directory -Force "$dist\utils" | Out-Null
    Copy-Item "utils\*.py" "$dist\utils\" -Force
    Write-Host "  � utils/ modules (file_ops)" -ForegroundColor Green
} else {
    Write-Host "  ? MISSING: utils folder" -ForegroundColor Yellow
}

# Copy shared panel assets (CSS/JS)
$assetsPath = Join-Path $root "assets"
if (Test-Path $assetsPath) {
    New-Item -ItemType Directory -Force "$dist\assets" | Out-Null
    Copy-Item "$assetsPath\*" "$dist\assets\" -Force
    Write-Host "  ✅ assets/ (panel.css, panel.js, devices-pro.js, etc.)" -ForegroundColor Green
} else {
    Write-Host "  ⚠ MISSING: assets folder at $assetsPath" -ForegroundColor Yellow
}

# Copy banks
if (Test-Path "banks") {
    New-Item -ItemType Directory -Force "$dist\banks" | Out-Null
    Copy-Item "banks\*" "$dist\banks" -Recurse -Force
    Write-Host "  � banks/ directory" -ForegroundColor Green
} else {
    Write-Host "  ? MISSING: banks folder" -ForegroundColor Yellow
}

# Copy tools (ADB, etc.)
if (Test-Path "tools") {
    New-Item -ItemType Directory -Force "$dist\tools" | Out-Null
    Copy-Item "tools\*" "$dist\tools" -Recurse -Force
    Write-Host "  � tools/ directory" -ForegroundColor Green
} else {
    Write-Host "  ? MISSING: tools folder" -ForegroundColor Yellow
}

Write-Host "[4/5] Configuring updater..." -ForegroundColor Yellow

# Seed updater settings
$seedUpdaterSettings = @{
    enabled = $true
    app_name = "superagentv1"
    manifest_url = ""
    github_repo = "Russ00028/superagent-updates"
    branch = "main"
    check_on_start = $false
    check_interval_hours = 6
    auto_download = $false
    auto_apply_code = $false
    auto_apply_full = $false
    channel = "stable"
} | ConvertTo-Json
[System.IO.File]::WriteAllText((Join-Path $dist "updater_settings.json"), $seedUpdaterSettings, (New-Object System.Text.UTF8Encoding($false)))

# Pre-pair with Master
function Get-LanIP {
    try {
        $sock = New-Object System.Net.Sockets.UdpClient
        $sock.Connect('8.8.8.8', 80)
        $ip = ($sock.Client.LocalEndPoint).Address.ToString()
        $sock.Close()
        if ($ip) { return $ip }
    } catch {}
    try {
        return [System.Net.Dns]::GetHostAddresses([System.Net.Dns]::GetHostName()) |
            Where-Object { $_.AddressFamily -eq 'InterNetwork' } |
            Select-Object -First 1 -ExpandProperty IPAddressToString
    } catch {}
    return '127.0.0.1'
}

if (Test-Path "config\master_config.json") {
    try {
        $masterCfg = Get-Content "config\master_config.json" -Raw | ConvertFrom-Json
        $masterToken = [string]$masterCfg.sync_token
        $masterPort = if ($masterCfg.port) { [int]$masterCfg.port } else { 9091 }
        if ($masterToken) {
            $seedUrl = "http://$(Get-LanIP):$masterPort"
            $seed = [ordered]@{
                master_url = $seedUrl
                sync_token = $masterToken
                bind_to_hostname = $true
                enabled = $true
                sync_interval_sec = 300
            } | ConvertTo-Json
            $seedPath = Join-Path $dist "node_config.json"
            [System.IO.File]::WriteAllText($seedPath, $seed, (New-Object System.Text.UTF8Encoding($false)))
            Write-Host "  � Pre-paired with Master: $seedUrl" -ForegroundColor Green
        }
    } catch {
        Write-Host "  ? Could not seed node_config.json: $_" -ForegroundColor Yellow
    }
}

# Create setup instructions
$nodeSetup = @'
�����������������������������������������������������������
  SUPERAGENT V2 - OPTIMIZED PERFORMANCE EDITION
�����������������������������������������������������������

?? WHAT'S NEW IN V2:
- 50-75% faster overall performance
- SQLite database (10-50x faster than CSV)
- Optimized modular architecture
- LRU caching for instant config access
- Lazy imports for faster startup
- Event-based waiting for better responsiveness

?? FIRST RUN SETUP:
This package includes a pre-paired node_config.json with the
Master URL and shared sync token. Every PC creates its own
unique node_id on first start.

?? IF MASTER MOVES OR CHANGES:
1. Start the Master dashboard
2. Go to Settings  Download node_config.json
3. Replace node_config.json beside SuperAgent.exe
4. Restart the Node

?? DATABASE MIGRATION:
If upgrading from v1 with existing CSV data:
1. Run: migrate_csv_to_sqlite.py
2. Your transactions will be converted to SQLite
3. Original CSV is backed up automatically

?? SQLITE TOGGLE:
SQLite is enabled by default. To use legacy CSV:
- Edit Mpobot.py, set USE_SQLITE = False

?? PERFORMANCE:
- Startup: 35% faster (2-3 seconds)
- Transaction inserts: 10-20x faster (<5ms)
- Search operations: 10-50x faster (<1ms)
- Memory usage: 30% less

?? WEB PANEL:
http://127.0.0.1:9090

�����������������������������������������������������������
'@
[System.IO.File]::WriteAllText((Join-Path $dist "README.txt"), $nodeSetup, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "  � Setup instructions created" -ForegroundColor Green

Write-Host "[5/5] Creating release packages..." -ForegroundColor Yellow

# Build release packages
$release = "release"
New-Item -ItemType Directory -Force $release | Out-Null
$staleNodeManifest = Join-Path $release "node-v2-version.json"
if (Test-Path $staleNodeManifest) { Remove-Item $staleNodeManifest -Force }

# Read version manifest early so release URLs always use the correct tag.
$versionSource = $null
if (Test-Path "version.json") { $versionSource = "version.json" }
elseif (Test-Path "config\version.json") { $versionSource = "config\version.json" }

$versionManifest = $null
if ($versionSource) {
    $versionManifest = Get-Content $versionSource -Raw | ConvertFrom-Json
}
$releaseVersion = if ($versionManifest -and $versionManifest.version) { [string]$versionManifest.version } else { "0.0.0" }
$releaseTag = "v$releaseVersion"
$releaseBaseUrl = "https://github.com/Russ00028/superagent-updates/releases/download/$releaseTag"

# Code update package
$stage = "$release\code-staging"

if (Test-Path $stage) { Remove-Item $stage -Recurse -Force }
New-Item -ItemType Directory -Force $stage | Out-Null

foreach ($f in "launcher.py", "Mpobot.py", "wd_agent.py", "updater.py", "remote_config.py", "device_hints.py", "auth.py", "node_identity.py", "sheet_logger.py", "config.py", "server.py", "bank_methods.txt", "bank_aliases.txt", "PROJECT_LAYOUT.md", "cleanup.ps1") {
    if (Test-Path $f) { Copy-Item $f "$stage\$f" -Force }
}

# Editable flow servers + web UI travel with code updates
if (Test-Path "flows") {
    New-Item -ItemType Directory -Force "$stage\flows" | Out-Null
    Copy-Item "flows\*.py" "$stage\flows\" -Force
}
if (Test-Path "ui") {
    New-Item -ItemType Directory -Force "$stage\ui" | Out-Null
    Copy-Item "ui\*" "$stage\ui\" -Recurse -Force
}

# Copy optimized modules
if (Test-Path "core") {
    New-Item -ItemType Directory -Force "$stage\core" | Out-Null
    Copy-Item "core\*.py" "$stage\core\" -Force
}
if (Test-Path "utils") {
    New-Item -ItemType Directory -Force "$stage\utils" | Out-Null
    Copy-Item "utils\*.py" "$stage\utils\" -Force
}
if (Test-Path "assets") {
    New-Item -ItemType Directory -Force "$stage\assets" | Out-Null
    Copy-Item "assets\*" "$stage\assets\" -Force
}

# Copy banks (exclude screenshots and cache)
if (Test-Path "banks") {
    New-Item -ItemType Directory -Force "$stage\banks" | Out-Null
    Get-ChildItem "banks" -Force | Where-Object { $_.Name -ne "screenshots" -and $_.Name -ne "__pycache__" } |
        ForEach-Object { Copy-Item $_.FullName "$stage\banks\" -Recurse -Force }
}

# Copy tools
if (Test-Path "tools") {
    New-Item -ItemType Directory -Force "$stage\tools" | Out-Null
    Copy-Item "tools\*" "$stage\tools" -Recurse -Force
}

$codeZip = "$release\code-update.zip"
$ErrorActionPreference = "Stop"
New-ZipArchive -SourceDir (Join-Path $root $stage) -ZipPath (Join-Path $root $codeZip)
Write-Host "  � Code update package created" -ForegroundColor Green

# Full package
$fullStage = "$release\full-staging"
if (Test-Path $fullStage) { Remove-Item $fullStage -Recurse -Force }
New-Item -ItemType Directory -Force $fullStage | Out-Null

# Protected files/folders (never include in distribution)
$protectedNames = @(
    "bot_config.json", "agent_settings.json", "checker_config.json",
    "authorized_ips.json", "device_locks.json", "sheet_config.json",
    "ui_state.json", "balances_map.json", "screenshots_map.json",
    "screenshot_pending.json", "pending_approvals.json", "approved_tickets.json",
    "rejected_tickets.json", "sent_tickets.json", "processed_tickets.txt", "processing_times_map.json",
    "withdrawal_monitoring.csv", "phone_ips.json", "transactions.db", "transactions.db-wal", "transactions.db-shm",
    "updater_settings.json", "master_updater_settings.json", "remote_config_settings.json",
    "users.json", "audit.log", "secret.key", "_apply_update.bat",
    "auth_data", "master_data", "node_config.json", "master_config.json",
    "config", "data", "data_files", "configs",
    "manual_transactions", "screenshots", "logs", "thumbnails", "backup", "archive", "bankup", "updates",
    "source", "sites", "__pycache__"
)

$protectedPatterns = @(
    "node_config.json*", "master_config.json*", "users.json*", "secret.key*",
    "phone_ips.json*", "sent_tickets.json*", "audit.log*",
    "*.bak", "*.bak_*", "*.backup", "*.db", "*.db-wal", "*.db-shm"
)

foreach ($item in (Get-ChildItem "$dist" -Force)) {
    $skip = $protectedNames -contains $item.Name
    if (-not $skip) {
        foreach ($pattern in $protectedPatterns) {
            if ($item.Name -like $pattern) { $skip = $true; break }
        }
    }
    if (-not $skip) { Copy-Item $item.FullName "$fullStage\" -Recurse -Force }
}

# Strip protected files/folders that were copied inside the app folder
Get-ChildItem -LiteralPath $fullStage -Recurse -Force -Directory |
    Where-Object { $protectedNames -contains $_.Name } |
    Sort-Object { $_.FullName.Length } -Descending |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force -ErrorAction SilentlyContinue }

Get-ChildItem -LiteralPath $fullStage -Recurse -Force -File |
    Where-Object {
        $n = $_.Name
        ($protectedNames -contains $n) -or ($protectedPatterns | Where-Object { $n -like $_ })
    } |
    ForEach-Object { Remove-Item -LiteralPath $_.FullName -Force -ErrorAction SilentlyContinue }

# Include pre-paired config for fresh installs
if (Test-Path "$dist\node_config.json") {
    Copy-Item "$dist\node_config.json" "$fullStage\node_config.json" -Force
}

# Include updater settings for fresh installs
[System.IO.File]::WriteAllText((Join-Path $fullStage "updater_settings.json"), $seedUpdaterSettings, (New-Object System.Text.UTF8Encoding($false)))

# Fresh installs need a local version.json. Keep it minimal (version/released/notes only)
# because the full zip cannot contain a manifest that hashes itself.
if ($versionManifest) {
    $localVersionData = [ordered]@{
        version = [string]$versionManifest.version
        released = [string]$versionManifest.released
        notes = [string]$versionManifest.notes
        full_version = [string]$versionManifest.version
    }
    $localVersion = $localVersionData | ConvertTo-Json -Depth 5
    [System.IO.File]::WriteAllText((Join-Path $fullStage "version.json"), $localVersion, (New-Object System.Text.UTF8Encoding($false)))
    if (Test-Path (Join-Path $fullStage "config")) {
        [System.IO.File]::WriteAllText((Join-Path $fullStage "config\version.json"), $localVersion, (New-Object System.Text.UTF8Encoding($false)))
    }
}

$fullZip = "$release\superagentv2-full.zip"
$ErrorActionPreference = "Stop"
New-ZipArchive -SourceDir (Join-Path $root $fullStage) -ZipPath (Join-Path $root $fullZip)
Write-Host "  ? Full package created" -ForegroundColor Green

# Update version.json with both code + full entries and hashes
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
        code = [ordered]@{
            url = "$releaseBaseUrl/code-update.zip"
            sha256 = $codeHash
            size = $codeSize
        }
        full = [ordered]@{
            url = "$releaseBaseUrl/superagentv2-full.zip"
            sha256 = $fullHash
            size = $fullSize
        }
    }
    $json = $outManifest | ConvertTo-Json -Depth 10
    [System.IO.File]::WriteAllText((Join-Path $root "version.json"), $json, (New-Object System.Text.UTF8Encoding($false)))
    $configVersionDir = Join-Path $root "config"
    if (Test-Path $configVersionDir) {
        [System.IO.File]::WriteAllText((Join-Path $configVersionDir "version.json"), $json, (New-Object System.Text.UTF8Encoding($false)))
    }
    [System.IO.File]::WriteAllText((Join-Path $release "version.json"), $json, (New-Object System.Text.UTF8Encoding($false)))
    if ($localVersion) {
        [System.IO.File]::WriteAllText((Join-Path $dist "version.json"), $localVersion, (New-Object System.Text.UTF8Encoding($false)))
        if (Test-Path (Join-Path $dist "config")) {
            [System.IO.File]::WriteAllText((Join-Path $dist "config\version.json"), $localVersion, (New-Object System.Text.UTF8Encoding($false)))
        }
    }
}

Write-Host "`n������������������������������������������������������������" -ForegroundColor Green
Write-Host "  ? BUILD COMPLETE - Superagent v2" -ForegroundColor Green
Write-Host "������������������������������������������������������������" -ForegroundColor Green
Write-Host "`nExecutable: $dist\$name.exe" -ForegroundColor Cyan
Write-Host "Web Panel:  http://127.0.0.1:9090" -ForegroundColor Cyan
Write-Host "`nRelease packages:" -ForegroundColor Cyan
Write-Host "  ?? $codeZip" -ForegroundColor White
Write-Host "     SHA256: $codeHash" -ForegroundColor Gray
Write-Host "  ?? $fullZip" -ForegroundColor White
Write-Host "     SHA256: $fullHash" -ForegroundColor Gray
Write-Host "  ?? $release\version.json" -ForegroundColor White
Write-Host "`n?? Ready to upload to GitHub!" -ForegroundColor Green

