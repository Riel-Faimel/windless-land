$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $files = @(
        'adventure-plugin\index.js',
        'adventure-plugin\lib\adventure-account-store.js',
        'adventure-plugin\lib\adventure-actions.js',
        'adventure-plugin\lib\adventure-binding-store.js',
        'adventure-plugin\lib\adventure-event-dispatcher.js',
        'adventure-plugin\lib\adventure-event-log.js',
        'adventure-plugin\lib\adventure-events.js',
        'adventure-plugin\lib\adventure-format.js',
        'adventure-plugin\lib\adventure-heartbeat.js',
        'adventure-plugin\lib\adventure-http-service.js',
        'adventure-plugin\lib\adventure-policy.js',
        'adventure-plugin\lib\adventure-policy-store.js',
        'adventure-plugin\lib\adventure-prompt.js',
        'adventure-plugin\lib\adventure-tools.js',
        'adventure-plugin\lib\adventure-watcher.js',
        'adventure-plugin\lib\game-service.js',
        'adventure-plugin\lib\wire.js',
        'adventure-plugin\tests\account-store.test.mjs',
        'adventure-plugin\tests\accounts.test.mjs',
        'adventure-plugin\tests\actions.test.mjs',
        'adventure-plugin\tests\attention-dispatcher.test.mjs',
        'adventure-plugin\tests\attention-tools.test.mjs',
        'adventure-plugin\tests\binding-store.test.mjs',
        'adventure-plugin\tests\dialogue-attention.test.mjs',
        'adventure-plugin\tests\dispatcher.test.mjs',
        'adventure-plugin\tests\event-log.test.mjs',
        'adventure-plugin\tests\events.test.mjs',
        'adventure-plugin\tests\http-fixtures.mjs',
        'adventure-plugin\tests\http-service.test.mjs',
        'adventure-plugin\tests\heartbeat.test.mjs',
        'adventure-plugin\tests\index-helpers.test.mjs',
        'adventure-plugin\tests\inventory-tools.test.mjs',
        'adventure-plugin\tests\map-info.test.mjs',
        'adventure-plugin\tests\policy-store.test.mjs',
        'adventure-plugin\tests\policy.test.mjs',
        'adventure-plugin\tests\prompt.test.mjs',
        'adventure-plugin\tests\tools.test.mjs',
        'adventure-plugin\tests\watcher.test.mjs',
        'adventure-plugin\tests\wire.test.mjs'
    )
    foreach ($file in $files) {
        node --check (Join-Path $root $file)
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }

    $tests = @(
        'adventure-plugin\tests\account-store.test.mjs',
        'adventure-plugin\tests\accounts.test.mjs',
        'adventure-plugin\tests\actions.test.mjs',
        'adventure-plugin\tests\attention-dispatcher.test.mjs',
        'adventure-plugin\tests\attention-tools.test.mjs',
        'adventure-plugin\tests\binding-store.test.mjs',
        'adventure-plugin\tests\dialogue-attention.test.mjs',
        'adventure-plugin\tests\dispatcher.test.mjs',
        'adventure-plugin\tests\event-log.test.mjs',
        'adventure-plugin\tests\events.test.mjs',
        'adventure-plugin\tests\http-service.test.mjs',
        'adventure-plugin\tests\heartbeat.test.mjs',
        'adventure-plugin\tests\index-helpers.test.mjs',
        'adventure-plugin\tests\inventory-tools.test.mjs',
        'adventure-plugin\tests\map-info.test.mjs',
        'adventure-plugin\tests\policy-store.test.mjs',
        'adventure-plugin\tests\policy.test.mjs',
        'adventure-plugin\tests\prompt.test.mjs',
        'adventure-plugin\tests\tools.test.mjs',
        'adventure-plugin\tests\watcher.test.mjs',
        'adventure-plugin\tests\wire.test.mjs'
    )
    $testArguments = @('--test', '--test-force-exit')
    foreach ($testFile in $tests) {
        $testArguments += (Join-Path $root $testFile)
    }
    & node @testArguments
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}
