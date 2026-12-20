$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $files = @(
        'adventure-plugin\index.js',
        'adventure-plugin\lib\adventure-format.js',
        'adventure-plugin\lib\adventure-http-service.js',
        'adventure-plugin\lib\adventure-tools.js',
        'adventure-plugin\lib\game-service.js',
        'adventure-plugin\tests\http-service.test.mjs',
        'adventure-plugin\tests\tools.test.mjs'
    )
    foreach ($file in $files) {
        node --check (Join-Path $root $file)
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }

    node --test-force-exit (Join-Path $root 'adventure-plugin\tests\tools.test.mjs')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    node --test-force-exit (Join-Path $root 'adventure-plugin\tests\http-service.test.mjs')
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}
