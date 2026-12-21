$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$env:QT_QPA_PLATFORM = 'offscreen'
$env:PYTHONIOENCODING = 'utf-8'
Push-Location $root
try {
    python -m unittest discover -s adventure/tests -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    python -m unittest discover -s adventure/terrain/tests -v
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}
