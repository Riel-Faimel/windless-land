$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$serverDir = Join-Path $root 'server'

if (-not $env:GOCACHE) {
    $env:GOCACHE = Join-Path $root '.cache\go-build'
}

Write-Host '--- JavaScript syntax ---'
node --check (Join-Path $root 'plugin\index.js')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
node --check (Join-Path $root 'server\web\app.js')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host '--- Go tests ---'
Push-Location $serverDir
try {
    go test ./...
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

Write-Host '--- Plugin integration tests ---'
# Run the file directly: the node:test runner spawns child processes that some
# sandboxes deny, while direct execution keeps the tests in this process.
node (Join-Path $root 'tests\plugin.test.mjs')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
