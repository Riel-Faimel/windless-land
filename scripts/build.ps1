$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$serverDir = Join-Path $root 'server'
$outDir = Join-Path $root 'plugin\bin'

New-Item -ItemType Directory -Force -Path $outDir | Out-Null
if (-not $env:GOCACHE) {
    # Keep Go's build cache inside the workspace so a restricted shell can build.
    $env:GOCACHE = Join-Path $root '.cache\go-build'
}

Push-Location $serverDir
try {
    go build -trimpath -ldflags '-s -w' -o (Join-Path $outDir 'yam-server.exe') .
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}

$built = Get-Item (Join-Path $outDir 'yam-server.exe')
Write-Host ("Built {0} ({1:N0} bytes)" -f $built.FullName, $built.Length)
