$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    python -m adventure @args
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
