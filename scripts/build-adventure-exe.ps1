param(
    [switch]$Msix,
    [switch]$RegenerateAssets
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $env:PYTHONIOENCODING = 'utf-8'
    $assets = @(
        'packaging\windows\adventure.ico',
        'packaging\msix\Assets\Square150x150Logo.png',
        'packaging\msix\Assets\Square44x44Logo.png',
        'packaging\msix\Assets\StoreLogo.png'
    )
    $missing = $assets | Where-Object { -not (Test-Path $_) }
    if ($RegenerateAssets -or $missing) {
        $env:QT_QPA_PLATFORM = 'offscreen'
        python scripts\adventure-packaging-assets.py
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }

    python -m PyInstaller --noconfirm --clean packaging\adventure.spec
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    if (-not (Test-Path 'dist\YamAdventure.exe')) {
        throw 'PyInstaller finished without producing dist\YamAdventure.exe.'
    }
    Write-Host "Built: $root\dist\YamAdventure.exe"

    if ($Msix) {
        $stage = Join-Path $root 'dist\msix'
        if (Test-Path $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
        New-Item -ItemType Directory -Path $stage | Out-Null
        Copy-Item -LiteralPath (Join-Path $root 'packaging\msix\AppxManifest.xml') -Destination $stage
        Copy-Item -LiteralPath (Join-Path $root 'dist\YamAdventure.exe') -Destination $stage
        Copy-Item -LiteralPath (Join-Path $root 'packaging\msix\Assets') -Destination $stage -Recurse
        Write-Host "MSIX layout prepared at: $stage"
        Write-Host 'Edit Identity/@Publisher in AppxManifest.xml to match your signing certificate before packaging.'
    }
} finally {
    Pop-Location
}
