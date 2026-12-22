param(
    [switch]$Serial,
    [string[]]$Modules = @(),
    [string[]]$Pattern = @(),
    [int]$Jobs = 0,
    [double]$Timeout = 0
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$env:QT_QPA_PLATFORM = 'offscreen'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$runner = Join-Path $root 'scripts\run_adventure_tests.py'
$runnerArgs = @($runner)
if ($Serial) {
    $runnerArgs += '--serial'
} elseif ($Jobs -gt 0) {
    $runnerArgs += @('--jobs', "$Jobs")
}
if ($Timeout -gt 0) {
    $runnerArgs += @('--timeout', "$Timeout")
}
foreach ($module in $Modules) {
    if ($module) { $runnerArgs += $module }
}
foreach ($item in $Pattern) {
    if ($item) { $runnerArgs += @('--pattern', $item) }
}
Push-Location $root
try {
    python @runnerArgs
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
