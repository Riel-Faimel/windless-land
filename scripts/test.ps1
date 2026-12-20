$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$serverDir = Join-Path $root 'server'

if (-not $env:GOCACHE) {
    $env:GOCACHE = Join-Path $root '.cache\go-build'
}

Write-Host '--- JavaScript syntax ---'
$jsFiles = @(
    'plugin\index.js',
    'plugin\lib\game-service.js',
    'plugin\lib\gomoku-format.js',
    'plugin\lib\gomoku-http-service.js',
    'plugin\lib\gomoku-tools.js',
    'server\web\app.js',
    'tests\tools.test.mjs',
    'tests\plugin.test.mjs'
)
foreach ($file in $jsFiles) {
    node --check (Join-Path $root $file)
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host '--- Go tests ---'
Push-Location $serverDir
try {
    go test ./...
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

# Run the files directly: the node:test runner spawns child processes that some
# sandboxes deny, while direct execution keeps the tests in this process.
Write-Host '--- Tool-layer contract tests ---'
node (Join-Path $root 'tests\tools.test.mjs')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host '--- Plugin integration tests ---'
node (Join-Path $root 'tests\plugin.test.mjs')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
