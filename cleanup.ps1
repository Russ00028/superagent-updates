<#
    cleanup.ps1 - remove the regenerable build output and caches.

    Safe to run any time: everything it deletes is recreated by
    build-v2.ps1 / build-master-v2.ps1 / publish-update.ps1 or by Python.
    It never touches the shared configuration (phone_ips.json,
    sheet_config.json, bank_methods.txt, bank_aliases.txt), the bank
    modules, the tools or the per-flow data folders.

    Usage:  .\cleanup.ps1          (ask before deleting)
            .\cleanup.ps1 -Force   (delete without asking)
#>
[CmdletBinding()]
param([switch]$Force)

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

$targets = @(
    @{ Path = 'build';                                    What = 'PyInstaller build workspace' },
    @{ Path = 'dist';                                     What = 'packaged .exe output' },
    @{ Path = 'release';                                  What = 'staging copies + publish zips' },
    @{ Path = '__pycache__';                              What = 'python bytecode cache' },
    @{ Path = 'core\__pycache__';                        What = 'python bytecode cache' },
    @{ Path = 'utils\__pycache__';                       What = 'python bytecode cache' },
    @{ Path = 'banks\__pycache__';                       What = 'python bytecode cache' }
)

function Get-SizeMB([string]$p) {
    if (-not (Test-Path -LiteralPath $p)) { return 0 }
    $item = Get-Item -LiteralPath $p
    if (-not $item.PSIsContainer) { return [math]::Round($item.Length / 1MB, 2) }
    $sum = (Get-ChildItem -LiteralPath $p -Recurse -File -ErrorAction SilentlyContinue |
            Measure-Object -Property Length -Sum).Sum
    return [math]::Round($sum / 1MB, 2)
}

$freed = 0
foreach ($t in $targets) {
    $full = Join-Path $root $t.Path
    if (-not (Test-Path -LiteralPath $full)) { continue }
    $mb = Get-SizeMB $full
    Write-Host ("  {0,-22} {1,9} MB   {2}" -f $t.Path, $mb, $t.What) -ForegroundColor DarkGray
    if (-not $Force) {
        $answer = Read-Host ("    delete '{0}'? [y/N] " -f $t.Path)
        if ($answer -notmatch '^(y|yes)$') { continue }
    }
    try {
        Remove-Item -LiteralPath $full -Recurse -Force -ErrorAction Stop
        $freed += $mb
        Write-Host ("    removed {0}" -f $t.Path) -ForegroundColor Green
    } catch {
        Write-Warning ("    could not remove {0}: {1}" -f $t.Path, $_.Exception.Message)
    }
}

Write-Host ""
Write-Host ("Freed {0:N1} MB. Rebuild with .\build-v2.ps1 / .\publish-update.ps1 when needed." -f $freed) -ForegroundColor Cyan
